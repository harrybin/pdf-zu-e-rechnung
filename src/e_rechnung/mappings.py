"""Strict declarative mappings and local, consent-based SQLite rule storage."""

from __future__ import annotations

import json
import re
import sqlite3
import zipfile
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from typing import NotRequired, TypedDict, cast
from uuid import uuid4

from jsonschema import Draft202012Validator

from .invoice import HEADER, LINE, InvoiceError, Parser, canonical

MAX_MAPPING_BYTES = 256 * 1024
MAX_MAPPINGS = 200
MAX_BUNDLE_BYTES = (MAX_MAPPINGS + 1) * MAX_MAPPING_BYTES
PARSER_FAMILY = {
    "decimal-comma": "number", "decimal-point": "number", "date-dmy": "date", "date-mdy": "date",
    "postcode-de": "text", "city-de": "text", "currency-label": "currency",
}
HEADER_DEFAULTS = {"BT-3": "380", "BT-5": "EUR", "BT-40": "DE", "BT-55": "DE", "BT-81": "30"}


class Region(TypedDict):
    """A normalized region on a specific one-based page."""

    page: int
    box: list[float]


class Mark(Region):
    """A stable literal mark in a region."""

    text: str
    tolerance: NotRequired[float]


class Selector(TypedDict):
    """Evidence identifying a known issuer and layout."""

    issuer: Mark
    anchors: list[Mark]


class Rule(Region):
    """A field crop, optionally extracting only after a stable literal label.

    ``page_end`` repeats the crop on following pages; ``select`` picks one row of a
    variable-height block: the first parseable row or the row before the first
    German postcode row.
    """

    page_end: NotRequired[int]
    anchor: NotRequired[str]
    parser: str
    select: NotRequired[str]


class Column(TypedDict):
    """A horizontal interval and parser."""

    x: list[float]
    parser: str
    anchor: str


class AmountRows(TypedDict):
    stop: list[str]
    quantity_unit: NotRequired[str]


class Table(TypedDict):
    """A sequence of bounded regions after a literal table header."""

    page_start: int
    page_end: int
    box: list[float]
    header: str
    columns: dict[str, Column]
    amount_rows: NotRequired[AmountRows]


class Mapping(TypedDict):
    """Runtime representation of a validated v1 mapping."""

    version: int
    selector: Selector
    fields: dict[str, Rule]
    lines: list[Table]
    omitted: NotRequired[list[str]]
    defaults: NotRequired[dict[str, str]]


@dataclass(frozen=True)
class RuleVersion:
    """One immutable local revision of a confirmed layout rule."""

    revision: int
    key: str
    created_at: str
    mapping: Mapping


def _literal(text: str) -> None:
    if not text.strip() or re.search(r"[/\\\[\]{}<>`^$*+?|=;\x00-\x1f]", text):
        raise InvoiceError("Mapping: Nur einfache Literalanker ohne Pfade oder Ausdrücke.")


def _box(box: list[float]) -> None:
    if box[0] >= box[2] or box[1] >= box[3]:
        raise InvoiceError("Mapping: Rechteck benötigt positive Breite und Höhe.")


def _parser(actual: str, expected: Parser) -> None:
    if PARSER_FAMILY.get(actual, actual) != expected:
        raise InvoiceError("Mapping: Parser passt nicht zum Feldtyp.")


def mapping_bytes(mapping: Mapping) -> bytes:
    """Return canonical bytes used to identify an exact layout mapping."""
    return json.dumps(mapping, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def parse_mapping(data: bytes) -> Mapping:
    """Reject unknown terms, executable content and unbounded or ambiguous shapes."""
    if len(data) > MAX_MAPPING_BYTES:
        raise InvoiceError("Mapping überschreitet 256 KiB.")

    def unique_pairs(pairs: list[tuple]) -> dict:
        values = dict(pairs)
        if len(values) != len(pairs):
            raise InvoiceError("Mapping: Doppelte JSON-Schlüssel.")
        return values

    def reject_constant(_value: str) -> None:
        raise InvoiceError("Mapping: Keine nicht-endlichen Koordinaten.")

    try:
        parsed = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_pairs,
                            parse_constant=reject_constant)
    except (UnicodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, InvoiceError):
            raise
        raise InvoiceError("Mapping: Ungültiges UTF-8-JSON.") from exc
    schema = json.loads(files("e_rechnung").joinpath("mapping-v1.schema.json").read_text())
    validator = Draft202012Validator(schema)
    if not validator.is_valid(parsed) or type(parsed["version"]) is not int:
        raise InvoiceError("Mapping: Struktur stimmt nicht mit Schema v1 überein.")
    mapping = cast(Mapping, parsed)
    if not mapping["fields"] and not mapping["lines"] and not mapping.get("omitted") \
            and not mapping.get("defaults"):
        raise InvoiceError("Mapping enthält keine Feld- oder Tabellenregeln.")
    if any(key not in HEADER or HEADER[key].required or key in mapping["fields"]
           for key in mapping.get("omitted", [])):
        raise InvoiceError("Mapping: Nur nicht zugeordnete optionale Kopffelder dürfen ausgelassen werden.")
    for mark in [mapping["selector"]["issuer"], *mapping["selector"]["anchors"]]:
        _box(mark["box"])
        _literal(mark["text"])
    for key, rule in mapping["fields"].items():
        if key not in HEADER:
            raise InvoiceError("Mapping: Unbekanntes Kopffeld.")
        _parser(rule["parser"], HEADER[key].parser)
        _box(rule["box"])
        if rule.get("page_end", rule["page"]) < rule["page"]:
            raise InvoiceError("Mapping: Seitenbereich läuft rückwärts.")
        if "anchor" in rule:
            _literal(rule["anchor"])
    for key, value in mapping.get("defaults", {}).items():
        if key in HEADER_DEFAULTS:
            if value != HEADER_DEFAULTS[key]:
                raise InvoiceError(f"Mapping: Unzulässiger Standardwert für {key}.")
        elif key == "BT-152":
            try:
                normalized = canonical(value, LINE[key].parser)
            except ValueError as exc:
                raise InvoiceError("Mapping: Ungültiger Steuersatz-Standardwert.") from exc
            if normalized != value or not 0 < Decimal(value) <= 100:
                raise InvoiceError("Mapping: Steuersatz-Standardwert muss über 0 und höchstens 100 liegen.")
        else:
            raise InvoiceError("Mapping: Unzulässiger Standardwert.")
    tables = mapping["lines"]
    for table in tables:
        _box(table["box"])
        _literal(table["header"])
        if table["page_start"] > table["page_end"]:
            raise InvoiceError("Mapping: Seitenbereich läuft rückwärts.")
        if "amount_rows" in table:
            if not {"BT-129", "BT-131", "BT-146", "BT-153"} <= table["columns"].keys():
                raise InvoiceError("Mapping: Betragszeilen brauchen Text, Menge, Preis und Betrag.")
            for stop in table["amount_rows"]["stop"]:
                _literal(stop)
        intervals = []
        for key, column in table["columns"].items():
            if key not in LINE:
                raise InvoiceError("Mapping: Unbekanntes Positionsfeld.")
            _parser(column["parser"], LINE[key].parser)
            _literal(column["anchor"])
            left, right = column["x"]
            if not table["box"][0] <= left < right <= table["box"][2]:
                raise InvoiceError("Mapping: Spalte außerhalb der Tabelle.")
            intervals.append((left, right))
        intervals.sort()
        if any(end > start for (_, end), (start, _) in zip(intervals, intervals[1:])):
            raise InvoiceError("Mapping: Spalten überlappen.")
    for index, first in enumerate(tables):
        for second in tables[index + 1:]:
            if (first["page_start"] <= second["page_end"] and second["page_start"] <= first["page_end"]
                    and first["box"][1] < second["box"][3] and second["box"][1] < first["box"][3]):
                raise InvoiceError("Mapping: Tabellenbereiche überlappen.")
    return mapping


def import_mapping(path: Path) -> Mapping:
    """Read no more than the maximum mapping size from a user-selected file."""
    try:
        from .pdf import local_directory

        source = path.resolve(strict=True)
        local_directory(source.parent)
        if not source.is_file():
            raise OSError("Keine Datei.")
        with source.open("rb") as stream:
            return parse_mapping(stream.read(MAX_MAPPING_BYTES + 1))
    except OSError as exc:
        raise InvoiceError("Mapping-Datei lokal öffnen fehlgeschlagen.") from exc


def mapping_bundle(preview: Mapping | None, rules: list[Mapping]) -> bytes:
    """Create an exchange archive containing only validated current mappings."""
    if len(rules) > MAX_MAPPINGS or preview is None and not rules:
        raise InvoiceError("Keine Zuordnungen zum Export vorhanden oder zu viele Regeln.")
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if preview is not None:
            archive.writestr("mapping.json", mapping_bytes(parse_mapping(mapping_bytes(preview))))
        seen = set()
        for rule in rules:
            body = mapping_bytes(parse_mapping(mapping_bytes(rule)))
            digest = sha256(body).hexdigest()
            if digest not in seen:
                archive.writestr(f"rules/{digest}.json", body)
                seen.add(digest)
    if output.tell() > MAX_BUNDLE_BYTES:
        raise InvoiceError("Regelarchiv ist zu groß.")
    return output.getvalue()


def import_bundle(path: Path) -> tuple[Mapping | None, list[Mapping]]:
    """Validate a bounded exchange archive without extracting files."""
    from .pdf import local_directory

    try:
        source = path.resolve(strict=True)
        local_directory(source.parent)
        with source.open("rb") as stream:
            data = stream.read(MAX_BUNDLE_BYTES + 1)
        if len(data) > MAX_BUNDLE_BYTES:
            raise InvoiceError("Regelarchiv ist zu groß.")
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > MAX_MAPPINGS + 1:
                raise InvoiceError("Regelarchiv enthält zu viele oder keine Dateien.")
            if len({entry.filename for entry in entries}) != len(entries):
                raise InvoiceError("Regelarchiv enthält doppelte Dateinamen.")
            preview = None
            rules = []
            for entry in entries:
                match = re.fullmatch(r"rules/([0-9a-f]{64})\.json", entry.filename)
                if (entry.filename != "mapping.json" and match is None
                        or entry.file_size > MAX_MAPPING_BYTES or entry.flag_bits & 1
                        or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                    raise InvoiceError("Regelarchiv enthält unzulässige Dateien.")
                mapping = parse_mapping(archive.read(entry))
                if match is not None:
                    if sha256(mapping_bytes(mapping)).hexdigest() != match.group(1):
                        raise InvoiceError("Regelarchiv enthält eine inkonsistente Regelkennung.")
                    rules.append(mapping)
                else:
                    preview = mapping
            return preview, rules
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise InvoiceError("Regelarchiv konnte nicht gelesen werden.") from exc


class RuleStore:
    """Persist only confirmed layout descriptions, never a draft or extracted values."""

    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        if self.path.is_symlink() or self.path.exists() and (
            self.path.stat().st_nlink != 1
            or getattr(self.path.lstat(), "st_file_attributes", 0) & 0x400
        ):
            raise InvoiceError("Lokaler Regelspeicher darf nicht verlinkt sein.")
        connection = sqlite3.connect(self.path, timeout=3)
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS mappings "
                "(id TEXT PRIMARY KEY, version INTEGER NOT NULL CHECK (version=1), body BLOB NOT NULL)"
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(mappings)")}
            if "family_id" not in columns:
                connection.execute(
                    "ALTER TABLE mappings ADD COLUMN family_id TEXT NOT NULL DEFAULT ''"
                )
            if "revision" not in columns:
                connection.execute(
                    "ALTER TABLE mappings ADD COLUMN revision INTEGER NOT NULL DEFAULT 1"
                )
            connection.execute(
                "UPDATE mappings SET family_id=id WHERE family_id=''"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS mapping_versions "
                "(family_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK (revision >= 1), "
                "id TEXT NOT NULL, body BLOB NOT NULL, created_at TEXT NOT NULL "
                "DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (family_id, revision))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS mapping_settings "
                "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS pending_mappings "
                "(id TEXT PRIMARY KEY, body BLOB NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS rule_preferences "
                "(field TEXT NOT NULL, winner TEXT NOT NULL, loser TEXT NOT NULL, "
                "PRIMARY KEY (field, winner, loser), CHECK (winner != loser))"
            )
            connection.execute(
                "INSERT OR IGNORE INTO mapping_settings VALUES ('retention', '10')"
            )
            connection.execute(
                "INSERT OR IGNORE INTO mapping_versions (family_id, revision, id, body) "
                "SELECT family_id, revision, id, body FROM mappings"
            )
            connection.commit()
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def stage(self, mappings: list[Mapping]) -> int:
        """Store imported mappings as untrusted previews, atomically."""
        bodies = [mapping_bytes(parse_mapping(mapping_bytes(mapping))) for mapping in mappings]
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                inserted = 0
                for body in bodies:
                    inserted += connection.execute(
                        "INSERT OR IGNORE INTO pending_mappings (id, body) VALUES (?, ?)",
                        (sha256(body).hexdigest(), body),
                    ).rowcount
                count, = connection.execute("SELECT COUNT(*) FROM pending_mappings").fetchone()
                if count > MAX_MAPPINGS + 1:
                    raise InvoiceError("Zu viele ungeprüfte Importe; zuerst Importe entfernen.")
            return inserted
        except sqlite3.Error as exc:
            raise InvoiceError("Importe konnten nicht lokal vorgemerkt werden.") from exc

    def pending(self) -> list[tuple[str, Mapping]]:
        """List imported mappings that have not been approved as rules."""
        try:
            with closing(self._connect()) as connection:
                rows = connection.execute("SELECT id, body FROM pending_mappings ORDER BY id").fetchall()
        except sqlite3.Error as exc:
            raise InvoiceError("Importe konnten nicht gelesen werden.") from exc
        return [(key, parse_mapping(body)) for key, body in rows]

    def remove_pending(self, key: str) -> None:
        """Remove one untrusted import without affecting confirmed rules."""
        try:
            with closing(self._connect()) as connection, connection:
                if not connection.execute("DELETE FROM pending_mappings WHERE id=?", (key,)).rowcount:
                    raise InvoiceError("Import existiert nicht mehr.")
        except sqlite3.Error as exc:
            raise InvoiceError("Import konnte nicht entfernt werden.") from exc

    @staticmethod
    def _trim_versions(
        connection: sqlite3.Connection, family_id: str, retention: int
    ) -> None:
        old = connection.execute(
            "SELECT revision FROM mapping_versions WHERE family_id=? "
            "ORDER BY revision DESC LIMIT -1 OFFSET ?",
            (family_id, retention),
        ).fetchall()
        connection.executemany(
            "DELETE FROM mapping_versions WHERE family_id=? AND revision=?",
            [(family_id, revision) for (revision,) in old],
        )

    def remember(self, mapping: Mapping, *, replace: str | None = None) -> str:
        """Store a confirmed mapping, recording changes as retained local revisions."""
        body = mapping_bytes(parse_mapping(mapping_bytes(mapping)))
        key = sha256(body).hexdigest()
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                if replace is None:
                    if connection.execute(
                        "SELECT 1 FROM mappings WHERE id=?", (key,)
                    ).fetchone():
                        return key
                    count, = connection.execute("SELECT COUNT(*) FROM mappings").fetchone()
                    if count >= MAX_MAPPINGS:
                        raise InvoiceError("Regelspeicher voll; zuerst eine alte Zuordnung entfernen.")
                    family_id = uuid4().hex
                    connection.execute(
                        "INSERT INTO mappings (id, version, body, family_id, revision) "
                        "VALUES (?, 1, ?, ?, 1)",
                        (key, body, family_id),
                    )
                    connection.execute(
                        "INSERT INTO mapping_versions (family_id, revision, id, body) "
                        "VALUES (?, 1, ?, ?)",
                        (family_id, key, body),
                    )
                else:
                    if replace == key:
                        if not connection.execute(
                            "SELECT 1 FROM mappings WHERE id=?", (replace,)
                        ).fetchone():
                            raise InvoiceError("Zu ersetzende Regel existiert nicht mehr.")
                        return key
                    current = connection.execute(
                        "SELECT family_id, revision FROM mappings WHERE id=?", (replace,)
                    ).fetchone()
                    if current is None:
                        raise InvoiceError("Zu ersetzende Regel existiert nicht mehr.")
                    if connection.execute(
                        "SELECT 1 FROM mappings WHERE id=?", (key,)
                    ).fetchone():
                        raise InvoiceError("Diese Regel ist bereits separat gespeichert.")
                    family_id, _revision = current
                    revision, = connection.execute(
                        "SELECT COALESCE(MAX(revision), 0) + 1 FROM mapping_versions "
                        "WHERE family_id=?",
                        (family_id,),
                    ).fetchone()
                    retention, = connection.execute(
                        "SELECT value FROM mapping_settings WHERE key='retention'"
                    ).fetchone()
                    connection.execute("DELETE FROM mappings WHERE id=?", (replace,))
                    connection.execute(
                        "INSERT INTO mappings (id, version, body, family_id, revision) "
                        "VALUES (?, 1, ?, ?, ?)",
                        (key, body, family_id, revision),
                    )
                    connection.execute(
                        "INSERT INTO mapping_versions (family_id, revision, id, body) "
                        "VALUES (?, ?, ?, ?)",
                        (family_id, revision, key, body),
                    )
                    # Explicit choices follow the improved revision of the same rule.
                    for column in ("winner", "loser"):
                        connection.execute(
                            f"UPDATE OR IGNORE rule_preferences SET {column}=? WHERE {column}=?",
                            (key, replace),
                        )
                    connection.execute(
                        "DELETE FROM rule_preferences WHERE winner=? OR loser=?", (replace, replace)
                    )
                    self._trim_versions(connection, family_id, int(retention))
        except sqlite3.Error as exc:
            raise InvoiceError("Lokaler Regelspeicher nicht beschreibbar.") from exc
        return key

    def list(self) -> list[tuple[str, Mapping]]:
        """List and verify confirmed mappings in stable order."""
        try:
            with closing(self._connect()) as connection:
                rows = connection.execute("SELECT id, body FROM mappings ORDER BY id").fetchall()
        except sqlite3.Error as exc:
            raise InvoiceError("Lokaler Regelspeicher nicht lesbar.") from exc
        return [(key, parse_mapping(body)) for key, body in rows]

    def preferences(self) -> dict[str, set[tuple[str, str]]]:
        """Return explicit field-specific comparisons without invoice values."""
        try:
            with closing(self._connect()) as connection:
                rows = connection.execute(
                    "SELECT field, winner, loser FROM rule_preferences"
                ).fetchall()
        except sqlite3.Error as exc:
            raise InvoiceError("Regelprioritäten konnten nicht gelesen werden.") from exc
        result: dict[str, set[tuple[str, str]]] = {}
        for field, winner, loser in rows:
            if field not in HEADER and field not in LINE or not all(
                re.fullmatch(r"[0-9a-f]{64}", item) for item in (winner, loser)
            ) or winner == loser:
                raise InvoiceError("Regelprioritäten sind beschädigt.")
            result.setdefault(field, set()).add((winner, loser))
        return result

    def prefer(self, field: str, winner: str, losers: set[str]) -> None:
        """Store only comparisons explicitly made for one field."""
        self.prefer_many(field, {winner}, losers)

    def prefer_many(self, field: str, winners: set[str], losers: set[str]) -> None:
        """Store all comparisons made by choosing a value as one transaction."""
        if (field not in HEADER and field not in LINE or not winners or not losers or winners & losers
                or not all(re.fullmatch(r"[0-9a-f]{64}", item) for item in winners | losers)):
            raise InvoiceError("Ungültige Regelpriorität.")
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                for winner in winners:
                    for loser in losers:
                        connection.execute(
                            "DELETE FROM rule_preferences WHERE field=? AND winner=? AND loser=?",
                            (field, loser, winner),
                        )
                        connection.execute(
                            "INSERT OR IGNORE INTO rule_preferences VALUES (?, ?, ?)",
                            (field, winner, loser),
                        )
        except sqlite3.Error as exc:
            raise InvoiceError("Regelpriorität konnte nicht gespeichert werden.") from exc

    def clear_preferences(self, field: str) -> None:
        if field not in HEADER and field not in LINE:
            raise InvoiceError("Ungültiges Feld für Regelpriorität.")
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("DELETE FROM rule_preferences WHERE field=?", (field,))
        except sqlite3.Error as exc:
            raise InvoiceError("Regelpriorität konnte nicht zurückgesetzt werden.") from exc

    def remove(self, key: str) -> None:
        """Remove a rule and its complete local version history."""
        try:
            with closing(self._connect()) as connection, connection:
                row = connection.execute(
                    "SELECT family_id FROM mappings WHERE id=?", (key,)
                ).fetchone()
                if row is None:
                    raise InvoiceError("Gewählte Regel existiert nicht mehr.")
                if not connection.execute("DELETE FROM mappings WHERE id=?", (key,)).rowcount:
                    raise InvoiceError("Gewählte Regel existiert nicht mehr.")
                connection.execute(
                    "DELETE FROM mapping_versions WHERE family_id=?", (row[0],)
                )
                connection.execute(
                    "DELETE FROM rule_preferences WHERE winner=? OR loser=?", (key, key)
                )
        except sqlite3.Error as exc:
            raise InvoiceError("Zuordnung konnte nicht gelöscht werden.") from exc

    def remove_all(self) -> None:
        """Clear rules, history, priorities and pending imports in one transaction."""
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("DELETE FROM rule_preferences")
                connection.execute("DELETE FROM mapping_versions")
                connection.execute("DELETE FROM mappings")
                connection.execute("DELETE FROM pending_mappings")
        except sqlite3.Error as exc:
            raise InvoiceError("Regeln konnten nicht gelöscht werden.") from exc

    def versions(self, key: str) -> list[RuleVersion]:
        """List retained revisions for one currently active rule."""
        try:
            with closing(self._connect()) as connection:
                row = connection.execute(
                    "SELECT family_id FROM mappings WHERE id=?", (key,)
                ).fetchone()
                if row is None:
                    raise InvoiceError("Gewählte Regel existiert nicht mehr.")
                rows = connection.execute(
                    "SELECT revision, id, created_at, body FROM mapping_versions "
                    "WHERE family_id=? ORDER BY revision",
                    (row[0],),
                ).fetchall()
        except sqlite3.Error as exc:
            raise InvoiceError("Lokale Regelversionen nicht lesbar.") from exc
        return [
            RuleVersion(revision, version_key, created_at, parse_mapping(body))
            for revision, version_key, created_at, body in rows
        ]

    def restore(self, key: str, revision: int) -> str:
        """Restore a retained revision as a new head, preserving the current head."""
        version = next((item for item in self.versions(key) if item.revision == revision), None)
        if version is None:
            raise InvoiceError("Gewählte Regelversion existiert nicht mehr.")
        return self.remember(version.mapping, replace=key)

    def retention(self) -> int:
        """Return the configured number of retained versions per rule."""
        try:
            with closing(self._connect()) as connection:
                value, = connection.execute(
                    "SELECT value FROM mapping_settings WHERE key='retention'"
                ).fetchone()
        except sqlite3.Error as exc:
            raise InvoiceError("Regelaufbewahrung nicht lesbar.") from exc
        try:
            result = int(value)
        except ValueError as exc:
            raise InvoiceError("Regelaufbewahrung ist beschädigt.") from exc
        if not 3 <= result <= 20:
            raise InvoiceError("Regelaufbewahrung muss zwischen 3 und 20 liegen.")
        return result

    def set_retention(self, count: int) -> None:
        """Set retention per rule and immediately prune older local revisions."""
        if type(count) is not int or not 3 <= count <= 20:
            raise InvoiceError("Regelaufbewahrung muss zwischen 3 und 20 liegen.")
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "UPDATE mapping_settings SET value=? WHERE key='retention'", (str(count),)
                )
                families = connection.execute(
                    "SELECT DISTINCT family_id FROM mapping_versions"
                ).fetchall()
                for (family_id,) in families:
                    self._trim_versions(connection, family_id, count)
        except sqlite3.Error as exc:
            raise InvoiceError("Regelaufbewahrung konnte nicht gespeichert werden.") from exc
