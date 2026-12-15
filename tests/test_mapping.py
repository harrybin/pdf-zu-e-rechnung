"""Exercise deterministic extraction, conflicting evidence and durable layout rules."""

import json
import sqlite3
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from e_rechnung.batch import Document, chosen
from e_rechnung.extract import Row, Word, geometry, learn, map_region, proposals
from e_rechnung.invoice import Draft, InvoiceError, Origin, Status, Value
from e_rechnung.mappings import RuleStore, mapping_bytes, parse_mapping


def test_region_rule_is_previewed_persisted_and_reused_without_invoice_values(sample, tmp_path):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, ())
    row = next(row for row in rows if "Invoice Number:" in row.text)
    mapping = map_region(rows, draft, None, "BT-1", row.page, row.box)
    review = proposals(rows, imported=mapping)
    assert review.header["BT-1"].state == Status.SUGGESTED
    assert review.header["BT-1"].candidates[0].text == "SYN-001"
    assert b"SYN-001" not in mapping_bytes(mapping)
    draft.header["BT-1"] = chosen("SYN-001", review.header["BT-1"])
    store = RuleStore(tmp_path / "regions.sqlite")
    store.remember(learn(rows, review, draft, mapping))
    changed = tuple(replace(row, words=tuple(
        replace(word, text="SYN-999") if word.text == "SYN-001" else word
        for word in row.words
    )) for row in rows)
    reused = proposals(changed, [store.list()[0][1]])
    assert reused.header["BT-1"].candidates[0].text == "SYN-999"
    assert reused.header["BT-1"].state == Status.CONFIRMED


def test_value_only_region_stays_unconfirmed_and_preserves_existing_rules(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({"BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)}, ())
    number = next(row for row in rows if "Invoice Number:" in row.text)
    original = map_region(rows, draft, None, "BT-1", 1, number.box)
    date_row = next(row for row in rows if "Invoice Date:" in row.text)
    mapping = map_region(rows, draft, original, "BT-2", 1, date_row.words[-1].box)
    assert "BT-2" not in original["fields"]
    assert mapping["fields"]["BT-1"] == original["fields"]["BT-1"]
    assert "anchor" not in mapping["fields"]["BT-2"]
    review = proposals(rows, [mapping])
    assert review.header["BT-2"].state != Status.CONFIRMED
    assert any(c.text == "2026-11-05" for c in review.header["BT-2"].candidates)


def test_region_requires_confirmed_issuer_single_row_and_matching_parser(sample):
    rows = geometry(sample.read_bytes())
    row = next(row for row in rows if "Invoice Number:" in row.text)
    with pytest.raises(InvoiceError, match="Verkäufernamen"):
        map_region(rows, Draft({}, ()), None, "BT-1", 1, row.box)
    draft = Draft({"BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)}, ())
    for box in ((0, 0, 1, 1), (.9, .8, 1, .9)):
        with pytest.raises(InvoiceError, match="Genau eine Textzeile"):
            map_region(rows, draft, None, "BT-1", 1, box)
    with pytest.raises(InvoiceError, match="passenden Wert"):
        map_region(rows, draft, None, "BT-110", 1, row.box)
    duplicate = (*rows, next(row for row in rows if row.text == "Musterwerk GmbH"))
    with pytest.raises(InvoiceError, match="nicht eindeutig"):
        map_region(duplicate, draft, None, "BT-1", 1, row.box)


def test_region_on_table_cell_creates_a_column_rule_not_a_fixed_line_value(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({"BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)}, ())
    cell_row = next(row for row in rows if "Montage" in row.text)
    cell = next(word for word in cell_row.words if word.text == "Montage")
    mapping = map_region(rows, draft, None, "BT-153", 1, cell.box)
    assert mapping["lines"][0]["columns"]["BT-153"]["anchor"] == "Beschreibung"
    assert b"Montage" not in mapping_bytes(mapping)
    assert b"Beratung" not in mapping_bytes(mapping)
    review = proposals(rows, imported=mapping)
    assert [line["BT-153"].candidates[0].text for line in review.lines] == ["Montage", "Beratung"]
    assert all(line["BT-153"].state == Status.SUGGESTED for line in review.lines)


@pytest.mark.parametrize("problem", [
    "duplicate", "version", "unknown", "path", "constant", "regex", "box", "oversize", "nan",
])
def test_mapping_rejects_unsupported_input(problem):
    source = {
        "version": 1,
        "selector": {
            "issuer": {"page": 1, "box": [0, 0, 1, .2], "text": "Test GmbH"},
            "anchors": [{"page": 1, "box": [0, .2, 1, .4], "text": "Invoice Number"}],
        },
        "fields": {"BT-1": {"page": 1, "box": [0, .2, 1, .4], "parser": "text",
                            "anchor": "Invoice Number"}},
        "lines": [],
    }
    if problem == "duplicate":
        data = b'{"version":1,' + json.dumps(source).encode()[1:]
    elif problem == "oversize":
        data = b" " * (256 * 1024 + 1)
    else:
        rule = source["fields"]["BT-1"]
        if problem == "version":
            source["version"] = 2
        elif problem == "unknown":
            source["fields"]["BT-999"] = rule
        elif problem == "path":
            rule["anchor"] = r"C:\private\invoice.pdf"
        elif problem == "constant":
            rule["value"] = "fixed result"
        elif problem == "regex":
            rule["anchor"] = r".*invoice"
        elif problem == "box":
            rule["box"] = [0, .8, 1, .4]
        else:
            rule["box"][0] = float("nan")
        data = json.dumps(source).encode()
    with pytest.raises(InvoiceError, match="Mapping"):
        parse_mapping(data)


def test_pdf_geometry_learns_from_a_confirmed_value_without_storing_it(sample, tmp_path):
    rows = geometry(sample.read_bytes())
    review = proposals(rows)
    field = review.header["BT-1"]
    assert field.state == Status.SUGGESTED and field.candidates[0].source.page == 1
    assert len(review.lines) == 2 and review.lines[1]["BT-153"].candidates[0].text == "Beratung"
    values = {
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
        "BT-1": chosen("SYN-001", field),
    }
    mapping = learn(rows, review, Draft(values, ()), None)
    assert b"SYN-001" not in mapping_bytes(mapping) and mapping["fields"]["BT-1"]["box"][2] < 1
    db = tmp_path / "rules.sqlite"
    key = RuleStore(db).remember(mapping)
    loaded = RuleStore(db).list()
    assert loaded == [(key, mapping)]
    next_rows = tuple(replace(row, words=tuple(
        replace(word, text="SYN-002") if word.text == "SYN-001" else word for word in row.words
    )) for row in rows)
    second = proposals(next_rows, [loaded[0][1]])
    assert second.header["BT-1"].state == Status.CONFIRMED
    assert second.header["BT-1"].candidates[0].text == "SYN-002"
    document = Document(sample)
    document.apply_review(second)
    assert document.draft.header["BT-1"].text == "SYN-002"
    drift = tuple(row for row in next_rows if row.text != "Musterwerk GmbH")
    assert proposals(drift, [mapping]).header["BT-1"].state == Status.SUGGESTED
    RuleStore(db).remove(key)
    assert RuleStore(db).list() == []


def test_rule_versions_compare_restore_and_obey_retention(tmp_path):
    store = RuleStore(tmp_path / "versions.sqlite")
    original = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
    first_key = store.remember(original)
    edited = deepcopy(original)
    edited["selector"]["anchors"][0]["text"] = "Invoice Date"
    second_key = store.remember(edited, replace=first_key)

    history = store.versions(second_key)
    assert [version.revision for version in history] == [1, 2]
    assert [version.mapping for version in history] == [original, edited]

    restored_key = store.restore(second_key, 1)
    assert store.list() == [(restored_key, original)]
    assert [version.revision for version in store.versions(restored_key)] == [1, 2, 3]
    with pytest.raises(InvoiceError, match="zwischen 3 und 20"):
        store.set_retention(2)

    for label in ("Invoice Due Date", "Currency Code", "Gross Total Amount"):
        changed = deepcopy(original)
        changed["selector"]["anchors"][0]["text"] = label
        current_key = store.list()[0][0]
        restored_key = store.remember(changed, replace=current_key)
    store.set_retention(3)
    assert [version.revision for version in store.versions(restored_key)] == [4, 5, 6]
    assert store.retention() == 3


def test_legacy_rule_database_migrates_to_history(tmp_path):
    path = tmp_path / "legacy.sqlite"
    mapping = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
    body = mapping_bytes(mapping)
    from hashlib import sha256

    key = sha256(body).hexdigest()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE mappings (id TEXT PRIMARY KEY, version INTEGER NOT NULL, body BLOB NOT NULL)"
        )
        connection.execute("INSERT INTO mappings VALUES (?, 1, ?)", (key, body))

    store = RuleStore(path)
    assert store.list() == [(key, mapping)]
    versions = store.versions(key)
    assert len(versions) == 1
    assert versions[0].revision == 1 and versions[0].mapping == mapping


def test_remembering_a_historical_mapping_starts_a_distinct_rule_family(tmp_path):
    store = RuleStore(tmp_path / "reused-content.sqlite")
    original = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
    old_key = store.remember(original)
    edited = deepcopy(original)
    edited["selector"]["anchors"][0]["text"] = "Invoice Date"
    current_key = store.remember(edited, replace=old_key)

    assert store.remember(original) == old_key
    active = dict(store.list())
    assert active == {old_key: original, current_key: edited}
    assert [version.revision for version in store.versions(old_key)] == [1]
    assert [version.revision for version in store.versions(current_key)] == [1, 2]


def test_ambiguous_values_and_unsupported_types_stay_unconfirmed():
    rows = (
        Row(1, (Word("Invoice Date: 01/02/2026", (.1, .1, .4, .12)),)),
        Row(1, (Word("Gross Total: 1.234", (.1, .2, .4, .22)),)),
    )
    head = proposals(rows).header
    assert {c.text for c in head["BT-2"].candidates} == {"2026-01-02", "2026-02-01"}
    assert {c.text for c in head["BT-112"].candidates} == {"1.234", "1234"}
    assert head["BT-112"].state == Status.AMBIGUOUS
    for title in ("Credit Note", "Stornorechnung Nr. 7", "Rechnungskorrektur", "Schlussrechnung",
                  "Proforma-Rechnung", "Abschlagsrechnung 3"):
        with pytest.raises(InvoiceError, match="nicht unterstützt"):
            proposals((*rows, Row(2, (Word(title, (.1, .1, .3, .12)),))))
    assert proposals((*rows, Row(1, (Word("1 Stornogebühr 1 Stk 50,00", (.1, .3, .6, .32)),))))


def test_import_is_only_a_preview(sample):
    rows = geometry(sample.read_bytes())
    review = proposals(rows)
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
        "BT-1": chosen("SYN-001", review.header["BT-1"]),
    }, ())
    mapping = learn(rows, review, draft, None)
    preview = proposals(rows, imported=mapping)
    assert preview.header["BT-1"].state == Status.SUGGESTED
    assert preview.header["BT-1"].candidates[0].source.kind == "imported"
    assert learn(rows, preview, draft, mapping) == mapping
    leaking = json.loads(mapping_bytes(mapping))
    leaking["selector"]["anchors"][0]["text"] = "SYN-001"
    leaked = parse_mapping(json.dumps(leaking).encode())
    with pytest.raises(InvoiceError, match="Rechnungswerte"):
        learn(rows, proposals(rows, imported=leaked), draft, leaked)


def test_table_rules_are_confirmed_then_refuse_column_drift(sample, draft):
    rows = geometry(sample.read_bytes())
    mapping = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
    preview = proposals(rows, imported=mapping)
    assert preview.lines[0]["BT-146"].state == Status.SUGGESTED
    assert learn(rows, preview, draft, mapping) == mapping
    learned = proposals(rows, [mapping])
    assert learned.lines[0]["BT-146"].state == Status.CONFIRMED
    assert learned.lines[1]["BT-153"].candidates[0].text == "Beratung"
    moved = tuple(replace(row, words=tuple(
        replace(word, text="Satz" if word.text == "Preis" else "Preis")
        if word.text in {"Satz", "Preis"} else word for word in row.words
    )) for row in rows)
    drift = proposals(moved, [mapping])
    assert any("Tabelle passt nicht" in note for note in drift.notes)
    assert drift.lines[0]["BT-146"].state != Status.CONFIRMED


def test_second_page_rows_remain_visible(sample):
    rows = geometry(sample.read_bytes())
    segment = tuple(row for row in rows if row.text.startswith(("Nr Beschreibung", "2 Beratung")))
    both = (*rows, *(replace(row, page=2) for row in segment))
    view = proposals(both)
    assert len(view.lines) == 3
    assert view.lines[-1]["BT-153"].candidates[0].source.page == 2
    orphan = tuple(replace(row, page=2) for row in segment if not row.text.startswith("Nr "))
    assert any("ohne Tabellenkopf" in note for note in proposals((*rows, *orphan)).notes)
