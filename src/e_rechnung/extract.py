"""Position-aware local proposals, layout guards and learning from confirmations."""

import re
from copy import deepcopy
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from typing import Literal

import pdfplumber
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils import cluster_objects

from .invoice import HEADER, LINE, Draft, InvoiceError, Origin, Status, canonical
from .mappings import PARSER_FAMILY, Mapping, Mark, Rule, Table, mapping_bytes, parse_mapping

type Box = tuple[float, float, float, float]
Kind = Literal["label", "imported", "learned"]

LABELS = {
    "BT-1": ("rechnungsnummer", "rechnungs-nr.", "invoice number", "invoice no."),
    "BT-2": ("rechnungsdatum", "invoice date"),
    "BT-5": ("währung", "currency"),
    "BT-9": ("fälligkeitsdatum", "due date", "zahlbar bis"),
    "BT-10": ("käuferreferenz", "buyer reference"),
    "BT-20": ("zahlungsbedingungen", "payment terms"),
    "BT-27": ("verkäufer", "seller name", "supplier name"),
    "BT-31": ("ust-idnr.", "ust-idnr", "vat id", "vat number"),
    "BT-32": ("steuernummer", "tax number"),
    "BT-35": ("verkäufer straße", "seller street"),
    "BT-37": ("verkäufer ort", "seller city"),
    "BT-38": ("verkäufer plz", "seller postcode"),
    "BT-40": ("verkäufer land", "seller country"),
    "BT-44": ("käufer", "buyer name", "customer name"),
    "BT-50": ("käufer straße", "buyer street"),
    "BT-52": ("käufer ort", "buyer city"),
    "BT-53": ("käufer plz", "buyer postcode"),
    "BT-55": ("käufer land", "buyer country"),
    "BT-84": ("iban",),
    "BT-109": ("gesamt netto", "netto gesamt", "net total", "total excluding vat"),
    "BT-110": ("umsatzsteuer gesamt", "mwst gesamt", "tax total", "vat total"),
    "BT-112": ("gesamt brutto", "brutto gesamt", "gross total", "total including vat"),
    "BT-115": ("zahlbetrag", "amount due", "total payable", "zu zahlen"),
}
TABLE_LABELS = {
    "nr": "BT-126", "pos": "BT-126", "line": "BT-126",
    "beschreibung": "BT-153", "description": "BT-153", "bezeichnung": "BT-153",
    "menge": "BT-129", "qty": "BT-129", "quantity": "BT-129",
    "einheit": "BT-130", "unit": "BT-130",
    "preis": "BT-146", "price": "BT-146",
    "netto": "BT-131", "net": "BT-131",
    "satz": "BT-152", "rate": "BT-152", "kat": "BT-151", "category": "BT-151",
}


@dataclass(frozen=True)
class Word:
    """Word and normalized PDF bounding box."""

    text: str
    box: Box


@dataclass(frozen=True)
class Row:
    """One spatial text row on its one-based page."""

    page: int
    words: tuple[Word, ...]

    @property
    def text(self) -> str:
        """Return words in reading order."""
        return " ".join(word.text for word in self.words)

    @property
    def box(self) -> Box:
        """Return a bounding rectangle for the row."""
        return (min(w.box[0] for w in self.words), min(w.box[1] for w in self.words),
                max(w.box[2] for w in self.words), max(w.box[3] for w in self.words))


@dataclass(frozen=True)
class Candidate:
    """Proposed canonical value, its source and a non-statistical evidence score."""

    text: str
    source: Origin
    score: int
    reason: str
    anchor: str | None = None


@dataclass(frozen=True)
class FieldReview:
    """Record missing, ambiguous or suggested/learned data separately."""

    state: Status
    candidates: tuple[Candidate, ...] = ()


@dataclass(frozen=True)
class Review:
    """Local invoice review with positional evidence and mapping notices."""

    header: dict[str, FieldReview]
    lines: tuple[dict[str, FieldReview], ...]
    notes: tuple[str, ...]


def geometry(data: bytes) -> tuple[Row, ...]:
    """Extract normalized word coordinates without OCR or network dependencies."""
    rows = []
    try:
        with pdfplumber.open(BytesIO(data), strict_metadata=False) as pdf:
            for index, page in enumerate(pdf.pages, 1):
                if page.width <= 0 or page.height <= 0:
                    raise InvoiceError("PDF: Ungültige Seitengröße.")
                words = page.extract_words()
                if len(words) > 16000:
                    raise InvoiceError("PDF: Zu viele Wörter auf einer Seite.")
                for cluster in cluster_objects(words, "top", 3):
                    spatial = tuple(
                        Word(w["text"], (
                            (w["x0"] - page.bbox[0]) / page.width,
                            (w["top"] - page.bbox[1]) / page.height,
                            (w["x1"] - page.bbox[0]) / page.width,
                            (w["bottom"] - page.bbox[1]) / page.height,
                        ))
                        for w in sorted(cluster, key=lambda w: w["x0"])
                    )
                    rows.append(Row(index, spatial))
                page.close()
    except (OSError, PDFSyntaxError, ValueError, RecursionError, KeyError) as exc:
        if isinstance(exc, InvoiceError):
            raise
        raise InvoiceError("PDF-Text konnte nicht extrahiert werden.") from exc
    if not rows or not any(any(char.isalnum() for char in row.text) for row in rows):
        raise InvoiceError("Kein Textlayer: Scan benötigt OCR und wird nicht unterstützt.")
    return tuple(rows)


def _literal_match(text: str, literal: str) -> bool:
    return re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)", text, re.IGNORECASE) is not None


def _after(text: str, literal: str) -> str:
    match = re.match(re.escape(literal) + r"(?!\w)", text, re.IGNORECASE)
    return text[match.end():].lstrip(" \t:–-") if match else ""


def _slice(row: Row, box: Iterable[float]) -> Row | None:
    x0, y0, x1, y1 = box
    words = tuple(
        word for word in row.words
        if x0 <= (word.box[0] + word.box[2]) / 2 < x1
        and y0 <= (word.box[1] + word.box[3]) / 2 < y1
    )
    return Row(row.page, words) if words else None


def _possibilities(raw: str, parser: str) -> tuple[str, ...]:
    raw = raw.strip()
    result: set[str] = set()
    family = PARSER_FAMILY.get(parser, parser)
    if family == "date" and (match := re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", raw)):
        a, b, year = map(int, match.groups())
        variants = []
        if parser != "date-mdy":
            variants.append((year, b, a))
        if parser != "date-dmy":
            variants.append((year, a, b))
        for variant in variants:
            try:
                result.add(date(*variant).isoformat())
            except ValueError:
                continue
        return tuple(sorted(result))
    if family == "number":
        raw = re.sub(r"(?:[ ]*(?:EUR|USD|GBP|CHF|€|%))$", "", raw, flags=re.IGNORECASE)
        formats = ((".", ","), (",", "."))
        for decimal, grouping in formats:
            if parser == "decimal-comma" and decimal != "," or parser == "decimal-point" and decimal != ".":
                continue
            group, sep = re.escape(grouping), re.escape(decimal)
            if re.fullmatch(rf"(?:[0-9]+|[0-9]{{1,3}}(?:[{group} ][0-9]{{3}})+)(?:{sep}[0-9]{{1,6}})?", raw):
                try:
                    result.add(canonical(raw.replace(grouping, "").replace(" ", "").replace(decimal, "."), "number"))
                except ValueError:
                    continue
        return tuple(sorted(result))
    try:
        return (canonical(raw, family),)
    except ValueError:
        return ()


def _propose(
    raw: str, parser: str, row: Row, kind: Kind, score: int, reason: str, anchor: str | None = None
) -> list[Candidate]:
    return [Candidate(value, Origin(kind, row.page, row.box), score, reason, anchor)
            for value in _possibilities(raw, parser)]


def _rank(candidates: Iterable[Candidate]) -> FieldReview:
    ordered = sorted(candidates, key=lambda c: (-c.score, c.source.page or 0, c.source.box or (), c.text))
    distinct: dict[tuple, Candidate] = {}
    for candidate in ordered:
        distinct.setdefault((candidate.text, candidate.source.page, candidate.source.box), candidate)
    values = tuple(distinct.values())
    if not values:
        return FieldReview(Status.MISSING)
    if len(values) != 1:
        return FieldReview(Status.AMBIGUOUS, values[:12])
    return FieldReview(Status.CONFIRMED if values[0].source.kind == "learned" else Status.SUGGESTED, values)


def _mark_hits(rows: tuple[Row, ...], mark: Mark) -> int:
    tolerance = mark.get("tolerance", 0)
    x0, y0, x1, y1 = mark["box"]
    matches = (
        _slice(row, (x0 - tolerance, y0 - tolerance, x1 + tolerance, y1 + tolerance))
        for row in rows if row.page == mark["page"]
    )
    return sum(bool(crop and _literal_match(crop.text, mark["text"])) for crop in matches)


def matches(rows: tuple[Row, ...], mapping: Mapping) -> bool:
    """Require one issuer hit and one hit per stable layout anchor."""
    selector = mapping["selector"]
    return all(_mark_hits(rows, mark) == 1 for mark in [selector["issuer"], *selector["anchors"]])


def _table(
    rows: tuple[Row, ...], table: Table, kind: Kind, *, strict: bool
) -> list[dict[str, FieldReview]] | None:
    result = []
    for page in range(table["page_start"], table["page_end"] + 1):
        region = [crop for row in rows if row.page == page and (crop := _slice(row, table["box"]))]
        headers = [i for i, row in enumerate(region) if _literal_match(row.text, table["header"])]
        if len(headers) != 1:
            if strict:
                return None
            continue
        if strict and any(
            not (label := _slice(region[headers[0]], (column["x"][0], 0, column["x"][1], 1)))
            or not _literal_match(label.text, column["anchor"])
            for column in table["columns"].values()
        ):
            return None
        for row in region[headers[0] + 1:]:
            if not strict and any(_after(row.text, label) for key in ("BT-109", "BT-110", "BT-112", "BT-115")
                                  for label in LABELS[key]):
                break
            proposals = {}
            for key, column in table["columns"].items():
                x0, x1 = column["x"]
                crop = _slice(row, (x0, 0, x1, 1))
                if crop:
                    proposals[key] = _rank(_propose(crop.text, column["parser"], crop, kind,
                                                   4 if kind == "learned" else 3,
                                                   "Tabellenkopf, Spalte und Format"))
            # Keep even unparsed table rows: a wrapped or unclear row must be reviewed.
            if strict or proposals:
                result.append({key: proposals.get(key, FieldReview(Status.MISSING)) for key in LINE})
    return result


def _detected_tables(rows: tuple[Row, ...]) -> list[Table]:
    result: list[Table] = []
    seen = set()
    for row in rows:
        if row.page in seen:
            continue
        columns = [(TABLE_LABELS[label], w.box[0], w.text) for w in row.words
                   if (label := w.text.casefold().strip(".:")) in TABLE_LABELS]
        keys = {key for key, _, _ in columns}
        if len(keys) != len(columns) or not {"BT-153", "BT-129", "BT-131"} <= keys:
            continue
        seen.add(row.page)
        reasons = [w.text for w in row.words if TABLE_LABELS.get(w.text.casefold().strip(".:")) == "BT-153"]
        end = next((other.box[1] for other in rows if other.page == row.page
                    and other.box[1] > row.box[1] and any(
                        _after(other.text, label)
                        for key in ("BT-109", "BT-110", "BT-112", "BT-115") for label in LABELS[key]
                    )), 1.0)
        rule: Table = {
            "page_start": row.page, "page_end": row.page,
            "box": [0, max(0, row.box[1] - .005), 1, end], "header": reasons[0],
            "columns": {
                key: {"x": [max(0, start - .01), end], "parser": LINE[key].parser, "anchor": label}
                for (key, start, label), end in zip(
                    columns, [x - .01 for _, x, _ in columns[1:]] + [1], strict=True
                )
            },
        }
        result.append(rule)
    return result


def _heuristic_tables(rows: tuple[Row, ...]) -> list[dict[str, FieldReview]]:
    return [line for table in _detected_tables(rows)
            for line in (_table(rows, table, "label", strict=False) or [])]


UNSUPPORTED_TYPES = re.compile(
    r"(?<!\w)(gutschrift|storno(?:rechnung|beleg)?|stornierung|rechnungskorrektur|korrektur(?:rechnung|beleg)"
    r"|teil(?:schluss)?rechnung|schlussrechnung|abschlagsrechnung|anzahlungsrechnung|vorauszahlungsrechnung"
    r"|pro[- ]?forma(?:[- ]?rechnung)?|credit note|credit memo|debit note|cancellation invoice"
    r"|corrected invoice|invoice correction|partial invoice|final invoice|advance invoice|prepayment invoice"
    r")(?!\w)", re.I)


def _title_type(text: str) -> bool:
    """Flag a title-like row (starting with the keyword, or very short) naming another document type."""
    match = UNSUPPORTED_TYPES.search(text)
    return match is not None and (match.start() == 0 or len(text.split()) <= 4)


def proposals(
    rows: tuple[Row, ...], learned: Iterable[Mapping] = (), imported: Mapping | None = None,
) -> Review:
    """Rank local proposals and preserve conflicts instead of choosing a plausible value."""
    head: dict[str, list[Candidate]] = {key: [] for key in HEADER}
    for row in rows:
        text = row.text.strip()
        if _title_type(text):
            raise InvoiceError("Gutschrift, Storno, Korrektur, Teil-/Schluss-/Abschlags- oder "
                               "Proformarechnung: Belegtyp nicht unterstützt.")
        if text.casefold() in {"invoice", "rechnung", "tax invoice"}:
            head["BT-3"].extend(_propose("380", "code", row, "label", 2, "Belegtitel"))
        for key, labels in LABELS.items():
            for label in labels:
                raw = _after(text, label)
                if raw:
                    head[key].extend(_propose(raw, HEADER[key].parser, row, "label", 2,
                                              "Literal und Format", label))
    rules: list[tuple[Kind, Mapping]] = [("learned", mapping) for mapping in learned]
    if imported is not None:
        rules.append(("imported", imported))
    notes: list[str] = []
    line_views = []
    for kind, mapping in rules:
        if not matches(rows, mapping):
            if kind == "imported":
                notes.append("Import passt nicht: Aussteller oder Layoutanker fehlen bzw. sind mehrdeutig.")
            continue
        notes.append(f"{'Gelernte Regel' if kind == 'learned' else 'Import'}: Aussteller + {len(mapping['selector']['anchors'])} Layoutanker eindeutig.")
        for key, rule in mapping["fields"].items():
            hits = []
            for row in rows:
                if row.page != rule["page"] or not (crop := _slice(row, rule["box"])):
                    continue
                raw = _after(crop.text, rule["anchor"]) if "anchor" in rule else crop.text
                hits.extend(_propose(raw, rule["parser"], row, kind, 5 if kind == "learned" else 4,
                                     "Aussteller, Layout, Region und Format", rule.get("anchor")))
                # Anchor-less learned regions (e.g. remembered imports) stay a suggestion.
                if len(hits) != 1 and kind == "learned" or kind == "learned" and "anchor" not in rule:
                    hits = [Candidate(hit.text, Origin("imported", hit.source.page, hit.source.box),
                                      hit.score, "Gelernte Regel: bitte bestätigen"
                                      if len(hits) == 1 else "Gelernte Regel nicht eindeutig",
                                      hit.anchor) for hit in hits]
                if (kind == "learned" and len(hits) == 1
                        and rule["parser"] in PARSER_FAMILY and rule.get("anchor")):
                    # The locally confirmed parser resolves locale ambiguity at that exact site.
                    hit = hits[0]
                    head[key] = [c for c in head[key] if not (
                        c.source.kind == "label" and c.source.page == hit.source.page
                        and c.source.box == hit.source.box and c.anchor == hit.anchor
                    )]
            head[key].extend(hits)
        if mapping["lines"]:
            tables = [_table(rows, table, kind, strict=True) for table in mapping["lines"]]
            if any(table is None for table in tables):
                notes.append("Tabelle passt nicht: erwarteten Kopf auf jeder Seite prüfen.")
            else:
                line_views.append([line for table in tables if table is not None for line in table])
    heuristics = _heuristic_tables(rows)
    lines = line_views[0] if line_views else heuristics
    def line_values(view: list[dict[str, FieldReview]]) -> list:
        return [[(key, tuple(c.text for c in field.candidates))
                 for key, field in sorted(line.items())] for line in view]

    def conflicts(view: list[dict[str, FieldReview]]) -> bool:
        if not view:
            return False
        if len(view) != len(lines):
            return True
        for line_a, line_b in zip(view, lines, strict=True):
            for key, first in line_a.items():
                second = line_b[key]
                if (first.candidates and second.candidates and
                        {c.text for c in first.candidates}.isdisjoint(c.text for c in second.candidates)):
                    return True
        return False

    if line_views and (conflicts(heuristics)
            or any(line_values(view) != line_values(lines) for view in line_views[1:])):
        notes.append("Mehrere Tabellenregeln widersprechen sich; Positionen prüfen.")
        count = max(len(view) for view in [heuristics, *line_views])
        lines = [
            {key: _rank(Candidate(c.text, Origin("imported", c.source.page, c.source.box),
                                  c.score, "Widersprechende Tabelle", c.anchor)
                        for view in [heuristics, *line_views] if index < len(view)
                        for c in view[index][key].candidates) for key in LINE}
            for index in range(count)
        ]
    if not lines:
        notes.append("Keine sicher segmentierte Tabelle. Positionen anhand des PDF-Texts anlegen.")
    else:
        covered = {page for table in _detected_tables(rows) for page in
                   range(table["page_start"], table["page_end"] + 1)}
        first = min(covered, default=0)
        uncovered = sorted({row.page for row in rows if row.page > first and row.page not in covered})
        if covered and uncovered:
            notes.append(f"Seite(n) {', '.join(map(str, uncovered))} ohne Tabellenkopf: "
                         "dort stehende Positionen wurden nicht übernommen – prüfen.")
    return Review({key: _rank(value) for key, value in head.items()}, tuple(lines), tuple(notes))


def learn(
    rows: tuple[Row, ...], review: Review, draft: Draft, imported: Mapping | None
) -> Mapping:
    """Build rules from confirmed evidence; never store the old amounts or buyer values."""
    seller = draft.header.get("BT-27")
    if seller is None or seller.status != Status.CONFIRMED:
        raise InvoiceError("Vor dem Merken den Aussteller bestätigen.")
    issuer = next((row for row in rows if _literal_match(row.text, seller.text)), None)
    if issuer is None:
        raise InvoiceError("Aussteller muss als stabiler Literalanker im PDF erkennbar sein.")

    def region(row: Row) -> list[float]:
        return [max(0, row.box[0] - .018), max(0, row.box[1] - .012),
                min(1, row.box[2] + .04), min(1, row.box[3] + .012)]

    def matching_lines(view: Iterable[dict[str, FieldReview]]) -> bool:
        items = tuple(view)
        return len(items) == len(draft.lines) and all(
            field.state == Status.SUGGESTED and key in confirmed
            and confirmed[key].status == Status.CONFIRMED and confirmed[key].text == field.candidates[0].text
            for reviewed, confirmed in zip(items, draft.lines, strict=True)
            for key, field in reviewed.items() if field.candidates
        )

    if imported is not None and matches(rows, imported):
        preview = proposals(rows, imported=imported)
        for key in imported["fields"]:
            choice = draft.header.get(key)
            field = preview.header[key]
            if (choice is None or choice.status != Status.CONFIRMED
                    or field.state != Status.SUGGESTED or choice.text != field.candidates[0].text
                    or field.candidates[0].source.kind != "imported"):
                raise InvoiceError("Import erst nach eindeutiger Bestätigung aller seiner Felder merken.")
        if imported["lines"]:
            if not matching_lines(preview.lines) or not all(
                (view := _table(rows, table, "imported", strict=True)) is not None
                and view and all(field.candidates for line in view
                                 for key, field in line.items() if key in table["columns"])
                for table in imported["lines"]
            ):
                raise InvoiceError("Import: Tabellenzuordnungen und Zeilenzahl erst eindeutig bestätigen.")
        if imported["selector"]["issuer"]["text"].casefold() != seller.text.casefold():
            raise InvoiceError("Mapping: Ausstelleranker muss dem bestätigten Verkäufernamen entsprechen.")
        values = {value.text.casefold() for key, value in draft.header.items()
                  if key != "BT-27" and len(value.text) >= 4}
        values |= {value.text.casefold() for line in draft.lines for value in line.values()
                   if len(value.text) >= 4}
        literals = [mark["text"] for mark in imported["selector"]["anchors"]]
        literals += [rule["anchor"] for rule in imported["fields"].values() if "anchor" in rule]
        literals += [table["header"] for table in imported["lines"]]
        literals += [column["anchor"] for table in imported["lines"] for column in table["columns"].values()]
        if any(value in literal.casefold() for literal in literals for value in values):
            raise InvoiceError("Import enthält Rechnungswerte als Anker; so nicht merkbar.")
        return imported

    mapping: Mapping = {
        "version": 1, "selector": {
            "issuer": {"page": issuer.page, "box": region(issuer), "text": seller.text, "tolerance": .01},
            "anchors": [],
        }, "fields": {}, "lines": [],
    }
    for key, confirmed in draft.header.items():
        if confirmed.status != Status.CONFIRMED:
            continue
        candidates = [candidate for candidate in review.header[key].candidates
                      if candidate.anchor and candidate.text == confirmed.text]
        if len(candidates) != 1:
            continue
        candidate = candidates[0]
        row = next(row for row in rows if row.page == candidate.source.page and row.box == candidate.source.box)
        box = region(row)
        box[2] = 1
        parser = HEADER[key].parser
        if parser == "text":
            # Stop a free-text region shortly after the confirmed value, excluding neighbour columns.
            tokens = confirmed.text.split()
            ends = [index for index in range(len(row.words) - len(tokens) + 1)
                    if [word.text for word in row.words[index:index + len(tokens)]] == tokens]
            if len(ends) == 1:
                box[2] = min(1, row.words[ends[0] + len(tokens) - 1].box[2] + .06)
        raw = _after(row.text, candidate.anchor)
        alternates = [style for style, family in PARSER_FAMILY.items()
                      if family == parser and _possibilities(raw, style) == (confirmed.text,)]
        if len(alternates) == 1:
            parser = alternates[0]
        mapping["fields"][key] = {
            "page": row.page, "box": box, "anchor": candidate.anchor, "parser": parser
        }
        if len(mapping["selector"]["anchors"]) < 8:
            mapping["selector"]["anchors"].append({
                "page": row.page, "box": region(row), "text": candidate.anchor, "tolerance": .006
            })
    if not mapping["fields"]:
        raise InvoiceError("Keine bestätigten Werte mit eindeutigen, stabilen PDF-Labels gefunden.")
    tables = _detected_tables(rows)
    if tables and matching_lines(_heuristic_tables(rows)) and all(
        (view := _table(rows, table, "label", strict=True)) is not None
        and view and all(field.candidates for line in view
                         for key, field in line.items() if key in table["columns"])
        for table in tables
    ):
        mapping["lines"] = tables
    return parse_mapping(mapping_bytes(mapping))


def map_region(
    rows: tuple[Row, ...], draft: Draft, mapping: Mapping | None,
    key: str, page: int, box: Box,
) -> Mapping:
    """Turn a user-selected text region into a guarded, value-free mapping preview."""
    if key not in HEADER and key not in LINE:
        raise InvoiceError("Mapping: Unbekanntes Feld.")
    if not (len(box) == 4 and all(0 <= n <= 1 for n in box)
            and box[0] < box[2] and box[1] < box[3]):
        raise InvoiceError("Mapping: Einen gültigen Bereich innerhalb der Seite wählen.")
    crops = [crop for row in rows if row.page == page and (crop := _slice(row, box))]
    if len(crops) != 1:
        raise InvoiceError("Mapping: Genau eine Textzeile bzw. Tabellenzelle auswählen.")
    seller = draft.header.get("BT-27")
    if seller is None or seller.status != Status.CONFIRMED:
        raise InvoiceError("Vor dem Zuordnen den Verkäufernamen (BT-27) bestätigen.")
    if mapping is None:
        issuer = next((row for row in rows if _literal_match(row.text, seller.text)), None)
        anchor = next(((row, label) for row in rows for labels in LABELS.values()
                       for label in labels if _after(row.text, label)), None)
        if issuer is None or anchor is None:
            raise InvoiceError("Mapping: Eindeutiger Aussteller und stabiler Layoutanker fehlen.")
        anchor_row, literal = anchor
        mapping = {
            "version": 1,
            "selector": {
                "issuer": {"page": issuer.page, "box": list(issuer.box), "text": seller.text},
                "anchors": [{"page": anchor_row.page, "box": list(anchor_row.box),
                             "text": literal}],
            },
            "fields": {}, "lines": [],
        }
    result = deepcopy(mapping)
    if (result["selector"]["issuer"]["text"].casefold() != seller.text.casefold()
            or not matches(rows, result)):
        raise InvoiceError("Mapping: Aussteller oder Layoutanker passen nicht eindeutig.")
    crop = crops[0]
    spec = (HEADER if key in HEADER else LINE)[key]
    parser = spec.parser
    raw = crop.text
    label = next((label for label in LABELS.get(key, ()) if _after(raw, label)), None)
    if label:
        raw = _after(raw, label)
    if not _possibilities(raw, parser):
        raise InvoiceError(f"{key}: Bereich enthält keinen passenden Wert; Auswahl prüfen.")
    if key in HEADER:
        rule: Rule = {"page": page, "box": list(box), "parser": parser}
        if label:
            rule["anchor"] = label
        result["fields"][key] = rule
    else:
        tables = [table for table in result["lines"]
                  if table["page_start"] <= page <= table["page_end"]
                  and table["box"][1] < crop.box[1] < table["box"][3]]
        if not tables:
            tables = [table for table in _detected_tables(rows)
                      if table["page_start"] == page
                      and table["box"][1] < crop.box[1] < table["box"][3]]
            if len(tables) == 1:
                result["lines"].append(tables[0])
        if len(tables) != 1:
            raise InvoiceError("Mapping: Positionsfeld benötigt eine erkennbare Tabelle mit Kopf.")
        table = tables[0]
        center = (box[0] + box[2]) / 2
        column = next((column for column in table["columns"].values()
                       if column["x"][0] <= center < column["x"][1]), None)
        if column is not None:
            box = (column["x"][0], box[1], column["x"][1], box[3])
        header = next((row for row in rows if row.page == page
                      and _literal_match(row.text, table["header"])
                      and table["box"][1] <= row.box[1] < crop.box[1]), None)
        if header is None:
            raise InvoiceError("Mapping: Eine Tabellenzelle unterhalb der Überschrift auswählen.")
        heading = _slice(header, (box[0], 0, box[2], 1))
        if heading is None:
            raise InvoiceError("Mapping: Spaltenbereich muss auch die Spaltenüberschrift umfassen.")
        table["columns"][key] = {
            "x": [box[0], box[2]], "parser": parser, "anchor": heading.text,
        }
    return parse_mapping(mapping_bytes(result))
