"""Explicit Qt approval dialogs for single and batch exports."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .batch import Document
from .invoice import InvoiceError
from .qt_preview import QtPdfPreview


class SavePreviewDialog(QDialog):
    """Compare the exact proposed values with a readable original before confirmation."""

    def __init__(self, doc: Document, rows: list[tuple[str, str, str]], parent: QWidget):
        super().__init__(parent)
        if doc.source is None:
            raise InvoiceError("Original nicht verfügbar; Beleg erneut laden.")
        self.setWindowTitle("E-Rechnung prüfen und speichern")
        self.resize(1200, 760)
        layout = QVBoxLayout(self)
        instruction = QLabel(
            "Werte und Positionen mit dem Original vergleichen. Die Bestätigung übernimmt "
            "eindeutige Vorschläge einschließlich Standardannahmen. Fehlende und "
            "mehrdeutige Angaben müssen einzeln geklärt werden."
        )
        instruction.setWordWrap(True)
        instruction.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(instruction)
        content = QSplitter(Qt.Orientation.Horizontal)
        self.preview = QtPdfPreview()
        self.preview.set_legend_visible(False)
        self.preview.set_source(doc.source, doc.rows)
        if self.preview.image is None:
            raise InvoiceError("PDF-Vorschau konnte nicht angezeigt werden; keine Freigabe.")
        self.preview.errorOccurred.connect(
            lambda message: QMessageBox.warning(self, "PDF-Vorschau", message)
        )
        content.addWidget(self.preview)
        table = QTableWidget(len(rows), 3)
        table.setHorizontalHeaderLabels(("Angabe", "Erkannter Wert", "Herkunft / Status"))
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))
        content.addWidget(table)
        content.setSizes([520, 680])
        layout.addWidget(content, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        back = QPushButton("Zurück zur Bearbeitung")
        back.clicked.connect(self.reject)
        buttons.addWidget(back)
        accept = QPushButton("Geprüft – weiter zum Speichern")
        accept.setObjectName("primaryAction")
        accept.clicked.connect(self._accept_if_rendered)
        buttons.addWidget(accept)
        layout.addLayout(buttons)

    def _accept_if_rendered(self) -> None:
        if self.preview.image is None:
            QMessageBox.warning(self, "PDF-Vorschau", "PDF-Seite konnte nicht angezeigt werden.")
            return
        self.accept()


def approve_batch(
    parent: QWidget, ready: list[tuple[int, Document]], mode: str,
) -> list[tuple[int, Document]]:
    """Require each document to be checked explicitly, with no default selections."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"Stapel freigeben – {mode}")
    dialog.resize(780, 500)
    layout = QVBoxLayout(dialog)
    description = QLabel(
        "Nur Belege anhaken, deren Daten, Sonderfälle und Positionszahl "
        "mit dem PDF abgeglichen sind."
    )
    description.setWordWrap(True)
    layout.addWidget(description)
    area = QScrollArea()
    area.setWidgetResizable(True)
    container = QWidget()
    items = QVBoxLayout(container)
    selections = []
    for item in ready:
        _, doc = item
        values = [*doc.draft.header.values(), *(v for line in doc.draft.lines for v in line.values())]
        automatic = sum(value.source.kind == "learned" for value in values)
        check = QCheckBox(
            f"{doc.path.name} · {len(doc.draft.lines)} Position(en) · {automatic} automatisch"
        )
        items.addWidget(check)
        selections.append((check, item))
    items.addStretch()
    area.setWidget(container)
    layout.addWidget(area, 1)
    buttons = QHBoxLayout()
    buttons.addStretch()
    cancel = QPushButton("Abbrechen")
    cancel.clicked.connect(dialog.reject)
    buttons.addWidget(cancel)
    accept = QPushButton("Angehakte freigeben")
    accept.setObjectName("primaryAction")

    def release() -> None:
        if not any(check.isChecked() for check, _ in selections):
            QMessageBox.warning(dialog, "Keine Belege ausgewählt", "Bitte mindestens einen Beleg anhaken.")
            return
        dialog.accept()

    accept.clicked.connect(release)
    buttons.addWidget(accept)
    layout.addLayout(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return []
    return [item for check, item in selections if check.isChecked()]
