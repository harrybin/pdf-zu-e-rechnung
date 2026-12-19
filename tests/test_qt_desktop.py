"""Synthetic integration checks for the Qt review workflow."""

import os
from copy import deepcopy
from pathlib import Path
from threading import Event

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QPointF, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDropEvent, QPalette
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QLineEdit, QMessageBox, QScrollArea,
)

from e_rechnung.batch import Document, State, inspect_batch
from e_rechnung.extract import Candidate, FieldReview, Review
from e_rechnung.invoice import Origin, Status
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
    assert window.preview.source == doc.source
    assert window.preview.image is not None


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
