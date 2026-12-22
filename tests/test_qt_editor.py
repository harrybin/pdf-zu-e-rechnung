"""Synthetic, headless regression tests for the Qt invoice editor."""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QInputDialog, QMessageBox, QPushButton

from e_rechnung.batch import Document, State
from e_rechnung.extract import Candidate, FieldReview, Review, geometry, proposals
from e_rechnung.invoice import Draft, InvoiceError, Origin, Status, Value, canonical
from e_rechnung.mappings import RuleStore, import_mapping
from e_rechnung.pdf import PdfSource
from e_rechnung.qt_desktop import STYLE
from e_rechnung.qt_editor import FIELD_MIME_TYPE, InvoiceEditor, _field, _FieldNameDelegate, save_preview
from e_rechnung.qt_preview import QtPdfPreview


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def editor(app, tmp_path):
    widget = InvoiceEditor()
    doc = Document(Path("synthetic.pdf"), review=Review({}, ({},), ()), draft=Draft({}, ({},)))
    widget.set_document(doc, [doc], RuleStore(tmp_path / "rules.sqlite"))
    yield widget
    widget.close()


def candidate(text, kind="label"):
    return Candidate(text, Origin(kind, 1), 1, "synthetic")


def test_table_controls_fit_their_cells_with_application_style(editor, app):
    previous_style = app.styleSheet()
    app.setStyleSheet(STYLE)
    try:
        doc = editor.document
        doc.review.header["BT-1"] = FieldReview(Status.SUGGESTED, (candidate("SYN-001"),))
        doc.invalid_fields = ((-1, "BT-1"),)
        doc.review.header["BT-2"] = FieldReview(
            Status.AMBIGUOUS, (candidate("2026-01-01"), candidate("2026-01-02"))
        )
        editor.resize(1200, 700)
        editor.refresh()
        editor.show()
        app.processEvents()
        for ref, column, widget_type in (
            ((-1, "BT-1"), 2, QPushButton),
            ((-1, "BT-2"), 1, QComboBox),
        ):
            row = next(row for row in range(editor.fields.rowCount())
                       if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == ref)
            widget = editor.fields.cellWidget(row, column)
            rect = editor.fields.visualItemRect(editor.fields.item(row, column))
            assert isinstance(widget, widget_type)
            assert rect.contains(widget.geometry())
            assert abs(rect.center().y() - widget.geometry().center().y()) <= 1
    finally:
        app.setStyleSheet(previous_style)


def test_ambiguity_popup_shows_all_options_with_application_style(editor, app):
    previous_style = app.styleSheet()
    app.setStyleSheet(STYLE)
    try:
        doc = editor.document
        doc.review.header["BT-1"] = FieldReview(
            Status.AMBIGUOUS, tuple(candidate(f"SYN-{i:03d}") for i in range(4))
        )
        editor.resize(1200, 700)
        editor.refresh()
        editor.show()
        app.processEvents()
        row = next(row for row in range(editor.fields.rowCount())
                   if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
        choices = editor.fields.cellWidget(row, 1)
        choices.showPopup()
        app.processEvents()
        view = choices.view()
        assert view.visualRect(view.model().index(3, 0)).bottom() < view.viewport().height()
        choices.hidePopup()
    finally:
        app.setStyleSheet(previous_style)


def test_equal_values_from_different_locations_can_be_confirmed_together(editor, sample, monkeypatch):
    doc = editor.document
    doc.source, _ = PdfSource.open(sample)
    learning = []
    monkeypatch.setattr("e_rechnung.qt_editor.learn_selected", lambda *args: learning.append(args))
    identical = FieldReview(Status.AMBIGUOUS, (
        Candidate("synthetic", Origin("imported", 1, (.1, .1, .2, .2)), 1, "rule"),
        Candidate("synthetic", Origin("imported", 1, (.3, .1, .4, .2)), 1, "rule"),
    ))
    doc.review.lines[0]["BT-153"] = identical
    doc.review.header["BT-1"] = FieldReview(
        Status.AMBIGUOUS, (candidate("different"), candidate("values"))
    )
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (0, "BT-153"))
    assert editor.fields.item(row, 2).text() == "Vorschlag"
    assert editor.fields.cellWidget(row, 1) is None
    _, updates = save_preview(doc)
    assert next(value for index, key, value in updates if (index, key) == (0, "BT-153")).source.kind == "manual"
    editor.confirm_unique()
    assert doc.draft.lines[0]["BT-153"] == Value("synthetic", Origin("manual"), Status.CONFIRMED)
    assert "BT-1" not in doc.draft.header
    assert doc.review.lines[0]["BT-153"] == identical
    assert not learning


def test_truncated_ambiguity_is_not_treated_as_one_value(editor):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.AMBIGUOUS, tuple(
        Candidate("synthetic", Origin("imported", i + 1), 1, "rule") for i in range(12)
    ))
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    assert editor.fields.item(row, 2).text() == "mehrdeutig"
    assert isinstance(editor.fields.cellWidget(row, 1), QComboBox)


def test_field_column_emphasizes_only_name_or_position_field(editor, app):
    delegate = editor.fields.itemDelegateForColumn(0)
    assert isinstance(delegate, _FieldNameDelegate)
    assert delegate.parts("BT-1 Rechnungsnummer", (-1, "BT-1")) == ("BT-1 ", "Rechnungsnummer")
    assert delegate.parts("Pos. 1: BT-126 Positionsnummer", (0, "BT-126")) == (
        "Pos. 1: ", "BT-126 Positionsnummer",
    )
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    assert not editor.fields.item(row, 0).font().bold()
    editor.show()
    app.processEvents()
    assert not editor.fields.grab().isNull()


def test_choose_rule_for_one_field_preserves_other_review_and_draft(
    editor, conflicting_rules, monkeypatch
):
    rows, first, second = conflicting_rules
    store = editor.store
    first_id, second_id = store.remember(first), store.remember(second)
    doc = editor.document
    doc.rows = rows
    doc.apply_review(proposals(rows, [first, second]))
    doc.draft.header["BT-27"] = Value("Example Seller", Origin("manual"), Status.CONFIRMED)
    other_field = doc.review.header["BT-10"]
    editor.refresh()
    editor.select_fields([(-1, "BT-1")])
    assert not editor.prefer_rule_button.isHidden()
    monkeypatch.setattr(
        QInputDialog, "getItem",
        lambda _parent, _title, _label, items, *_args: (
            next(item for item in items if first_id[:10] in item), True
        ),
    )
    editor.prefer_rule_button.click()
    assert store.preferences()["BT-1"] == {(first_id, second_id)}
    assert doc.review.header["BT-1"].state == Status.SUGGESTED
    assert doc.review.header["BT-10"] == other_field
    assert doc.draft.header["BT-27"].text == "Example Seller"
    assert "BT-1" not in doc.draft.header
    assert editor.toast.message.text() == "Regelpriorität für dieses Feld gespeichert; Wert prüfen."
    editor.confirm_field()
    confirmed = doc.draft.header["BT-1"]
    editor.reset_rule_priority()
    assert not store.preferences()
    assert doc.review.header["BT-1"].state == Status.AMBIGUOUS
    assert doc.review.header["BT-10"] == other_field
    assert doc.draft.header["BT-27"].text == "Example Seller"
    assert doc.draft.header["BT-1"] == confirmed


def test_cancel_rule_selection_does_not_change_review(editor, conflicting_rules, monkeypatch):
    rows, first, second = conflicting_rules
    editor.store.remember(first)
    editor.store.remember(second)
    doc = editor.document
    doc.rows = rows
    doc.apply_review(proposals(rows, [first, second]))
    editor.refresh()
    editor.select_fields([(-1, "BT-1")])
    before = deepcopy(doc.review)
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_args: ("", False))
    editor.prefer_rule_button.click()
    assert doc.review == before
    assert not editor.store.preferences()


def test_choose_rule_keeps_independent_ai_proposal(editor, conflicting_rules, monkeypatch):
    rows, first, second = conflicting_rules
    first_id = editor.store.remember(first)
    editor.store.remember(second)
    doc = editor.document
    doc.rows = rows
    doc.apply_review(proposals(rows, [first, second]))
    field = doc.review.header["BT-1"]
    doc.review.header["BT-1"] = FieldReview(
        Status.AMBIGUOUS, (*field.candidates, candidate("AI-SYN", "ai"))
    )
    editor.refresh()
    editor.select_fields([(-1, "BT-1")])
    monkeypatch.setattr(
        QInputDialog, "getItem",
        lambda _parent, _title, _label, items, *_args: (
            next(item for item in items if first_id[:10] in item), True
        ),
    )
    editor.prefer_rule_button.click()
    assert doc.review.header["BT-1"].state == Status.AMBIGUOUS
    assert {c.text for c in doc.review.header["BT-1"].candidates} == {"PREFIX SYN-1", "AI-SYN"}


def test_preview_is_nonmutating_and_marks_ambiguity_and_omission(editor):
    doc = editor.document
    doc.review.header.update({
        "BT-2": FieldReview(Status.SUGGESTED, (candidate("2026-11-05", "imported"),)),
        "BT-27": FieldReview(Status.AMBIGUOUS, (candidate("A"), candidate("B"))),
    })
    doc.ignored.add("BT-10")
    before = deepcopy(doc)
    rows, updates = save_preview(doc)
    assert doc == before
    assert any("BT-2 " in label and status == "pr\u00fcfen \u00b7 importierte Regel"
               for label, _, status in rows)
    assert any("BT-27 " in label and "mehrdeutig" in status for label, _, status in rows)
    assert any("BT-10 " in label and status == "ausgelassen" for label, _, status in rows)
    assert (-1, "BT-2", Value("2026-11-05", Origin("imported", 1), Status.CONFIRMED)) in updates
    assert not any(key in {"BT-10", "BT-27"} for _, key, _ in updates)


def test_invalid_shared_input_does_not_partially_update(editor):
    editor.select_fields([(-1, "BT-109"), (-1, "BT-110")])
    editor.value.setEditText("12,50")
    before = deepcopy(editor.document.draft)
    with pytest.raises(InvoiceError):
        editor.confirm_field()
    assert editor.document.draft == before
    editor.value.setEditText("12.50")
    editor.confirm_field()
    assert [editor.document.draft.header[k].text for k in ("BT-109", "BT-110")] == ["12.5"] * 2


def test_unique_confirmation_skips_extra_consent_and_preserves_ignored(editor, monkeypatch):
    doc = editor.document
    doc.ignored.add("BT-81")
    doc.review.header["BT-1"] = FieldReview(Status.AMBIGUOUS, (candidate("A"), candidate("B")))
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args, **_kwargs: pytest.fail("Bulk confirmation should not open a dialog"),
    )
    editor.confirm_unique()
    assert doc.draft.header["BT-3"].source.kind == "default"
    assert "BT-1" not in doc.draft.header and "BT-81" not in doc.draft.header
    assert not editor.toast.isHidden()
    assert editor.toast.message.text().endswith("eindeutige Vorschläge bestätigt.")
    editor.confirm_unique()
    assert editor.toast.message.text() == (
        "Keine offenen eindeutigen Vorschläge. Weitere Prüfungen sind erforderlich."
    )


@pytest.mark.parametrize(("key", "default", "observed"), [("BT-81", "58", "30"), ("BT-115", "0", "142.80")])
def test_header_default_does_not_override_pdf_evidence(editor, key, default, observed):
    doc = editor.document
    suggestion = _field(doc, -1, key)
    assert suggestion.state == Status.SUGGESTED
    assert [(candidate.text, candidate.source.kind) for candidate in suggestion.candidates] == [
        (default, "default"),
    ]
    assert key not in doc.draft.header

    evidence = Candidate(observed, Origin("label", 1), 2, "synthetic")
    doc.review.header[key] = FieldReview(Status.SUGGESTED, (evidence,))
    assert _field(doc, -1, key).candidates == (evidence,)


def test_missing_quantity_suggests_one_without_overriding_evidence(editor):
    doc = editor.document
    explicit = candidate("3", "label")
    ambiguous = (candidate("2", "label"), candidate("4", "imported"))
    doc.draft = Draft({}, ({}, {}, {}))
    doc.review = Review({}, (
        {},
        {"BT-129": FieldReview(Status.SUGGESTED, (explicit,))},
        {"BT-129": FieldReview(Status.AMBIGUOUS, ambiguous)},
    ), ())
    editor.refresh()
    rows = {
        tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)): row
        for row in range(editor.fields.rowCount())
    }
    assert editor.fields.item(rows[(0, "BT-129")], 1).text() == "1"
    assert editor.fields.item(rows[(0, "BT-129")], 3).text() == "Standardannahme"
    assert "BT-129" not in doc.draft.lines[0]
    editor.confirm_unique()
    assert doc.draft.lines[0]["BT-129"] == Value("1", Origin("default"), Status.CONFIRMED)
    assert doc.draft.lines[1]["BT-129"].text == "3"
    assert "BT-129" not in doc.draft.lines[2]


def test_bulk_confirmation_is_directly_accessible_and_keeps_ambiguous_values_open(editor, monkeypatch):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.SUGGESTED, (candidate("SYN-001"),))
    doc.review.header["BT-27"] = FieldReview(Status.AMBIGUOUS, (candidate("A"), candidate("B")))
    editor.refresh()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    button = editor.confirm_all_button
    button.click()
    assert doc.draft.header["BT-1"].status == Status.CONFIRMED
    assert "BT-27" not in doc.draft.header
    assert not editor.toast.isHidden()
    assert editor.toast.message.text().endswith("eindeutige Vorschläge bestätigt.")


def test_default_sort_prioritizes_missing_required_fields_and_preserves_manual_sort(editor):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.SUGGESTED, (candidate("SYN-001"),))
    doc.draft.header["BT-2"] = Value("2026-11-05", Origin("manual"), Status.CONFIRMED)
    editor.refresh()
    refs = [tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole))
            for row in range(editor.fields.rowCount())]
    assert refs.index((-1, "BT-27")) < refs.index((-1, "BT-1"))
    assert refs.index((-1, "BT-27")) < refs.index((-1, "BT-10"))
    assert refs.index((-1, "BT-1")) < refs.index((-1, "BT-2"))
    editor.fields.sortByColumn(0, Qt.SortOrder.DescendingOrder)
    editor.refresh()
    assert editor.fields.horizontalHeader().sortIndicatorSection() == 0
    assert editor.fields.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder


def test_confirmed_rows_are_green_but_invalid_fields_remain_distinct(editor):
    doc = editor.document
    doc.draft.header["BT-1"] = Value("SYN-001", Origin("manual"), Status.CONFIRMED)
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    assert not editor.fields.item(row, 0).font().bold()
    assert editor.fields.item(row, 1).font().bold()
    assert editor.fields.item(row, 2).background().color().name() == "#e4f5ef"
    assert editor.fields.item(row, 2).foreground().color().name() == "#17644f"
    doc.invalid_fields = ((-1, "BT-1"),)
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    assert editor.fields.item(row, 2).background().color().name() != "#e4f5ef"
    assert editor.fields.item(row, 2).text() == "korrigieren"
    assert editor.fields.item(row, 2).foreground().color().name() == "#a52c32"


def test_incorrect_confirmed_line_total_offers_correction_and_stays_blocked_until_fixed(
    editor, draft, monkeypatch,
):
    doc = editor.document
    doc.draft = draft
    wrong = canonical(draft.header["BT-112"].text, "number")
    correct = draft.header["BT-109"].text
    ref = (-1, "BT-106")
    evidence = candidate(wrong, "imported")
    draft.header["BT-106"] = Value(wrong, evidence.source, Status.CONFIRMED)
    doc.review.header["BT-106"] = FieldReview(Status.SUGGESTED, (evidence,))
    doc.refresh_readiness()
    assert doc.state == State.REVIEW and doc.invalid_fields == (ref,)
    editor.refresh()
    editor.show()
    QApplication.processEvents()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == ref)
    button = editor.fields.cellWidget(row, 2)
    assert isinstance(button, QPushButton)
    assert button.text() == "korrigieren"
    assert "ohne Umsatzsteuer" in button.toolTip()
    changed = []
    learned = []
    editor.changed.connect(lambda: changed.append(True))
    monkeypatch.setattr(editor, "_learn_confirmed_edits", lambda *_args: learned.append(True))

    button.click()
    assert editor._selection() == [ref]
    assert editor.value.lineEdit().hasFocus()
    assert editor.value.lineEdit().selectedText() == wrong
    assert not changed and not learned

    editor.confirm_field()
    assert doc.state == State.REVIEW
    assert doc.draft.header["BT-106"].text == wrong
    assert editor.toast.message.text() == doc.message
    assert not learned

    editor.value.lineEdit().selectAll()
    QTest.keyClicks(editor.value.lineEdit(), correct)
    editor.confirm_field()
    assert doc.state == State.APPROVABLE and not doc.invalid_fields
    assert doc.draft.header["BT-106"].text == correct


def test_red_status_button_confirms_a_valid_unconfirmed_line_total(editor, draft):
    doc = editor.document
    doc.draft = draft
    correct = draft.header["BT-109"].text
    doc.review.header["BT-106"] = FieldReview(Status.SUGGESTED, (candidate(correct),))
    doc.refresh_readiness()
    assert doc.state == State.REVIEW and doc.invalid_fields == ((-1, "BT-106"),)
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-106"))
    button = editor.fields.cellWidget(row, 2)
    assert isinstance(button, QPushButton)
    assert button.text() == "prüfen ✓"
    assert editor.fields.item(row, 1).text() == correct
    button.click()
    assert doc.state == State.APPROVABLE and not doc.invalid_fields
    assert doc.draft.header["BT-106"].text == correct
    assert editor.toast.message.text() == "Wert bestätigt."


def test_ambiguous_invalid_field_requires_explicit_choice(editor):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(
        Status.AMBIGUOUS, (candidate("SYN-001", "imported"), candidate("SYN-002"))
    )
    doc.invalid_fields = ((-1, "BT-1"),)
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    assert editor.fields.item(row, 1).text() == "Mehrere Vorschläge – bitte auswählen"
    assert editor.fields.item(row, 2).text() == "mehrdeutig"
    choices = editor.fields.cellWidget(row, 1)
    assert isinstance(choices, QComboBox)
    assert choices.currentIndex() == -1
    assert [choices.itemText(i) for i in range(choices.count())] == ["SYN-001", "SYN-002"]
    assert editor.fields.item(row, 3).text() == ""
    assert editor.fields.cellWidget(row, 2) is None
    editor.select_fields([(-1, "BT-1")])
    assert editor.value.currentText() == ""
    assert editor.value.currentIndex() == -1
    assert editor.value.lineEdit().placeholderText() == "Vorschlag auswählen oder Wert eingeben"
    assert editor.details.text().startswith("Mehrere Vorschläge:")
    with pytest.raises(InvoiceError, match="Vorschlag auswählen"):
        editor.confirm_field()
    assert "BT-1" not in doc.draft.header
    editor.value.setCurrentIndex(0)
    editor.confirm_field()
    assert doc.draft.header["BT-1"].text == "SYN-001"
    assert doc.draft.header["BT-1"].source.kind == "imported"
    assert editor.value.lineEdit().placeholderText() == ""


def test_table_choice_confirms_value_and_prioritizes_only_its_field(editor, conflicting_rules, app):
    rows, first, second = conflicting_rules
    first_id, second_id = editor.store.remember(first), editor.store.remember(second)
    editor.store.prefer("BT-1", second_id, {first_id})
    doc = editor.document
    doc.rows = rows
    doc.apply_review(proposals(rows, [first, second]))
    other = doc.review.header["BT-10"]
    field = doc.review.header["BT-1"]
    selected = next(c.text for c in field.candidates if first_id in c.rule_ids)
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    choices = editor.fields.cellWidget(row, 1)
    index = choices.findText(selected)
    choices.setCurrentIndex(index)
    choices.activated.emit(index)
    app.processEvents()
    assert doc.draft.header["BT-1"].text == selected
    assert doc.draft.header["BT-1"].status == Status.CONFIRMED
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    assert editor.fields.item(row, 2).text() == "bestätigt"
    assert editor.store.preferences() == {"BT-1": {(first_id, second_id)}}
    assert doc.review.header["BT-10"] == other
    assert "BT-10" not in doc.draft.header
    assert proposals(rows, [first, second], preferences=editor.store.preferences()).header["BT-1"].state \
        == Status.CONFIRMED


def test_confirming_selected_proposal_saves_priority_for_reload(editor, conflicting_rules):
    rows, first, second = conflicting_rules
    first_id, second_id = editor.store.remember(first), editor.store.remember(second)
    doc = editor.document
    doc.rows = rows
    doc.apply_review(proposals(rows, [first, second]))
    editor.refresh()
    editor.select_fields([(-1, "BT-1")])
    editor.value.setEditText("PREFIX SYN-1")
    editor.confirm_field()
    assert doc.draft.header["BT-1"].text == "PREFIX SYN-1"
    assert editor.store.preferences() == {"BT-1": {(first_id, second_id)}}
    reloaded = proposals(rows, [first, second], preferences=editor.store.preferences())
    assert reloaded.header["BT-1"].state == Status.CONFIRMED
    assert reloaded.header["BT-10"].state == Status.AMBIGUOUS


def test_table_choice_without_competing_rules_confirms_without_priority(editor, app):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.AMBIGUOUS, (candidate("A"), candidate("B")))
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    choices = editor.fields.cellWidget(row, 1)
    choices.setCurrentIndex(1)
    choices.activated.emit(1)
    app.processEvents()
    assert doc.draft.header["BT-1"].text == "B"
    assert not editor.store.preferences()
    assert "keine eindeutige Regelpriorität" in editor.toast.message.text()


def test_table_choice_prioritizes_all_rules_supporting_the_selected_value(editor, conflicting_rules, app):
    rows, first, second = conflicting_rules
    same_value = deepcopy(first)
    same_value["fields"]["BT-10"] = deepcopy(second["fields"]["BT-10"])
    winners = {editor.store.remember(rule) for rule in (first, same_value)}
    loser = editor.store.remember(second)
    doc = editor.document
    doc.rows = rows
    doc.apply_review(proposals(rows, [first, same_value, second]))
    selected = next(c.text for c in doc.review.header["BT-1"].candidates
                    if set(c.rule_ids) & winners)
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    choices = editor.fields.cellWidget(row, 1)
    index = choices.findText(selected)
    choices.activated.emit(index)
    app.processEvents()
    assert doc.draft.header["BT-1"].text == selected
    assert editor.store.preferences()["BT-1"] == {(winner, loser) for winner in winners}


def test_table_choice_does_not_prioritize_a_rule_proposing_multiple_values(editor, app):
    doc = editor.document
    rule = "a" * 64
    doc.review.header["BT-1"] = FieldReview(Status.AMBIGUOUS, (
        Candidate("A", Origin("learned", 1), 1, "synthetic", rule_ids=(rule,)),
        Candidate("B", Origin("learned", 1), 1, "synthetic", rule_ids=(rule,)),
    ))
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    choices = editor.fields.cellWidget(row, 1)
    choices.activated.emit(0)
    app.processEvents()
    assert doc.draft.header["BT-1"].text == "A"
    assert not editor.store.preferences()


def test_table_choice_respects_rejected_discard_of_pending_edit(editor, app, monkeypatch):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.AMBIGUOUS, (candidate("A"), candidate("B")))
    editor.refresh()
    editor.select_fields([(-1, "BT-1")])
    editor.value.setEditText("pending")
    editor._mark_editing()
    monkeypatch.setattr(editor, "_confirm", lambda *_: False)
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    choices = editor.fields.cellWidget(row, 1)
    choices.setCurrentIndex(1)
    choices.activated.emit(1)
    app.processEvents()
    assert "BT-1" not in doc.draft.header
    assert editor.value.currentText() == "pending"
    assert editor._editing and choices.currentIndex() == -1


def test_confirmed_ambiguous_field_shows_confirmed_value(editor):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.AMBIGUOUS, (candidate("A"), candidate("B")))
    doc.draft.header["BT-1"] = Value("B", Origin("manual"), Status.CONFIRMED)
    editor.refresh()
    row = next(row for row in range(editor.fields.rowCount())
               if tuple(editor.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == (-1, "BT-1"))
    assert editor.fields.item(row, 1).text() == "B"
    assert editor.fields.item(row, 2).text() == "bestätigt"


def test_selected_ambiguous_proposal_does_not_partially_confirm(editor):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.SUGGESTED, (candidate("A"),))
    doc.review.header["BT-27"] = FieldReview(Status.AMBIGUOUS, (candidate("B"), candidate("C")))
    editor.select_fields([(-1, "BT-1"), (-1, "BT-27")])
    editor.value.setEditText("")
    with pytest.raises(InvoiceError):
        editor.confirm_field()
    assert not doc.draft.header


def test_source_is_retained_only_for_unique_evidence(editor):
    doc = editor.document
    doc.review.header["BT-1"] = FieldReview(Status.SUGGESTED, (candidate("A"),))
    editor.select_fields([(-1, "BT-1")])
    editor.value.setEditText("A")
    editor.confirm_field()
    assert doc.draft.header["BT-1"].source == Origin("label", 1)
    editor.value.setEditText("B")
    editor.confirm_field()
    assert doc.draft.header["BT-1"].source == Origin("manual")


def test_omission_and_clear_do_not_confirm_proposal(editor):
    doc = editor.document
    doc.review.header["BT-10"] = FieldReview(Status.SUGGESTED, (candidate("A"),))
    editor.select_fields([(-1, "BT-10")])
    editor.clear_field()
    assert "BT-10" in doc.ignored and "BT-10" not in doc.draft.header
    assert "BT-10" not in doc.empty_ignored
    editor.select_fields([(-1, "BT-20")])
    editor.value.setEditText("")
    editor.confirm_field()
    assert "BT-20" in doc.empty_ignored


def test_remove_line_requires_consent_and_keeps_review_alignment(editor, monkeypatch):
    doc = editor.document
    doc.draft = Draft({}, ({"BT-153": Value("A", Origin("manual"), Status.CONFIRMED)}, {}))
    doc.review = Review({}, ({"BT-153": FieldReview(Status.MISSING)}, {}), ())
    editor.refresh()
    editor.select_fields([(0, "BT-153")])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.remove_line()
    assert len(doc.draft.lines) == 2
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    editor.remove_line()
    assert doc.draft.lines == ({},) and doc.review.lines == ({},)


def test_import_cancel_preserves_all_editor_state(editor, monkeypatch):
    doc = editor.document
    doc.draft.header["BT-1"] = Value("A", Origin("manual"), Status.CONFIRMED)
    before = deepcopy(doc)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.apply_mapping({"invalid": "must not be used"})
    assert doc == before


def test_selection_and_change_signals_and_empty_document(editor):
    changes, selections = [], []
    editor.changed.connect(lambda: changes.append(True))
    editor.selectionChanged.connect(lambda index, key: selections.append((index, key)))
    editor.select_fields([(-1, "BT-1")])
    editor.value.setEditText("SYN")
    editor.confirm_field()
    assert changes and (-1, "BT-1") in selections
    editor.set_document(None, [], editor.store)
    assert editor.document is None


def test_generated_numbers_do_not_duplicate_confirmed_or_proposed(editor):
    doc = editor.document
    doc.draft = Draft({}, ({}, {"BT-126": Value("1", Origin("manual"), Status.CONFIRMED)}))
    doc.review = Review({}, ({}, {}), ())
    editor.refresh()
    assert not any(index == 0 and key == "BT-126" for index, key, _ in save_preview(doc)[1])


@pytest.fixture
def extracted(editor, sample):
    source, raw = PdfSource.open(sample)
    doc = Document(sample, source=source, rows=geometry(raw))
    doc.apply_review(proposals(doc.rows))
    doc.draft.header["BT-27"] = Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)
    editor.set_document(doc, [doc], editor.store)
    return doc


def test_mapping_region_then_confirmation_learns_only_layout(editor, extracted):
    doc = extracted
    editor.select_fields([(-1, "BT-1")])
    row = next(row for row in doc.rows if "Invoice Number:" in row.text)
    editor.map_region(1, row.box)
    assert "BT-1" not in doc.draft.header
    assert doc.imported and "BT-1" in doc.manual_mappings
    editor.value.setEditText("SYN-001")
    editor.confirm_field()
    assert doc.draft.header["BT-1"].source.kind == "imported"
    [(_, rule)] = editor.store.list()
    assert "BT-1" in rule["fields"] and "SYN-001" not in str(rule)


def test_mapping_import_replacement_requires_explicit_consent(editor, extracted, monkeypatch):
    doc = extracted
    mapping = import_mapping(Path("examples/synthetic.mapping.json"))
    before = deepcopy(doc)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.apply_mapping(mapping)
    assert doc == before
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    editor.apply_mapping(mapping)
    assert doc.imported == mapping
    assert "BT-27" not in doc.draft.header


def test_rule_learning_is_direct_and_can_learn_omission(editor, extracted, monkeypatch):
    doc = extracted
    editor.select_fields([(-1, "BT-10")])
    editor.value.setEditText("")
    editor.confirm_field()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: pytest.fail("Unexpected confirmation dialog")
    )
    editor.remember_field()
    [(_, rule)] = editor.store.list()
    assert rule["omitted"] == ["BT-10"]
    assert editor.toast.message.text() == "Regel für 1 ausgewähltes Feld lokal gemerkt."
    later = Document(doc.path, rows=doc.rows)
    later.apply_review(proposals(doc.rows, [rule]))
    later.apply_omission_rules([rule])
    assert "BT-10" in later.learned_ignored


def test_remember_failure_shows_error_instead_of_success(editor, extracted, monkeypatch):
    editor.select_fields([(-1, "BT-10")])
    editor.value.setEditText("")
    editor.confirm_field()

    def fail_store(*args, **kwargs):
        raise InvoiceError("Regelspeicher nicht beschreibbar.")

    monkeypatch.setattr(editor.store, "remember", fail_store)
    editor._action(editor.remember_field)
    assert editor.toast.message.text() == "Regelspeicher nicht beschreibbar."


def test_add_line_respects_limit_and_zero_rate_has_no_tax_category_default(editor):
    doc = editor.document
    editor.add_line()
    assert len(doc.draft.lines) == len(doc.review.lines) == 2
    doc.draft.lines[0]["BT-152"] = Value("0", Origin("manual"), Status.CONFIRMED)
    assert not any(i == 0 and key == "BT-151" for i, key, _ in save_preview(doc)[1])
    doc.draft = Draft(doc.draft.header, tuple({} for _ in range(500)))
    with pytest.raises(InvoiceError):
        editor.add_line()
    assert len(doc.draft.lines) == 500


def test_unconfirmed_text_is_not_lost_on_selection_or_document_switch(editor, monkeypatch):
    doc = editor.document
    editor.select_fields([(-1, "BT-1")])
    QTest.keyClicks(editor.value.lineEdit(), "typed")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.select_fields([(-1, "BT-2")])
    assert editor._selection() == [(-1, "BT-1")]
    assert editor.value.currentText() == "typed"
    editor.set_document(None, [], editor.store)
    assert editor.document is doc and editor.value.currentText() == "typed"


def test_remember_all_never_persists_unconfirmed_values(editor, extracted, monkeypatch):
    doc = extracted
    editor.select_fields([(-1, "BT-1")])
    row = next(row for row in doc.rows if "Invoice Number:" in row.text)
    editor.map_region(1, row.box)
    editor.value.setEditText("SYN-001")
    editor.confirm_field()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: pytest.fail("Unexpected confirmation dialog")
    )
    editor.remember()
    assert all("SYN-001" not in str(rule) for _, rule in editor.store.list())
    assert editor.toast.message.text() == "Layoutregel lokal gemerkt."


def test_learning_default_is_direct_and_remains_only_a_suggestion(editor, extracted, monkeypatch):
    doc = extracted
    doc.draft.header["BT-3"] = Value("380", Origin("default"), Status.CONFIRMED)
    editor.select_fields([(-1, "BT-3")])
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: pytest.fail("Unexpected confirmation dialog")
    )
    editor.remember_field()
    [(_, rule)] = editor.store.list()
    assert rule["defaults"]["BT-3"] == "380"
    later = Document(doc.path, rows=doc.rows)
    later.apply_review(proposals(doc.rows, [rule]))
    assert "BT-3" not in later.draft.header
    assert later.review.header["BT-3"].candidates[0].source.kind == "label"
    later.rows = tuple(row for row in doc.rows if row.text != "Invoice")
    later.apply_review(proposals(later.rows, [rule]))
    assert "BT-3" not in later.draft.header
    assert later.review.header["BT-3"].candidates[0].source.kind == "default"


def test_mapping_line_cancel_does_not_discard_confirmed_lines(editor, extracted, monkeypatch):
    doc = extracted
    doc.imported = import_mapping(Path("examples/synthetic.mapping.json"))
    doc.draft.lines[0]["BT-153"] = Value("kept", Origin("manual"), Status.CONFIRMED)
    editor.refresh()
    editor.select_fields([(0, "BT-153")])
    row = next(row for row in doc.rows if "Montage" in row.text)
    word = next(word for word in row.words if word.text == "Montage")
    before = deepcopy(doc)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.map_region(1, word.box)
    assert doc == before


def test_selecting_option_does_not_silently_discard_unconfirmed_choice(editor, monkeypatch):
    editor.select_fields([(-1, "BT-3")])
    editor.value.activated.emit(0)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.select_fields([(-1, "BT-1")])
    assert editor._selection() == [(-1, "BT-3")]


def test_public_imported_mapping_api_honors_replacement_consent(editor, extracted, monkeypatch):
    doc = extracted
    before = deepcopy(doc)
    mapping = import_mapping(Path("examples/synthetic.mapping.json"))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.apply_imported_mapping(mapping)
    assert doc == before
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    editor.apply_imported_mapping(mapping)
    assert doc.imported == mapping


def test_public_mapping_import_preserves_unconfirmed_typed_text(editor, extracted, monkeypatch):
    editor.select_fields([(-1, "BT-1")])
    editor.value.lineEdit().selectAll()
    QTest.keyClicks(editor.value.lineEdit(), "typed")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    editor.apply_imported_mapping(import_mapping(Path("examples/synthetic.mapping.json")))
    assert editor.value.currentText() == "typed"
    assert editor.document.imported is None


def test_pick_action_emits_single_field_and_rejects_multiple_selection(editor):
    received = []
    editor.pickRequested.connect(lambda index, key: received.append((index, key)))
    assert not editor.pick_button.isEnabled()
    editor.select_fields([(0, "BT-153")])
    assert editor.pick_button.isEnabled()
    editor.pick_button.click()
    assert received == [(0, "BT-153")]
    editor.select_fields([(-1, "BT-1"), (-1, "BT-2")])
    assert not editor.pick_button.isEnabled()
    editor.pick_button.click()
    assert received == [(0, "BT-153")]


def test_drag_contains_only_field_reference_in_explicit_qt_mime(editor, monkeypatch):
    captured = []

    class FakeDrag:
        def __init__(self, source):
            assert source is editor.fields

        def setMimeData(self, mime):
            captured.append(mime)

        def exec(self, actions):
            assert actions == Qt.DropAction.CopyAction
            return Qt.DropAction.CopyAction

    monkeypatch.setattr("e_rechnung.qt_editor.QDrag", FakeDrag)
    editor.document.draft.header["BT-1"] = Value(
        "SYNTHETIC-PRIVATE-VALUE", Origin("manual"), Status.CONFIRMED,
    )
    editor.refresh()
    editor.select_fields([(-1, "BT-1")])
    assert editor.fields.dragEnabled()
    editor.fields.startDrag(Qt.DropAction.CopyAction)
    [mime] = captured
    assert mime.formats() == [FIELD_MIME_TYPE]
    assert FIELD_MIME_TYPE == "application/x-e-rechnung-field"
    assert json.loads(bytes(mime.data(FIELD_MIME_TYPE)).decode("utf-8")) == {
        "index": -1, "key": "BT-1",
    }


@pytest.mark.parametrize("refuse_selection", [False, True])
def test_drag_payload_consumed_by_preview_without_mapping_after_veto(
    editor, app, sample, monkeypatch, refuse_selection,
):
    captured = []

    class FakeDrag:
        def __init__(self, _source):
            pass

        def setMimeData(self, mime):
            captured.append(mime)

        def exec(self, _actions):
            return Qt.DropAction.CopyAction

    monkeypatch.setattr("e_rechnung.qt_editor.QDrag", FakeDrag)
    editor.select_fields([(-1, "BT-1")])
    editor.fields.startDrag(Qt.DropAction.CopyAction)
    [mime] = captured
    preview = QtPdfPreview()
    try:
        preview.resize(700, 600)
        preview.show()
        app.processEvents()
        preview.set_document(sample)
        source, raw = PdfSource.open(sample)
        rows = geometry(raw)
        preview.set_rows(rows)
        editor.selectionChanged.connect(lambda index, key: preview.set_focused(f"{index}:{key}"))
        preview.fieldSelected.connect(
            lambda field: editor.select_fields([(int(field.split(":")[0]), field.split(":")[1])])
        )
        editor.select_fields([(-1, "BT-2")])
        mapped = []
        preview.regionSelected.connect(lambda page, box: mapped.append((page, box)))
        if refuse_selection:
            QTest.keyClicks(editor.value.lineEdit(), "X")
            monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
        row = next(row for row in rows if "Invoice Number:" in row.text)
        x = (row.box[0] + row.box[2]) / 2
        y = (row.box[1] + row.box[3]) / 2
        rect = preview.page_rect
        pos = preview.view.mapFromScene(rect.left() + x * rect.width(),
                                        rect.top() + y * rect.height())
        viewport = preview.view.viewport()
        enter = QDragEnterEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier)
        move = QDragMoveEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                              Qt.KeyboardModifier.NoModifier)
        drop = QDropEvent(QPointF(pos), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                          Qt.KeyboardModifier.NoModifier)
        for event in (enter, move, drop):
            QApplication.sendEvent(viewport, event)
        assert enter.isAccepted() and move.isAccepted()
        assert drop.isAccepted() != refuse_selection
        assert bool(mapped) != refuse_selection
        assert preview.focused == ("-1:BT-2" if refuse_selection else "-1:BT-1")
        assert source is not None
    finally:
        preview.close()


def test_drag_is_rejected_for_zero_or_multiple_fields(editor, monkeypatch):
    def unexpected_drag(*_args):
        pytest.fail("No drag may be created for an ambiguous selection")

    monkeypatch.setattr("e_rechnung.qt_editor.QDrag", unexpected_drag)
    editor.fields.startDrag(Qt.DropAction.CopyAction)
    editor.select_fields([(-1, "BT-1"), (-1, "BT-2")])
    editor.fields.startDrag(Qt.DropAction.CopyAction)


def test_action_menu_preserves_rare_actions_and_position_addition(editor):
    menu = editor.more_button.menu()
    assert {action.text() for action in menu.actions()} == {
        "Weglassen / löschen",
        "Position hinzufügen", "Position entfernen", "Mapping laden",
        "Regelpriorität für Feld zurücksetzen",
        "Ausgew\u00e4hlte Regeln merken", "Alle Regeln merken",
    }
    assert all(button.text() != "Position hinzufügen" for button in editor.common_buttons)
    next(action for action in menu.actions() if action.text() == "Position hinzufügen").trigger()
    assert len(editor.document.draft.lines) == 2


def test_add_line_menu_respects_unconfirmed_input(editor, monkeypatch):
    editor.select_fields([(-1, "BT-1")])
    QTest.keyClicks(editor.value.lineEdit(), "typed")
    action = next(action for action in editor.more_button.menu().actions()
                  if action.text() == "Position hinzufügen")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    action.trigger()
    assert len(editor.document.draft.lines) == 1
    assert editor.value.currentText() == "typed"
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    action.trigger()
    assert len(editor.document.draft.lines) == 2


def test_discard_pending_edit_decline_keeps_ui_and_accept_restores_value(editor, monkeypatch):
    editor.select_fields([(-1, "BT-1")])
    QTest.keyClicks(editor.value.lineEdit(), "typed")
    doc = deepcopy(editor.document)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    assert editor.discard_pending_edit() is False
    assert editor.value.currentText() == "typed"
    assert editor.document == doc and editor._selection() == [(-1, "BT-1")]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    assert editor.discard_pending_edit() is True
    assert editor.value.currentText() == ""
    assert editor.document == doc and editor._selection() == [(-1, "BT-1")]


def test_discard_pending_edit_without_changes_never_prompts(editor, monkeypatch):
    def unexpected_question(*_args, **_kwargs):
        pytest.fail("Unchanged editor must not ask for confirmation")

    monkeypatch.setattr(QMessageBox, "question", unexpected_question)
    assert editor.discard_pending_edit() is True


def test_sorting_keeps_field_keys_and_values_aligned_during_refresh_and_confirmation(editor):
    doc = editor.document
    doc.draft = Draft({"BT-1": Value("HEADER", Origin("manual"), Status.CONFIRMED)},
                      ({"BT-153": Value("LINE", Origin("manual"), Status.CONFIRMED)},))
    editor.refresh()
    editor.fields.sortItems(2, Qt.SortOrder.DescendingOrder)
    editor.select_fields([(0, "BT-153")])
    assert editor.value.currentText() == "LINE"
    editor.value.setEditText("NEW")
    editor.confirm_field()
    assert doc.draft.lines[0]["BT-153"].text == "NEW"
    assert doc.draft.header["BT-1"].text == "HEADER"
    assert editor._selection() == [(0, "BT-153")]
    editor.select_fields([(-1, "BT-1")])
    assert editor.value.currentText() == "HEADER"


def test_ctrl_a_selects_all_field_rows(editor):
    editor.show()
    editor.select_fields([(-1, "BT-1")])
    editor.fields.setFocus()
    QTest.keyClick(editor.fields, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert len(editor._selection()) == editor.fields.rowCount()
    assert not editor.pick_button.isEnabled()


def test_typing_into_single_table_selection_edits_value_and_stays_protected(editor, app, monkeypatch):
    editor.show()
    editor.activateWindow()
    app.processEvents()
    editor.select_fields([(-1, "BT-1")])
    editor.fields.setFocus()
    QTest.keyClicks(editor.fields, "X")
    assert editor.value.currentText() == "X"
    assert editor.value.lineEdit().hasFocus()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    assert not editor.discard_pending_edit()
    assert editor.value.currentText() == "X"


def test_enter_on_table_confirms_current_field(editor):
    editor.select_fields([(-1, "BT-3")])
    editor.fields.setFocus()
    QTest.keyClick(editor.fields, Qt.Key.Key_Return)
    assert editor.document.draft.header["BT-3"].text == "380"


def test_invoice_text_and_provenance_labels_never_interpret_html(editor):
    doc = editor.document
    doc.message = '<img src="file:///not-an-image">'
    doc.review.header["BT-1"] = FieldReview(
        Status.SUGGESTED, (candidate("<b>synthetic</b>"),),
    )
    editor.refresh()
    editor.select_fields([(-1, "BT-1")])
    assert editor.summary.textFormat() == Qt.TextFormat.PlainText
    assert editor.details.textFormat() == Qt.TextFormat.PlainText
    assert "<img" in editor.summary.text() and "<b>synthetic</b>" in editor.details.text()
