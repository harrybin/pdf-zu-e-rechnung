"""Pilot invoice fields, provenance, normalization and business invariants."""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Literal

from iso4217 import Currency
from stdnum import iban

Parser = Literal["text", "date", "number", "country", "code", "currency", "iban"]
FieldRef = tuple[int, str]
CENT = Decimal("0.01")
PROFILE_ID = "urn:cen.eu:en16931:2017"


class InvoiceError(ValueError):
    """A safe, user-facing failure that identifies a stage without logging invoice values."""


class FieldValidationError(InvoiceError):
    """A validation failure with field IDs and zero-based line indices (-1 for the header)."""

    def __init__(self, message: str, *fields: FieldRef) -> None:
        super().__init__(message)
        self.fields = fields


class Status(StrEnum):
    """Review state assigned to a value."""

    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    SUGGESTED = "suggested"
    CONFIRMED = "confirmed"


@dataclass(frozen=True)
class Origin:
    """Local reference to PDF evidence or an explicit manual correction."""

    kind: Literal["label", "imported", "learned", "manual", "ai", "default", "generated"]
    page: int | None = None
    box: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class Value:
    """An invoice value accompanied by its approval state and provenance."""

    text: str
    source: Origin
    status: Status = Status.SUGGESTED


@dataclass(frozen=True)
class Field:
    """UI prompt, parser, requirement and relevant business-rule reference."""

    label: str
    parser: Parser
    required: bool
    rule: str


HEADER: dict[str, Field] = {
    "BT-1": Field("Rechnungsnummer", "text", True, "BR-02"),
    "BT-2": Field("Rechnungsdatum", "date", True, "BR-03"),
    "BT-3": Field("Belegtyp (380 = Rechnung)", "code", True, "BR-04"),
    "BT-5": Field("Währung", "currency", True, "BR-05"),
    "BT-9": Field("Fälligkeitsdatum", "date", False, "BR-CO-25"),
    "BT-10": Field("Käuferreferenz", "text", False, "BT-10"),
    "BT-20": Field("Zahlungsbedingungen", "text", False, "BR-CO-25"),
    "BT-27": Field("Verkäufer: Name", "text", True, "BR-06"),
    "BT-31": Field("Verkäufer: USt-IdNr.", "text", False, "BR-S-02"),
    "BT-32": Field("Verkäufer: Steuernummer", "text", False, "BR-S-02"),
    "BT-35": Field("Verkäufer: Straße", "text", True, "Pilot/BG-5"),
    "BT-37": Field("Verkäufer: Ort", "text", True, "Pilot/BG-5"),
    "BT-38": Field("Verkäufer: PLZ", "text", True, "Pilot/BG-5"),
    "BT-40": Field("Verkäufer: Ländercode", "country", True, "BR-09"),
    "BT-44": Field("Käufer: Name", "text", True, "BR-07"),
    "BT-50": Field("Käufer: Straße", "text", True, "Pilot/BG-8"),
    "BT-52": Field("Käufer: Ort", "text", True, "Pilot/BG-8"),
    "BT-53": Field("Käufer: PLZ", "text", True, "Pilot/BG-8"),
    "BT-55": Field("Käufer: Ländercode", "country", True, "BR-11"),
    "BT-81": Field("Zahlungsart (z. B. 58 = SEPA-Überweisung)", "code", False, "BR-49"),
    "BT-84": Field("IBAN des Verkäufers", "iban", False, "BR-61"),
    "BT-83": Field("Zahlungsreferenz", "text", False, "BT-83"),
    "BT-106": Field("Summe Positionsnetto", "number", False, "BR-CO-10"),
    "BT-109": Field("Gesamtnetto", "number", True, "BR-13"),
    "BT-110": Field("Umsatzsteuer gesamt", "number", True, "BR-CO-14"),
    "BT-112": Field("Gesamtbrutto", "number", True, "BR-14"),
    "BT-115": Field("Offener Zahlbetrag", "number", True, "BR-15"),
}
LINE: dict[str, Field] = {
    "BT-126": Field("Positionsnummer (Beleg bzw. bestätigte Zeilenreihenfolge)", "text", True, "BR-21"),
    "BT-129": Field("Menge", "number", True, "BR-22"),
    "BT-130": Field("Einheit (UNECE-Code, z. B. HUR für Stunde)", "code", True, "BR-23"),
    "BT-131": Field("Positionsnetto", "number", True, "BR-24"),
    "BT-146": Field("Netto-Einzelpreis", "number", True, "BR-26"),
    "BT-151": Field("Steuerkategorie (S oder Z)", "code", True, "BR-CO-04"),
    "BT-152": Field("Steuersatz (%)", "number", True, "BR-S-05/BR-Z-05"),
    "BT-153": Field("Bezeichnung", "text", True, "BR-25"),
}


@dataclass(frozen=True)
class Draft:
    """Reviewed header and positional evidence, with no inherited invoice data."""

    header: dict[str, Value]
    lines: tuple[dict[str, Value], ...]


@dataclass(frozen=True)
class Item:
    """Normalized and reconciled invoice line."""

    number: str
    name: str
    quantity: Decimal
    unit: str
    price: Decimal
    net: Decimal
    tax_category: str
    rate: Decimal


@dataclass(frozen=True)
class Tax:
    """Computed summary for a single confirmed category and rate."""

    category: str
    rate: Decimal
    net: Decimal
    amount: Decimal


@dataclass(frozen=True)
class Invoice:
    """All values needed by the CII serializer after strict reconciliation."""

    values: dict[str, str]
    items: tuple[Item, ...]
    taxes: tuple[Tax, ...]
    net: Decimal
    tax: Decimal
    total: Decimal


def canonical(text: str, parser: Parser) -> str:
    """Parse an explicit value; numeric manual input uses a decimal point, no grouping."""
    text = " ".join(text.split())
    if not text or len(text) > 1024 or any(ord(char) < 32 or ord(char) in (0xFFFE, 0xFFFF)
                                         for char in text):
        raise ValueError("Leerer, zu langer oder ungültiger Wert.")
    if parser == "date":
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError("Datum im Format JJJJ-MM-TT eingeben.")
        return date.fromisoformat(text).isoformat()
    if parser == "number":
        if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?", text):
            raise ValueError("Positive Zahl oder Null ohne Gruppierung, mit Dezimalpunkt.")
        return format(Decimal(text).normalize(), "f")
    if parser == "currency":
        if text.upper() not in Currency.__members__:
            raise ValueError("Dreistelligen ISO-Währungscode eingeben.")
        if Currency(text.upper()).exponent != 2:
            raise ValueError("Im Pilot nur Währungen mit zwei Dezimalstellen.")
        return text.upper()
    if parser == "country":
        if not re.fullmatch(r"[A-Za-z]{2}", text):
            raise ValueError("Zweistelligen ISO-Ländercode eingeben.")
        return text.upper()
    if parser == "code":
        if not re.fullmatch(r"[A-Za-z0-9]{1,3}", text):
            raise ValueError("Code mit bis zu drei Zeichen eingeben.")
        return text.upper()
    if parser == "iban":
        if not iban.is_valid(text):
            raise ValueError("IBAN und Prüfziffer prüfen.")
        return iban.compact(text)
    return text


def _confirmed(values: dict[str, Value], matrix: dict[str, Field], index: int = -1) -> dict[str, str]:
    result: dict[str, str] = {}
    prefix = f"Position {index + 1}, " if index >= 0 else ""
    for key, spec in matrix.items():
        value = values.get(key)
        if value is None and not spec.required:
            continue
        if value is None or value.status != Status.CONFIRMED:
            raise FieldValidationError(f"{prefix}{key} ({spec.label}) bestätigen.", (index, key))
        try:
            result[key] = canonical(value.text, spec.parser)
        except ValueError as exc:
            guidance = "Datum prüfen (JJJJ-MM-TT)." if spec.parser == "date" else str(exc)
            raise FieldValidationError(
                f"{prefix}{key} ({spec.label}): {guidance}", (index, key),
            ) from exc
    return result


def _rounded(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _item(values: dict[str, str], index: int) -> Item:
    prefix = f"Position {index + 1}"
    rate = Decimal(values["BT-152"])
    category = values["BT-151"]
    if not ((category == "S" and 0 < rate <= 100) or (category == "Z" and rate == 0)):
        raise FieldValidationError(
            f"{prefix}: BT-151/152 – nur S mit positivem Satz oder Z mit 0.",
            (index, "BT-151"), (index, "BT-152"),
        )
    quantity, price, net = (Decimal(values[key]) for key in ("BT-129", "BT-146", "BT-131"))
    if quantity <= 0:
        raise FieldValidationError(f"{prefix}: BT-129 muss größer als null sein.", (index, "BT-129"))
    if net != _rounded(quantity * price):
        raise FieldValidationError(
            f"{prefix}: BT-131 stimmt nicht mit Menge × Netto-Einzelpreis überein.", (index, "BT-131"),
        )
    return Item(values["BT-126"], values["BT-153"], quantity, values["BT-130"],
                price, net, category, rate)


def reconcile(draft: Draft) -> Invoice:
    """Require confirmed evidence and reconcile the supported ordinary-invoice subset."""
    head = _confirmed(draft.header, HEADER)
    if head["BT-3"] != "380":
        raise FieldValidationError(
            "BT-3: Nur gewöhnliche Rechnungen (380) werden unterstützt.", (-1, "BT-3"),
        )
    if not 1 <= len(draft.lines) <= 500:
        raise InvoiceError("Zwischen 1 und 500 bestätigte Positionen sind erforderlich.")
    items = tuple(
        _item(_confirmed(values, LINE, index), index)
        for index, values in enumerate(draft.lines)
    )
    counts = Counter(item.number for item in items)
    duplicates = tuple((index, "BT-126") for index, item in enumerate(items) if counts[item.number] > 1)
    if duplicates:
        raise FieldValidationError("BT-126: Positionsnummern müssen eindeutig sein.", *duplicates)
    if any(item.tax_category == "S" for item in items) and not {"BT-31", "BT-32"} & head.keys():
        raise FieldValidationError(
            "Für Kategorie S BT-31 (USt-IdNr.) oder BT-32 (Steuernummer) bestätigen.",
            (-1, "BT-31"), (-1, "BT-32"),
        )
    if head.get("BT-81", "") not in {"", "30", "58"}:
        raise FieldValidationError(
            "BT-81: Im Pilot werden nur Überweisungen oder keine Angabe unterstützt.", (-1, "BT-81"),
        )
    if ("BT-81" in head) != ("BT-84" in head):
        missing = "BT-84" if "BT-81" in head else "BT-81"
        raise FieldValidationError(
            "BT-81 und BT-84 für Überweisung gemeinsam bestätigen.", (-1, missing),
        )
    groups: dict[tuple[str, Decimal], Decimal] = {}
    for item in items:
        key = item.tax_category, item.rate
        groups[key] = groups.get(key, Decimal(0)) + item.net
    taxes = tuple(
        Tax(category, rate, base, _rounded(base * rate / 100))
        for (category, rate), base in sorted(groups.items())
    )
    net = sum((item.net for item in items), Decimal(0))
    tax = sum((entry.amount for entry in taxes), Decimal(0))
    total = net + tax
    for key, expected in {
        "BT-106": net, "BT-109": net, "BT-110": tax, "BT-112": total, "BT-115": total
    }.items():
        if key in head and Decimal(head[key]) != expected:
            message = (
                "BT-106: Summe der Positionsnettos stimmt nicht. "
                "Nettosumme ohne Umsatzsteuer und Positionen mit dem PDF abgleichen."
                if key == "BT-106" else f"{key}: Belegsumme stimmt nicht; Sonderfälle nicht umdeuten."
            )
            raise FieldValidationError(message, (-1, key))
    if total > 0 and not {"BT-9", "BT-20"} & head.keys():
        raise FieldValidationError(
            "Bei offenem Zahlbetrag Fälligkeitsdatum (BT-9) oder Bedingungen (BT-20) bestätigen.",
            (-1, "BT-9"), (-1, "BT-20"),
        )
    return Invoice(head, items, taxes, net, tax, total)
