"""Synthetic Qt Copilot integration tests."""

import os
from pathlib import Path
from threading import Event

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QEventLoop, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from e_rechnung.ai import (
    CopilotContextLimit, CopilotDeviceCode, CopilotResponseError, CopilotTimeout, VisualSuggestion,
)
from e_rechnung.batch import Document
from e_rechnung.extract import geometry, proposals
from e_rechnung.invoice import InvoiceError, Status
from e_rechnung.mappings import RuleStore, parse_mapping
from e_rechnung.pdf import PdfSource
from e_rechnung.qt_copilot import CopilotController


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def doc(sample):
    source, raw = PdfSource.open(sample)
    document = Document(sample, source=source, rows=geometry(raw))
    document.apply_review(proposals(document.rows, []))
    return document


@pytest.fixture
def ui(app, tmp_path, monkeypatch):
    parent = QWidget()
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args[2]))
    yield parent, RuleStore(tmp_path / "rules.db"), errors
    if shiboken6.isValid(parent):
        parent.close()
        parent.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def wait_finished(controller):
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    controller.finished.connect(loop.quit)
    timer.start(10000)
    loop.exec()
    assert timer.isActive(), "worker did not finish"
    timer.stop()


def test_declined_consent_never_transmits(doc, ui, monkeypatch):
    parent, store, _ = ui
    prompts = []

    def decline(*args):
        prompts.append(args)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", decline)
    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch",
                        lambda *a: pytest.fail("transmission without consent"))
    other = Document(doc.path, source=doc.source, rows=doc.rows, review=doc.review)
    unreviewed = Document(doc.path)
    controller = CopilotController(parent, [doc, other, unreviewed], store, lambda _: None)
    controller.ai_mapping()
    assert not controller.busy
    _, title, text, buttons, default = prompts[0]
    assert title == "KI-Zuordnung für den Stapel"
    assert "2 PDFs" in text
    assert "Anlagenseiten" in text
    assert "Text" in text and "Seitenbilder" in text and "Bildanhänge" in text
    assert "gemeinsamen" in text and "Kontext" in text and "Regeln" in text
    assert "Teilstapeln von höchstens 5 PDFs" in text
    assert "GitHub Copilot" in text
    assert "Nicht verarbeitbare PDFs: 1" in text
    assert buttons == QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
    assert default == QMessageBox.StandardButton.No


def test_suggestions_remain_unconfirmed_and_sources_unchanged(doc, ui, monkeypatch):
    parent, store, errors = ui
    original = doc.path.read_bytes()
    changed = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(
        "e_rechnung.qt_copilot.suggest_visual_batch",
        lambda inputs, cancel, progress: (
            VisualSuggestion(None, (), {"BT-44": "Synthetic buyer"}, ()),
        ),
    )
    controller = CopilotController(parent, [doc], store, changed.append)
    controller.ai_mapping()
    wait_finished(controller)
    assert doc.review.header["BT-44"].state == Status.SUGGESTED
    assert doc.review.header["BT-44"].candidates[0].source.kind == "ai"
    assert "BT-44" not in doc.draft.header
    assert doc.path.read_bytes() == original
    assert store.list() == []
    assert changed == [doc]
    assert not errors


def test_batch_rule_reused_for_other_document(doc, ui, monkeypatch):
    parent, store, errors = ui
    second = Document(doc.path, source=doc.source, rows=doc.rows)
    second.apply_review(proposals(second.rows, []))
    mapping = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr("e_rechnung.qt_copilot.rule_gaps", lambda rows, rule: 0)
    monkeypatch.setattr(
        "e_rechnung.qt_copilot.suggest_visual_batch",
        lambda *args: (VisualSuggestion(mapping, (), {}, ()), VisualSuggestion(None, (), {}, ())),
    )
    controller = CopilotController(parent, [doc, second], store, lambda _: None)
    controller.ai_mapping()
    wait_finished(controller)
    assert doc.imported == second.imported == mapping
    assert any("anderen Stapel" in note for note in second.review.notes)
    assert not errors


def test_cancel_discards_results(doc, ui, monkeypatch):
    parent, store, errors = ui
    entered, release = Event(), Event()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def suggest(*args):
        entered.set()
        assert release.wait(5)
        return (VisualSuggestion(None, (), {"BT-44": "Synthetic buyer"}, ()),)

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", suggest)
    controller = CopilotController(parent, [doc], store, lambda _: pytest.fail("changed"))
    old_review = doc.review
    controller.ai_mapping()
    assert entered.wait(5)
    assert "KI-Zuordnung wird vorbereitet" in controller._dialog.labelText()
    controller.cancel()
    assert "Vorgang wird abgebrochen" in controller._dialog.labelText()
    release.set()
    wait_finished(controller)
    assert doc.review is old_review
    assert not errors


def test_changed_document_or_original_is_not_updated(doc, ui, monkeypatch):
    parent, store, errors = ui
    entered, release = Event(), Event()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def suggest(*args):
        entered.set()
        assert release.wait(5)
        return (VisualSuggestion(None, (), {"BT-44": "Synthetic buyer"}, ()),)

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", suggest)
    controller = CopilotController(parent, [doc], store, lambda _: pytest.fail("changed"))
    controller.ai_mapping()
    assert entered.wait(5)
    doc.path.write_bytes(b"synthetic modified")
    release.set()
    wait_finished(controller)
    assert errors == [
        "KI-Vorschlag für Stapelbeleg(e) 1 konnte nicht übernommen werden. Beleg erneut prüfen."
    ]
    assert "BT-44" not in doc.draft.header


def test_worker_errors_are_visible_without_sensitive_text(doc, ui, monkeypatch, caplog):
    parent, store, errors = ui
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def fail(*args):
        raise InvoiceError("PRIVATE-INVOICE-TOKEN")

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", fail)
    controller = CopilotController(parent, [doc], store, lambda _: None)
    controller.ai_mapping()
    wait_finished(controller)
    assert errors == ["Copilot-Vorgang fehlgeschlagen. Bitte Anmeldung und Verbindung prüfen."]
    assert "PRIVATE-INVOICE-TOKEN" not in str(errors) + caplog.text


@pytest.mark.parametrize(("error", "expected"), [
    (CopilotContextLimit, "Textkontext des Stapels ist zu groß"),
    (CopilotResponseError, "Antwort konnte nicht als vollständiger Stapel verarbeitet werden"),
    (CopilotTimeout, "Zeitlimit für einen Teilstapel erreicht"),
])
def test_mapping_errors_give_safe_actionable_reasons(doc, ui, monkeypatch, caplog, error, expected):
    parent, store, errors = ui
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def fail(*_args):
        raise error("PRIVATE-INVOICE-TOKEN")

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", fail)
    controller = CopilotController(parent, [doc], store, lambda _: None)
    controller.ai_mapping()
    wait_finished(controller)
    assert len(errors) == 1 and expected in errors[0]
    assert "PRIVATE-INVOICE-TOKEN" not in str(errors) + caplog.text


def test_mapping_progress_shows_phase_elapsed_time_and_cancellation(doc, ui, monkeypatch):
    parent, store, _ = ui
    entered, release = Event(), Event()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def suggest(_inputs, _cancel, progress):
        progress("PDF-Seitenbilder werden vorbereitet: 1/1…")
        entered.set()
        assert release.wait(5)
        return (VisualSuggestion(None, (), {"BT-44": "Synthetic buyer"}, ()),)

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", suggest)
    controller = CopilotController(parent, [doc], store, lambda _: None)
    controller.ai_mapping()
    assert entered.wait(5)
    for _ in range(100):
        QTest.qWait(10)
        if "PDF-Seitenbilder" in controller._dialog.labelText():
            break
    assert "PDF-Seitenbilder werden vorbereitet: 1/1" in controller._dialog.labelText()
    assert "Vergangene Zeit:" in controller._dialog.labelText()
    controller.cancel()
    controller._show_progress("Veralteter Fortschritt")
    assert "Vorgang wird abgebrochen" in controller._dialog.labelText()
    release.set()
    wait_finished(controller)
    assert not controller._progress_timer.isActive()
    assert "BT-44" not in doc.draft.header


def test_abort_failure_is_visible_even_after_cancellation(doc, ui, monkeypatch):
    from e_rechnung.ai import CopilotAbortError

    parent, store, errors = ui
    entered, release = Event(), Event()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def fail(*args):
        entered.set()
        assert release.wait(5)
        raise CopilotAbortError("sensitive content")

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", fail)
    controller = CopilotController(parent, [doc], store, lambda _: None)
    controller.ai_mapping()
    assert entered.wait(5)
    controller.cancel()
    release.set()
    wait_finished(controller)
    assert errors
    assert "sensitive content" not in str(errors)


def test_removed_document_is_not_updated(doc, ui, monkeypatch):
    parent, store, errors = ui
    entered, release = Event(), Event()
    documents = [doc]
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def suggest(*args):
        entered.set()
        assert release.wait(5)
        return (VisualSuggestion(None, (), {"BT-44": "Synthetic buyer"}, ()),)

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", suggest)
    controller = CopilotController(parent, documents, store, lambda _: pytest.fail("changed"))
    controller.ai_mapping()
    assert entered.wait(5)
    documents.clear()
    release.set()
    wait_finished(controller)
    assert "BT-44" not in doc.draft.header
    assert not errors


def test_edited_document_is_not_overwritten(doc, ui, monkeypatch):
    parent, store, errors = ui
    entered, release = Event(), Event()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def suggest(*args):
        entered.set()
        assert release.wait(5)
        return (VisualSuggestion(None, (), {"BT-44": "Synthetic buyer"}, ()),)

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", suggest)
    controller = CopilotController(parent, [doc], store, lambda _: pytest.fail("changed"))
    controller.ai_mapping()
    assert entered.wait(5)
    doc.ignored.add("BT-44")
    release.set()
    wait_finished(controller)
    assert "BT-44" in doc.ignored
    assert errors


def test_parent_destruction_cancels_worker_and_prevents_delivery(doc, ui, monkeypatch):
    parent, store, _ = ui
    entered, release = Event(), Event()
    cancellation = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)

    def suggest(inputs, cancel, progress):
        entered.set()
        assert release.wait(5)
        cancellation.append(cancel.is_set())
        return (VisualSuggestion(None, (), {"BT-44": "Synthetic buyer"}, ()),)

    monkeypatch.setattr("e_rechnung.qt_copilot.suggest_visual_batch", suggest)
    controller = CopilotController(parent, [doc], store, lambda _: pytest.fail("changed"))
    controller.ai_mapping()
    assert entered.wait(5)
    worker = controller._worker
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    worker.finished.connect(loop.quit)
    parent.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    release.set()
    timer.start(10000)
    loop.exec()
    assert timer.isActive()
    assert cancellation == [True]
    assert "BT-44" not in doc.draft.header


def test_login_displays_device_code_and_finishes(ui, monkeypatch):
    parent, store, errors = ui
    flow = CopilotDeviceCode("ABCD-1234", "https://github.com/login/device", 900)
    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_is_authenticated", lambda: False)
    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_device_login",
                        lambda cancel, show: show(flow))
    controller = CopilotController(parent, [], store, lambda _: None)
    controller.copilot_setup()
    assert controller._dialog.windowTitle() == "GitHub-Geräteanmeldung"
    assert controller._open_button.text() == "GitHub-Anmeldung öffnen"
    wait_finished(controller)
    assert controller.signed_in
    assert not errors


def wait_existing_account(controller):
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    controller._worker.existing_account.connect(loop.quit)
    timer.start(10000)
    loop.exec()
    assert timer.isActive(), "existing account prompt did not appear"
    timer.stop()


def test_existing_copilot_account_can_be_used_without_new_login(ui, monkeypatch):
    parent, store, errors = ui
    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_is_authenticated", lambda: True)
    monkeypatch.setattr(
        "e_rechnung.qt_copilot.copilot_device_login",
        lambda *_: pytest.fail("Existing account should not trigger another device flow"),
    )
    controller = CopilotController(parent, [], store, lambda _: None)
    controller.copilot_setup()
    wait_existing_account(controller)
    assert not controller._existing_button.isHidden()
    assert not controller._reauth_button.isHidden()
    controller._existing_button.click()
    wait_finished(controller)
    assert controller.signed_in
    assert not errors


def test_existing_copilot_account_can_still_be_reauthenticated(ui, monkeypatch):
    parent, store, errors = ui
    calls = []
    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_is_authenticated", lambda: True)
    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_device_login",
                        lambda _cancel, _show: calls.append("device_login"))
    controller = CopilotController(parent, [], store, lambda _: None)
    controller.copilot_setup()
    wait_existing_account(controller)
    controller._reauth_button.click()
    wait_finished(controller)
    assert calls == ["device_login"]
    assert controller.signed_in
    assert not errors


def test_cancel_existing_account_choice_does_not_sign_in(ui, monkeypatch):
    parent, store, errors = ui
    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_is_authenticated", lambda: True)
    controller = CopilotController(parent, [], store, lambda _: None)
    controller.copilot_setup()
    wait_existing_account(controller)
    controller.cancel()
    wait_finished(controller)
    assert not controller.signed_in
    assert not errors


def test_status_check_failure_does_not_start_device_login(ui, monkeypatch, caplog):
    parent, store, errors = ui

    def fail():
        raise InvoiceError("PRIVATE-INVOICE-TOKEN")

    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_is_authenticated", fail)
    monkeypatch.setattr(
        "e_rechnung.qt_copilot.copilot_device_login",
        lambda *_: pytest.fail("A failed status check must not start a device flow"),
    )
    controller = CopilotController(parent, [], store, lambda _: None)
    controller.copilot_setup()
    wait_finished(controller)
    assert len(errors) == 1 and "Anmeldestatus konnte nicht geprüft werden" in errors[0]
    assert "PRIVATE-INVOICE-TOKEN" not in str(errors) + caplog.text


@pytest.mark.parametrize(("message", "expected"), [
    ("GitHub-Anmeldung erfordert unverschlüsselte Token-Speicherung; diese wird nicht automatisch erlaubt.",
     "Eine unverschlüsselte Speicherung wird nicht automatisch erlaubt."),
    ("PRIVATE-INVOICE-TOKEN", "Die GitHub-Geräteanmeldung ist fehlgeschlagen."),
])
def test_login_failures_are_actionable_and_do_not_leak_details(ui, monkeypatch, caplog, message, expected):
    parent, store, errors = ui
    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_is_authenticated", lambda: False)

    def fail(*_args):
        raise InvoiceError(message)

    monkeypatch.setattr("e_rechnung.qt_copilot.copilot_device_login", fail)
    controller = CopilotController(parent, [], store, lambda _: None)
    controller.copilot_setup()
    wait_finished(controller)
    assert len(errors) == 1 and expected in errors[0]
    assert "PRIVATE-INVOICE-TOKEN" not in str(errors) + caplog.text


def test_existing_line_notice_uses_german_umlauts(doc, draft, ui, monkeypatch):
    parent, store, errors = ui
    doc.draft = draft
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(
        "e_rechnung.qt_copilot.suggest_visual_batch",
        lambda *args: (VisualSuggestion(None, (), {}, ()),),
    )
    controller = CopilotController(parent, [doc], store, lambda _: None)
    controller.ai_mapping()
    wait_finished(controller)
    assert "Bestehende Positionen bleiben unverändert; KI-Tabelle prüfen." in doc.review.notes
    assert not errors
