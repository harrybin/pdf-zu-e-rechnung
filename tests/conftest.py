"""Synthetic, shareable fixtures. Never reference workspace invoices here."""

from pathlib import Path
from copy import deepcopy
import json

import pytest
from reportlab.pdfgen import canvas

from e_rechnung.invoice import Draft, Origin, Status, Value
from e_rechnung.extract import Row, Word
from e_rechnung.mappings import parse_mapping


def confirmed(values: dict[str, str]) -> dict[str, Value]:
    """Make synthetic values explicitly confirmed."""
    return {key: Value(value, Origin("manual"), Status.CONFIRMED) for key, value in values.items()}


@pytest.fixture
def conflicting_rules():
    rows = (
        Row(1, (Word("Example Seller", (.05, .05, .30, .07)),)),
        Row(1, (Word("Number:", (.05, .12, .19, .14)),
                Word("PREFIX", (.20, .12, .28, .14)), Word("SYN-1", (.30, .12, .39, .14)))),
    )
    rule = {
        "version": 1,
        "selector": {"issuer": {"page": 1, "box": [.01, .01, .5, .1],
                                "text": "Example Seller"}, "anchors": []},
        "fields": {
            key: {"page": 1, "box": [.01, .1, .5, .15], "anchor": "Number", "parser": "text"}
            for key in ("BT-1", "BT-10")
        },
        "lines": [],
    }
    other = deepcopy(rule)
    for field in other["fields"].values():
        field.pop("anchor")
        field["box"] = [.29, .1, .5, .15]
    return rows, parse_mapping(json.dumps(rule).encode()), parse_mapping(json.dumps(other).encode())


@pytest.fixture
def draft() -> Draft:
    """A synthetic ordinary invoice with two hours-based positions."""
    return Draft(confirmed({
        "BT-1": "SYN-001", "BT-2": "2026-11-05", "BT-3": "380", "BT-5": "EUR",
        "BT-9": "2026-12-05", "BT-27": "Musterwerk GmbH", "BT-31": "DE123456789",
        "BT-35": "Teststrasse 1", "BT-37": "Berlin", "BT-38": "10115", "BT-40": "DE",
        "BT-44": "Beispielkunde GmbH", "BT-50": "Beispielweg 2", "BT-52": "Berlin",
        "BT-53": "10117", "BT-55": "DE", "BT-81": "58", "BT-84": "DE89370400440532013000",
        "BT-109": "120", "BT-110": "22.80", "BT-112": "142.80", "BT-115": "142.80",
    }), (
        confirmed({"BT-126": "1", "BT-129": "2", "BT-130": "HUR", "BT-131": "100",
                   "BT-146": "50", "BT-151": "S", "BT-152": "19", "BT-153": "Montage"}),
        confirmed({"BT-126": "2", "BT-129": "1", "BT-130": "HUR", "BT-131": "20",
                   "BT-146": "20", "BT-151": "S", "BT-152": "19", "BT-153": "Beratung"}),
    ))


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    """Make a miniature positioned invoice with fonts and two distinct lines."""
    from reportlab import __file__ as reportlab_file
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    pdfmetrics.registerFont(TTFont("FixtureVera", str(Path(reportlab_file).parent / "fonts" / "Vera.ttf")))
    path = tmp_path / "synthetic.pdf"
    pdf = canvas.Canvas(str(path), pagesize=(600, 800))
    pdf.setFont("FixtureVera", 10)
    for y, text in (
        (760, "Musterwerk GmbH"), (740, "Invoice"), (720, "Invoice Number: SYN-001"),
        (700, "Invoice Date: 2026-11-05"), (680, "Currency: EUR"),
        (660, "Due Date: 2026-12-05"), (510, "Net Total: 120.00"),
        (490, "Tax Total: 22.80"), (470, "Gross Total: 142.80"), (450, "Amount Due: 142.80"),
    ):
        pdf.drawString(40, y, text)
    for y, cells in (
        (600, ("Nr", "Beschreibung", "Menge", "Einheit", "Preis", "Netto", "Satz", "Kat")),
        (580, ("1", "Montage", "2", "HUR", "50", "100", "19", "S")),
        (560, ("2", "Beratung", "1", "HUR", "20", "20", "19", "S")),
    ):
        for x, text in zip((40, 85, 235, 290, 350, 405, 470, 523), cells, strict=True):
            pdf.drawString(x, y, text)
    pdf.save()
    return path
