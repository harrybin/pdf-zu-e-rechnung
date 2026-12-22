"""Qt desktop shell for the local invoice review workflow."""

import logging
import sys
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread

from PySide6.QtCore import QByteArray, QItemSelectionModel, QSettings, QTimer, Qt
from PySide6.QtGui import QColor, QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QStackedLayout,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .batch import Document, State, check_canceled, inspect_batch, queue_documents
from .cii import XmlValidator
from .extract import matches
from .invoice import HEADER, LINE
from .invoice import FieldValidationError, InvoiceError
from .mappings import RuleStore
from .pdf import (
    OutputOverwrite, PdfTools, alternate_output_target, app_directory, clear_ignored_text_pages,
    ignored_text_pages, local_directory, recover_work, registered_output, VisualReviewResult,
)
from .qt_export import ExportSummary, export_documents
from .runtime import runtime, set_windows_app_id

logger = logging.getLogger(__name__)


class _FileProgress(QWidget):
    def __init__(self, *, animate_until_complete: bool = False) -> None:
        super().__init__()
        self._animate_until_complete = animate_until_complete
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        if animate_until_complete:
            palette = self.bar.palette()
            palette.setColor(QPalette.ColorRole.Highlight, QColor("#006d91"))
            self.bar.setPalette(palette)
        layout.addWidget(self.message)
        layout.addWidget(self.bar)
        self.hide()

    def update_progress(
        self, total: int, completed: int, step: str | None, *, position: int | None = None,
    ) -> None:
        if completed < total and (total == 1 or self._animate_until_complete):
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, total)
            self.bar.setValue(completed)
        text = f"{completed} von {total} Dateien verarbeitet."
        if step is not None:
            text = f"Datei {position or (completed + 1)} von {total}: {step}"
        self.message.setText(text)
        self.bar.setAccessibleName(text)


STYLE = """
QMainWindow, QDialog { background: #f1f3f6; color: #1a1b24; }
QWidget { color: #1a1b24; font-size: 13px; }
QLabel#sectionTitle { color: #1a1b24; font-size: 16px; font-weight: 600; }
QLabel#workflowPdf, QLabel#workflowAssignment, QLabel#workflowExport {
    border-radius: 5px; font-weight: 600; padding-left: 6px; padding-right: 6px;
}
QLabel#workflowPdf { background: #dff3fa; color: #163545; }
QLabel#workflowAssignment { background: #bce7f5; color: #163545; }
QLabel#workflowExport { background: #686e78; color: #ffffff; }
QMenuBar { background: #1a1b24; color: #ffffff; padding: 4px; }
QMenu { background: #ffffff; color: #1a1b24; padding: 4px; }
QMenuBar::item, QMenu::item { padding: 7px 12px; border-radius: 5px; }
QMenuBar::item:selected { background: #30313d; color: #ffffff; }
QMenu::item:selected { background: #dff3fa; color: #10131d; }
QPushButton {
    background: #ffffff; color: #1a1b24; border: 1px solid #b9c5d0; border-radius: 7px;
    padding: 8px 13px; min-height: 18px;
}
QPushButton:hover { background: #e4f5fb; border-color: #1785ad; }
QPushButton:focus { border: 2px solid #087a9f; }
QPushButton:disabled { background: #e6e9ed; color: #4d5966; border-color: #cbd2d9; }
QPushButton#primaryAction { background: #1a1b24; color: #ffffff; border-color: #1a1b24; font-weight: 600; }
QPushButton#primaryAction:hover { background: #30313d; border-color: #27bbed; }
QPushButton#primaryAction:disabled { background: #dce2e8; color: #4d5966; border-color: #dce2e8; }
QToolButton {
    background: #ffffff; color: #1a1b24; border: 1px solid #b9c5d0;
    border-radius: 6px; padding: 4px 8px; min-height: 20px; min-width: 20px;
}
QToolButton:hover { background: #e4f5fb; border-color: #1785ad; }
QToolButton:pressed { background: #c8eaf6; }
QToolButton:checked { background: #dff3fa; color: #163545; border-color: #81b9cd; }
QToolButton:focus { border: 2px solid #087a9f; }
QToolButton:disabled { background: #e6e9ed; color: #4d5966; border-color: #cbd2d9; }
QScrollArea { background: #f1f3f6; border: none; }
QGroupBox {
    background: #ffffff; color: #1a1b24; border: 1px solid #c7d1dc;
    border-radius: 8px; margin-top: 16px; padding: 14px 10px 10px;
}
QGroupBox::title {
    subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #1a1b24;
}
QListWidget, QTreeView, QTableView, QTextEdit, QPlainTextEdit, QLineEdit, QComboBox, QSpinBox {
    background: #ffffff; color: #1a1b24; border: 1px solid #c7d1dc; border-radius: 7px;
    selection-background-color: #d5edf7; selection-color: #10131d;
}
QComboBox, QSpinBox { min-height: 24px; padding: 3px 6px; }
QListWidget::item, QTreeView::item, QTableView::item { padding: 6px; }
QTableWidget#invoiceFields::item { padding: 0 6px; }
QTableWidget#invoiceFields QComboBox { min-height: 0px; padding: 0px 6px; }
QHeaderView::section {
    background: #e9eef3; color: #1a1b24; border: none; border-bottom: 1px solid #c7d1dc;
    padding: 8px; font-weight: 600;
}
QScrollBar:vertical { background: #e9eef3; width: 12px; margin: 3px; }
QScrollBar::handle:vertical { background: #8193a3; border-radius: 3px; min-height: 32px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar:horizontal { background: #e9eef3; height: 12px; margin: 3px; }
QScrollBar::handle:horizontal { background: #8193a3; border-radius: 3px; min-width: 32px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
QSplitter::handle { background: transparent; }
QStatusBar { background: #f1f3f6; color: #384b5c; }
QToolTip { background: #1a1b24; color: #ffffff; border: 1px solid #27bbed; padding: 4px; }
"""


def configure_appearance(application: QApplication) -> None:
    application.setStyle("Fusion")
    palette = application.style().standardPalette()
    for role, color in (
        (QPalette.ColorRole.Window, "#f1f3f6"),
        (QPalette.ColorRole.WindowText, "#1a1b24"),
        (QPalette.ColorRole.Base, "#ffffff"),
        (QPalette.ColorRole.AlternateBase, "#e9eef3"),
        (QPalette.ColorRole.Text, "#1a1b24"),
        (QPalette.ColorRole.Button, "#ffffff"),
        (QPalette.ColorRole.ButtonText, "#1a1b24"),
        (QPalette.ColorRole.ToolTipBase, "#1a1b24"),
        (QPalette.ColorRole.ToolTipText, "#ffffff"),
        (QPalette.ColorRole.Highlight, "#d5edf7"),
        (QPalette.ColorRole.HighlightedText, "#10131d"),
        (QPalette.ColorRole.Link, "#006d91"),
        (QPalette.ColorRole.PlaceholderText, "#586879"),
    ):
        palette.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#4d5966"))
    application.setPalette(palette)
    application.setStyleSheet(STYLE)


class DesktopWindow(QMainWindow):
    """Keep document work off the UI thread and explicit decisions on it."""

    def __init__(self, app_data: Path, resources: Path):
        super().__init__()
        self.resources = resources
        self.settings_path = app_data / "ui-settings.ini"
        self.work = app_data / "work"
        self.work.mkdir(mode=0o700, exist_ok=True)
        if self.work.is_symlink() or self.work.resolve() != self.work:
            raise InvoiceError("Der PDF-Arbeitsordner darf nicht umgeleitet sein.")
        recovered = recover_work(self.work)
        self.store = RuleStore(app_data / "mappings.sqlite")
        self.validator = XmlValidator(resources)
        self.documents: list[Document] = []
        self.cancel = Event()
        self.worker: Thread | None = None
        self.jobs: Queue[Callable[[], None]] = Queue()
        self.setWindowTitle("PDF zu E-Rechnung")
        self.resize(1440, 900)
        self.setAcceptDrops(True)
        self._layout()
        self._restore_ui_settings()
        from .qt_copilot import CopilotController

        self.copilot = CopilotController(self, self.documents, self.store, self._copilot_changed)
        self.copilot.finished.connect(self._finished)
        self.save_button.setEnabled(False)
        self.pump = QTimer(self)
        self.pump.timeout.connect(self._drain)
        self.pump.start(70)
        if recovered:
            self.global_status.setText(
                f"{recovered} verwaiste Arbeitsordner enthalten unbekannte Dateien; bitte manuell prüfen."
            )
        else:
            self.global_status.setText("PDF auswählen oder hierher ziehen.")

    def _layout(self) -> None:
        from .qt_editor import InvoiceEditor
        from .qt_preview import QtPdfPreview

        container = QWidget()
        root = QVBoxLayout(container)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)
        self.editor = InvoiceEditor(
            selected_documents=lambda: [self.documents[index] for index in self._selected_document_rows()],
        )
        self.save_button = QPushButton("E-Rechnung speichern…")
        self.save_button.setObjectName("primaryAction")
        self.save_button.setEnabled(False)
        self.save_button.setToolTip("Mehrere PDFs links markieren und gemeinsam speichern.")
        self.save_button.clicked.connect(self.save_selected)
        self.cancel_button = QPushButton("Abbrechen")
        self.cancel_button.clicked.connect(self._cancel)
        self.cancel_button.hide()

        content = QSplitter(Qt.Orientation.Horizontal)
        content.setHandleWidth(16)
        self.splitter = content

        self.pdf_segment = QWidget()
        pdf_layout = QVBoxLayout(self.pdf_segment)
        pdf_layout.setContentsMargins(0, 0, 0, 0)
        pdf_layout.setSpacing(6)
        self.pdf_stage = QLabel("1  PDFs  →")
        self.pdf_stage.setObjectName("workflowPdf")
        pdf_layout.addWidget(self.pdf_stage)
        self.open_button = QPushButton("PDFs auswählen…")
        self.open_button.setObjectName("primaryAction")
        self.open_button.clicked.connect(self.open_batch)
        pdf_layout.addWidget(self.open_button)
        documents_header = QHBoxLayout()
        documents_header.addWidget(QLabel("Belege"))
        documents_header.addStretch()
        self.select_all_button = QToolButton()
        self.select_all_button.setText("Alle auswählen")
        self.select_all_button.setEnabled(False)
        documents_header.addWidget(self.select_all_button)
        pdf_layout.addLayout(documents_header)
        self.global_status = QLabel()
        self.global_status.setWordWrap(True)
        self.global_status.setTextFormat(Qt.TextFormat.PlainText)
        pdf_layout.addWidget(self.global_status)
        self.import_progress = _FileProgress(animate_until_complete=True)
        pdf_layout.addWidget(self.import_progress)
        self.listing = QListWidget()
        self.listing.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.listing.customContextMenuRequested.connect(self._pdf_context_menu)
        self.listing.currentRowChanged.connect(self._select_document)
        self.listing.itemSelectionChanged.connect(self._update_document_actions)
        self.select_all_button.clicked.connect(self.listing.selectAll)
        document_area = QWidget()
        self.document_area = document_area
        document_stack = QStackedLayout(document_area)
        document_stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        document_stack.addWidget(self.listing)
        self.drop_hint = QLabel("PDFs hier rein ziehen")
        self.drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drop_hint.setWordWrap(True)
        self.drop_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.drop_hint.setStyleSheet("color: #586879; background: transparent;")
        document_stack.addWidget(self.drop_hint)
        pdf_layout.addWidget(document_area, 1)
        content.addWidget(self.pdf_segment)

        self.assignment_segment = QWidget()
        assignment_layout = QVBoxLayout(self.assignment_segment)
        assignment_layout.setContentsMargins(0, 0, 0, 0)
        assignment_layout.setSpacing(6)
        self.assignment_stage = QLabel("→  2  Zuweisungen  →")
        self.assignment_stage.setObjectName("workflowAssignment")
        assignment_layout.addWidget(self.assignment_stage)
        assignment_layout.addWidget(self.editor.action_bar)
        assignment_layout.addWidget(self.editor, 1)
        content.addWidget(self.assignment_segment)

        self.export_segment = QWidget()
        export_layout = QVBoxLayout(self.export_segment)
        export_layout.setContentsMargins(0, 0, 0, 0)
        export_layout.setSpacing(6)
        self.export_stage = QLabel("→  3  Export")
        self.export_stage.setObjectName("workflowExport")
        export_layout.addWidget(self.export_stage)
        export_layout.addWidget(self.save_button)
        self.export_progress = _FileProgress()
        export_layout.addWidget(self.export_progress)
        export_layout.addWidget(self.cancel_button)
        export_layout.addWidget(QLabel("Vorschau"))
        self.preview = QtPdfPreview()
        export_layout.addWidget(self.preview, 1)
        content.addWidget(self.export_segment)
        self.editor.changed.connect(self._editor_changed)
        self.editor.selectionChanged.connect(self._field_selected)
        self.editor.pickRequested.connect(
            lambda index, key: self.preview.begin_pick(f"{index}:{key}")
        )
        self.preview.regionSelected.connect(
            lambda page, box: self._action(lambda: self.editor.map_region(page, box))
        )
        self.preview.fieldSelected.connect(self._select_field)
        self.preview.pageChanged.connect(lambda _page: self._refresh_preview())
        self.preview.errorOccurred.connect(
            lambda message: QMessageBox.warning(self, "PDF-Vorschau", message)
        )
        content.setStretchFactor(0, 0)
        content.setStretchFactor(1, 4)
        content.setStretchFactor(2, 3)
        content.setSizes([210, 670, 560])
        root.addWidget(content, 1)
        self.setCentralWidget(container)
        self._menus()

    def _settings(self) -> QSettings:
        if self.settings_path.is_symlink():
            raise InvoiceError("Die Einstellungsdatei darf nicht umgeleitet sein.")
        return QSettings(str(self.settings_path), QSettings.Format.IniFormat)

    def _restore_ui_settings(self) -> None:
        try:
            settings = self._settings()
            settings.sync()
            invalid = settings.status() != QSettings.Status.NoError
            for name, restore in (
                ("window/geometry", self.restoreGeometry),
                ("window/splitter", self.splitter.restoreState),
                ("editor/columns", self.editor.fields.horizontalHeader().restoreState),
            ):
                value = settings.value(name)
                if value is not None and (
                    not isinstance(value, QByteArray) or not restore(value)
                ):
                    invalid = True
            if str(settings.value("editor/columns_version", "")) != "2":
                self.editor.fields.sortByColumn(2, Qt.SortOrder.AscendingOrder)
            if invalid:
                raise InvoiceError("Gespeicherte Einstellungen sind nicht lesbar.")
        except (InvoiceError, OSError):
            logger.warning("ui_settings_error stage=restore")
            QMessageBox.warning(
                self, "Oberflächeneinstellungen",
                "Gespeicherte Oberflächeneinstellungen konnten nicht vollständig geladen werden.",
            )

    def _save_ui_settings(self) -> None:
        settings = self._settings()
        settings.setValue("window/geometry", self.saveGeometry())
        settings.setValue("window/splitter", self.splitter.saveState())
        settings.setValue("editor/columns", self.editor.fields.horizontalHeader().saveState())
        settings.setValue("editor/columns_version", 2)
        settings.sync()
        if settings.status() != QSettings.Status.NoError:
            raise InvoiceError("Oberflächeneinstellungen konnten nicht gespeichert werden.")

    def _menus(self) -> None:
        file_menu = self.menuBar().addMenu("Datei")
        file_menu.addAction("PDFs auswählen…", self.open_batch)
        file_menu.addAction("Beleg aus Stapel entfernen…", self.remove_document)
        file_menu.addSeparator()
        file_menu.addAction("E-Rechnung speichern…", self.save_selected)
        file_menu.addAction("Mehrere Hybrid-PDFs freigeben…", self.save_batch)
        file_menu.addAction("CII-XML exportieren…", self.save_xml)
        file_menu.addSeparator()
        file_menu.addAction("Beenden", self.close)
        self.rules_menu = self.menuBar().addMenu("Zuordnungen & Regeln")
        self.rules_menu.addAction("KI-Zuordnung vorschlagen…", self.ai_mapping)
        self.rules_menu.addAction("GitHub Copilot anmelden…", self.copilot_setup)
        self.rules_menu.addSeparator()
        self.rules_menu.addAction("Layoutregeln und Versionen verwalten…", self.manage_rules)
        self.rules_menu.addAction("Regeln importieren…", self.import_rules)
        self.rules_menu.addAction("Regeln exportieren…", self.export_rules)
        self.rules_menu.addAction("Aktuelle Zuordnung exportieren…", self.export_mapping)
        self.rules_menu.addSeparator()
        self.rules_menu.addAction("PDF-Text anzeigen…", self.show_text)
        self.rules_menu.addAction("Steuerkategorien…", self.show_tax_categories)

    def _action(self, action: Callable[[], None]) -> None:
        try:
            action()
        except InvoiceError as exc:
            QMessageBox.warning(self, "Lokale Prüfung", str(exc))
        except OSError:
            QMessageBox.critical(self, "Lokaler Zugriff", "Datei oder Ordner nicht zugänglich.")

    def _drain(self) -> None:
        while True:
            try:
                action = self.jobs.get_nowait()
            except Empty:
                return
            try:
                action()
            except Exception as exc:
                logger.error("document_error stage=ui type=%s", type(exc).__name__)
                QMessageBox.critical(
                    self, "Lokale Verarbeitung",
                    "Die Anzeige konnte nicht aktualisiert werden. Bitte Vorgang erneut versuchen.",
                )

    def _run(self, task: Callable[[], None]) -> None:
        if self.worker is not None or self.copilot.busy:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        self.cancel.clear()
        self._set_busy(True)

        def guarded() -> None:
            try:
                task()
            except Exception as exc:
                logger.error("document_error stage=worker type=%s", type(exc).__name__)
                self.jobs.put(lambda: QMessageBox.critical(
                    self, "Lokale Verarbeitung",
                    "Vorgang fehlgeschlagen; Ergebnisse pro Datei prüfen.",
                ))
            finally:
                self.jobs.put(self._finished)

        self.worker = Thread(target=guarded, daemon=False)
        self.worker.start()

    def _set_busy(self, busy: bool) -> None:
        self.open_button.setEnabled(not busy)
        self.listing.setEnabled(not busy)
        self._update_document_actions()
        self.editor.setEnabled(not busy)
        self.editor.action_bar.setEnabled(not busy)
        self.menuBar().setEnabled(not busy)
        self.cancel_button.setVisible(busy)

    def _cancel(self) -> None:
        self.cancel.set()
        self.copilot.cancel()
        message = "Breche an nächster sicherer Stelle ab…"
        self.global_status.setText(message)
        for progress in (self.import_progress, self.export_progress):
            if not progress.isHidden():
                progress.message.setText(message)
                progress.bar.setAccessibleName(message)

    def _finished(self) -> None:
        self.worker = None
        self._set_busy(False)
        self.import_progress.hide()
        self.export_progress.hide()
        self.global_status.setText("Abgebrochen." if self.cancel.is_set() else "Bereit.")
        self._refresh_documents()
        self._select_document(self.listing.currentRow(), force=True)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker is not None or self.copilot.busy:
            self._cancel()
            event.ignore()
            return
        if not self.editor.discard_pending_edit():
            event.ignore()
            return
        try:
            self._save_ui_settings()
        except (InvoiceError, OSError):
            logger.warning("ui_settings_error stage=save")
            QMessageBox.warning(
                self, "Oberflächeneinstellungen",
                "Oberflächeneinstellungen konnten nicht gespeichert werden.",
            )
        super().closeEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.worker is None and not self.copilot.busy and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        if not urls or any(not url.isLocalFile() for url in urls):
            QMessageBox.warning(self, "PDF auswählen", "Bitte ausschließlich lokale PDF-Dateien ablegen.")
            return
        paths = tuple(Path(url.toLocalFile()) for url in urls)
        if any(path.suffix.casefold() != ".pdf" for path in paths):
            QMessageBox.warning(self, "PDF auswählen", "Bitte ausschließlich PDF-Dateien ablegen.")
            return
        self._action(lambda: self.load_paths(paths))
        event.acceptProposedAction()

    def open_batch(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "PDFs auswählen", "", "PDF (*.pdf)")
        if paths:
            self._action(lambda: self.load_paths(tuple(Path(path) for path in paths)))

    def load_paths(self, paths: tuple[Path, ...]) -> None:
        if self.worker is not None or self.copilot.busy:
            raise InvoiceError("Ein Stapel läuft bereits.")
        documents = queue_documents(paths)
        if self.documents and not self.editor.discard_pending_edit():
            return
        self.documents = documents
        self.copilot.documents = documents
        self._refresh_documents(0)
        self._select_document(0)
        self.global_status.clear()
        total = len(documents)
        self.import_progress.update_progress(total, 0, "PDF wird eingelesen…")
        self.import_progress.show()

        def loaded(index: int) -> None:
            self._refresh_documents()
            if not self.cancel.is_set():
                step = "PDF wird eingelesen…" if index + 1 < total else None
                self.import_progress.update_progress(total, index + 1, step)
                if step is None:
                    self.listing.selectAll()

        def task() -> None:
            inspect_batch(
                documents, [mapping for _, mapping in self.store.list()], self.cancel,
                lambda index, _doc: self.jobs.put(lambda: loaded(index)),
                [mapping for _, mapping in self.store.pending()], self.store.preferences(),
            )

        self._run(task)

    def _selected_document_rows(self) -> list[int]:
        return sorted(index.row() for index in self.listing.selectedIndexes())

    def _update_document_actions(self) -> None:
        enabled = self.listing.isEnabled()
        self.select_all_button.setEnabled(enabled and bool(self.documents))
        self.save_button.setEnabled(enabled and any(
            self.documents[index].review is not None for index in self._selected_document_rows()
        ))

    def _pdf_context_menu(self, position) -> None:
        item = self.listing.itemAt(position)
        if item is None:
            return
        index = self.listing.row(item)
        if not 0 <= index < len(self.documents):
            return
        doc = self.documents[index]
        if doc.source is None:
            return
        try:
            excluded = ignored_text_pages(doc.source.path, doc.source.digest, self.work)
        except InvoiceError as exc:
            QMessageBox.warning(self, "Vergleichseinstellungen", str(exc))
            return
        menu = QMenu(self.listing)
        pages = ", ".join(map(str, excluded))
        action = menu.addAction(
            f"Textvergleichsausnahmen zurücksetzen (Seiten {pages})" if pages
            else "Textvergleichsausnahmen zurücksetzen"
        )
        action.setEnabled(bool(excluded))
        if menu.exec(self.listing.mapToGlobal(position)) != action:
            return
        try:
            clear_ignored_text_pages(doc.source.path, doc.source.digest, self.work)
            self.global_status.setText("Seitenvergleich für dieses PDF prüft wieder alle Texte.")
        except InvoiceError as exc:
            QMessageBox.warning(self, "Vergleichseinstellungen", str(exc))

    def _refresh_documents(self, selected: int | None = None) -> None:
        current = self.listing.currentRow() if selected is None else selected
        rows = self._selected_document_rows() if selected is None and current >= 0 else None
        self.listing.blockSignals(True)
        self.listing.clear()
        for doc in self.documents:
            name = f"✓ {doc.path.name}" if doc.state == State.EXPORTED else doc.path.name
            item = QListWidgetItem(f"{name}\n{doc.state}")
            color = {
                State.EXPORTED: ("#1b5e20", "#e8f5e9"),
                State.REVIEW: ("#8a4b08", "#fff3e0"),
                State.FAILED: ("#b71c1c", "#ffebee"),
            }.get(doc.state)
            if color:
                item.setForeground(QColor(color[0]))
                item.setBackground(QColor(color[1]))
            if doc.message:
                item.setToolTip(doc.message)
            self.listing.addItem(item)
        self.drop_hint.setVisible(not self.documents)
        if self.documents:
            current = max(0, min(current, len(self.documents) - 1))
            self.listing.setCurrentRow(current, QItemSelectionModel.SelectionFlag.NoUpdate)
            for index in ([current] if rows is None else rows):
                if 0 <= index < len(self.documents):
                    self.listing.item(index).setSelected(True)
        self.listing.blockSignals(False)
        self._update_document_actions()

    def _update_document(self, index: int) -> None:
        self._refresh_documents()
        if self.listing.currentRow() == index:
            self._select_document(index, force=True)

    def _document(self) -> Document:
        index = self.listing.currentRow()
        if not 0 <= index < len(self.documents) or self.documents[index].review is None:
            raise InvoiceError("Zuerst ein PDF mit lesbarem Text auswählen.")
        return self.documents[index]

    def _select_document(self, index: int, *, force: bool = False) -> None:
        doc = self.documents[index] if 0 <= index < len(self.documents) else None
        old = self.editor.document
        if (doc is not old or force) and not self.editor.set_document(doc, self.documents, self.store):
            previous = next((i for i, item in enumerate(self.documents) if item is old), -1)
            self.listing.blockSignals(True)
            self.listing.setCurrentRow(previous)
            self.listing.blockSignals(False)
            self._update_document_actions()
            return
        self._action(self._refresh_preview)

    def _editor_changed(self) -> None:
        self._refresh_documents()
        self._action(self._refresh_preview)

    def _select_field(self, field: str) -> None:
        index, separator, key = field.partition(":")
        if separator and index.lstrip("-").isdigit() and key:
            self.editor.select_fields([(int(index), key)])

    def _field_selected(self, index: int, key: str) -> None:
        from .qt_editor import _field

        doc = self.editor.document
        if doc is not None and doc.review is not None:
            field = _field(doc, index, key)
            if field.candidates and (page := field.candidates[0].source.page):
                if self.preview.source == doc.source and self.preview.page != page - 1:
                    self._action(lambda: self.preview.set_page(page - 1))
        self._action(self._refresh_preview)

    def _refresh_preview(self) -> None:
        from .qt_editor import _field

        doc = self.editor.document
        if doc is None or doc.source is None or doc.review is None:
            self.preview.clear()
            return
        self.preview.set_source(doc.source, doc.rows)
        page = self.preview.page + 1
        rules = ([doc.imported] if doc.imported is not None else
                 [rule for _, rule in self.store.list()])
        rules = [rule for rule in rules if matches(doc.rows, rule)]
        overlays = []
        covered = set()
        for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
            for key in HEADER if index < 0 else LINE:
                field = _field(doc, index, key)
                sources = [candidate.source for candidate in field.candidates]
                if key in values:
                    sources.append(values[key].source)
                mapped = any(
                    key in rule["fields"] if index < 0 else
                    any(key in table["columns"] for table in rule["lines"])
                    for rule in rules
                )
                for source in set(sources):
                    if source.page != page or not source.box:
                        continue
                    box = source.box
                    is_mapped = source.kind in {"imported", "learned"} and mapped
                    if index < 0:
                        rule = next((rule["fields"][key] for rule in rules
                                     if key in rule["fields"] and rule["fields"][key]["page"] == page
                                     and rule["fields"][key]["box"][1] < box[3]
                                     and rule["fields"][key]["box"][3] > box[1]), None)
                        if rule is not None:
                            box = tuple(rule["box"])
                            is_mapped = True
                    overlays.append((f"{index}:{key}", box, "mapped" if is_mapped else "unmapped"))
                    covered.add((page, box))
        for row in doc.rows:
            if row.page == page:
                for word in row.words:
                    if not any(
                        source_page == page
                        and box[0] <= (word.box[0] + word.box[2]) / 2 <= box[2]
                        and box[1] <= (word.box[1] + word.box[3]) / 2 <= box[3]
                        for source_page, box in covered
                    ):
                        overlays.append(("", word.box, "unknown"))
        selected = self.editor._selection()
        focused = f"{selected[0][0]}:{selected[0][1]}" if len(selected) == 1 else ""
        self.preview.set_overlays(overlays, focused=focused)

    def remove_document(self) -> None:
        def remove() -> None:
            index = self.listing.currentRow()
            if not 0 <= index < len(self.documents):
                raise InvoiceError("Zuerst einen Beleg auswählen.")
            if QMessageBox.question(
                self, "Beleg entfernen",
                "Beleg aus dem Stapel entfernen? Sein Prüfstand geht verloren; "
                "die Originaldatei bleibt unverändert.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            if not self.editor.discard_pending_edit():
                return
            self.documents.pop(index)
            self._refresh_documents(index)
            self._select_document(self.listing.currentRow())

        self._action(remove)

    def _copilot_changed(self, document: Document) -> None:
        if any(item is document for item in self.documents):
            self._refresh_documents()
            index = self.listing.currentRow()
            if 0 <= index < len(self.documents) and self.documents[index] is document:
                self._select_document(index, force=True)

    def ai_mapping(self) -> None:
        if not self.editor.discard_pending_edit():
            return
        self.cancel.clear()
        self.copilot.ai_mapping()
        if self.copilot.busy:
            self._set_busy(True)

    def copilot_setup(self) -> None:
        if not self.editor.discard_pending_edit():
            return
        self.cancel.clear()
        self.copilot.copilot_setup()
        if self.copilot.busy:
            self._set_busy(True)

    def save_selected(self) -> None:
        self._action(self._save_selected)

    def _save_selected(self) -> None:
        from .qt_editor import save_preview
        from .qt_review import SavePreviewDialog

        if self.worker is not None or self.copilot.busy:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        selected = self._selected_document_rows()
        if not selected:
            raise InvoiceError("Zuerst ein PDF auswählen.")
        if not self.editor.discard_pending_edit():
            return
        if len(selected) > 1:
            self._save_selection(selected)
            return
        self.listing.setCurrentRow(selected[0])
        doc = self._document()
        if doc.state == State.EXPORTED:
            raise InvoiceError("Dieser Beleg wurde bereits exportiert. Für einen neuen Export erneut laden.")
        rows, updates = save_preview(doc)
        dialog = SavePreviewDialog(doc, rows, self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        for index, key, value in updates:
            (doc.draft.header if index < 0 else doc.draft.lines[index])[key] = value
        doc.xml = doc.pdfa = doc.fidelity = "ungeprüft"
        doc.refresh_readiness()
        self.editor.refresh()
        self._editor_changed()
        if doc.state != State.APPROVABLE:
            message = "Noch nicht speicherbar: " + doc.message
            if not doc.draft.lines:
                message += " Bitte eine Position hinzufügen und prüfen."
            if doc.invalid_fields:
                self.editor.select_fields(list(doc.invalid_fields))
                raise FieldValidationError(message, *doc.invalid_fields)
            raise InvoiceError(message)
        tools = PdfTools.discover(self.resources)
        destination = QFileDialog.getExistingDirectory(self, "Lokalen Ausgabeordner auswählen")
        if destination:
            self._export([(self.listing.currentRow(), doc)], local_directory(Path(destination)), tools, False)

    def _save_selection(self, rows: list[int]) -> None:
        ready, skipped = [], []
        for index in rows:
            doc = self.documents[index]
            if doc.state == State.APPROVABLE:
                ready.append((index, doc))
            else:
                skipped.append((doc.path.name, doc.message or doc.state))
        if not ready:
            raise InvoiceError("Keine freigabefähigen Belege ausgewählt. Hinweise stehen in der Belegliste.")
        tools = PdfTools.discover(self.resources)
        destination = QFileDialog.getExistingDirectory(self, f"Ausgabeordner für {len(ready)} Belege auswählen")
        if destination:
            self._export(ready, local_directory(Path(destination)), tools, False,
                         unattended=True, skipped=tuple(skipped))

    def save_batch(self) -> None:
        self._action(lambda: self._start_batch_export(False))

    def save_xml(self) -> None:
        self._action(lambda: self._start_batch_export(True))

    def _start_batch_export(self, xml_only: bool) -> None:
        from .qt_review import approve_batch

        if self.worker is not None or self.copilot.busy:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        if not self.editor.discard_pending_edit():
            return
        for doc in self.documents:
            if doc.state in {State.FAILED, State.CANCELED} and doc.review is not None:
                previous = doc.message
                doc.refresh_readiness()
                if doc.state == State.APPROVABLE:
                    doc.message = f"Erneuter Versuch; zuvor: {previous}"
        ready = [(index, doc) for index, doc in enumerate(self.documents) if doc.state == State.APPROVABLE]
        if not ready:
            raise InvoiceError("Keine freigabefähigen Belege. Fehlende Angaben im Beleg prüfen.")
        tools = None if xml_only else PdfTools.discover(self.resources)
        mode = "CII-XML (kein ZUGFeRD, keine XRechnung)" if xml_only else "Hybrid-PDF"
        approved = approve_batch(self, ready, mode)
        if not approved:
            return
        destination = QFileDialog.getExistingDirectory(self, "Lokalen Ausgabeordner auswählen")
        if destination:
            self._export(approved, local_directory(Path(destination)), tools, xml_only)

    def _export(
        self, ready: list[tuple[int, Document]], destination: Path,
        tools: PdfTools | None, xml_only: bool,
        *, unattended: bool = False, skipped: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self.global_status.clear()
        total = len(ready)
        start = "Export wird vorbereitet…"
        self.export_progress.update_progress(total, 0, start)
        self.export_progress.show()
        protected = tuple(doc.source.path if doc.source else doc.path for doc in self.documents)

        def show_progress(completed: int, position: int | None, step: str | None) -> None:
            if not self.cancel.is_set():
                self.export_progress.update_progress(total, completed, step, position=position)

        def queue_progress(completed: int, position: int | None, step: str | None) -> None:
            self.jobs.put(lambda: show_progress(completed, position, step))

        def task() -> None:
            summary = export_documents(
                ready, destination, self.validator, tools, xml_only, self.work, self.cancel,
                lambda index: self.jobs.put(lambda i=index: self._update_document(i)),
                None if unattended else self._visual_review,
                None if unattended else self._choose_output_name,
                protected,
                parallel=unattended, on_progress=queue_progress,
            )
            self.jobs.put(lambda: self._report_export(summary, skipped, unattended=unattended))

        self._run(task)

    def _choose_output_name(self, target: Path) -> str | OutputOverwrite | None:
        answer: Queue[tuple[str | OutputOverwrite | None, bool]] = Queue()
        self.jobs.put(lambda: self._output_name_dialog(target, answer))
        while True:
            try:
                name, failed = answer.get(timeout=.2)
                break
            except Empty:
                check_canceled(self.cancel)
        check_canceled(self.cancel)
        if failed:
            raise InvoiceError("Die Auswahl eines anderen Dateinamens ist fehlgeschlagen.")
        return name

    def _output_name_dialog(
        self, target: Path, answer: Queue[tuple[str | OutputOverwrite | None, bool]]
    ) -> None:
        self.export_progress.message.setText("Export wartet auf die Auswahl des Dateinamens…")
        suffix = ".cii.xml" if target.name.casefold().endswith(".cii.xml") else ".pdf"
        suggested = f"{target.name[:-len(suffix)][:255 - len(suffix) - 4]} (1){suffix}"
        try:
            protected = tuple(doc.source.path if doc.source else doc.path for doc in self.documents)
            existing = registered_output(target, self.work, protected)
            if existing is not None:
                choice = QMessageBox.question(
                    self, "Ausgabe bereits vorhanden",
                    "Die unveränderte, zuvor erzeugte Ausgabe überschreiben? "
                    "Mit Nein können Sie einen anderen Namen wählen.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No |
                    QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel,
                )
                if choice == QMessageBox.StandardButton.Yes:
                    answer.put((OutputOverwrite(existing), False))
                    return
                if choice == QMessageBox.StandardButton.Cancel:
                    answer.put((None, False))
                    return
            while True:
                name, accepted = QInputDialog.getText(
                    self, "Dateiname bereits vorhanden",
                    f"Die Datei „{target.name}“ existiert bereits. Anderen Dateinamen wählen:",
                    QLineEdit.EchoMode.Normal, suggested,
                )
                if not accepted:
                    answer.put((None, False))
                    return
                try:
                    alternate_output_target(target, name)
                except InvoiceError as exc:
                    QMessageBox.warning(self, "Ungültiger Dateiname", str(exc))
                    suggested = name
                    continue
                answer.put((name, False))
                return
        except Exception as exc:
            logger.error("document_error stage=output_name type=%s", type(exc).__name__)
            answer.put((None, True))

    def _visual_review(
        self, before: Path, after: Path, pages: int, text_mismatch_pages: tuple[int, ...],
    ) -> VisualReviewResult:
        answer: Queue[VisualReviewResult] = Queue()
        self.jobs.put(
            lambda: self._visual_dialog(before, after, pages, answer, text_mismatch_pages)
        )
        while True:
            try:
                result = answer.get(timeout=.2)
                break
            except Empty:
                check_canceled(self.cancel)
        check_canceled(self.cancel)
        return result

    def _visual_dialog(
        self, before: Path, after: Path, pages: int, answer: Queue[VisualReviewResult],
        text_mismatch_pages: tuple[int, ...],
    ) -> None:
        from .qt_preview import confirm_pdf_fidelity

        self.export_progress.message.setText("Export wartet auf den visuellen Abgleich…")
        try:
            answer.put(confirm_pdf_fidelity(
                before, after, pages, self, cancel=self.cancel,
                text_mismatch_pages=text_mismatch_pages,
            ))
        except Exception as exc:
            logger.error("document_error stage=visual type=%s", type(exc).__name__)
            answer.put(VisualReviewResult(False))

    def _report_export(
        self, summary: ExportSummary, skipped: tuple[tuple[str, str], ...] = (), *, unattended: bool = False,
    ) -> None:
        self.export_progress.hide()
        message = (f"{summary.succeeded} erstellt · {summary.failed} fehlgeschlagen · "
                   f"{summary.canceled} abgebrochen")
        if skipped:
            message += f" · {len(skipped)} übersprungen"
        message += "."
        if summary.text_mismatch:
            message += "\nBeim Inhaltsvergleich wurde eine Textabweichung festgestellt."
        details = []
        if unattended and summary.warnings:
            message += f"\n{len(summary.warnings)} erstellte Belege mit XML-Hinweisen."
            details.append("Erstellt mit XML-Hinweisen:\n" + "\n".join(
                f"{name}: {', '.join(rules[:8])}" for name, rules in summary.warnings
            ))
        if summary.failures:
            details.append("Fehlgeschlagene Belege:\n" + "\n".join(
                f"{name}: {error}" for name, error in summary.failures
            ))
        if skipped:
            details.append("Übersprungene Belege:\n" + "\n".join(f"{name}: {reason}" for name, reason in skipped))
        incomplete = bool(summary.failed or skipped)
        title = "Export nicht vollständig" if incomplete else "Export abgeschlossen"
        detail_text = "\n\n".join(details)
        if unattended:
            icon = QMessageBox.Icon.Warning if incomplete else QMessageBox.Icon.Information
            dialog = QMessageBox(icon, title, message, QMessageBox.StandardButton.Ok, self)
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            if detail_text:
                dialog.setDetailedText(detail_text)
            dialog.exec()
            return
        if detail_text:
            message += "\n\n" + detail_text
        notify = QMessageBox.warning if incomplete else QMessageBox.information
        notify(self, title, message)

    def manage_rules(self) -> None:
        from .qt_rules import show_rule_manager

        show_rule_manager(
            self, self.store, self.work, preview_import=self.editor.apply_imported_mapping,
            replace_rule=self.editor.remember,
        )

    def import_rules(self) -> None:
        from .qt_rules import import_rules

        import_rules(self, self.store)

    def export_rules(self) -> None:
        from .qt_rules import export_rules

        index = self.listing.currentRow()
        preview = self.documents[index].imported if 0 <= index < len(self.documents) else None
        export_rules(self, self.store, self.work, preview)

    def export_mapping(self) -> None:
        from .qt_rules import export_mapping

        def action() -> None:
            mapping = self._document().imported
            if mapping is None:
                raise InvoiceError("Für dieses PDF ist keine Mapping-Vorschau vorhanden.")
            export_mapping(self, mapping, self.work)

        self._action(action)

    def show_text(self) -> None:
        def action() -> None:
            doc = self._document()
            dialog = QDialog(self)
            dialog.setWindowTitle("PDF-Text (lokal)")
            dialog.resize(850, 600)
            layout = QVBoxLayout(dialog)
            text = QPlainTextEdit()
            text.setReadOnly(True)
            text.setPlainText("\n".join(f"S. {row.page}: {row.text}" for row in doc.rows))
            layout.addWidget(text)
            dialog.exec()

        self._action(action)

    def show_tax_categories(self) -> None:
        QMessageBox.information(
            self, "Steuerkategorien",
            "S – Standard rate: über 0 %, z. B. 19 % oder 7 %.\n"
            "Z – Zero rated: 0 %, steuerpflichtiger Umsatz zum Nullsatz.\n"
            "E – Exempt, AE – Reverse Charge, K – innergemeinschaftliche Lieferung.\n\n"
            "Der Pilot unterstützt beim Export nur S und Z. Ein Nullsatz allein bestimmt "
            "nicht die richtige Steuerkategorie.",
        )


def main() -> None:
    set_windows_app_id()
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    application = QApplication.instance() or QApplication(sys.argv)
    configure_appearance(application)
    icon = QPixmap()
    if icon.loadFromData(files("e_rechnung").joinpath("app-icon.png").read_bytes()):
        application.setWindowIcon(QIcon(icon))
    try:
        window = DesktopWindow(app_directory(), runtime())
    except (InvoiceError, OSError) as exc:
        QMessageBox.critical(
            None, "Start fehlgeschlagen",
            str(exc) if isinstance(exc, InvoiceError) else "Lokale Appdaten nicht zugänglich.",
        )
        return
    window.show()
    application.exec()


if __name__ == "__main__":
    main()
