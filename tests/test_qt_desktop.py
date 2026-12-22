"""Synthetic integration checks for the Qt review workflow."""

import os
from copy import deepcopy
from pathlib import Path
from queue import Queue
from threading import Event
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QItemSelectionModel, QMimeData, QPointF, QSettings, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDropEvent, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QInputDialog, QLineEdit, QMessageBox, QPushButton, QScrollArea,
    QStatusBar,
)

from e_rechnung.batch import Document, State, inspect_batch
from e_rechnung.extract import Candidate, FieldReview, Review
from e_rechnung.invoice import Origin, Status, Value
from e_rechnung.pdf import PdfSource, PdfTools
from e_rechnung.qt_desktop import STYLE, DesktopWindow, configure_appearance
from e_rechnung.qt_review import SavePreviewDialog, approve_batch


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    widget = DesktopWindow(tmp_path, tmp_path)
    yield widget
    widget.close()


def load_document(window, sample, draft):
    source, _ = PdfSource.open(sample)
    draft.header.pop("BT-2")
    review = Review({
        "BT-2": FieldReview(Status.SUGGESTED, (
            Candidate("2026-11-05", Origin("label", 1), 1, "synthetic"),
        )),
    }, tuple({} for _ in draft.lines), ())
    doc = Document(sample, source=source, draft=draft, review=review)
    doc.refresh_readiness()
    window.documents = [doc]
    window.copilot.documents = window.documents
    window._refresh_documents(0)
    window._select_document(0)
    return doc


def test_selecting_read_document_shows_preview(window, sample):
    doc = Document(sample)
    inspect_batch([doc], [], Event(), lambda *_args: None)
    window.documents = [doc]
    window.copilot.documents = window.documents
    window._refresh_documents(0)
    window._select_document(0)
    assert window.editor.document is doc
    assert window.drop_hint.isHidden()
    assert window.preview.source == doc.source
    assert window.preview.image is not None


@pytest.mark.parametrize(
    ("state", "message", "color", "background", "checkmark"),
    [
        (State.EXPORTED, "Hybrid geprüft: result.pdf", "#1b5e20", "#e8f5e9", True),
        (State.REVIEW, "Pflichtangabe fehlt.", "#8a4b08", "#fff3e0", False),
        (State.FAILED, "PDF/A-3b-Prüfung fehlgeschlagen.", "#b71c1c", "#ffebee", False),
    ],
)
def test_document_list_uses_state_colors_and_error_tooltip(
    window, sample, state, message, color, background, checkmark,
):
    doc = Document(sample, state=state, message=message)
    window.documents = [doc]
    window._refresh_documents(0)

    item = window.listing.item(0)
    assert item.foreground().color().name() == color
    assert item.background().color().name() == background
    assert item.toolTip() == message
    assert item.text().startswith("✓ ") is checkmark


def test_document_list_stays_yellow_for_invalid_totals_but_not_when_ready(window, sample, draft):
    doc = load_document(window, sample, draft)
    window.editor.confirm_unique()
    assert doc.state == State.APPROVABLE
    assert window.listing.item(0).background().color().name() != "#fff3e0"

    doc.draft.header["BT-109"] = Value("1", Origin("manual"), Status.CONFIRMED)
    doc.refresh_readiness()
    window._refresh_documents()
    assert doc.state == State.REVIEW
    assert doc.invalid_fields
    assert window.listing.item(0).background().color().name() == "#fff3e0"


@pytest.mark.parametrize("width", [750, 1440])
def test_main_actions_and_value_editor_remain_visible_above_fields(window, app, width):
    window.show()
    window.resize(width, 700)
    app.processEvents()
    assert window.pdf_stage.text() == "1  PDFs  →"
    assert window.assignment_stage.text() == "→  2  Zuweisungen  →"
    assert window.export_stage.text() == "→  3  Export"
    assert window.pdf_stage.objectName() == "workflowPdf"
    assert window.assignment_stage.objectName() == "workflowAssignment"
    assert window.export_stage.objectName() == "workflowExport"
    bar = window.editor.action_bar
    assignment_buttons = [window.editor.confirm_all_button, *window.editor.common_buttons]
    assert all(button.isVisible() and bar.rect().contains(button.geometry())
               for button in assignment_buttons)
    positions = [(button.y(), button.x()) for button in assignment_buttons]
    assert positions == sorted(set(positions))
    assert window.assignment_segment.x() - window.pdf_segment.geometry().right() - 1 >= 16
    assert window.open_button.isVisible()
    assert window.open_button.objectName() == "primaryAction"
    assert window.drop_hint.text() == "PDFs hier rein ziehen"
    assert window.drop_hint.isVisible()
    assert window.save_button.isVisible()
    assert window.open_button.parentWidget() is window.pdf_segment
    assert bar.parentWidget() is window.assignment_segment
    assert window.editor.parentWidget() is window.assignment_segment
    assert window.save_button.parentWidget() is window.export_segment
    assert window.preview.parentWidget() is window.export_segment
    assert window.pdf_stage.geometry().bottom() < window.open_button.geometry().top()
    assert window.assignment_stage.geometry().bottom() < bar.geometry().top()
    assert window.export_stage.geometry().bottom() < window.save_button.geometry().top()
    assert window.pdf_segment.width() == window.listing.width()
    assert window.assignment_segment.width() == window.editor.width()
    assert window.export_segment.width() == window.preview.width()
    assert window.open_button.geometry().bottom() < window.document_area.geometry().top()
    assert bar.geometry().bottom() < window.editor.geometry().top()
    assert window.save_button.geometry().bottom() < window.preview.geometry().top()
    rule_actions = {action.text() for action in window.rules_menu.actions()}
    assert "Regeln importieren…" in rule_actions
    assert "Regeln exportieren…" in rule_actions
    assert window.editor.value.geometry().bottom() < window.editor.fields.geometry().top()
    assert window.editor.confirm_all_button.objectName() == "primaryAction"
    assert window.save_button.objectName() == "primaryAction"
    assert not window.findChildren(QStatusBar)


def test_export_stage_is_grey_and_bulk_button_is_double_width(window, app):
    previous_style = app.styleSheet()
    try:
        app.setStyleSheet(STYLE)
        window.show()
        app.processEvents()
        assert window.export_stage.palette().color(QPalette.ColorRole.Window).name() == "#686e78"
        button = window.editor.confirm_all_button
        layout = window.editor.action_layout
        single_width = QPushButton.sizeHint(button).width()
        other_width = sum(action.sizeHint().width() + layout.spacing()
                          for action in window.editor.common_buttons)
        wide = other_width + 2 * single_width + 24
        window.resize(wide + 650, 700)
        window.splitter.setSizes([240, wide, 360])
        app.processEvents()
        assert button.text() == "Alle eindeutigen Vorschläge bestätigen"
        assert button.width() == 2 * single_width
        assert window.editor.action_bar.rect().contains(button.geometry())
        medium = other_width + single_width + 24
        window.splitter.setSizes([240, medium, window.splitter.width() - 240 - medium])
        app.processEvents()
        assert single_width <= button.width() < 2 * single_width
        assert button.y() == window.editor.common_buttons[0].y()
        window.resize(750, 700)
        app.processEvents()
        assert window.editor.action_bar.rect().contains(button.geometry())
    finally:
        app.setStyleSheet(previous_style)


def test_actions_disable_during_work_but_cancel_remains_available(window, app):
    window.show()
    window.resize(750, 700)
    app.processEvents()
    before = [button.isEnabled() for button in window.editor.common_buttons]
    window._set_busy(True)
    assert all(not button.isEnabled() for button in window.editor.common_buttons)
    assert not window.editor.confirm_all_button.isEnabled()
    assert not window.save_button.isEnabled()
    assert window.cancel_button.isVisible() and window.cancel_button.isEnabled()
    app.processEvents()
    assert window.cancel_button.parentWidget().rect().contains(window.cancel_button.geometry())
    assert all(window.editor.action_bar.rect().contains(button.geometry())
               for button in (*window.editor.common_buttons, window.editor.confirm_all_button))
    assert window.save_button.parentWidget().rect().contains(window.save_button.geometry())
    window.editor.pick_button.setEnabled(True)
    assert not window.editor.pick_button.isEnabled()
    window.editor.pick_button.setEnabled(before[1])
    window._set_busy(False)
    assert [button.isEnabled() for button in window.editor.common_buttons] == before
    assert window.editor.confirm_all_button.isEnabled()
    assert window.cancel_button.isHidden()


def test_preview_toolbar_text_contrast_for_enabled_and_disabled_controls(window, app):
    def luminance(color):
        channels = (color.redF(), color.greenF(), color.blueF())
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                  for value in channels]
        return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

    previous_style = app.styleSheet()
    previous_palette = app.palette()
    try:
        dark_palette = QPalette(previous_palette)
        dark_palette.setColor(QPalette.ColorRole.Button, QColor("#30313d"))
        dark_palette.setColor(QPalette.ColorRole.ButtonText, QColor("#ffffff"))
        app.setPalette(dark_palette)
        app.setStyleSheet(STYLE)
        for button in (window.preview.legend_button, window.preview.previous_button):
            button.ensurePolished()
            group = (QPalette.ColorGroup.Active if button.isEnabled()
                     else QPalette.ColorGroup.Disabled)
            palette = button.palette()
            foreground = luminance(palette.color(group, QPalette.ColorRole.ButtonText))
            background = luminance(palette.color(group, QPalette.ColorRole.Button))
            assert (max(foreground, background) + 0.05) / (min(foreground, background) + 0.05) >= 4.5
    finally:
        app.setStyleSheet(previous_style)
        app.setPalette(previous_palette)


def test_batch_approval_stays_unselected_and_readable_with_dark_palette(
    window, app, draft, tmp_path, monkeypatch
):
    previous_palette, previous_style = app.palette(), app.styleSheet()
    try:
        dark_palette = QPalette(previous_palette)
        dark_palette.setColor(QPalette.ColorRole.Window, QColor("#1a1b24"))
        dark_palette.setColor(QPalette.ColorRole.WindowText, QColor("#ffffff"))
        app.setPalette(dark_palette)
        configure_appearance(app)
        document = Document(tmp_path / "synthetic.pdf", draft=draft)
        observed = []

        def inspect_dialog(dialog):
            content = dialog.findChild(QScrollArea).widget()
            check = content.findChild(QCheckBox)
            content.ensurePolished()
            check.ensurePolished()
            assert not check.isChecked()
            assert content.palette().color(QPalette.ColorRole.Window).lightness() > 200
            assert check.palette().color(QPalette.ColorRole.WindowText).lightness() < 60
            observed.append(True)
            return QDialog.DialogCode.Rejected

        monkeypatch.setattr(QDialog, "exec", inspect_dialog)
        assert approve_batch(window, [(0, document)], "Test") == []
        assert observed
    finally:
        app.setStyleSheet(previous_style)
        app.setPalette(previous_palette)


def test_window_splitter_and_field_columns_persist_in_user_profile(app, tmp_path):
    first = DesktopWindow(tmp_path, tmp_path)
    first.show()
    app.processEvents()
    first.resize(750, 650)
    first.splitter.setSizes([260, 440, 600])
    first.editor.fields.setColumnWidth(0, 240)
    first.editor.fields.setColumnWidth(1, 150)
    first.editor.fields.sortByColumn(0, Qt.SortOrder.DescendingOrder)
    app.processEvents()
    sizes = first.splitter.sizes()
    geometry = first.saveGeometry()
    assert first.close()
    assert (tmp_path / "ui-settings.ini").is_file()
    settings = QSettings(str(tmp_path / "ui-settings.ini"), QSettings.Format.IniFormat)
    assert settings.value("window/geometry") == geometry

    second = DesktopWindow(tmp_path, tmp_path)
    try:
        second.show()
        app.processEvents()
        restored = second.splitter.sizes()
        assert all(abs(left / sum(restored) - right / sum(sizes)) < 0.05
                   for left, right in zip(restored, sizes))
        assert second.editor.fields.columnWidth(0) == 240
        assert second.editor.fields.columnWidth(1) == 150
        header = second.editor.fields.horizontalHeader()
        assert header.sortIndicatorSection() == 0
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    finally:
        second.close()


def test_legacy_column_sort_defaults_to_status_but_preserves_widths(app, tmp_path, sample, draft):
    first = DesktopWindow(tmp_path, tmp_path)
    first.editor.fields.setColumnWidth(0, 240)
    first.editor.fields.sortByColumn(1, Qt.SortOrder.AscendingOrder)
    assert first.close()
    settings = QSettings(str(tmp_path / "ui-settings.ini"), QSettings.Format.IniFormat)
    settings.remove("editor/columns_version")
    settings.sync()

    second = DesktopWindow(tmp_path, tmp_path)
    try:
        load_document(second, sample, draft)
        header = second.editor.fields.horizontalHeader()
        assert header.sortIndicatorSection() == 2
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        assert second.editor.fields.columnWidth(0) == 240
        assert second.editor.fields.item(0, 2).text() == "prüfen"
    finally:
        second.close()


def test_cancelled_close_does_not_save_ui_settings(window, tmp_path, monkeypatch):
    window.editor._editing = True
    monkeypatch.setattr(window.editor, "_confirm", lambda *_args: False)
    assert not window.close()
    assert not (tmp_path / "ui-settings.ini").exists()
    window.editor._editing = False


def test_invalid_saved_ui_state_warns_and_keeps_window_usable(app, tmp_path, monkeypatch):
    settings = QSettings(str(tmp_path / "ui-settings.ini"), QSettings.Format.IniFormat)
    settings.setValue("window/splitter", "invalid")
    settings.sync()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    widget = DesktopWindow(tmp_path, tmp_path)
    try:
        widget.show()
        app.processEvents()
        assert warnings and warnings[0][0] == "Oberflächeneinstellungen"
        assert widget.editor.fields.isVisible()
    finally:
        widget.close()


@pytest.mark.parametrize("kind", ["open", "multiple", "save", "directory", "cancel"])
def test_qt_file_dialog_selection_and_cancellation(app, tmp_path, kind):
    previous = QApplication.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    source = tmp_path / "synthetic.json"
    source.write_text("{}", encoding="utf-8")
    destination = tmp_path / "new.json"
    pdfs = [tmp_path / "one.pdf", tmp_path / "two.pdf"]
    for pdf in pdfs:
        pdf.write_bytes(b"synthetic")
    seen = []

    def choose():
        dialog = app.activeModalWidget()
        if not isinstance(dialog, QFileDialog):
            return
        seen.append(dialog.selectedNameFilter())
        if kind == "cancel":
            dialog.reject()
        else:
            if kind == "multiple":
                dialog.findChild(QLineEdit, "fileNameEdit").setText('"one.pdf" "two.pdf"')
            else:
                selected = source if kind == "open" else tmp_path if kind == "directory" else destination
                dialog.selectFile(str(selected))
            dialog.accept()
            QTimer.singleShot(
                1000, lambda: dialog.reject() if app.activeModalWidget() is dialog else None
            )

    try:
        QTimer.singleShot(0, choose)
        if kind in ("open", "cancel"):
            result, _ = QFileDialog.getOpenFileName(None, "Open", str(tmp_path), "JSON (*.json)")
            assert (Path(result) == source) if kind == "open" else result == ""
        elif kind == "multiple":
            results, _ = QFileDialog.getOpenFileNames(None, "Open", str(tmp_path), "PDF (*.pdf)")
            assert {Path(result) for result in results} == set(pdfs)
        elif kind == "save":
            result, _ = QFileDialog.getSaveFileName(None, "Save", str(tmp_path), "JSON (*.json)")
            assert Path(result) == destination
        else:
            result = QFileDialog.getExistingDirectory(None, "Directory", str(tmp_path))
            assert Path(result) == tmp_path
        assert len(seen) == 1
        if kind == "multiple":
            assert seen == ["PDF (*.pdf)"]
        elif kind != "directory":
            assert seen == ["JSON (*.json)"]
    finally:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, previous)


def test_dropped_pdf_uses_batch_inspection_path(window, sample, monkeypatch):
    seen = []
    monkeypatch.setattr(window, "load_paths", lambda paths: seen.append(paths))
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(sample))])
    event = QDropEvent(
        QPointF(1, 1), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    window.dropEvent(event)
    assert seen == [(sample,)]


def test_save_cancel_does_not_confirm_suggestions(window, sample, draft, monkeypatch):
    doc = load_document(window, sample, draft)
    before = deepcopy(doc.draft)

    class CancelPreview:
        DialogCode = QDialog.DialogCode

        def __init__(self, *_args):
            pass

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr("e_rechnung.qt_review.SavePreviewDialog", CancelPreview)
    window._save_selected()
    assert doc.draft == before
    assert doc.state != State.EXPORTED


def test_output_name_dialog_retries_invalid_name_and_accepts_cancel(window, tmp_path, monkeypatch):
    choices = iter([("../outside.pdf", True), ("other.pdf", True), ("", False)])
    warnings = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args: next(choices))
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(True))
    answer = Queue()
    window._output_name_dialog(tmp_path / "output.pdf", answer)
    assert answer.get_nowait() == ("other.pdf", False)
    assert warnings == [True]
    window._output_name_dialog(tmp_path / "output.pdf", answer)
    assert answer.get_nowait() == (None, False)


def test_output_name_dialog_confirms_registered_replacement(window, tmp_path, monkeypatch):
    from e_rechnung.pdf import ExistingOutput, OutputOverwrite

    existing = ExistingOutput(tmp_path / "output.pdf", (1, 2, 3, 4, 5))
    monkeypatch.setattr("e_rechnung.qt_desktop.registered_output", lambda *_args: existing)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    answer = Queue()
    window._output_name_dialog(tmp_path / "output.pdf", answer)
    assert answer.get_nowait() == (OutputOverwrite(existing), False)


def test_confirmed_preview_still_runs_export_gates(window, sample, draft, tmp_path, monkeypatch):
    doc = load_document(window, sample, draft)
    calls = []

    class AcceptPreview:
        DialogCode = QDialog.DialogCode

        def __init__(self, *_args):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr("e_rechnung.qt_review.SavePreviewDialog", AcceptPreview)
    monkeypatch.setattr(PdfTools, "discover", lambda _path: "tools")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: str(tmp_path))
    monkeypatch.setattr(window, "_export", lambda *args: calls.append(args))
    window._save_selected()
    assert doc.draft.header["BT-2"].status == Status.CONFIRMED
    assert doc.state == State.APPROVABLE
    assert calls == [([(0, doc)], tmp_path, "tools", False)]


def test_confirm_unique_confirms_each_selected_pdf_and_leaves_conflicts_open(
    window, sample, draft, tmp_path, monkeypatch,
):
    first = load_document(window, sample, draft)
    unselected, ambiguous = deepcopy(first), deepcopy(first)
    unselected.path = tmp_path / "unselected.pdf"
    ambiguous.path = tmp_path / "ambiguous.pdf"
    ambiguous.review.header["BT-2"] = FieldReview(Status.SUGGESTED, (
        Candidate("2026-11-06", Origin("label", 1), 1, "synthetic"),
    ))
    ambiguous.draft.header.pop("BT-1")
    ambiguous.review.header["BT-1"] = FieldReview(Status.AMBIGUOUS, (
        Candidate("SYN-A", Origin("label", 1), 1, "synthetic"),
        Candidate("SYN-B", Origin("label", 1), 1, "synthetic"),
    ))
    unreadable = Document(tmp_path / "unreadable.pdf", state=State.FAILED)
    window.documents.extend((unselected, ambiguous, unreadable))
    window._refresh_documents(0)
    window.listing.item(3).setSelected(True)
    window.listing.item(2).setSelected(True)
    window.listing.setCurrentRow(2, QItemSelectionModel.SelectionFlag.NoUpdate)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: pytest.fail("Extra approval dialog"))

    window.editor.confirm_all_button.click()

    assert first.draft.header["BT-2"] == Value("2026-11-05", Origin("label", 1), Status.CONFIRMED)
    assert ambiguous.draft.header["BT-2"] == Value("2026-11-06", Origin("label", 1), Status.CONFIRMED)
    assert "BT-2" not in unselected.draft.header
    assert "BT-1" not in ambiguous.draft.header
    assert [doc.state for doc in window.documents] == [
        State.APPROVABLE, State.REVIEW, State.REVIEW, State.FAILED,
    ]
    assert window._selected_document_rows() == [0, 2, 3]
    assert window.listing.currentRow() == 2 and window.editor.document is ambiguous
    assert window.editor.toast.message.text() == (
        "2 eindeutige Vorschläge in 2 Belegen bestätigt. 1 Beleg ohne lesbaren Text übersprungen."
    )


def test_save_selected_exports_only_ready_pdfs_in_multi_selection(window, sample, draft, tmp_path, monkeypatch):
    first = load_document(window, sample, draft)
    window.editor.confirm_unique()
    for name in ("unselected", "needs-review", "also-ready"):
        doc = deepcopy(first)
        doc.path = tmp_path / f"{name}.pdf"
        doc.path.write_bytes(sample.read_bytes())
        doc.source, _ = PdfSource.open(doc.path)
        if name == "needs-review":
            doc.draft.header.pop("BT-2")
            doc.refresh_readiness()
        window.documents.append(doc)
    window._refresh_documents(0)
    window.show()
    QApplication.processEvents()
    for index in (2, 3):
        point = window.listing.visualItemRect(window.listing.item(index)).center()
        QTest.mouseClick(window.listing.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
                         point)
    window._refresh_documents()
    assert window.listing.currentRow() == 3
    assert sorted(index.row() for index in window.listing.selectedIndexes()) == [0, 2, 3]

    exported, summaries, folders = [], [], []

    def fake_export(source, _draft, destination, _validator, **kwargs):
        assert destination == tmp_path
        assert kwargs["review"] is None and kwargs["choose_name"] is None
        exported.append(source.path.name)
        return SimpleNamespace(
            path=destination / f"{source.path.stem}.zugferd.pdf",
            xml=SimpleNamespace(
                profile_warnings=("PEPPOL-EN16931-R008",) if source.path == sample else (), cen_warnings=(),
            ),
        )

    monkeypatch.setattr("e_rechnung.qt_export.export", fake_export)
    monkeypatch.setattr("e_rechnung.qt_review.SavePreviewDialog", lambda *_: pytest.fail("Single-file preview"))
    monkeypatch.setattr("e_rechnung.qt_review.approve_batch", lambda *_: pytest.fail("Extra approval dialog"))
    monkeypatch.setattr(PdfTools, "discover", lambda _path: "tools")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: folders.append(True) or str(tmp_path))
    monkeypatch.setattr(window, "_run", lambda task: task())
    monkeypatch.setattr(QMessageBox, "exec", lambda dialog: summaries.append((dialog.text(), dialog.detailedText())))

    window.save_button.click()
    window._drain()

    assert sorted(exported) == sorted([sample.name, "also-ready.pdf"])
    assert folders == [True]
    assert [doc.state for doc in window.documents] == [
        State.EXPORTED, State.APPROVABLE, State.REVIEW, State.EXPORTED,
    ]
    assert len(summaries) == 1
    heading, details = summaries[0]
    assert "1 übersprungen" in heading and "needs-review.pdf" in details
    assert "PEPPOL-EN16931-R008" in details and first.xml == "bestanden mit Warnungen"
    assert window.export_progress.isHidden()
    assert window.export_progress.bar.maximum() == window.export_progress.bar.value() == 2


def test_pdf_import_shows_busy_then_clears_progress(window, sample, monkeypatch):
    tasks = []
    monkeypatch.setattr(window, "_run", tasks.append)
    window.load_paths((sample,))
    assert not window.import_progress.isHidden()
    assert window.import_progress.bar.maximum() == 0
    assert "PDF wird eingelesen" in window.import_progress.message.text()
    tasks[0]()
    window._drain()
    assert window.import_progress.bar.value() == 1
    window._finished()
    assert window.import_progress.isHidden()


@pytest.mark.parametrize("cancel", [False, True])
def test_batch_import_animates_until_finished_and_selects_all_on_completion(
    window, sample, tmp_path, monkeypatch, cancel,
):
    second = tmp_path / "synthetic-second.pdf"
    second.write_bytes(sample.read_bytes())
    start, first_reported, finish = Event(), Event(), Event()

    def inspect_in_stages(documents, learned, canceled, notify, imports, preferences):
        assert start.wait(5)
        inspect_batch(documents[:1], learned, canceled, notify, imports, preferences)
        first_reported.set()
        assert finish.wait(5)
        inspect_batch(
            documents[1:], learned, canceled, lambda index, doc: notify(index + 1, doc),
            imports, preferences,
        )

    monkeypatch.setattr("e_rechnung.qt_desktop.inspect_batch", inspect_in_stages)
    window.show()
    assert not window.select_all_button.isEnabled()
    window.load_paths((sample, second))
    worker = window.worker
    assert worker is not None
    try:
        progress = window.import_progress
        assert progress.isVisible() and progress.bar.maximum() == 0
        assert progress.message.text().startswith("Datei 1 von 2:")
        assert not window.select_all_button.isEnabled()
        start.set()
        assert first_reported.wait(5)
        window._drain()
        assert progress.isVisible() and progress.bar.maximum() == 0
        assert progress.message.text().startswith("Datei 2 von 2:")
        assert window.preview.source is None
        if cancel:
            window.cancel_button.click()
    finally:
        start.set()
        finish.set()
        worker.join(6)
        window._drain()

    assert window.worker is None and window.import_progress.isHidden()
    assert window.select_all_button.isEnabled()
    assert window.listing.currentRow() == 0 and window.preview.source == window.documents[0].source
    assert window._selected_document_rows() == ([0] if cancel else [0, 1])
    window.listing.setCurrentRow(1, QItemSelectionModel.SelectionFlag.ClearAndSelect)
    window.select_all_button.click()
    assert window._selected_document_rows() == [0, 1]
    assert window.listing.currentRow() == 1


def test_failed_preview_cannot_be_confirmed(window, sample, draft, monkeypatch):
    doc = load_document(window, sample, draft)
    dialog = SavePreviewDialog(doc, [], window)
    dialog.preview.image = None
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    dialog._accept_if_rendered()
    assert dialog.result() != QDialog.DialogCode.Accepted
    dialog.close()


def test_refused_unconfirmed_edit_keeps_selected_document(window, sample, draft, monkeypatch):
    first = load_document(window, sample, draft)
    second = deepcopy(first)
    window.documents.append(second)
    window._refresh_documents(0)
    window.editor._editing = True
    monkeypatch.setattr(window.editor, "_confirm", lambda *_args: False)
    window.listing.setCurrentRow(1)
    assert window.listing.currentRow() == 0
    assert window.editor.document is first
    assert window.preview.source is first.source
    window.editor._editing = False


def test_refused_unconfirmed_edit_keeps_batch(window, sample, draft, monkeypatch):
    first = load_document(window, sample, draft)
    window.editor._editing = True
    monkeypatch.setattr(window.editor, "_confirm", lambda *_args: False)
    window.load_paths((sample,))
    assert window.documents == [first]
    assert window.worker is None
    window.editor._editing = False


@pytest.mark.parametrize("operation", ["ai_mapping", "copilot_setup"])
def test_refused_unconfirmed_edit_prevents_copilot_operation(
    window, sample, draft, monkeypatch, operation
):
    doc = load_document(window, sample, draft)
    window.editor._editing = True
    monkeypatch.setattr(window.editor, "_confirm", lambda *_args: False)
    calls = []
    monkeypatch.setattr(window.copilot, operation, lambda: calls.append(True))
    getattr(window, operation)()
    assert not calls
    assert window.editor.document is doc
    assert window.editor._editing
    window.editor._editing = False
