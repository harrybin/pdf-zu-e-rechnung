"""Qt Copilot login and consent-gated, unconfirmed batch suggestions.

Keep the controller alive with the window. Call ai_mapping() or copilot_setup();
on_changed(document) runs on the GUI thread after each successfully updated document.
finished is emitted after each background operation; cancel() discards pending results.
"""

import logging
import webbrowser
from copy import deepcopy
from threading import Event

from PySide6.QtCore import QElapsedTimer, QObject, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QVBoxLayout,
)

from .ai import (
    CopilotAbortError, CopilotContextLimit, CopilotResponseError, CopilotTimeout, VisualInput,
    copilot_device_login, copilot_is_authenticated, suggest_visual_batch,
)
from .extract import Review, apply_line_defaults, matches, merge_ai_suggestions, proposals, rule_gaps
from .invoice import Draft, InvoiceError
from .mappings import mapping_bytes

logger = logging.getLogger(__name__)
_running = set()
LOGIN_FAILURES = {
    "GitHub-Geräteanmeldung ist derzeit nicht verfügbar.": "verification_unavailable",
    "GitHub-Anmeldung benötigt weitere Eingaben.": "interaction_required",
    "GitHub-Konto wurde nicht gespeichert.": "storage_declined",
    "GitHub-Anmeldung wurde durch eine Organisationsrichtlinie abgelehnt.": "tenant_denied",
    "GitHub-Anmeldung ist nicht verfügbar.": "unavailable",
    "GitHub-Anmeldung erfordert unverschlüsselte Token-Speicherung; "
    "diese wird nicht automatisch erlaubt.": "plaintext_storage",
}
MAPPING_FAILURE_CODES = {
    CopilotContextLimit: "context_limit",
    CopilotResponseError: "response_invalid",
    CopilotTimeout: "timeout",
}
FAILURE_MESSAGES = {
    "verification_unavailable": "GitHub-Geräteanmeldung ist derzeit nicht verfügbar. Später erneut versuchen.",
    "interaction_required": "GitHub-Anmeldung benötigt weitere Eingaben. Anmeldung erneut versuchen.",
    "storage_declined": "Das GitHub-Konto wurde nicht gespeichert. Anmeldung erneut versuchen.",
    "tenant_denied": "Eine Organisationsrichtlinie hat die GitHub-Anmeldung abgelehnt.",
    "unavailable": "GitHub-Anmeldung ist derzeit nicht verfügbar.",
    "plaintext_storage": "Die sichere Speicherung der Anmeldung ist nicht verfügbar. "
                         "Eine unverschlüsselte Speicherung wird nicht automatisch erlaubt.",
    "login_failed": "Die GitHub-Geräteanmeldung ist fehlgeschlagen. Falls bereits eine Anmeldung "
                    "besteht, diese im Anmeldedialog auswählen; andernfalls später erneut versuchen.",
    "status_failed": "Der Copilot-Anmeldestatus konnte nicht geprüft werden. "
                     "Verbindung und SDK-Laufzeit prüfen und erneut versuchen.",
    "context_limit": "Der Textkontext des Stapels ist zu groß. "
                     "Weniger PDFs gleichzeitig auswählen und erneut versuchen.",
    "response_invalid": "Die Copilot-Antwort konnte nicht als vollständiger Stapel verarbeitet werden. "
                        "Erneut versuchen oder weniger PDFs gleichzeitig auswählen.",
    "timeout": "Copilot hat das Zeitlimit für einen Teilstapel erreicht. "
               "Erneut versuchen oder weniger PDFs gleichzeitig auswählen.",
}


class _Worker(QThread):
    result = Signal(object)
    device_code = Signal(object)
    existing_account = Signal()
    failure = Signal(str)
    progress = Signal(str)

    def __init__(self, mode, cancel, inputs=()):
        super().__init__()
        self.mode, self.cancel_event, self.inputs = mode, cancel, inputs
        self.login_decision = Event()
        self.reauthenticate = False

    def choose_account(self, reauthenticate):
        self.reauthenticate = reauthenticate
        self.login_decision.set()

    def run(self):
        stage = "status"
        try:
            if self.mode == "login":
                if copilot_is_authenticated():
                    if self.cancel_event.is_set():
                        return
                    self.existing_account.emit()
                    while not self.login_decision.wait(.1):
                        if self.cancel_event.is_set():
                            return
                    if self.cancel_event.is_set():
                        return
                    if not self.reauthenticate:
                        self.result.emit(None)
                        return
                stage = "device_login"
                copilot_device_login(self.cancel_event, self.device_code.emit)
                self.result.emit(None)
            else:
                self.result.emit(suggest_visual_batch(self.inputs, self.cancel_event, self.progress.emit))
        except Exception as exc:
            # Provider errors can contain prompts, tokens, paths or invoice data.
            code = (("status_failed" if stage == "status"
                     else LOGIN_FAILURES.get(str(exc), "login_failed"))
                    if self.mode == "login" and isinstance(exc, InvoiceError)
                    and not isinstance(exc, CopilotAbortError) else type(exc).__name__)
            if self.mode != "login":
                code = MAPPING_FAILURE_CODES.get(type(exc), code)
            logger.error("copilot_worker_error operation=%s type=%s code=%s",
                         self.mode, type(exc).__name__, code)
            self.failure.emit(code)


def _snapshot(doc):
    return deepcopy((
        doc.path, doc.rows, doc.review, doc.draft, doc.imported, doc.manual_mappings,
        doc.ignored, doc.learned_ignored, doc.empty_ignored, doc.state,
    ))


class CopilotController(QObject):
    """Owns the Qt interaction; documents and store remain owned by the caller."""

    finished = Signal()

    def __init__(self, parent, documents, store, on_changed):
        super().__init__(parent)
        self.parent_window = parent
        self.documents = documents
        self.store = store
        self.on_changed = on_changed
        self.signed_in = False
        self._worker = None
        self._dialog = None
        self._cancel = None
        self._entries = ()
        self._rules = ()
        self._flow = None
        self._progress_clock = QElapsedTimer()
        self._progress_text = ""
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(1000)
        self._progress_timer.timeout.connect(self._refresh_progress)

    @property
    def busy(self):
        return self._worker is not None

    def _error(self, text):
        QMessageBox.warning(self.parent_window, "GitHub Copilot", text)

    def cancel(self):
        """Request cooperative cancellation and suppress all subsequent results."""
        if self._cancel is not None:
            self._cancel.set()
        if isinstance(self._dialog, QProgressDialog):
            self._progress_text = "Vorgang wird abgebrochen…"
            self._refresh_progress()

    def _start(self, mode, inputs=()):
        self._cancel = Event()
        cancel = self._cancel
        self.parent_window.destroyed.connect(cancel.set)
        worker = _Worker(mode, cancel, inputs)
        self._worker = worker
        _running.add(worker)
        worker.result.connect(self._result)
        worker.failure.connect(self._failed)
        worker.progress.connect(self._show_progress)
        worker.device_code.connect(self._show_flow)
        worker.existing_account.connect(self._show_existing_account)
        worker.finished.connect(self._finished)
        worker.finished.connect(lambda: _running.discard(worker))
        worker.start()

    def ai_mapping(self):
        """Ask for permission for this batch, then start a single background request."""
        if self.busy:
            self._error("Zuerst den laufenden Vorgang beenden.")
            return
        try:
            rules = deepcopy([mapping for _, mapping in self.store.list()])
            entries = tuple((doc, doc.source, _snapshot(doc)) for doc in self.documents
                            if doc.source is not None and doc.review is not None)
            inputs = tuple(
                VisualInput(source, snapshot[1], tuple(
                    mapping for mapping in (*snapshot[5].values(), *rules)
                    if matches(snapshot[1], mapping)
                ))
                for _, source, snapshot in entries
            )
        except Exception as exc:
            logger.error("copilot_prepare_error type=%s", type(exc).__name__)
            self._error("KI-Zuordnung konnte nicht vorbereitet werden.")
            return
        if not inputs:
            self._error("Zuerst mindestens ein PDF mit lesbarem Text laden.")
            return
        answer = QMessageBox.question(
            self.parent_window, "KI-Zuordnung für den Stapel",
            f"Der Text aller Seiten von {len(inputs)} PDFs, einschließlich etwaiger Anlagenseiten, "
            "wird zusammen mit passenden Regeln in Teilstapeln von höchstens 5 PDFs "
            "an GitHub Copilot gesendet. Jeder Teilstapel hat einen gemeinsamen Kontext. "
            "Falls unterstützt, werden auch Seitenbilder einschließlich Anlagenseiten als "
            "Bildanhänge übertragen. "
            "Dürfen diese Daten übertragen werden? Nur zustimmen, wenn die Übertragung zulässig ist. "
            f"Nicht verarbeitbare PDFs: {len(self.documents) - len(inputs)}.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._entries, self._rules = entries, rules
        dialog = QProgressDialog("KI-Zuordnung läuft...", "Abbrechen", 0, 0, self.parent_window)
        dialog.setWindowTitle("GitHub Copilot")
        dialog.setMinimumWidth(480)
        dialog.setAutoClose(False)
        dialog.canceled.connect(self.cancel)
        self._dialog = dialog
        self._progress_text = "KI-Zuordnung wird vorbereitet…"
        self._progress_clock.start()
        self._progress_timer.start()
        self._refresh_progress()
        dialog.show()
        self._start("mapping", inputs)

    @Slot(str)
    def _show_progress(self, text):
        if self._cancel is not None and not self._cancel.is_set() and isinstance(self._dialog, QProgressDialog):
            self._progress_text = text
            self._refresh_progress()

    def _refresh_progress(self):
        if isinstance(self._dialog, QProgressDialog) and self._progress_clock.isValid():
            seconds = self._progress_clock.elapsed() // 1000
            self._dialog.setLabelText(f"{self._progress_text}\nVergangene Zeit: {seconds} s")

    def copilot_setup(self):
        """Start the SDK device login without sending invoice data."""
        if self.busy:
            self._error("Zuerst den laufenden Vorgang beenden.")
            return
        dialog = QDialog(self.parent_window)
        dialog.setWindowTitle("GitHub-Geräteanmeldung")
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        self._login_status = QLabel("Copilot-Anmeldung wird vorbereitet...", dialog)
        self._login_status.setWordWrap(True)
        layout.addWidget(self._login_status)
        self._login_code = QLabel("", dialog)
        layout.addWidget(self._login_code)
        actions = QHBoxLayout()
        self._open_button = QPushButton("GitHub-Anmeldung öffnen", dialog)
        self._copy_button = QPushButton("Code kopieren", dialog)
        for button in (self._open_button, self._copy_button):
            button.setEnabled(False)
            button.hide()
            actions.addWidget(button)
        cancel = QPushButton("Abbrechen", dialog)
        actions.addWidget(cancel)
        self._existing_button = QPushButton("Bestehende Anmeldung verwenden", dialog)
        self._reauth_button = QPushButton("Erneut anmelden", dialog)
        for button in (self._existing_button, self._reauth_button):
            button.hide()
            layout.addWidget(button)
        self._existing_button.clicked.connect(lambda: self._choose_account(False))
        self._reauth_button.clicked.connect(lambda: self._choose_account(True))
        layout.addLayout(actions)
        self._open_button.clicked.connect(self._open_login)
        self._copy_button.clicked.connect(self._copy_login)
        cancel.clicked.connect(self.cancel)
        dialog.rejected.connect(self.cancel)
        self._dialog = dialog
        self._flow = None
        dialog.show()
        self._start("login")

    @Slot()
    def _show_existing_account(self):
        if self._cancel.is_set() or self._worker is None or self._worker.mode != "login":
            return
        self._login_status.setText(
            "GitHub Copilot ist bereits angemeldet. Bestehende Anmeldung verwenden "
            "oder ein anderes Konto anmelden?"
        )
        self._existing_button.show()
        self._reauth_button.show()

    def _choose_account(self, reauthenticate):
        if self._worker is None or self._worker.mode != "login":
            return
        self._existing_button.hide()
        self._reauth_button.hide()
        self._login_status.setText("Copilot-Anmeldung wird vorbereitet...")
        self._worker.choose_account(reauthenticate)

    @Slot(object)
    def _show_flow(self, flow):
        if self._cancel.is_set() or self._worker is None or self._worker.mode != "login":
            return
        self._flow = flow
        self._login_status.setText("Auf GitHub anmelden und den Code bestätigen.")
        self._login_code.setText(flow.user_code)
        self._open_button.setEnabled(True)
        self._copy_button.setEnabled(True)
        self._open_button.show()
        self._copy_button.show()

    def _open_login(self):
        if self._flow is not None:
            try:
                if not webbrowser.open(self._flow.verification_uri):
                    self._error("GitHub-Anmeldung konnte nicht im Browser geöffnet werden.")
            except Exception as exc:
                logger.error("copilot_browser_error type=%s", type(exc).__name__)
                self._error("GitHub-Anmeldung konnte nicht im Browser geöffnet werden.")

    def _copy_login(self):
        if self._flow is not None:
            QApplication.clipboard().setText(self._flow.user_code)

    @Slot(str)
    def _failed(self, error_type):
        if error_type == "CopilotAbortError":
            self._error("Copilot-Aufruf konnte nicht abgebrochen werden.")
        elif not self._cancel.is_set():
            self._error(FAILURE_MESSAGES.get(
                error_type, "Copilot-Vorgang fehlgeschlagen. Bitte Anmeldung und Verbindung prüfen."
            ))

    @Slot(object)
    def _result(self, result):
        if self._cancel.is_set():
            return
        if self._worker.mode == "login":
            self.signed_in = True
            return
        try:
            self._apply_results(result)
        except Exception as exc:
            logger.error("copilot_result_error type=%s", type(exc).__name__)
            self._error("KI-Ergebnis konnte nicht verarbeitet werden.")

    def _apply_results(self, suggestions):
        if len(suggestions) != len(self._entries):
            raise ValueError("Invalid batch size")
        pool = list({mapping_bytes(item.mapping): item.mapping for item in suggestions
                     if not isinstance(item, InvoiceError) and item.mapping is not None}.values())
        failures = []
        for index, ((doc, source, snapshot), suggestion) in enumerate(
            zip(self._entries, suggestions, strict=True), 1
        ):
            if self._cancel.is_set():
                return
            if not any(item is doc for item in self.documents):
                continue
            try:
                if isinstance(suggestion, InvoiceError):
                    raise suggestion
                if doc.source is not source or _snapshot(doc) != snapshot:
                    raise InvoiceError("Document changed")
                source.unchanged()
                own = mapping_bytes(suggestion.mapping) if suggestion.mapping is not None else None
                scored = sorted(
                    (gaps, mapping_bytes(candidate) != own, position, candidate)
                    for position, candidate in enumerate(pool)
                    if (gaps := rule_gaps(doc.rows, candidate)) is not None
                )
                mapping = scored[0][3] if scored else doc.imported
                review = proposals(doc.rows, self._rules, mapping, self.store.preferences())
                notes = list(review.notes)
                if not scored:
                    notes.append("KI-Mapping passt nicht eindeutig oder liefert keine Layoutregel.")
                else:
                    if scored[0][1]:
                        notes.append("Regel eines anderen Stapel-PDFs deckt dieses PDF besser ab.")
                    notes.append(f"Lokaler Regeltest: {scored[0][0]} Pflichtangabe(n) nicht eindeutig.")
                if any(doc.draft.lines):
                    notes.append("Bestehende Positionen bleiben unverändert; KI-Tabelle prüfen.")
                    review = Review(review.header, doc.review.lines, review.notes)
                review = merge_ai_suggestions(
                    Review(review.header, review.lines, tuple(notes)), doc.draft,
                    suggestion.header, suggestion.lines, suggestion.common_line,
                )
                review = apply_line_defaults(
                    review, doc.rows, [*self._rules, *([mapping] if mapping is not None else [])],
                    self.store.preferences(),
                )
                if not any(doc.draft.lines):
                    doc.draft = Draft(doc.draft.header, tuple({} for _ in review.lines))
                doc.update_review(review)
                doc.imported = mapping
                doc.xml = doc.pdfa = doc.fidelity = "ungeprüft"
                doc.refresh_readiness()
                self.on_changed(doc)
            except Exception as exc:
                logger.error("copilot_document_error index=%d type=%s", index, type(exc).__name__)
                failures.append(str(index))
        if failures:
            self._error("KI-Vorschlag für Stapelbeleg(e) " + ", ".join(failures)
                        + " konnte nicht übernommen werden. Beleg erneut prüfen.")

    @Slot()
    def _finished(self):
        self._progress_timer.stop()
        if self._dialog is not None:
            self._dialog.close()
            self._dialog.deleteLater()
            self._dialog = None
        self._worker = None
        self._entries = ()
        self._rules = ()
        self._flow = None
        self.finished.emit()
