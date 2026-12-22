"""Exercise deterministic extraction, conflicting evidence and durable layout rules."""

import json
import sqlite3
import zipfile
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from reportlab.pdfgen import canvas

from e_rechnung.batch import Document, chosen, inspect_batch
from e_rechnung.extract import (
    LABEL_EVIDENCE, Candidate, FieldReview, Review, Row, Word, _preferred, _preferred_view,
    apply_line_defaults, geometry, improves_rule, learn, learn_defaults, learn_selected, map_region,
    proposals, rule_gaps,
)
from e_rechnung.invoice import LINE, Draft, InvoiceError, Origin, Status, Value
from e_rechnung.mappings import (
    MAX_MAPPING_BYTES, RuleStore, import_bundle, mapping_bundle, mapping_bytes, parse_mapping,
)


def test_exchange_bundle_roundtrip_stages_rules_without_trusting_them(tmp_path):
    mapping = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
    path = tmp_path / "synthetic.zip"
    path.write_bytes(mapping_bundle(mapping, [mapping, mapping]))
    preview, rules = import_bundle(path)
    assert preview == mapping and rules == [mapping]
    store = RuleStore(tmp_path / "rules.sqlite")
    store.stage([preview, *rules])
    assert store.list() == []
    [(key, pending)] = store.pending()
    assert pending == mapping
    store.remove_pending(key)
    assert store.pending() == []


def test_rule_preference_is_field_scoped_persistent_and_reproduces_choice(conflicting_rules, tmp_path):
    rows, first, second = conflicting_rules
    store = RuleStore(tmp_path / "rules.sqlite")
    first_id, second_id = store.remember(first), store.remember(second)
    assert proposals(rows, [first, second]).header["BT-1"].state == Status.AMBIGUOUS
    store.prefer("BT-1", first_id, {second_id})
    preferences = RuleStore(store.path).preferences()
    review = proposals(rows, [first, second], preferences=preferences)
    assert review.header["BT-1"].state == Status.CONFIRMED
    assert review.header["BT-1"].candidates[0].text == "PREFIX SYN-1"
    assert review.header["BT-10"].state == Status.AMBIGUOUS
    assert b"SYN-1" not in store.path.read_bytes()
    store.prefer("BT-1", second_id, {first_id})
    assert proposals(rows, [first, second], preferences=store.preferences()).header[
        "BT-1"
    ].candidates[0].text == "SYN-1"


def test_preference_does_not_hide_new_rule_or_internal_ambiguity(conflicting_rules, tmp_path):
    rows, first, second = conflicting_rules
    store = RuleStore(tmp_path / "rules.sqlite")
    first_id, second_id = store.remember(first), store.remember(second)
    store.prefer("BT-1", first_id, {second_id})
    third = deepcopy(second)
    third["fields"]["BT-1"]["box"] = [.19, .1, .29, .15]
    review = proposals(rows, [first, second, third], preferences=store.preferences())
    assert review.header["BT-1"].state == Status.AMBIGUOUS
    assert {candidate.text for candidate in review.header["BT-1"].candidates} == {
        "PREFIX SYN-1", "PREFIX"
    }
    duplicated = (*rows, replace(rows[1], words=tuple(
        replace(word, text=word.text.replace("SYN-1", "SYN-2"),
                box=(word.box[0], .16, word.box[2], .18)) for word in rows[1].words
    )))
    broad = deepcopy(first)
    broad["fields"]["BT-1"]["box"] = [.01, .1, .5, .19]
    broad_id = store.remember(broad)
    store.prefer("BT-1", broad_id, {second_id})
    assert proposals(duplicated, [broad, second], preferences=store.preferences()).header[
        "BT-1"
    ].state == Status.AMBIGUOUS


def test_agreeing_rules_and_preferences_resolve_identical_values(conflicting_rules, tmp_path):
    rows, first, second = conflicting_rules
    repeated = (*rows, replace(rows[1], words=tuple(
        replace(word, box=(word.box[0], .16, word.box[2], .18)) for word in rows[1].words
    )))
    broad = deepcopy(first)
    broad["fields"]["BT-1"]["box"] = [.01, .1, .5, .19]
    field = proposals(repeated, [broad]).header["BT-1"]
    assert field.state == Status.SUGGESTED and len(field.candidates) == 1
    store = RuleStore(tmp_path / "rules.sqlite")
    broad_id, second_id = store.remember(broad), store.remember(second)
    store.prefer("BT-1", broad_id, {second_id})
    field = proposals(repeated, [broad, second], preferences=store.preferences()).header["BT-1"]
    assert field.state == Status.SUGGESTED
    assert [candidate.text for candidate in field.candidates] == ["PREFIX SYN-1"]


def test_label_evidence_is_only_overruled_by_an_explicit_choice(conflicting_rules, tmp_path):
    rows, first, _second = conflicting_rules
    label = Candidate("OTHER", Origin("label", 1, (.0, .3, .1, .32)), 2, "Literal")
    rule = Candidate("PREFIX SYN-1", Origin("learned", 1, rows[1].box), 5, "Regel",
                     rule_ids=("a" * 64,))
    ai = replace(label, text="AI", source=Origin("ai"))
    field = FieldReview(Status.AMBIGUOUS, (rule, label))
    assert _preferred(field, set()).state == Status.AMBIGUOUS
    resolved = _preferred(field, {("a" * 64, LABEL_EVIDENCE)})
    assert [candidate.text for candidate in resolved.candidates] == ["PREFIX SYN-1"]
    kept = _preferred(FieldReview(Status.AMBIGUOUS, (rule, label, ai)), {("a" * 64, LABEL_EVIDENCE)})
    assert {candidate.text for candidate in kept.candidates} == {"PREFIX SYN-1", "AI"}


def test_explicit_line_choice_selects_one_table_over_a_disagreeing_table():
    def view(rule: str, *values: str) -> list[dict[str, FieldReview]]:
        return [{key: FieldReview(Status.CONFIRMED, (Candidate(
            text, Origin("learned", 1, (.1, .1 * n, .2, .1 * n + .05)), 5, "Regel", rule_ids=(rule,),
        ),)) if key == "BT-153" else FieldReview(Status.MISSING) for key in LINE}
            for n, text in enumerate(values, 1)]

    winner, twin, loser = "a" * 64, "b" * 64, "c" * 64
    views = [view(winner, "A", "B", "C"), view(loser, "X", "Y"), view(twin, "A", "B", "C")]
    assert _preferred_view(views, [], {}) is None
    assert _preferred_view(views, [], {"BT-153": {(loser, winner)}}) is None
    lines = _preferred_view(views, [], {"BT-153": {(winner, loser)}})
    assert [line["BT-153"].candidates[0].text for line in lines] == ["A", "B", "C"]
    lines = _preferred_view(views, [], {"BT-153": {(winner, loser), (twin, loser)}})
    assert set(lines[0]["BT-153"].candidates[0].rule_ids) == {winner, twin}


def test_rule_revision_keeps_its_explicit_priority(conflicting_rules, tmp_path):
    _rows, first, second = conflicting_rules
    store = RuleStore(tmp_path / "rules.sqlite")
    first_id, second_id = store.remember(first), store.remember(second)
    store.prefer("BT-1", first_id, {second_id})
    revised = deepcopy(first)
    revised["fields"]["BT-1"]["box"] = [.01, .1, .5, .16]
    revised_id = store.remember(revised, replace=first_id)
    assert store.preferences() == {"BT-1": {(revised_id, second_id)}}
    store.remove(second_id)
    assert store.preferences() == {}


def test_imported_preference_remains_untrusted(conflicting_rules, tmp_path):
    rows, first, imported = conflicting_rules
    store = RuleStore(tmp_path / "rules.sqlite")
    first_id = store.remember(first)
    store.stage([imported])
    imported_id = store.pending()[0][0]
    store.prefer("BT-1", imported_id, {first_id})
    field = proposals(rows, [first], imported, store.preferences()).header["BT-1"]
    assert field.state == Status.SUGGESTED
    assert field.candidates[0].source.kind == "imported"


def test_priorities_do_not_infer_uncompared_rule_order(conflicting_rules, tmp_path):
    rows, first, second = conflicting_rules
    store = RuleStore(tmp_path / "rules.sqlite")
    first_id, second_id = store.remember(first), store.remember(second)
    third = deepcopy(second)
    third["fields"]["BT-1"]["box"] = [.19, .1, .29, .15]
    third_id = store.remember(third)
    store.prefer("BT-1", first_id, {second_id})
    store.prefer("BT-1", third_id, {first_id})
    field = proposals(rows, [first, second, third], preferences=store.preferences()).header["BT-1"]
    assert field.state == Status.AMBIGUOUS
    assert {candidate.text for candidate in field.candidates} == {"PREFIX", "SYN-1"}


def test_batch_reload_reproduces_saved_priority_as_confirmed_value(
    sample, conflicting_rules, tmp_path, monkeypatch
):
    rows, first, second = conflicting_rules
    store = RuleStore(tmp_path / "rules.sqlite")
    first_id, second_id = store.remember(first), store.remember(second)
    store.prefer("BT-1", first_id, {second_id})
    monkeypatch.setattr("e_rechnung.batch.geometry", lambda _data: rows)
    doc = Document(sample)
    inspect_batch(
        [doc], [first, second], Event(), lambda *_args: None,
        preferences=RuleStore(store.path).preferences(),
    )
    assert doc.review.header["BT-1"].state == Status.CONFIRMED
    assert doc.review.header["BT-10"].state == Status.AMBIGUOUS
    assert doc.draft.header["BT-1"].text == "PREFIX SYN-1"
    assert "BT-10" not in doc.draft.header


@pytest.mark.parametrize("name,content", [
    ("../escape.json", b"{}"),
    ("rules/" + "0" * 64 + ".json", Path("examples/synthetic.mapping.json").read_bytes()),
    ("mapping.json", b" " * (MAX_MAPPING_BYTES + 1)),
], ids=["path-traversal", "bad-digest", "oversize"])
def test_exchange_bundle_rejects_unsafe_entries(tmp_path, name, content):
    path = tmp_path / "synthetic.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name, content)
    with pytest.raises(InvoiceError):
        import_bundle(path)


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


def test_manually_confirmed_pdf_value_can_become_a_value_free_rule(sample):
    extracted = geometry(sample.read_bytes())
    rows = tuple(
        replace(row, words=(
            replace(row.words[0], text="Invoice"),
            replace(row.words[-1], text="#SYN-001"),
        )) if "Invoice Number:" in row.text else row
        for row in extracted
    )
    number_row = next(row for row in rows if row.words[-1].text == "#SYN-001")
    draft = Draft({
        "BT-1": Value("#SYN-001", Origin("manual"), Status.CONFIRMED),
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, ())

    rule = learn_selected(rows, proposals(rows), draft, None, [(-1, "BT-1")])

    assert set(rule["fields"]) == {"BT-1"}
    assert b"#SYN-001" not in mapping_bytes(rule)
    changed = tuple(replace(row, words=tuple(
        replace(word, text="#SYN-999") if word.text == "#SYN-001" else word
        for word in row.words
    )) for row in rows)
    assert proposals(changed, [rule]).header["BT-1"].candidates[0].text == "#SYN-999"
    with pytest.raises(InvoiceError, match="eindeutig im PDF-Text"):
        learn_selected((*rows, number_row), proposals((*rows, number_row)), draft, None,
                       [(-1, "BT-1")])


def test_manual_value_that_does_not_match_detected_rule_fails_without_recursion(
    conflicting_rules, monkeypatch,
):
    rows, mismatched_rule, _ = conflicting_rules
    draft = Draft({
        "BT-1": Value("SYN-1", Origin("manual"), Status.CONFIRMED),
        "BT-27": Value("Example Seller", Origin("manual"), Status.CONFIRMED),
    }, ())
    calls = []

    def detect(*_args):
        calls.append(1)
        if len(calls) > 1:
            pytest.fail("A failed rule must not be detected repeatedly")
        return mismatched_rule

    monkeypatch.setattr("e_rechnung.extract.map_region", detect)
    with pytest.raises(InvoiceError, match="nicht eindeutig zugeordnet"):
        learn_selected(rows, proposals(rows), draft, None, [(-1, "BT-1")])
    assert len(calls) == 1


def test_learned_amount_table_replays_changed_rows_without_ai(tmp_path):
    def row(y, *cells, page=1):
        return Row(page, tuple(Word(text, (x, y, x + .08, y + .01)) for x, text in cells))

    def invoice(number, amount):
        return (
            row(.05, (.05, "Test Seller")),
            row(.09, (.05, f"Invoice #{number}")),
            row(.2, (.05, "DETAILS"), (.5, "QTY"), (.65, "RATE"), (.8, "AMOUNT")),
            row(.24, (.05, "Milestone"), (.8, amount)),
            row(.26, (.05, "with continuation 2026")),
            row(.3, (.05, "Non-billable"), (.5, "2,5"), (.8, "0,00")),
            row(.34, (.05, "Services"), (.5, "2"), (.65, "40,00"), (.8, "80,00")),
            row(.4, (.05, "NOTES"), (.8, "999,00")),
            row(.2, (.05, "Attached receipt"), (.8, "125,00"), page=2),
        )

    rows = invoice("SYN-001", "120,00")
    mapping = parse_mapping(json.dumps({
        "version": 1,
        "selector": {"issuer": {"page": 1, "box": [0, .04, .4, .07], "text": "Test Seller"},
                     "anchors": [{"page": 1, "box": [0, .19, .4, .22], "text": "DETAILS"}]},
        "fields": {
            "BT-1": {"page": 1, "box": [0, .08, .5, .11], "anchor": "Invoice #", "parser": "text"},
            "BT-27": {"page": 1, "box": [0, .04, .4, .07], "parser": "text"},
        },
        "lines": [{
            "page_start": 1, "page_end": 1, "box": [0, .18, 1, 1], "header": "DETAILS",
            "amount_rows": {"stop": ["NOTES", "Page"], "quantity_unit": "HUR"},
            "columns": {
                "BT-153": {"x": [0, .49], "anchor": "DETAILS", "parser": "text"},
                "BT-129": {"x": [.49, .63], "anchor": "QTY", "parser": "decimal-comma"},
                "BT-146": {"x": [.63, .78], "anchor": "RATE", "parser": "decimal-comma"},
                "BT-131": {"x": [.78, 1], "anchor": "AMOUNT", "parser": "decimal-comma"},
            },
        }],
        "defaults": {"BT-55": "DE", "BT-152": "19"},
    }).encode())

    def values(fields):
        return {key: chosen(field.candidates[0].text, field)
                for key, field in fields.items() if field.candidates}

    preview = proposals(rows, imported=mapping)
    draft = Draft(values(preview.header), tuple(values(line) for line in preview.lines))
    confirmed = learn(rows, preview, draft, mapping, confirmed_only=True)
    store = RuleStore(tmp_path / "amounts.sqlite")
    store.remember(confirmed)
    saved = [rule for _, rule in store.list()]
    assert b"SYN-001" not in mapping_bytes(saved[0])

    changed = invoice("SYN-002", "240,00")
    replay = proposals(changed, saved)
    assert replay.header["BT-1"].candidates[0].text == "SYN-002"
    assert replay.header["BT-55"].state == Status.SUGGESTED
    expected = [
        ("1", "1", "C62", "240", "240", "S", "19", "Milestone with continuation 2026"),
        ("2", "2.5", "HUR", "0", "0", "S", "19", "Non-billable"),
        ("3", "2", "HUR", "80", "40", "S", "19", "Services"),
    ]
    assert [
        tuple(line[key].candidates[0].text for key in
              ("BT-126", "BT-129", "BT-130", "BT-131", "BT-146", "BT-151", "BT-152", "BT-153"))
        for line in replay.lines
    ] == expected
    assert not proposals(tuple(row for row in changed if "NOTES" not in row.text), saved).lines
    before = deepcopy(confirmed)
    before.pop("defaults")
    assert improves_rule(before, confirmed, (rows, changed))
    assert not improves_rule(confirmed, before, (rows, changed))
    broken = deepcopy(confirmed)
    broken["lines"][0]["amount_rows"]["stop"] = ["Page"]
    assert not improves_rule(before, broken, (rows, changed))


def test_variable_address_block_and_total_page_are_mapped_by_one_rule(tmp_path):
    def row(y, *cells, page=1):
        return Row(page, tuple(Word(text, (x, y, x + .08, y + .01)) for x, text in cells))

    def invoice(address, total_page):
        return (
            row(.05, (.05, "Test Seller")),
            row(.1, (.05, "BILL TO"), (.2, "Buyer AG")),
            *(row(.12 + .02 * index, (.2, text)) for index, text in enumerate(address)),
            row(.3, (.05, "SUBJECT"), (.2, "October")),
            row(.2, (.6, "Total Invoiced"), (.8, "119,00"), page=total_page),
        )

    mapping = parse_mapping(json.dumps({
        "version": 1,
        "selector": {"issuer": {"page": 1, "box": [0, .04, .4, .07], "text": "Test Seller"},
                     "anchors": [{"page": 1, "box": [0, .09, .15, .12], "text": "BILL TO"}]},
        "fields": {
            "BT-27": {"page": 1, "box": [0, .04, .4, .07], "parser": "text"},
            "BT-50": {"page": 1, "box": [.15, .115, .6, .29], "parser": "text",
                      "select": "before-postcode"},
            "BT-53": {"page": 1, "box": [.15, .115, .6, .29], "parser": "postcode-de",
                      "select": "first"},
            "BT-52": {"page": 1, "box": [.15, .115, .6, .29], "parser": "city-de", "select": "first"},
            "BT-112": {"page": 1, "page_end": 2, "box": [.55, 0, 1, 1], "anchor": "Total Invoiced",
                       "parser": "decimal-comma"},
        },
        "lines": [],
    }).encode())
    short = invoice(["Main St. 1", "12345 Berlin"], 1)
    long = invoice(["Attn. Purchasing", "Dock 7", "54321 Hamburg", "Delivery", "99999 Elsewhere"], 2)

    def found(rows, rules=(), imported=None):
        review = proposals(rows, rules, imported)
        return {key: [c.text for c in review.header[key].candidates]
                for key in ("BT-50", "BT-52", "BT-53", "BT-112")}

    assert found(short, imported=mapping) == {
        "BT-50": ["Main St. 1"], "BT-52": ["Berlin"], "BT-53": ["12345"], "BT-112": ["119"]}
    assert found(long, imported=mapping) == {
        "BT-50": ["Dock 7"], "BT-52": ["Hamburg"], "BT-53": ["54321"], "BT-112": ["119"]}
    assert found(invoice(["12345 Berlin"], 3), imported=mapping) == {
        "BT-50": [], "BT-52": ["Berlin"], "BT-53": ["12345"], "BT-112": []}

    preview = proposals(short, imported=mapping)
    draft = Draft({key: chosen(field.candidates[0].text, field)
                   for key, field in preview.header.items() if len(field.candidates) == 1}, ())
    store = RuleStore(tmp_path / "address.sqlite")
    store.remember(learn(short, preview, draft, mapping, confirmed_only=True))
    [(_, saved)] = store.list()
    assert saved["fields"]["BT-50"]["select"] == "before-postcode"
    assert found(long, [saved])["BT-50"] == ["Dock 7"]
    assert proposals(long, [saved]).header["BT-112"].state == Status.CONFIRMED
    assert rule_gaps(long, mapping) < rule_gaps(long, {**mapping, "fields": {}})
    assert rule_gaps((row(.05, (.05, "Other Seller")),), mapping) is None
    with pytest.raises(InvoiceError):
        parse_mapping(json.dumps({**mapping, "fields": {"BT-112": {
            **mapping["fields"]["BT-112"], "page": 2, "page_end": 1}}}).encode())


def test_learned_omissions_are_scoped_and_never_hide_a_value(sample, tmp_path):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, ())
    review = proposals(rows)
    rule = learn_selected(rows, review, draft, None, [(-1, "BT-10")], {"BT-10"})
    assert rule["omitted"] == ["BT-10"]
    assert not rule["fields"] and not rule["lines"]
    store = RuleStore(tmp_path / "omission-rules.sqlite")
    store.remember(rule)
    learned = [mapping for _, mapping in store.list()]
    doc = Document(sample, rows=rows)
    doc.apply_review(proposals(rows, learned))
    doc.apply_omission_rules(learned)
    assert doc.ignored == doc.learned_ignored == {"BT-10"}

    reference = Row(1, (
        Word("Buyer", (.1, .32, .16, .33)),
        Word("reference:", (.17, .32, .25, .33)),
        Word("SYN-REF", (.26, .32, .35, .33)),
    ))
    changed = (*rows, reference)
    doc.update_review(proposals(changed, learned))
    assert not doc.ignored and not doc.learned_ignored
    assert doc.review.header["BT-10"].candidates
    doc.rows = changed
    doc.apply_omission_rules(learned)
    assert not doc.ignored

    unmatched = tuple(replace(row, words=tuple(
        replace(word, text="Different") if word.text == "Musterwerk" else word
        for word in row.words
    )) for row in rows)
    other = Document(sample, rows=unmatched)
    other.apply_review(proposals(unmatched, learned))
    other.apply_omission_rules(learned)
    assert not other.ignored
    imported = Document(sample, rows=rows)
    imported.apply_review(proposals(rows, imported=rule))
    assert not imported.ignored
    assert b"SYN-001" not in mapping_bytes(rule)
    original_reference = next(row for row in changed if "Buyer reference:" in row.text)
    mapped = map_region(changed, draft, rule, "BT-10", 1, original_reference.box)
    assert "BT-10" in mapped["fields"] and "omitted" not in mapped
    assert rule["omitted"] == ["BT-10"]


def test_omission_schema_rejects_required_or_mapped_fields(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({"BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)}, ())
    rule = learn_selected(rows, proposals(rows), draft, None, [(-1, "BT-10")], {"BT-10"})
    for invalid in ("BT-1", "BT-999"):
        with pytest.raises(InvoiceError, match="optionale"):
            parse_mapping(mapping_bytes({**rule, "omitted": [invalid]}))
    due = next(row for row in rows if "Due Date:" in row.text)
    with_value = map_region(rows, draft, rule, "BT-9", 1, due.box)
    with pytest.raises(InvoiceError, match="optionale"):
        parse_mapping(mapping_bytes({**with_value, "omitted": ["BT-9"]}))
    with pytest.raises(InvoiceError, match="optionale"):
        learn_selected(rows, proposals(rows), draft, None, [(-1, "BT-1")], {"BT-1"})


def test_issuer_scoped_tax_default_is_saved_and_proposed_without_confirmation(sample, tmp_path):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, tuple({"BT-152": Value("19", Origin("manual"), Status.CONFIRMED)} for _ in range(2)))
    rule = learn_defaults(rows, draft, [(0, "BT-152"), (1, "BT-152")])
    assert rule["defaults"] == {"BT-152": "19"}
    assert not rule["selector"]["anchors"]
    store = RuleStore(tmp_path / "defaults.sqlite")
    store.remember(rule)

    missing_rates = tuple(replace(row, words=tuple(
        word for word in row.words if word.text != "19"
    )) for row in rows)
    review = proposals(missing_rates, [store.list()[0][1]])
    assert len(review.lines) == 2
    for line in review.lines:
        rate = line["BT-152"]
        assert rate.state == Status.SUGGESTED
        assert rate.candidates[0].text == "19"
        assert rate.candidates[0].source.kind == "default"
    evidence = proposals(rows, [rule])
    assert all(line["BT-152"].candidates[0].source.kind != "default"
               for line in evidence.lines)

    conflict = deepcopy(rule)
    conflict["defaults"]["BT-152"] = "7"
    conflict = parse_mapping(mapping_bytes(conflict))
    conflicting = proposals(missing_rates, [rule, conflict])
    for line in conflicting.lines:
        assert line["BT-152"].state == Status.AMBIGUOUS
        assert {candidate.text for candidate in line["BT-152"].candidates} == {"7", "19"}
    preferred = proposals(missing_rates, [rule, conflict], preferences={
        "BT-152": {(store.remember(rule), store.remember(conflict))},
    })
    assert all(line["BT-152"].state == Status.SUGGESTED
               and line["BT-152"].candidates[0].text == "19" for line in preferred.lines)

    other_issuer = tuple(replace(row, words=tuple(
        replace(word, text="Anderswerk GmbH") if word.text == "Musterwerk" else word
        for word in row.words
    )) for row in missing_rates)
    unmatched = proposals(other_issuer, [rule])
    assert all(line["BT-152"].state == Status.MISSING for line in unmatched.lines)
    assert b"19" in mapping_bytes(rule)


def test_defaults_on_later_positions_preserve_evidence_and_conflicts(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, ({"BT-152": Value("19", Origin("manual"), Status.CONFIRMED)},))
    rule = learn_defaults(rows, draft, [(0, "BT-152")])
    explicit = Candidate("7", Origin("ai"), 0, "KI-Vorschlag")
    review = Review({}, ({}, {"BT-152": FieldReview(Status.SUGGESTED, (explicit,))}), ())

    updated = apply_line_defaults(review, rows, [rule])
    assert updated.lines[0]["BT-152"].candidates[0].text == "19"
    assert updated.lines[1]["BT-152"].candidates == (explicit,)
    assert not review.lines[0]

    other = deepcopy(rule)
    other["defaults"]["BT-152"] = "7"
    conflict = apply_line_defaults(review, rows, [rule, other])
    assert conflict.lines[0]["BT-152"].state == Status.AMBIGUOUS
    assert {item.text for item in conflict.lines[0]["BT-152"].candidates} == {"7", "19"}
    assert conflict.lines[1]["BT-152"].candidates == (explicit,)
    assert apply_line_defaults(updated, rows, [other]).lines[0]["BT-152"] == conflict.lines[0]["BT-152"]
    assert "BT-152" not in apply_line_defaults(review, (), [rule]).lines[0]


def test_default_rules_reject_other_fields_and_invalid_tax_values(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, (
        {"BT-146": Value("19", Origin("manual"), Status.CONFIRMED),
         "BT-152": Value("101", Origin("manual"), Status.CONFIRMED)},
    ))
    with pytest.raises(InvoiceError, match="Standardwert"):
        learn_defaults(rows, draft, [(0, "BT-146")])
    with pytest.raises(InvoiceError, match="Steuersatz-Standardwert"):
        learn_defaults(rows, draft, [(0, "BT-152")])


def test_remember_imported_mapping_only_includes_confirmed_fields(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, ())
    number = next(row for row in rows if "Invoice Number:" in row.text)
    date_row = next(row for row in rows if "Invoice Date:" in row.text)
    mapping = map_region(rows, draft, None, "BT-1", 1, number.box)
    mapping = map_region(rows, draft, mapping, "BT-2", 1, date_row.box)
    review = proposals(rows, imported=mapping)
    draft.header["BT-1"] = chosen("SYN-001", review.header["BT-1"])
    with pytest.raises(InvoiceError, match="Import erst nach"):
        learn(rows, review, draft, mapping)
    result = learn(rows, review, draft, mapping, confirmed_only=True)
    assert set(result["fields"]) == {"BT-1"}
    assert b"SYN-001" not in mapping_bytes(result)

    draft.header.pop("BT-1")
    with pytest.raises(InvoiceError, match="Keine bestätigten"):
        learn(rows, review, draft, mapping, confirmed_only=True)


def test_selected_corrected_field_does_not_depend_on_other_imported_fields(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
        "BT-1": Value("SYN-001", Origin("manual"), Status.CONFIRMED),
    }, ())
    number = next(row for row in rows if "Invoice Number:" in row.text)
    date_row = next(row for row in rows if "Invoice Date:" in row.text)
    mapping = map_region(rows, draft, None, "BT-1", 1, number.box)
    mapping = map_region(rows, draft, mapping, "BT-2", 1, date_row.box)
    mapping["fields"]["BT-1"] = {
        "page": 1, "box": list(date_row.box), "parser": "text", "anchor": "Invoice Date",
    }
    review = proposals(rows, imported=mapping)

    result = learn_selected(rows, review, draft, mapping, [(-1, "BT-1")])

    assert set(result["fields"]) == {"BT-1"}
    assert b"SYN-001" not in mapping_bytes(result)
    assert proposals(rows, imported=result).header["BT-1"].candidates[0].text == "SYN-001"
    assert "BT-2" not in draft.header


def test_remember_only_fully_confirmed_table_columns(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, ({}, {}))
    line = next(row for row in rows if "Montage" in row.text)
    mapping = map_region(rows, draft, None, "BT-153", 1, next(
        word.box for word in line.words if word.text == "Montage"
    ))
    mapping = map_region(rows, draft, mapping, "BT-129", 1, next(
        word.box for word in line.words if word.text == "2"
    ))
    review = proposals(rows, imported=mapping)
    for index, values in enumerate(draft.lines):
        field = review.lines[index]["BT-153"]
        values["BT-153"] = chosen(field.candidates[0].text, field)
    draft.lines[0]["BT-129"] = chosen("2", review.lines[0]["BT-129"])
    result = learn(rows, review, draft, mapping, confirmed_only=True)
    assert set(result["lines"][0]["columns"]) == {"BT-153"}


def test_selected_rules_combine_only_confirmed_fields(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({
        "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
    }, ({}, {}))
    number = next(row for row in rows if "Invoice Number:" in row.text)
    date_row = next(row for row in rows if "Invoice Date:" in row.text)
    line = next(row for row in rows if "Montage" in row.text)
    mapping = map_region(rows, draft, None, "BT-1", 1, number.box)
    mapping = map_region(rows, draft, mapping, "BT-2", 1, date_row.box)
    mapping = map_region(rows, draft, mapping, "BT-153", 1, next(
        word.box for word in line.words if word.text == "Montage"
    ))
    review = proposals(rows, imported=mapping)
    for key in ("BT-1", "BT-2"):
        field = review.header[key]
        draft.header[key] = chosen(field.candidates[0].text, field)
    for index, values in enumerate(draft.lines):
        field = review.lines[index]["BT-153"]
        values["BT-153"] = chosen(field.candidates[0].text, field)
    selected = [(-1, "BT-1"), (-1, "BT-2"), (0, "BT-153"), (1, "BT-153")]
    result = learn_selected(rows, review, draft, mapping, selected)
    assert set(result["fields"]) == {"BT-1", "BT-2"}
    assert set(result["lines"][0]["columns"]) == {"BT-153"}
    assert b"SYN-001" not in mapping_bytes(result)
    draft.header.pop("BT-2")
    with pytest.raises(InvoiceError, match="Feld bestätigen"):
        learn_selected(rows, review, draft, mapping, selected)


def test_value_only_region_uses_label_and_preserves_existing_rules(sample):
    rows = geometry(sample.read_bytes())
    draft = Draft({"BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)}, ())
    number = next(row for row in rows if "Invoice Number:" in row.text)
    original = map_region(rows, draft, None, "BT-1", 1, number.box)
    date_row = next(row for row in rows if "Invoice Date:" in row.text)
    mapping = map_region(rows, draft, original, "BT-2", 1, date_row.words[-1].box)
    assert "BT-2" not in original["fields"]
    assert mapping["fields"]["BT-1"] == original["fields"]["BT-1"]
    assert mapping["fields"]["BT-2"]["anchor"] == "invoice date"
    review = proposals(rows, imported=mapping)
    assert review.header["BT-2"].state == Status.SUGGESTED
    assert any(c.text == "2026-11-05" for c in review.header["BT-2"].candidates)


def test_custom_label_replays_a_longer_value_only_for_the_matching_layout(tmp_path):
    def invoice(name, seller, reference, y):
        pdf = canvas.Canvas(str(tmp_path / name), pagesize=(600, 800))
        pdf.drawString(40, 760, seller)
        pdf.drawString(40, y, f"Document reference: {reference}")
        pdf.save()
        return geometry((tmp_path / name).read_bytes())

    rows = invoice("first.pdf", "Test Seller", "SYN-1", 720)
    draft = Draft({
        "BT-27": Value("Test Seller", Origin("manual"), Status.CONFIRMED),
        "BT-1": Value("SYN-1", Origin("manual"), Status.CONFIRMED),
    }, ())
    rule = learn_selected(rows, proposals(rows), draft, None, [(-1, "BT-1")])
    assert rule["fields"]["BT-1"]["anchor"] == "Document reference:"
    assert b"SYN-1" not in mapping_bytes(rule)
    path = tmp_path / "learned.sqlite"
    RuleStore(path).remember(rule)
    learned = [mapping for _, mapping in RuleStore(path).list()]
    value = "SYN-2026-000001234567890"
    changed = invoice("changed.pdf", "Test Seller", value, 712)
    field = proposals(changed, learned).header["BT-1"]
    assert field.state == Status.CONFIRMED and field.candidates[0].text == value
    other = invoice("other.pdf", "Other Seller", value, 712)
    assert proposals(other, learned).header["BT-1"].state == Status.MISSING
    assert proposals((*changed, changed[1]), learned).header["BT-1"].state != Status.CONFIRMED


def test_region_does_not_require_confirmed_issuer_and_checks_single_row_and_parser(sample):
    rows = geometry(sample.read_bytes())
    row = next(row for row in rows if "Invoice Number:" in row.text)
    mapping = map_region(rows, Draft({}, ()), None, "BT-1", 1, row.box)
    assert mapping["fields"]["BT-1"]["parser"] == "text"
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


def test_independently_learned_columns_replay_together(sample, draft):
    rows = geometry(sample.read_bytes())
    cell_row = next(row for row in rows if "Montage" in row.text)
    rules = []
    for key, text in (("BT-153", "Montage"), ("BT-146", "50")):
        box = next(word.box for word in cell_row.words if word.text == text)
        mapping = map_region(rows, draft, None, key, 1, box)
        review = proposals(rows, imported=mapping)
        rules.append(learn_selected(rows, review, draft, mapping, [(0, key)]))
    lines = proposals(rows, rules).lines
    assert len(lines) == 2
    assert all(line[key].state == Status.CONFIRMED for line in lines for key in ("BT-153", "BT-146"))
    assert lines[1]["BT-153"].candidates[0].text == "Beratung"
    assert lines[1]["BT-146"].candidates[0].text == "20"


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
