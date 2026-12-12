"""Strict declarative mappings and local, consent-based SQLite rule storage."""

import json
import re
import sqlite3
from contextlib import closing
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from jsonschema import Draft202012Validator

from .invoice import HEADER, LINE, InvoiceError, Parser

MAX_MAPPING_BYTES = 256 * 1024
MAX_MAPPINGS = 200
PARSER_FAMILY = {
    "decimal-comma": "number", "decimal-point": "number", "date-dmy": "date", "date-mdy": "date"
}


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
    """A field crop, optionally extracting only after a stable literal label."""

    anchor: NotRequired[str]
    parser: str


class Column(TypedDict):
    """A horizontal interval and parser."""

    x: list[float]
    parser: str
    anchor: str


class Table(TypedDict):
    """A sequence of bounded regions after a literal table header."""

    page_start: int
    page_end: int
    box: list[float]
    header: str
    columns: dict[str, Column]


class Mapping(TypedDict):
    """Runtime representation of a validated v1 mapping."""

    version: int
    selector: Selector
    fields: dict[str, Rule]
    lines: list[Table]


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
    if not mapping["fields"] and not mapping["lines"]:
        raise InvoiceError("Mapping enthält keine Feld- oder Tabellenregeln.")
    for mark in [mapping["selector"]["issuer"], *mapping["selector"]["anchors"]]:
        _box(mark["box"])
        _literal(mark["text"])
    for key, rule in mapping["fields"].items():
        if key not in HEADER:
            raise InvoiceError("Mapping: Unbekanntes Kopffeld.")
        _parser(rule["parser"], HEADER[key].parser)
        _box(rule["box"])
        if "anchor" in rule:
            _literal(rule["anchor"])
    tables = mapping["lines"]
    for table in tables:
        _box(table["box"])
        _literal(table["header"])
        if table["page_start"] > table["page_end"]:
            raise InvoiceError("Mapping: Seitenbereich läuft rückwärts.")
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
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def remember(self, mapping: Mapping, *, replace: str | None = None) -> str:
        """Store a confirmed mapping and optionally replace an explicitly chosen entry."""
        body = mapping_bytes(parse_mapping(mapping_bytes(mapping)))
        key = sha256(body).hexdigest()
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                if replace is not None and replace != key:
                    if not connection.execute("DELETE FROM mappings WHERE id=?", (replace,)).rowcount:
                        raise InvoiceError("Zu ersetzende Regel existiert nicht mehr.")
                count, = connection.execute("SELECT COUNT(*) FROM mappings").fetchone()
                if count >= MAX_MAPPINGS and not connection.execute(
                    "SELECT 1 FROM mappings WHERE id=?", (key,)
                ).fetchone():
                    raise InvoiceError("Regelspeicher voll; zuerst eine alte Zuordnung entfernen.")
                connection.execute("INSERT OR IGNORE INTO mappings VALUES (?, 1, ?)", (key, body))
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

    def remove(self, key: str) -> None:
        """Remove exactly the chosen mapping."""
        try:
            with closing(self._connect()) as connection, connection:
                if not connection.execute("DELETE FROM mappings WHERE id=?", (key,)).rowcount:
                    raise InvoiceError("Gewählte Regel existiert nicht mehr.")
        except sqlite3.Error as exc:
            raise InvoiceError("Zuordnung konnte nicht gelöscht werden.") from exc
