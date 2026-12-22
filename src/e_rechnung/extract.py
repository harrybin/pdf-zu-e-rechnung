"""Position-aware local proposals, layout guards and learning from confirmations."""

import re
from copy import deepcopy
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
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
    rule_ids: tuple[str, ...] = ()
    independent: bool = False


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
    boundary = "" if literal.endswith(("#", ":")) else r"(?!\w)"
    match = re.match(re.escape(literal) + boundary, text, re.IGNORECASE)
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
    if parser in {"postcode-de", "city-de"}:
        address = re.fullmatch(r"(\d{5})\s+(\D.+)", raw)
        if not address:
            return ()
        raw = address[1 if parser == "postcode-de" else 2]
    if parser == "currency-label":
        currency = re.match(r"\(([A-Z]{3})\)(?:\s|$)", raw)
        if not currency:
            return ()
        raw = currency[1]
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
        key = (candidate.text, candidate.source.page, candidate.source.box)
        if key in distinct:
            previous = distinct[key]
            distinct[key] = replace(
                previous,
                rule_ids=tuple(sorted(set(previous.rule_ids) | set(candidate.rule_ids))),
                independent=(previous.independent or not previous.rule_ids
                             or candidate.independent or not candidate.rule_ids),
            )
        else:
            distinct[key] = candidate
    values = tuple(distinct.values())
    if not values:
        return FieldReview(Status.MISSING)
    if len(values) > 1 and len({value.text for value in values}) == 1 and all(
        value.rule_ids and not value.independent for value in values
    ):
        # Several confirmed rules agree on the value; only the evidence location differs.
        values = (replace(values[0], rule_ids=tuple(sorted(
            {rule for value in values for rule in value.rule_ids}
        ))),)
    if len(values) != 1:
        return FieldReview(Status.AMBIGUOUS, values[:12])
    return FieldReview(Status.CONFIRMED if values[0].source.kind == "learned" else Status.SUGGESTED, values)


# Pseudo rule ID for an explicit choice against unmapped label evidence of one field.
LABEL_EVIDENCE = sha256(b"e-rechnung:label-evidence").hexdigest()


def evidence(candidate: Candidate) -> frozenset[str] | None:
    """Return the decision IDs supporting a candidate, or None for evidence never overruled."""
    if candidate.rule_ids:
        return None if candidate.independent else frozenset(candidate.rule_ids)
    return frozenset({LABEL_EVIDENCE}) if candidate.source.kind == "label" else None


def _preferred(field: FieldReview, comparisons: set[tuple[str, str]]) -> FieldReview:
    if field.state != Status.AMBIGUOUS or not comparisons or len(field.candidates) >= 12:
        return field
    candidates = field.candidates
    supported: dict[str, set[str]] = {}
    for candidate in candidates:
        for rule in evidence(candidate) or candidate.rule_ids:
            supported.setdefault(rule, set()).add(candidate.text)
    valid = set()
    for winner, loser in comparisons:
        if len(supported.get(winner, ())) != 1 or not supported.get(loser):
            continue
        if (loser, winner) in comparisons:
            continue
        valid.add((winner, loser))
    defeated = {loser for _, loser in valid}
    effective = {(winner, loser) for winner, loser in valid if winner not in defeated}
    texts = {text for winner, _ in effective for text in supported[winner]}
    if len(texts) != 1:
        return field
    text, = texts
    removable = {loser for _, loser in effective}
    remaining = [
        candidate for candidate in candidates
        if candidate.text == text or (ids := evidence(candidate)) is None or not ids <= removable
    ]
    if len(remaining) == len(candidates):
        return field
    winners = {winner for winner, _ in effective}
    if len({candidate.text for candidate in remaining}) == 1:
        # Keep the evidence location of the preferred rule for identical values.
        remaining = [candidate for candidate in remaining
                     if winners & set(candidate.rule_ids)] or remaining[:1]
    return _rank(remaining)


def preserve_independent_evidence(field: FieldReview, previous: FieldReview) -> FieldReview:
    """Keep non-rule evidence when recomputing a single field."""
    present = {(c.text, c.source.page, c.source.box) for c in field.candidates}
    independent = {
        (c.text, c.source.page, c.source.box) for c in previous.candidates
        if c.independent or not c.rule_ids
    }
    field = FieldReview(field.state, tuple(
        replace(c, independent=True) if (c.text, c.source.page, c.source.box) in independent else c
        for c in field.candidates
    ))
    extra = [
        replace(c, rule_ids=(), independent=True) for c in previous.candidates
        if (c.independent or not c.rule_ids)
        and (c.text, c.source.page, c.source.box) not in present
    ]
    if not extra:
        return field
    result = _rank((*field.candidates, *extra))
    if result.state == Status.CONFIRMED:
        return FieldReview(Status.SUGGESTED, result.candidates)
    return result


def merge_ai_suggestions(
    review: Review, draft: Draft, header: dict[str, str], lines: tuple[dict[str, str], ...],
    common_line: dict[str, str] | None = None,
) -> Review:
    """Keep AI values unconfirmed and merge line values only with unambiguous row identity."""
    def merge(fields: dict[str, FieldReview], values: dict[str, str]) -> dict[str, FieldReview]:
        merged = dict(fields)
        for key, text in values.items():
            field = merged.get(key, FieldReview(Status.MISSING))
            if any(candidate.text == text for candidate in field.candidates):
                continue
            candidate = Candidate(text, Origin("ai"), 0, "KI-Vorschlag oder Annahme, fachlich prüfen")
            merged[key] = _rank((*field.candidates, candidate))
        return merged

    updated_header = merge(review.header, header)
    updated_lines = list(review.lines)
    notes = list(review.notes)
    if header or lines or common_line:
        notes.append("KI-Feldvorschläge und Standardannahmen sind ungeprüft; mit dem PDF abgleichen.")
    if lines and not updated_lines and not any(draft.lines):
        updated_lines = [merge({key: FieldReview(Status.MISSING) for key in LINE}, line)
                         for line in lines]
    elif lines:
        local_ids = []
        for index, row in enumerate(updated_lines):
            confirmed = draft.lines[index].get("BT-126") if index < len(draft.lines) else None
            field = row.get("BT-126", FieldReview(Status.MISSING))
            local_ids.append(
                confirmed.text if confirmed else
                field.candidates[0].text if len(field.candidates) == 1 else None
            )
        ai_ids = [line.get("BT-126") for line in lines]
        if (all(local_ids) and len(set(local_ids)) == len(local_ids)
                and all(ai_ids) and len(set(ai_ids)) == len(ai_ids)
                and set(local_ids) == set(ai_ids)):
            by_id = dict(zip(ai_ids, lines, strict=True))
            updated_lines = [merge(row, by_id[number])
                             for number, row in zip(local_ids, updated_lines, strict=True)]
        else:
            notes.append("KI-Positionen nicht eindeutig zuordenbar; Positionen manuell prüfen.")
    if common_line and updated_lines:
        conflicting = set()
        def observed_values(key: str) -> set[str]:
            observed = {
                candidate.text for row in updated_lines
                for candidate in row.get(key, FieldReview(Status.MISSING)).candidates
            }
            observed.update(
                line[key].text for line in draft.lines
                if key in line and line[key].status == Status.CONFIRMED
            )
            observed.update(line[key] for line in lines if key in line)
            return observed

        for key, text in common_line.items():
            observed = observed_values(key)
            if observed - {text}:
                conflicting.add(key)
        categories = observed_values("BT-151")
        rates = observed_values("BT-152")
        if "BT-152" in common_line:
            rate = Decimal(common_line["BT-152"])
            if any(not (category == "S" and rate > 0 or category == "Z" and rate == 0)
                   for category in categories):
                conflicting.add("BT-152")
        if "BT-151" in common_line:
            category = common_line["BT-151"]
            if len(rates) > 1 or any(
                not (category == "S" and Decimal(rate) > 0
                     or category == "Z" and Decimal(rate) == 0) for rate in rates
            ):
                conflicting.add("BT-151")
        if conflicting & {"BT-151", "BT-152"}:
            conflicting.update({"BT-151", "BT-152"})
        if conflicting:
            notes.append(
                "Abweichende Positionsangaben: gemeinsame KI-Vorschläge für "
                + ", ".join(sorted(conflicting & set(common_line))) + " nicht übernommen."
            )
        shared = {key: value for key, value in common_line.items() if key not in conflicting}
        updated_lines = [merge(row, shared) for row in updated_lines]
    return Review(updated_header, tuple(updated_lines), tuple(notes))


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


def _layout_issuer(rows: tuple[Row, ...], draft: Draft) -> Mark | None:
    """Return a stable layout issuer mark, using BT-27 when available."""
    seller = draft.header.get("BT-27")
    if seller is not None and seller.status == Status.CONFIRMED:
        issuer = next((row for row in rows if _literal_match(row.text, seller.text)), None)
        if issuer is not None:
            box = [
                max(0, issuer.box[0] - .018),
                max(0, issuer.box[1] - .012),
                min(1, issuer.box[2] + .04),
                min(1, issuer.box[3] + .012),
            ]
            return {"page": issuer.page, "box": box, "text": seller.text, "tolerance": .01}

    candidates: list[tuple[Row, str]] = []
    for row in rows:
        for labels in LABELS.values():
            for label in labels:
                if _after(row.text, label):
                    candidates.append((row, label))
    for row, label in candidates:
        hits = [item for item in rows if _literal_match(item.text, label)]
        if len(hits) == 1:
            return {"page": row.page, "box": list(row.box), "text": label, "tolerance": .01}
    return None


def _table(
    rows: tuple[Row, ...], table: Table, kind: Kind, *, strict: bool, offset: int = 0,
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
        body = region[headers[0] + 1:]
        if "amount_rows" in table:
            parsed = _amount_rows(body, table, kind, offset + len(result))
            if not parsed:
                return None
            result.extend(parsed)
            continue
        for row in body:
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


def _amount_rows(body: list[Row], table: Table, kind: Kind, offset: int) -> list[dict[str, FieldReview]] | None:
    config = table["amount_rows"]
    columns = table["columns"]
    groups: list[tuple[Row, dict[str, Row], list[Word]]] = []
    stopped = False
    for row in body:
        if any(row.text.casefold() == label.casefold() or _after(row.text, label)
               for label in config["stop"]):
            stopped = True
            break
        cells = {key: cell for key, column in columns.items()
                 if (cell := _slice(row, (column["x"][0], 0, column["x"][1], 1)))}
        description = cells.get("BT-153")
        if "BT-131" in cells and description:
            groups.append((row, cells, list(description.words)))
        elif set(cells) == {"BT-153"} and description and groups:
            groups[-1][2].extend(description.words)
        elif cells:
            return None
    if not stopped:
        return None
    result = []
    for number, (row, cells, description_words) in enumerate(groups, offset + 1):
        cells["BT-153"] = Row(row.page, tuple(description_words))
        line = {key: FieldReview(Status.MISSING) for key in LINE}
        for key, cell in cells.items():
            line[key] = _rank(_propose(cell.text, columns[key]["parser"], cell, kind, 4,
                                       "Tabellenkopf, Spalte und Format"))
            if not line[key].candidates:
                return None

        def assumption(key: str, text: str) -> None:
            if not line[key].candidates:
                line[key] = _rank([Candidate(text, Origin("default", row.page, row.box), 0,
                                             "Tabellenregel: bitte fachlich prüfen")])

        if "BT-126" not in columns:
            assumption("BT-126", str(number))
        amounts = line["BT-131"].candidates
        if len(amounts) == 1 and "BT-146" not in cells:
            amount = amounts[0].text
            if "BT-129" not in cells:
                assumption("BT-129", "1")
                assumption("BT-146", amount)
                assumption("BT-130", "C62")
            elif Decimal(amount) == 0:
                assumption("BT-146", "0")
        if "BT-129" in cells and (unit := config.get("quantity_unit")):
            assumption("BT-130", unit)
        result.append(line)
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


def _apply_line_defaults(
    lines: Iterable[dict[str, FieldReview]], defaults: dict[str, list[Candidate]],
) -> tuple[dict[str, FieldReview], ...]:
    result = []
    for line in lines:
        updated = dict(line)
        for key, values in defaults.items():
            existing = updated.get(key, FieldReview(Status.MISSING)).candidates
            if not existing or all(candidate.source.kind == "default" for candidate in existing):
                updated[key] = _rank(
                    (*existing, *values)
                )
        rate = updated.get("BT-152", FieldReview(Status.MISSING))
        if (len(rate.candidates) == 1 and rate.candidates[0].source.kind == "default"
                and Decimal(rate.candidates[0].text) > 0
                and not updated.get("BT-151", FieldReview(Status.MISSING)).candidates):
            updated["BT-151"] = _rank([Candidate("S", Origin("default"), 0,
                                                  "Positiver Regel-Steuersatz; bitte prüfen")])
        result.append(updated)
    return tuple(result)


def apply_line_defaults(
    review: Review, rows: tuple[Row, ...], mappings: Iterable[Mapping],
    preferences: dict[str, set[tuple[str, str]]] | None = None,
) -> Review:
    """Apply matching rule defaults to positions created after initial extraction."""
    defaults: dict[str, list[Candidate]] = {}
    for mapping in mappings:
        if matches(rows, mapping):
            for key, value in mapping.get("defaults", {}).items():
                if key in LINE:
                    defaults.setdefault(key, []).append(Candidate(
                        value, Origin("default"), 0, "Regel-Standardwert; bitte fachlich prüfen",
                        rule_ids=(sha256(mapping_bytes(mapping)).hexdigest(),),
                    ))
    preferences = preferences or {}
    return Review(review.header, tuple(
        {key: _preferred(field, preferences.get(key, set())) for key, field in line.items()}
        for line in _apply_line_defaults(review.lines, defaults)
    ), review.notes)


def _preferred_view(
    views: list[list[dict[str, FieldReview]]], heuristics: list[dict[str, FieldReview]],
    preferences: dict[str, set[tuple[str, str]]],
) -> list[dict[str, FieldReview]] | None:
    """Choose one table view only if explicit choices rank it above every disagreeing table."""
    comparisons = {pair for key in LINE for pair in preferences.get(key, set())}
    if not comparisons or not views:
        return None

    def ids(view: list[dict[str, FieldReview]]) -> set[str] | None:
        result: set[str] = set()
        for line in view:
            for field in line.values():
                for candidate in field.candidates:
                    support = evidence(candidate)
                    if support is None:
                        return None
                    result |= support
        return result

    def agrees(left: list[dict[str, FieldReview]], right: list[dict[str, FieldReview]]) -> bool:
        return len(left) == len(right) and all(
            not a[key].candidates or not b[key].candidates
            or not {c.text for c in a[key].candidates}.isdisjoint(c.text for c in b[key].candidates)
            for a, b in zip(left, right, strict=True) for key in LINE if key in a and key in b
        )

    competitors = [*views, *([heuristics] if heuristics else [])]
    if all(agrees(competitors[0], other) for other in competitors[1:]):
        return None
    chosen = []
    for index, view in enumerate(views):
        winners = ids(view)
        if not winners:
            continue
        for other in competitors[:index] + competitors[index + 1:]:
            if agrees(view, other):
                continue
            losers = ids(other)
            if not losers or any(
                (loser, winner) in comparisons for loser in losers for winner in winners
            ) or not all(
                any((winner, loser) in comparisons for winner in winners) for loser in losers
            ):
                break
        else:
            chosen.append(view)
    if not chosen or not all(agrees(chosen[0], other) for other in chosen[1:]):
        return None
    return [
        {key: _rank(c for view in chosen for c in view[index].get(key, FieldReview(Status.MISSING)).candidates)
         for key in LINE}
        for index in range(len(chosen[0]))
    ]


def proposals(
    rows: tuple[Row, ...], learned: Iterable[Mapping] = (), imported: Mapping | None = None,
    preferences: dict[str, set[tuple[str, str]]] | None = None,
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
    table_views: list[tuple[list[Table], list[dict[str, FieldReview]]]] = []
    header_defaults: dict[str, list[Candidate]] = {}
    line_defaults: dict[str, list[Candidate]] = {}
    for kind, mapping in rules:
        if not matches(rows, mapping):
            if kind == "imported":
                notes.append("Import passt nicht: Aussteller oder Layoutanker fehlen bzw. sind mehrdeutig.")
            continue
        notes.append(f"{'Gelernte Regel' if kind == 'learned' else 'Import'}: Aussteller + {len(mapping['selector']['anchors'])} Layoutanker eindeutig.")
        rule_id = sha256(mapping_bytes(mapping)).hexdigest()
        for key, value in mapping.get("defaults", {}).items():
            (header_defaults if key in HEADER else line_defaults).setdefault(key, []).append(
                Candidate(value, Origin("default"), 0, "Regel-Standardwert; bitte fachlich prüfen",
                          rule_ids=(rule_id,))
            )
        for key, rule in mapping["fields"].items():
            crops = [(row, crop) for row in rows
                     if rule["page"] <= row.page <= rule.get("page_end", rule["page"])
                     and (crop := _slice(row, rule["box"]))]
            select = rule.get("select")
            if select == "before-postcode":
                postcode = next((index for index, (_, crop) in enumerate(crops)
                                 if _possibilities(crop.text, "postcode-de")), 0)
                crops = crops[postcode - 1:postcode] if postcode else []
            hits = []
            for row, crop in crops:
                raw = _after(crop.text, rule["anchor"]) if "anchor" in rule else crop.text
                hits.extend(_propose(raw, rule["parser"], row, kind, 5 if kind == "learned" else 4,
                                     "Aussteller, Layout, Region und Format", rule.get("anchor")))
                if select == "first" and hits:
                    break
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
            head[key].extend(replace(hit, rule_ids=(rule_id,)) for hit in hits)
        if mapping["lines"]:
            mapped_lines = []
            for table in mapping["lines"]:
                view = _table(rows, table, kind, strict=True, offset=len(mapped_lines))
                if view is None:
                    notes.append("Tabelle passt nicht: Spalten, Zeilen und Seitenende prüfen.")
                    break
                view = [
                    {key: FieldReview(field.state, tuple(
                        replace(candidate, rule_ids=(rule_id,)) for candidate in field.candidates
                    )) for key, field in line.items()} for line in view
                ]
                mapped_lines.extend(view)
            else:
                table_views.append((mapping["lines"], mapped_lines))
    heuristics = _heuristic_tables(rows)
    line_views: list[list[dict[str, FieldReview]]] = []
    layouts: list[list[dict]] = []
    for tables, view in table_views:
        layout = [{key: value for key, value in table.items() if key != "columns"} for table in tables]
        mergeable = all("amount_rows" not in table for table in tables)
        for index, previous in enumerate(line_views):
            if not mergeable or layouts[index] != layout or len(previous) != len(view):
                continue
            if any(
                left[key].candidates and right[key].candidates
                and {c.text for c in left[key].candidates} != {c.text for c in right[key].candidates}
                for left, right in zip(previous, view, strict=True) for key in LINE
            ):
                continue
            line_views[index] = [
                {key: _rank((*left[key].candidates, *right[key].candidates)) for key in LINE}
                for left, right in zip(previous, view, strict=True)
            ]
            break
        else:
            layouts.append(layout)
            line_views.append(view)
    lines = line_views[0] if line_views else heuristics
    preferences = preferences or {}
    resolved = _preferred_view(line_views, heuristics, preferences)
    if resolved is not None:
        lines, line_views, heuristics = resolved, [resolved], []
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
            {key: _rank(replace(c, source=Origin("imported", c.source.page, c.source.box),
                                reason="Widersprechende Tabelle")
                        for view in [heuristics, *line_views] if index < len(view)
                        for c in view[index][key].candidates) for key in LINE}
            for index in range(count)
        ]
    for key, values in header_defaults.items():
        if not head[key] and (key != "BT-81" or len(_rank(head["BT-84"]).candidates) == 1):
            head[key].extend(values)
    lines = list(_apply_line_defaults(lines, line_defaults))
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
    preferences = preferences or {}
    same_line_count = len({len(view) for view in [heuristics, *line_views] if view}) <= 1
    return Review(
        {key: _preferred(_rank(value), preferences.get(key, set())) for key, value in head.items()},
        tuple({key: _preferred(field, preferences.get(key, set())) if same_line_count else field
               for key, field in line.items()}
              for line in lines),
        tuple(notes),
    )


def rule_gaps(rows: tuple[Row, ...], mapping: Mapping) -> int | None:
    """Count required fields a rule alone leaves missing or ambiguous; None if it does not match."""
    if not matches(rows, mapping):
        return None
    review = proposals(rows, imported=mapping)
    required = [key for key, field in LINE.items() if field.required]
    return (sum(field.required and len(review.header[key].candidates) != 1
                for key, field in HEADER.items())
            + sum(len(line[key].candidates) != 1 for line in review.lines for key in required)
            + (0 if review.lines else len(required)))


def improves_rule(before: Mapping, after: Mapping, samples: Iterable[tuple[Row, ...]]) -> bool:
    """Require more unambiguous fields without changing any previous sample result."""
    improved = False

    def values(fields: dict[str, FieldReview]) -> dict[str, str]:
        return {key: field.candidates[0].text for key, field in fields.items()
                if len(field.candidates) == 1}

    for rows in samples:
        if not matches(rows, before):
            continue
        if not matches(rows, after):
            return False
        old, new = proposals(rows, imported=before), proposals(rows, imported=after)
        if old.lines and len(old.lines) != len(new.lines):
            return False
        comparisons = [(values(old.header), values(new.header))]
        comparisons.extend((values(first), values(second)) for first, second in zip(old.lines, new.lines))
        if any(previous.items() - updated.items() for previous, updated in comparisons):
            return False
        improved |= any(updated.items() - previous.items() for previous, updated in comparisons)
        improved |= bool(new.lines and not old.lines and all(
            all(key in values(line) for key, field in LINE.items() if field.required) for line in new.lines
        ))
    return improved


def learn(
    rows: tuple[Row, ...], review: Review, draft: Draft, imported: Mapping | None, *,
    confirmed_only: bool = False, omitted: set[str] | None = None,
) -> Mapping:
    """Build rules from confirmed evidence; never store the old amounts or buyer values."""
    omitted = omitted or set()
    if any(key not in HEADER or HEADER[key].required or key in draft.header
           or review.header.get(key, FieldReview(Status.MISSING)).candidates for key in omitted):
        raise InvoiceError("Nur optionale Felder ohne Wert können als ausgelassen gelernt werden.")
    seller = draft.header.get("BT-27")
    issuer = _layout_issuer(rows, draft)
    if issuer is None:
        raise InvoiceError("Mapping: Eindeutiger Layoutanker fehlt.")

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
        imported = deepcopy(imported)
        imported.pop("omitted", None)
        for key in omitted:
            imported["fields"].pop(key, None)
        if omitted:
            imported["omitted"] = sorted(omitted)
        if (not imported["fields"] and not imported["lines"] and not omitted
                and not imported.get("defaults")):
            raise InvoiceError("Keine bestätigten Felder mit eindeutiger PDF-Zuordnung zum Speichern gefunden.")
        preview = proposals(rows, imported=imported)
        if confirmed_only:
            subset = parse_mapping(mapping_bytes(imported))
            subset["fields"] = {
                key: rule for key, rule in imported["fields"].items()
                if (choice := draft.header.get(key)) is not None
                and choice.status == Status.CONFIRMED
                and (field := preview.header[key]).state == Status.SUGGESTED
                and choice.text == field.candidates[0].text
                and field.candidates[0].source.kind == "imported"
            }
            subset["lines"] = []
            for table in imported["lines"]:
                if "amount_rows" in table:
                    if matching_lines(preview.lines):
                        subset["lines"].append(table)
                    continue
                columns = {}
                for key, rule in table["columns"].items():
                    single = {**table, "columns": {key: rule}}
                    view = _table(rows, single, "imported", strict=True)
                    if view and matching_lines(view) and all(
                        key in line and line[key].candidates for line in view
                    ):
                        columns[key] = rule
                if columns:
                    subset["lines"].append({**table, "columns": columns})
            accepted_defaults = {}
            for key, value in imported.get("defaults", {}).items():
                if key in HEADER:
                    choice = draft.header.get(key)
                    field = preview.header[key]
                    if (choice is not None and choice.status == Status.CONFIRMED
                            and choice.text == value and field.candidates
                            and field.candidates[0].text == value):
                        accepted_defaults[key] = value
                elif key == "BT-152" and draft.lines and len(preview.lines) == len(draft.lines):
                    if all(
                        (choice := line.get(key)) is not None
                        and choice.status == Status.CONFIRMED and choice.text == value
                        for line in draft.lines
                    ):
                        accepted_defaults[key] = value
            if accepted_defaults:
                subset["defaults"] = accepted_defaults
            else:
                subset.pop("defaults", None)
            if (not subset["fields"] and not subset["lines"] and not omitted
                    and not subset.get("defaults")):
                raise InvoiceError(
                    "Keine bestätigten Felder mit eindeutiger PDF-Zuordnung zum Speichern gefunden."
                )
            imported = parse_mapping(mapping_bytes(subset))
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
                and view and ("amount_rows" in table or all(
                    field.candidates for line in view
                    for key, field in line.items() if key in table["columns"]
                ))
                for table in imported["lines"]
            ):
                raise InvoiceError("Import: Tabellenzuordnungen und Zeilenzahl erst eindeutig bestätigen.")
        if (seller is not None and seller.status == Status.CONFIRMED
                and imported["selector"]["issuer"]["text"].casefold() != seller.text.casefold()):
            raise InvoiceError("Mapping: Ausstelleranker muss dem bestätigten Verkäufernamen entsprechen.")
        values = {value.text.casefold() for key, value in draft.header.items()
                  if key != "BT-27" and len(value.text) >= 4}
        values |= {value.text.casefold() for line in draft.lines for value in line.values()
                   if len(value.text) >= 4}
        literals = [mark["text"] for mark in imported["selector"]["anchors"]]
        literals += [rule["anchor"] for rule in imported["fields"].values() if "anchor" in rule]
        literals += [table["header"] for table in imported["lines"]]
        literals += [stop for table in imported["lines"] if "amount_rows" in table
                     for stop in table["amount_rows"]["stop"]]
        literals += [column["anchor"] for table in imported["lines"] for column in table["columns"].values()]
        if any(value in literal.casefold() for literal in literals for value in values):
            raise InvoiceError("Import enthält Rechnungswerte als Anker; so nicht merkbar.")
        return imported

    mapping: Mapping = {
        "version": 1,
        "selector": {"issuer": issuer, "anchors": []},
        "fields": {},
        "lines": [],
    }
    if omitted:
        mapping["omitted"] = sorted(omitted)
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
    if not mapping["fields"] and omitted:
        for field in review.header.values():
            for candidate in field.candidates:
                if candidate.source.kind != "label" or not candidate.anchor:
                    continue
                row = next((row for row in rows
                            if row.page == candidate.source.page and row.box == candidate.source.box), None)
                if row is None:
                    continue
                mark: Mark = {
                    "page": row.page, "box": region(row), "text": candidate.anchor, "tolerance": .006,
                }
                if _mark_hits(rows, mark) == 1:
                    mapping["selector"]["anchors"].append(mark)
                    break
            if mapping["selector"]["anchors"]:
                break
    if not mapping["fields"] and not mapping["selector"]["anchors"]:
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


def learn_field(
    rows: tuple[Row, ...], review: Review, draft: Draft, imported: Mapping | None,
    index: int, key: str, *, _detected: bool = False,
) -> Mapping:
    """Build one field rule without learning unconfirmed neighboring fields."""
    definitions = HEADER if index < 0 else LINE
    values = draft.header if index < 0 else draft.lines[index]
    if key not in definitions or key not in values or values[key].status != Status.CONFIRMED:
        raise InvoiceError("Zuerst das ausgewählte Feld bestätigen.")
    if imported is not None and matches(rows, imported):
        subset = parse_mapping(mapping_bytes(imported))
        subset.pop("defaults", None)
        subset.pop("omitted", None)
        if index < 0:
            subset["fields"] = {key: subset["fields"][key]} if key in subset["fields"] else {}
            subset["lines"] = []
        else:
            subset["fields"] = {}
            subset["lines"] = [
                {**table, "columns": {key: table["columns"][key]}}
                for table in subset["lines"] if key in table["columns"]
            ]
        if subset["fields"] or subset["lines"]:
            subset = parse_mapping(mapping_bytes(subset))
            if index < 0:
                field = proposals(rows, imported=subset).header[key]
                if (field.state != Status.SUGGESTED or not field.candidates
                        or field.candidates[0].text != values[key].text
                        or field.candidates[0].source.kind != "imported"):
                    if values[key].source.kind == "imported":
                        raise InvoiceError(
                            f"{key}: Bestätigter Wert passt nicht zur importierten Zuordnung; "
                            "Feld erneut im PDF zuordnen und bestätigen."
                        )
                    imported = None
                else:
                    return learn(rows, review, draft, subset)
            else:
                return learn(rows, review, draft, subset)
    if _detected:
        raise InvoiceError(
            f"{key}: Der bestätigte Wert konnte nicht eindeutig zugeordnet werden; "
            "Feld erneut im PDF zuordnen und bestätigen."
        )
    if values[key].source.kind == "manual":
        needle = re.compile(r"(?<!\w)" + re.escape(values[key].text) + r"(?!\w)", re.IGNORECASE)
        locations = []
        for row in rows:
            offsets = []
            offset = 0
            for word in row.words:
                offsets.append((offset, offset + len(word.text), word))
                offset += len(word.text) + 1
            for match in needle.finditer(row.text):
                matched = [word for start, end, word in offsets
                           if start < match.end() and match.start() < end]
                if matched:
                    locations.append((
                        row.page,
                        (
                            min(word.box[0] for word in matched),
                            min(word.box[1] for word in matched),
                            max(word.box[2] for word in matched),
                            max(word.box[3] for word in matched),
                        ),
                    ))
        if len(locations) != 1:
            raise InvoiceError(
                "Manuell bestätigter Wert muss eindeutig im PDF-Text stehen; "
                "sonst zuerst »Feld im PDF zuordnen«."
            )
        page, box = locations[0]
        base = imported if imported is not None and matches(rows, imported) else None
        detected = map_region(rows, draft, base, key, page, box)
        return learn_field(rows, review, draft, detected, index, key, _detected=True)
    if index >= 0:
        field = review.lines[index].get(key, FieldReview(Status.MISSING))
        candidates = [
            candidate for candidate in field.candidates
            if candidate.text == values[key].text and candidate.source.page and candidate.source.box
        ]
        if len(candidates) != 1:
            raise InvoiceError("Positionsfeld benötigt eine eindeutige PDF-Fundstelle.")
        source = candidates[0].source
        assert source.page is not None and source.box is not None
        detected = map_region(rows, draft, None, key, source.page, source.box)
        return learn_field(rows, review, draft, detected, index, key, _detected=True)
    selected_header = {name: draft.header[name] for name in {"BT-27", key} if name in draft.header}
    candidate = learn(rows, review, Draft(selected_header, ()), None)
    if key not in candidate["fields"]:
        raise InvoiceError("Für dieses Feld wurde kein eindeutiger stabiler PDF-Anker gefunden.")
    candidate["fields"] = {key: candidate["fields"][key]}
    candidate["lines"] = []
    return parse_mapping(mapping_bytes(candidate))


def learn_selected(
    rows: tuple[Row, ...], review: Review, draft: Draft, imported: Mapping | None,
    selected: list[tuple[int, str]], omitted: set[str] | None = None,
) -> Mapping:
    """Build and validate one mapping from all selected, confirmed fields."""
    if not selected:
        raise InvoiceError("Zuerst mindestens ein Feld auswählen.")
    omitted = {key for index, key in selected if index < 0 and key in (omitted or set())}
    combined = None
    for index, key in selected:
        if index < 0 and key in omitted:
            continue
        part = learn_field(rows, review, draft, imported, index, key)
        if combined is None:
            combined = deepcopy(part)
            continue
        if part["selector"]["issuer"] != combined["selector"]["issuer"]:
            raise InvoiceError("Ausgewählte Regeln haben unterschiedliche Ausstelleranker.")
        for anchor in part["selector"]["anchors"]:
            if anchor not in combined["selector"]["anchors"]:
                combined["selector"]["anchors"].append(anchor)
        if len(combined["selector"]["anchors"]) > 8:
            raise InvoiceError("Zu viele Layoutanker; bitte weniger Felder gleichzeitig auswählen.")
        for field, rule in part["fields"].items():
            if field in combined["fields"] and combined["fields"][field] != rule:
                raise InvoiceError(f"{field}: Ausgewählte Regeln widersprechen sich.")
            combined["fields"][field] = rule
        for table in part["lines"]:
            identity = {key: value for key, value in table.items() if key != "columns"}
            existing = next(
                (item for item in combined["lines"]
                 if {key: value for key, value in item.items() if key != "columns"} == identity),
                None,
            )
            if existing is None:
                combined["lines"].append(deepcopy(table))
                continue
            for field, rule in table["columns"].items():
                if field in existing["columns"] and existing["columns"][field] != rule:
                    raise InvoiceError(f"{field}: Ausgewählte Tabellenregeln widersprechen sich.")
                existing["columns"][field] = rule
    if combined is None:
        combined = learn(rows, review, draft, imported, confirmed_only=True, omitted=omitted)
        combined["fields"] = {}
        combined["lines"] = []
        return parse_mapping(mapping_bytes(combined))
    combined = parse_mapping(mapping_bytes(combined))
    if not matches(rows, combined):
        raise InvoiceError("Die ausgewählten Regeln passen nicht eindeutig zum PDF-Layout.")
    return learn(rows, review, draft, combined, omitted=omitted)


def learn_defaults(
    rows: tuple[Row, ...], draft: Draft, selected: list[tuple[int, str]],
) -> Mapping:
    """Build explicit, issuer-scoped defaults for supported fields without PDF values."""
    if not selected:
        raise InvoiceError("Zuerst mindestens ein Feld auswählen.")
    defaults: dict[str, str] = {}
    for index, key in selected:
        if key not in {"BT-3", "BT-152"} or (key == "BT-3" and index >= 0) \
                or (key == "BT-152" and index < 0):
            raise InvoiceError("Als Standardwert können nur BT-3 und Positions-Steuersatz BT-152 dienen.")
        values = draft.header if index < 0 else (
            draft.lines[index] if index < len(draft.lines) else {}
        )
        value = values.get(key)
        if value is None or value.status != Status.CONFIRMED:
            raise InvoiceError("Zuerst alle ausgewählten Standardwerte bestätigen.")
        try:
            normalized = canonical(value.text, (HEADER if index < 0 else LINE)[key].parser)
        except ValueError as exc:
            raise InvoiceError(f"{key}: Eingabeformat prüfen.") from exc
        if key == "BT-3" and normalized != "380":
            raise InvoiceError("Als Standard-Belegtyp ist nur 380 (Rechnung) zulässig.")
        if key == "BT-152" and not 0 < Decimal(normalized) <= 100:
            raise InvoiceError("Ein Steuersatz-Standardwert muss über 0 und höchstens 100 liegen.")
        if key in defaults and defaults[key] != normalized:
            raise InvoiceError(f"{key}: Ausgewählte Standardwerte müssen übereinstimmen.")
        defaults[key] = normalized

    seller = draft.header.get("BT-27")
    if seller is None or seller.status != Status.CONFIRMED:
        raise InvoiceError("Vor dem Merken den Aussteller bestätigen.")
    row = next((row for row in rows if _literal_match(row.text, seller.text)), None)
    if row is None:
        raise InvoiceError("Aussteller muss als stabiler Literalanker im PDF erkennbar sein.")
    issuer: Mark = {
        "page": row.page,
        "box": [max(0, row.box[0] - .018), max(0, row.box[1] - .012),
                min(1, row.box[2] + .04), min(1, row.box[3] + .012)],
        "text": seller.text,
        "tolerance": .01,
    }
    return parse_mapping(mapping_bytes({
        "version": 1,
        "selector": {
            "issuer": issuer,
            "anchors": [],
        },
        "fields": {},
        "lines": [],
        "defaults": defaults,
    }))


def _header_region(row: Row, crop: Row, box: Box, key: str, parser: str) -> Rule:
    rule: Rule = {"page": row.page, "box": list(box), "parser": parser}
    start = row.words.index(crop.words[0])
    end = start + len(crop.words)
    prefix = " ".join(word.text for word in row.words[:start])
    text = " ".join(word.text for word in row.words[:end])
    label = next((label for label in LABELS.get(key, ()) if _after(text, label)), None)
    if label is None and (match := re.match(r"([^\W\d_](?:[^\W\d_]|[ .-]){2,63}:)", text)):
        label = match[1]
    if label is None:
        return rule
    expected = _possibilities(_after(crop.text, label) or crop.text, parser)
    if not expected or _possibilities(_after(text, label), parser) != expected:
        return rule
    left = max(0, row.box[0] - .02)
    right = (row.words[end].box[0] + row.words[end].box[2]) / 2 if end < len(row.words) else 1
    if prefix and not _literal_match(prefix, label):
        return rule
    rule["anchor"] = label
    rule["box"] = [left, max(0, row.box[1] - .02), right, min(1, row.box[3] + .02)]
    return rule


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
    crops = [(row, crop) for row in rows if row.page == page and (crop := _slice(row, box))]
    if len(crops) != 1:
        raise InvoiceError("Mapping: Genau eine Textzeile bzw. Tabellenzelle auswählen.")
    if mapping is None:
        issuer = _layout_issuer(rows, draft)
        if issuer is None:
            raise InvoiceError("Mapping: Eindeutiger Layoutanker fehlt.")
        mapping = {
            "version": 1,
            "selector": {
                "issuer": issuer,
                "anchors": [],
            },
            "fields": {}, "lines": [],
        }
    result = deepcopy(mapping)
    seller = draft.header.get("BT-27")
    if (seller is not None and seller.status == Status.CONFIRMED
            and result["selector"]["issuer"]["text"].casefold() != seller.text.casefold()):
        raise InvoiceError("Mapping: Ausstelleranker muss dem bestätigten Verkäufernamen entsprechen.")
    if not matches(rows, result):
        raise InvoiceError("Mapping: Layoutanker passen nicht eindeutig.")
    row, crop = crops[0]
    spec = (HEADER if key in HEADER else LINE)[key]
    parser = spec.parser
    rule = _header_region(row, crop, box, key, parser) if key in HEADER else None
    raw = (_after(crop.text, rule["anchor"]) or crop.text
           if rule is not None and "anchor" in rule else crop.text)
    if not _possibilities(raw, parser):
        raise InvoiceError(f"{key}: Bereich enthält keinen passenden Wert; Auswahl prüfen.")
    if rule is not None:
        if key in result.get("omitted", []):
            remaining = [item for item in result["omitted"] if item != key]
            if remaining:
                result["omitted"] = remaining
            else:
                result.pop("omitted")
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
