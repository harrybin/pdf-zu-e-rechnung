"""Qt invoice review widget, independent of the desktop window and PDF viewer."""

import json
from collections.abc import Callable
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from iso4217 import Currency
from PySide6.QtCore import (
    QItemSelectionModel, QMimeData, QRect, QSignalBlocker, QSize, QTimer, Qt, Signal,
)
from PySide6.QtGui import QColor, QDrag, QFont, QFontMetrics, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QInputDialog,
    QLabel,
    QLayout,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from .batch import Document, State, chosen
from .extract import (
    LABEL_EVIDENCE,
    Box,
    Candidate,
    FieldReview,
    Review,
    apply_line_defaults,
    evidence,
    improves_rule,
    learn,
    learn_defaults,
    learn_field,
    learn_selected,
    map_region as extract_map_region,
    matches,
    preserve_independent_evidence,
    proposals,
)
from .invoice import HEADER, LINE, Draft, FieldRef, InvoiceError, Origin, Status, Value, canonical
from .mappings import Mapping, RuleStore, import_mapping, mapping_bytes, parse_mapping

EMPTY = FieldReview(Status.MISSING)
FIELD_MIME_TYPE = "application/x-e-rechnung-field"
OPTIONS = {
    "BT-3": ("380",),
    "BT-5": tuple(sorted(currency.name for currency in Currency if currency.exponent == 2)),
    "BT-81": ("30", "58"),
    "BT-151": ("S", "Z"),
}
CONFIRM_UNIQUE_LABEL = "Alle eindeutigen Vorschläge bestätigen"
ORIGINS = {
    "learned": "gelernte Regel",
    "imported": "importierte Regel",
    "label": "PDF-Fundstelle",
    "manual": "manuell",
    "ai": "KI-Vorschlag",
    "default": "Standardannahme",
    "generated": "Zeilenreihenfolge, nicht im PDF",
}


def _field(doc: Document, index: int, key: str) -> FieldReview:
    if doc.review is None:
        return EMPTY
    if index < 0:
        field = doc.review.header.get(key, EMPTY)
        default = {
            "BT-3": "380", "BT-5": "EUR", "BT-40": "DE", "BT-55": "DE",
            "BT-81": "58", "BT-115": "0",
        }.get(key)
        if field.state == Status.MISSING and default is not None:
            return FieldReview(Status.SUGGESTED, (
                Candidate(default, Origin("default"), 0, "Standardannahme, fachlich prüfen"),
            ))
        return _same_value_suggestion(field)
    line = doc.review.lines[index] if index < len(doc.review.lines) else {}
    field = line.get(key, EMPTY)
    if key == "BT-129" and field.state == Status.MISSING and not field.candidates:
        return FieldReview(Status.SUGGESTED, (
            Candidate("1", Origin("default"), 0, "Standardannahme, fachlich prüfen"),
        ))
    if key == "BT-126" and field.state == Status.MISSING:
        if index < len(doc.draft.lines) and key in doc.draft.lines[index]:
            return field
        number = str(index + 1)
        for other, values in enumerate(doc.draft.lines):
            if other == index:
                continue
            known = values.get(key)
            other_review = doc.review.lines[other] if other < len(doc.review.lines) else {}
            if ((known is not None and known.text == number) or
                    any(candidate.text == number
                        for candidate in other_review.get(key, EMPTY).candidates)):
                return field
        return FieldReview(Status.SUGGESTED, (
            Candidate(number, Origin("generated"), 0, "Reihenfolge; nicht im PDF belegt"),
        ))
    if field.state == Status.MISSING and key in {"BT-130", "BT-151"}:
        rate = doc.draft.lines[index].get("BT-152") if index < len(doc.draft.lines) else None
        rate_field = line.get("BT-152", EMPTY)
        if key == "BT-151" and (
            rate is not None and rate.text == "0"
            or rate is None and any(item.text == "0" for item in rate_field.candidates)
        ):
            return field
        return FieldReview(Status.SUGGESTED, (
            Candidate("HUR" if key == "BT-130" else "S", Origin("default"), 0,
                      "Standardannahme, fachlich prüfen"),
        ))
    return _same_value_suggestion(field)


def _same_value_suggestion(field: FieldReview) -> FieldReview:
    if (field.state == Status.AMBIGUOUS and 1 < len(field.candidates) < 12
            and len({candidate.text for candidate in field.candidates}) == 1):
        return FieldReview(Status.SUGGESTED, field.candidates)
    return field


def _single_suggestion(field: FieldReview) -> bool:
    return (field.state == Status.SUGGESTED and bool(field.candidates)
            and len({candidate.text for candidate in field.candidates}) == 1)


def save_preview(doc: Document) -> tuple[list[tuple[str, str, str]], list[tuple[int, str, Value]]]:
    """Return display rows and potential confirmations without modifying the document."""
    rows, updates = [], []
    for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
        for key, spec in (HEADER if index < 0 else LINE).items():
            label = f"{'Pos. ' + str(index + 1) + ': ' if index >= 0 else ''}{key} {spec.label}"
            field = _field(doc, index, key)
            if key in values:
                value = values[key]
                rows.append((label, value.text, f"bestätigt · {ORIGINS[value.source.kind]}"))
            elif index < 0 and key in doc.ignored:
                rows.append((label, "—", "ausgelassen"))
            elif _single_suggestion(field):
                candidate = field.candidates[0]
                value = chosen(candidate.text, field)
                updates.append((index, key, value))
                rows.append((label, candidate.text, f"prüfen · {ORIGINS[value.source.kind]}"))
            elif field.state == Status.AMBIGUOUS or field.candidates:
                rows.append((label, " / ".join(c.text for c in field.candidates),
                             "mehrdeutig · einzeln klären"))
            elif spec.required:
                rows.append((label, "—", "fehlt · einzeln ergänzen"))
    if not doc.draft.lines:
        rows.append(("Positionen", "—", "fehlt · Position hinzufügen"))
    return rows, updates


class _FieldTable(QTableWidget):
    editRequested = Signal(str)
    confirmRequested = Signal()

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        selected = self.selectionModel().selectedRows()
        if len(selected) != 1 or not supported_actions & Qt.DropAction.CopyAction:
            return
        index, key = self.item(selected[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        mime = QMimeData()
        payload = json.dumps({"index": index, "key": key}, separators=(",", ":"))
        mime.setData(FIELD_MIME_TYPE, payload.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.selectAll()
            return
        if self.selectionModel().selectedRows():
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.confirmRequested.emit()
                return
            modifiers = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier |
                         Qt.KeyboardModifier.MetaModifier)
            if (len(self.selectionModel().selectedRows()) == 1 and not event.modifiers() & modifiers
                    and event.text() and event.text().isprintable()):
                self.editRequested.emit(event.text())
                return
        super().keyPressEvent(event)


class _StatusItem(QTableWidgetItem):
    def __lt__(self, other: QTableWidgetItem) -> bool:
        return self.data(Qt.ItemDataRole.UserRole) < other.data(Qt.ItemDataRole.UserRole)


class _FieldNameDelegate(QStyledItemDelegate):
    @staticmethod
    def parts(text: str, ref: tuple[int, str]) -> tuple[str, str]:
        index, key = ref
        prefix = f"{key} " if index < 0 else f"Pos. {index + 1}: "
        return (prefix, text[len(prefix):]) if text.startswith(prefix) else ("", text)

    def paint(self, painter, option, index) -> None:
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        text = styled.text
        ref = index.data(Qt.ItemDataRole.UserRole)
        if not ref:
            super().paint(painter, option, index)
            return
        prefix, bold = self.parts(text, tuple(ref))
        style = styled.widget.style() if styled.widget else QApplication.style()
        text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, styled, styled.widget)
        styled.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, styled.widget)
        painter.save()
        painter.setClipRect(text_rect)
        role = (QPalette.ColorRole.HighlightedText if styled.state & QStyle.StateFlag.State_Selected
                else QPalette.ColorRole.Text)
        group = (QPalette.ColorGroup.Normal if styled.state & QStyle.StateFlag.State_Enabled
                 else QPalette.ColorGroup.Disabled)
        painter.setPen(styled.palette.color(group, role))
        normal_font = QFont(styled.font)
        normal_font.setBold(False)
        painter.setFont(normal_font)
        metrics = QFontMetrics(normal_font)
        prefix_width = metrics.horizontalAdvance(prefix)
        flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine
        if prefix_width >= text_rect.width():
            painter.drawText(text_rect, flags, metrics.elidedText(prefix, styled.textElideMode, text_rect.width()))
        else:
            painter.drawText(text_rect, flags, prefix)
            bold_rect = QRect(text_rect)
            bold_rect.setLeft(bold_rect.left() + prefix_width)
            bold_font = QFont(normal_font)
            bold_font.setBold(True)
            painter.setFont(bold_font)
            painter.drawText(
                bold_rect, flags, QFontMetrics(bold_font).elidedText(bold, styled.textElideMode, bold_rect.width())
            )
        painter.restore()


class _WideActionButton(QPushButton):
    def minimumSizeHint(self):
        return super().sizeHint()

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(size.width() * 2)
        return size


class _ActionLayout(QLayout):
    """Keep actions accessible as the available width changes."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(6)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def sizeHint(self):
        return QSize(sum(item.sizeHint().width() for item in self.items), self.heightForWidth(1200))

    def minimumSize(self):
        size = QSize()
        for item in self.items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size

    def _arrange(self, rect, apply):
        x, y, height = rect.x(), rect.y(), 0
        items = [item for item in self.items if not item.isEmpty()]
        minimums = [item.minimumSize().width() for item in items]
        extra = max(0, rect.width() - sum(minimums) - self.spacing() * (len(items) - 1))
        for item, minimum in zip(items, minimums):
            size = item.sizeHint()
            growth = min(extra, max(0, size.width() - minimum))
            extra -= growth
            width = minimum + growth
            remaining = rect.x() + rect.width() - x
            if height and width > remaining:
                x, y, height = rect.x(), y + height + self.spacing(), 0
                remaining = rect.width()
            size.setWidth(min(width, remaining))
            if apply:
                item.setGeometry(QRect(x, y, size.width(), size.height()))
            x += size.width() + self.spacing()
            height = max(height, size.height())
        return y + height - rect.y()


class _Toast(QFrame):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("toast")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setStyleSheet(
            "QFrame#toast { background: #1a1b24; color: #ffffff; "
            "border: 1px solid #27bbed; border-radius: 8px; } "
            "QFrame#toast QLabel { color: #ffffff; border: none; }"
        )
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.addWidget(self.message)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.hide()

    def show_message(self, message: str) -> None:
        self.message.setText(message)
        available_width = max(1, min(560, self.parentWidget().width() - 24))
        self.setFixedWidth(min(self.sizeHint().width(), available_width))
        self.adjustSize()
        self.move(
            max(12, (self.parentWidget().width() - self.width()) // 2),
            max(12, self.parentWidget().height() - self.height() - 16),
        )
        self.show()
        self.raise_()
        self.timer.start(3500)


class InvoiceEditor(QWidget):
    """Review one document; the host owns document selection and the PDF viewer."""

    changed = Signal()
    selectionChanged = Signal(int, str)
    pickRequested = Signal(int, str)

    def __init__(
        self, parent: QWidget | None = None, *,
        selected_documents: Callable[[], list[Document]] | None = None,
    ):
        super().__init__(parent)
        self.document: Document | None = None
        self.documents: list[Document] = []
        self.store: RuleStore | None = None
        self._selected_documents = selected_documents
        self._refreshing = False
        self._editing = False
        self._last_selection: list[tuple[int, str]] = []
        layout = QVBoxLayout(self)
        title = QLabel("Rechnungsfelder prüfen und bearbeiten")
        title.setObjectName("sectionTitle")
        title.setWordWrap(True)
        title.setToolTip(
            "Werte bestätigen oder ändern, Positionen verwalten und Felder im PDF zuordnen."
        )
        layout.addWidget(title)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.fields = _FieldTable(0, 5)
        self.fields.setObjectName("invoiceFields")
        self.fields.setItemDelegateForColumn(0, _FieldNameDelegate(self.fields))
        self.fields.setHorizontalHeaderLabels(("Feld", "Wert", "Status", "Herkunft", "Zuordnung"))
        self.fields.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.fields.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.fields.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.fields.setDragEnabled(True)
        self.fields.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.fields.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.fields.setAccessibleName("Rechnungsfelder")
        self.fields.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.fields.customContextMenuRequested.connect(self._field_context_menu)
        self.fields.horizontalHeader().setStretchLastSection(True)
        self.fields.setSortingEnabled(True)
        self.fields.sortByColumn(2, Qt.SortOrder.AscendingOrder)
        self.fields.itemSelectionChanged.connect(self._selection_changed)
        self.fields.editRequested.connect(self._type_into_field)
        self.fields.confirmRequested.connect(lambda: self._action(self.confirm_field))
        self.details = QLabel("Feld auswählen.")
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        self.value = QComboBox()
        self.value.setEditable(True)
        self.value.setAccessibleName("Wert für ausgewählte Felder")
        self.value.lineEdit().textEdited.connect(self._mark_editing)
        self.value.activated.connect(self._mark_editing)
        self.value.lineEdit().returnPressed.connect(lambda: self._action(self.confirm_field))
        layout.addWidget(self.value)
        self.prefer_rule_button = QPushButton("Regel für dieses Feld bevorzugen…")
        self.prefer_rule_button.clicked.connect(lambda: self._action(self.prefer_rule))
        self.prefer_rule_button.hide()
        layout.addWidget(self.prefer_rule_button)
        layout.addWidget(self.fields, 1)
        self.action_bar = QWidget()
        self.action_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.action_layout = _ActionLayout(self.action_bar)
        confirm_all = self.confirm_all_button = _WideActionButton(CONFIRM_UNIQUE_LABEL)
        confirm_all.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        if selected_documents is not None:
            confirm_all.setToolTip("Eindeutige Vorschläge in allen markierten PDFs bestätigen")
        confirm_all.setObjectName("primaryAction")
        confirm_all.clicked.connect(lambda: self._action(self.confirm_unique))
        self.action_layout.addWidget(confirm_all)
        button = QPushButton("Bestätigen")
        button.clicked.connect(lambda: self._action(self.confirm_field))
        self.action_layout.addWidget(button)
        self.pick_button = QPushButton("PDF zuordnen")
        self.pick_button.setToolTip("Ausgewähltes Feld im PDF zuordnen")
        self.pick_button.setAccessibleName("Feld im PDF zuordnen")
        self.pick_button.clicked.connect(lambda: self._action(self._request_pick))
        self.action_layout.addWidget(self.pick_button)
        self.more_button = QPushButton("Weitere Aktionen")
        menu = QMenu(self.more_button)
        for label, action in (
            ("Weglassen / löschen", self.clear_field),
            ("Position hinzufügen", self.add_line),
            ("Position entfernen", self.remove_line),
            ("Mapping laden", self.load_mapping),
            ("Regelpriorität für Feld zurücksetzen", self.reset_rule_priority),
            ("Ausgewählte Regeln merken", self.remember_field),
            ("Alle Regeln merken", self.remember),
        ):
            item = menu.addAction(label)
            item.triggered.connect(lambda _checked=False, fn=action: self._action(fn))
        self.more_button.setMenu(menu)
        self.action_layout.addWidget(self.more_button)
        self.common_buttons = (button, self.pick_button, self.more_button)
        self.toast = _Toast(self)
        self.refresh()

    def _action(self, action):
        try:
            if (action not in (self.confirm_field, self.clear_field)
                    and not self.discard_pending_edit()):
                return
            action()
        except (InvoiceError, OSError, ValueError) as exc:
            self.toast.show_message(str(exc))

    def _document(self) -> Document:
        if self.document is None or self.document.review is None:
            raise InvoiceError("Zuerst einen Beleg mit lesbarem Text auswählen.")
        return self.document

    def _mark_editing(self) -> None:
        self._editing = True

    def _type_into_field(self, text: str) -> None:
        if not self.value.isEnabled():
            return
        self.value.setEditText(text)
        self.value.setFocus()
        self.value.lineEdit().setCursorPosition(len(text))
        self._mark_editing()

    def _discard_edit(self) -> bool:
        if self._editing and not self._confirm(
            "Unbestätigte Eingabe", "Unbestätigte Eingabe verwerfen?"
        ):
            return False
        self._editing = False
        return True

    def discard_pending_edit(self) -> bool:
        """Discard unconfirmed input with consent; return False without changes on refusal."""
        pending = self._editing
        if not self._discard_edit():
            return False
        if pending:
            self._selection_changed()
        return True

    def _request_pick(self) -> None:
        self._document()
        selected = self._selection()
        if len(selected) != 1:
            raise InvoiceError("Für die Zuordnung genau ein Feld auswählen.")
        self.pickRequested.emit(*selected[0])

    def set_document(self, document: Document | None, documents: list[Document],
                     store: RuleStore) -> bool:
        if not self._discard_edit():
            return False
        self.document, self.documents, self.store = document, documents, store
        self._last_selection = []
        self.refresh()
        return True

    def _selection(self) -> list[tuple[int, str]]:
        return [tuple(self.fields.item(row.row(), 0).data(Qt.ItemDataRole.UserRole))
                for row in self.fields.selectionModel().selectedRows()]

    def select_fields(self, fields: list[tuple[int, str]]) -> None:
        """Select field references; useful to hosts navigating validation errors."""
        with QSignalBlocker(self.fields):
            self.fields.clearSelection()
            model = self.fields.selectionModel()
            for row in range(self.fields.rowCount()):
                if tuple(self.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) in fields:
                    model.select(self.fields.model().index(row, 0),
                                 QItemSelectionModel.SelectionFlag.Select |
                                 QItemSelectionModel.SelectionFlag.Rows)
        self._selection_changed()

    def refresh(self, selected: list[tuple[int, str]] | None = None) -> None:
        doc = self.document
        if selected is None:
            selected = self._selection()
        self._refreshing = True
        self.fields.setSortingEnabled(False)
        self.fields.setRowCount(0)
        self.value.clear()
        self.prefer_rule_button.hide()
        self.summary.setText(doc.message if doc else "Kein Beleg ausgewählt.")
        if doc and doc.review:
            if not doc.draft.lines:
                self.summary.setText(self.summary.text() + " Keine Position vorhanden.")
            rules = ([doc.imported] if doc.imported is not None else
                     [rule for _, rule in self.store.list()])
            rules = [rule for rule in rules if matches(doc.rows, rule)]
            for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
                for key, spec in (HEADER if index < 0 else LINE).items():
                    field = _field(doc, index, key)
                    value = values.get(key)
                    invalid = (index, key) in doc.invalid_fields
                    confirmed = value is not None and value.status == Status.CONFIRMED
                    candidate = field.candidates[0] if field.candidates else None
                    ambiguous = (
                        value is None and field.state == Status.AMBIGUOUS
                        and not (index < 0 and key in doc.ignored)
                    )
                    origin = value.source if value else (
                        chosen(candidate.text, field).source if candidate and not ambiguous else None
                    )
                    mapped = any(key in rule["fields"] if index < 0 else
                                 any(key in table["columns"] for table in rule["lines"])
                                 for rule in rules)
                    if ambiguous:
                        status = "mehrdeutig"
                    elif invalid:
                        status = "korrigieren" if confirmed else "prüfen"
                    elif value:
                        status = ("automatisch (gelernt)"
                                  if value.source.kind == "learned" and field.state == Status.CONFIRMED
                                  else "bestätigt")
                    elif index < 0 and key in doc.ignored:
                        status = "ausgelassen (Regel)" if key in doc.learned_ignored else "ausgelassen"
                    else:
                        status = {Status.MISSING: "fehlt" if spec.required else "optional",
                                  Status.AMBIGUOUS: "mehrdeutig",
                                  Status.SUGGESTED: "Vorschlag",
                                  Status.CONFIRMED: "Vorschlag"}[field.state]
                    priority = {
                        "fehlt": 0, "prüfen": 1, "korrigieren": 1, "mehrdeutig": 2, "Vorschlag": 3,
                        "optional": 4, "bestätigt": 5, "automatisch (gelernt)": 5,
                        "ausgelassen": 6, "ausgelassen (Regel)": 6,
                    }[status]
                    if value is None and spec.required and field.state == Status.MISSING:
                        priority = 0
                    if ambiguous and invalid:
                        priority = 1
                    name = f"{key} {spec.label}" if index < 0 else f"Pos. {index + 1}: {key} {spec.label}"
                    location = ORIGINS[origin.kind] if origin else ""
                    if origin and origin.page:
                        location += f", S. {origin.page}"
                    display_value = ("Mehrere Vorschläge – bitte auswählen" if ambiguous else
                                     value.text if value else candidate.text if candidate else "")
                    row = self.fields.rowCount()
                    self.fields.insertRow(row)
                    for column, text in enumerate((name, display_value, status, location,
                                                   "zugeordnet" if mapped else "nicht zugeordnet")):
                        item = _StatusItem(text) if column == 2 else QTableWidgetItem(text)
                        if column == 2:
                            item.setData(Qt.ItemDataRole.UserRole, priority)
                        if ambiguous and column in {1, 2}:
                            item.setToolTip("Vorschlag auswählen oder Wert eingeben.")
                        if column == 2 and confirmed and not invalid:
                            item.setBackground(QColor("#e4f5ef"))
                            item.setForeground(QColor("#17644f"))
                        if column == 2 and (invalid or status in {"fehlt", "mehrdeutig"}):
                            item.setForeground(QColor("#a52c32"))
                        if column == 1 or (column == 2 and (invalid or status in {"fehlt", "mehrdeutig"})):
                            font = QFont(item.font())
                            font.setBold(True)
                            item.setFont(font)
                        if column == 0:
                            item.setData(Qt.ItemDataRole.UserRole, (index, key))
                        self.fields.setItem(row, column, item)
                    if ambiguous and field.candidates:
                        choices = QComboBox()
                        choices.setAccessibleName(f"Mehrdeutigen Wert auswählen: {name}")
                        choices.setToolTip("Auswahl bestätigt den Wert und priorisiert eindeutige Regeln für dieses Feld.")
                        choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                        choices.addItems(list(dict.fromkeys(candidate.text for candidate in field.candidates)))
                        choices.setMaxVisibleItems(choices.count())
                        choices.view().setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                        height = sum(choices.view().sizeHintForRow(i) for i in range(choices.count()))
                        choices.view().setMinimumHeight(min(
                            height + choices.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent),
                            choices.screen().availableGeometry().height() - 40,
                        ))
                        width = max(QFontMetrics(choices.font()).horizontalAdvance(choices.itemText(i))
                                    for i in range(choices.count())) + 32
                        choices.view().setMinimumWidth(min(width, choices.screen().availableGeometry().width()))
                        for i in range(choices.count()):
                            choices.setItemData(i, choices.itemText(i), Qt.ItemDataRole.ToolTipRole)
                        choices.setPlaceholderText("Vorschlag auswählen…")
                        choices.setCurrentIndex(-1)
                        choices.activated.connect(
                            lambda position, widget=choices, document=doc, ref=(index, key):
                            QTimer.singleShot(
                                0, lambda text=widget.itemText(position):
                                self._choose_table_value(document, ref, text)
                            )
                        )
                        self.fields.setCellWidget(row, 1, choices)
                    correct = status == "korrigieren"
                    if correct or (status == "prüfen" and (value is not None or _single_suggestion(field))):
                        button = QPushButton("korrigieren" if correct else "prüfen ✓")
                        button.setToolTip(doc.message if correct else "Wert bestätigen")
                        button.setAccessibleName(f"Wert {'korrigieren' if correct else 'bestätigen'}: {name}")
                        button.setStyleSheet(
                            "color: #a52c32; font-weight: 600; text-align: left; "
                            "min-height: 0px; padding: 0px 6px;"
                        )
                        button.clicked.connect(
                            lambda _checked=False, field=(index, key), needs_edit=correct:
                            self._activate_status_action(field, correct=needs_edit)
                        )
                        self.fields.setCellWidget(row, 2, button)
        self.fields.setSortingEnabled(True)
        self._refreshing = False
        self.select_fields(selected)
        self._selection_changed()

    def _selection_changed(self) -> None:
        if self._refreshing:
            return
        selected = self._selection()
        if self._editing:
            if selected == self._last_selection:
                return
            if not self._discard_edit():
                self.select_fields(self._last_selection)
                return
        self._last_selection = selected
        self.pick_button.setEnabled(
            self.document is not None and self.document.review is not None and len(selected) == 1
        )
        self.value.clear()
        self.prefer_rule_button.hide()
        self.value.lineEdit().setPlaceholderText("")
        if not selected or self.document is None:
            self.details.setText("Feld auswählen.")
            self.value.setEnabled(False)
            return
        doc = self.document
        parsers = {(HEADER if index < 0 else LINE)[key].parser for index, key in selected}
        self.value.setEnabled(len(parsers) == 1)
        index, key = selected[0]
        self.selectionChanged.emit(index, key)
        if len(selected) > 1:
            values = [(doc.draft.header if i < 0 else doc.draft.lines[i]).get(k)
                      for i, k in selected]
            if all(value is not None and value.text == values[0].text for value in values):
                self.value.setEditText(values[0].text)
            self.details.setText("Gemeinsamen Wert eingeben oder eindeutige Vorschläge bestätigen.")
            return
        field = _field(doc, index, key)
        rule_ids = {rule for candidate in field.candidates for rule in candidate.rule_ids}
        self.prefer_rule_button.setVisible(field.state == Status.AMBIGUOUS and len(rule_ids) > 1)
        self.value.addItems(list(dict.fromkeys([*(c.text for c in field.candidates),
                                               *OPTIONS.get(key, ())])))
        value = (doc.draft.header if index < 0 else doc.draft.lines[index]).get(key)
        ambiguous = value is None and field.state == Status.AMBIGUOUS
        if ambiguous:
            self.value.setCurrentIndex(-1)
            self.value.lineEdit().setPlaceholderText("Vorschlag auswählen oder Wert eingeben")
        self.value.setEditText(value.text if value else field.candidates[0].text
                               if field.state == Status.SUGGESTED and field.candidates else "")
        details = " | ".join(
            f"{c.text} / {ORIGINS[c.source.kind]}"
            f"{', S. ' + str(c.source.page) if c.source.page else ''}"
            f" {c.source.box or ''} / {c.score}: {c.reason}"
            for c in field.candidates[:4]
        ) or "Manuell prüfen. Datum JJJJ-MM-TT, Zahlen mit Dezimalpunkt."
        self.details.setText(("Mehrere Vorschläge: Bitte einen Wert auswählen oder eingeben. "
                              if ambiguous else "") + details)

    def _field_context_menu(self, position) -> None:
        selected = self._selection()
        menu = QMenu(self.fields)
        confirm = menu.addAction("Feld bestätigen")
        confirm.setEnabled(bool(selected))
        confirm.triggered.connect(lambda: self._action(self.confirm_field))
        confirm_all = menu.addAction(CONFIRM_UNIQUE_LABEL)
        confirm_all.triggered.connect(lambda: self._action(self.confirm_unique))
        menu.addSeparator()
        assign = menu.addAction("Feld im PDF zuordnen")
        assign.setEnabled(len(selected) == 1)
        assign.triggered.connect(lambda: self._action(self._request_pick))
        clear = menu.addAction("Weglassen / löschen")
        clear.setEnabled(bool(selected))
        clear.triggered.connect(lambda: self._action(self.clear_field))
        remember = menu.addAction("Ausgewählte Regeln merken")
        remember.setEnabled(bool(selected))
        remember.triggered.connect(lambda: self._action(self.remember_field))
        reset_priority = menu.addAction("Regelpriorität für Feld zurücksetzen")
        reset_priority.setEnabled(len(selected) == 1)
        reset_priority.triggered.connect(lambda: self._action(self.reset_rule_priority))
        menu.addSeparator()
        add_line = menu.addAction("Position hinzufügen")
        add_line.triggered.connect(lambda: self._action(self.add_line))
        remove_line = menu.addAction("Position entfernen")
        remove_line.setEnabled(bool(selected))
        remove_line.triggered.connect(lambda: self._action(self.remove_line))
        menu.addSeparator()
        mapping = menu.addAction("Mapping laden")
        mapping.triggered.connect(lambda: self._action(self.load_mapping))
        menu.exec(self.fields.viewport().mapToGlobal(position))

    def _activate_status_action(self, field: tuple[int, str], *, correct: bool) -> None:
        self.select_fields([field])
        if self._selection() != [field]:
            return
        if correct:
            self.value.lineEdit().setFocus()
            self.value.lineEdit().selectAll()
        else:
            self._action(self.confirm_field)

    def _choose_table_value(self, document: Document, ref: tuple[int, str], text: str) -> None:
        if self.document is not document:
            return
        if not self.discard_pending_edit():
            self._reset_table_choice(ref)
            return
        try:
            self._confirm_table_value(document, ref, text)
        except (InvoiceError, OSError, ValueError) as exc:
            self._reset_table_choice(ref)
            self.toast.show_message(str(exc))

    def _reset_table_choice(self, ref: tuple[int, str]) -> None:
        for row in range(self.fields.rowCount()):
            if tuple(self.fields.item(row, 0).data(Qt.ItemDataRole.UserRole)) == ref:
                choice = self.fields.cellWidget(row, 1)
                if isinstance(choice, QComboBox):
                    choice.setCurrentIndex(-1)
                return

    def _confirm_table_value(self, doc: Document, ref: tuple[int, str], text: str) -> None:
        index, key = ref
        field = _field(doc, index, key)
        values = doc.draft.header if index < 0 else doc.draft.lines[index]
        if (field.state != Status.AMBIGUOUS or key in values
                or not any(candidate.text == text for candidate in field.candidates)):
            raise InvoiceError("Der Vorschlag ist nicht mehr aktuell; bitte erneut auswählen.")
        try:
            normalized = canonical(text, (HEADER if index < 0 else LINE)[key].parser)
        except ValueError as exc:
            raise InvoiceError(f"{key}: Eingabeformat prüfen.") from exc
        value = Value(normalized, chosen(text, field).source, Status.CONFIRMED)
        priority_saved = self._prioritize_choice(doc, index, key, value, field)
        values[key] = value
        if index < 0:
            doc.ignored.discard(key)
            doc.learned_ignored.discard(key)
            doc.empty_ignored.discard(key)
        self._changed([ref])
        self._learn_confirmed_edits(doc, [ref])
        self.toast.show_message(
            "Wert bestätigt und Regelpriorität für dieses Feld gespeichert."
            if priority_saved else "Wert bestätigt; keine eindeutige Regelpriorität gespeichert."
        )

    def _prioritize_choice(
        self, doc: Document, index: int, key: str, value: Value, field: FieldReview
    ) -> bool:
        """Persist an explicit choice so the same layout resolves this field on reload."""
        support: dict[str, set[str]] = {}
        for candidate in field.candidates:
            for rule in evidence(candidate) or candidate.rule_ids:
                support.setdefault(rule, set()).add(candidate.text)
        winners = {rule for rule, texts in support.items()
                   if texts == {value.text} and rule != LABEL_EVIDENCE}
        losers = {rule for candidate in field.candidates if candidate.text != value.text
                  for rule in evidence(candidate) or ()} - winners
        if not losers or not winners and (value.source.page is None or value.source.box is None):
            return False
        available = dict(self.store.list())
        if doc.imported is not None:
            available[sha256(mapping_bytes(doc.imported)).hexdigest()] = doc.imported
        if not (winners | losers) - {LABEL_EVIDENCE} <= available.keys():
            raise InvoiceError("Eine beteiligte Regel ist nicht mehr verfügbar. Beleg erneut laden.")
        if doc.source is not None:
            doc.source.unchanged()
        if not winners:
            rule = self._choice_rule(doc, index, key, value)
            if rule is None:
                return False
            winners = {rule}
        preferences = self.store.preferences()
        comparisons = preferences.setdefault(key, set())
        for winner in winners:
            for loser in losers:
                comparisons.discard((loser, winner))
                comparisons.add((winner, loser))
        learned = [rule for _, rule in self.store.list()]
        review = self._priority_review(doc, index, key, learned, preferences)
        self.store.prefer_many(key, winners, losers)
        doc.update_review(review)
        return True

    def _choice_rule(self, doc: Document, index: int, key: str, value: Value) -> str | None:
        """Learn a rule for exactly the chosen PDF location when no existing rule isolates it."""
        source = value.source
        if doc.review is None or source.page is None or source.box is None:
            return None
        header = dict(doc.draft.header)
        lines = [dict(line) for line in doc.draft.lines]
        (header if index < 0 else lines[index])[key] = value
        draft = Draft(header, tuple(lines))
        try:
            region = extract_map_region(doc.rows, draft, None, key, source.page, source.box)
            rule = learn_field(doc.rows, doc.review, draft, region, index, key, _detected=True)
        except InvoiceError:
            return None
        check = proposals(doc.rows, imported=rule)
        found = (check.header.get(key, EMPTY) if index < 0 else
                 check.lines[index].get(key, EMPTY) if index < len(check.lines) else EMPTY)
        if [candidate.text for candidate in found.candidates] != [value.text]:
            return None
        return self.store.remember(rule)

    def prefer_rule(self) -> None:
        doc = self._document()
        selected = self._selection()
        if len(selected) != 1:
            raise InvoiceError("Für die Regelpriorität genau ein Feld auswählen.")
        index, key = selected[0]
        field = _field(doc, index, key)
        candidates = field.candidates
        ids = sorted({rule for candidate in candidates for rule in candidate.rule_ids})
        if field.state != Status.AMBIGUOUS or len(ids) < 2:
            raise InvoiceError("Für dieses Feld gibt es keinen Konflikt zwischen Regeln.")
        available = dict(self.store.list())
        learned = list(available.values())
        learned_ids = set(available)
        if doc.imported is not None:
            available[sha256(mapping_bytes(doc.imported)).hexdigest()] = doc.imported
        if any(rule not in available for rule in ids):
            raise InvoiceError("Eine beteiligte Regel ist nicht mehr verfügbar. Beleg erneut laden.")
        labels = []
        for number, rule in enumerate(ids, 1):
            values = list(dict.fromkeys(candidate.text for candidate in candidates
                                        if rule in candidate.rule_ids))
            kind = "gespeichert" if rule in learned_ids else "importiert"
            labels.append(f"Regel {number}: {kind} · {rule[:10]} · {' / '.join(values)}")
        label, accepted = QInputDialog.getItem(
            self, "Regel bevorzugen", f"Regel für {key} auswählen:", labels, 0, False
        )
        if not accepted:
            return
        winner = ids[labels.index(label)]
        if len({candidate.text for candidate in candidates if winner in candidate.rule_ids}) != 1:
            raise InvoiceError("Die gewählte Regel ist selbst nicht eindeutig; zuerst im PDF prüfen.")
        if doc.source is not None:
            doc.source.unchanged()
        preferences = self.store.preferences()
        comparisons = preferences.setdefault(key, set())
        for loser in set(ids) - {winner}:
            comparisons.discard((loser, winner))
            comparisons.add((winner, loser))
        review = self._priority_review(doc, index, key, learned, preferences)
        self.store.prefer(key, winner, set(ids) - {winner})
        doc.update_review(review)
        self._changed(selected)
        self.toast.show_message("Regelpriorität für dieses Feld gespeichert; Wert prüfen.")

    def _priority_review(self, doc, index, key, learned, preferences):
        review = proposals(doc.rows, learned, doc.imported, preferences)
        if len(review.lines) != len(doc.review.lines):
            raise InvoiceError("Die Positionen haben sich geändert; Beleg zuerst erneut laden.")

        def current(new: FieldReview, old: FieldReview) -> FieldReview:
            # The user decides in this session; only a reload applies the learned result itself.
            field = preserve_independent_evidence(new, old)
            return (FieldReview(Status.SUGGESTED, field.candidates)
                    if field.state == Status.CONFIRMED else field)

        if index < 0:
            field = current(review.header[key], doc.review.header.get(key, EMPTY))
            review = Review({**doc.review.header, key: field},
                            doc.review.lines, doc.review.notes)
        else:
            review = Review(doc.review.header, tuple(
                {**old, key: current(new[key], old.get(key, EMPTY))}
                for old, new in zip(doc.review.lines, review.lines, strict=True)
            ), doc.review.notes)
        return review

    def reset_rule_priority(self) -> None:
        doc = self._document()
        selected = self._selection()
        if len(selected) != 1:
            raise InvoiceError("Zum Zurücksetzen genau ein Feld auswählen.")
        index, key = selected[0]
        preferences = self.store.preferences()
        if key not in preferences:
            raise InvoiceError("Für dieses Feld ist keine Regelpriorität gespeichert.")
        if doc.source is not None:
            doc.source.unchanged()
        preferences.pop(key)
        review = self._priority_review(
            doc, index, key, [rule for _, rule in self.store.list()], preferences
        )
        self.store.clear_preferences(key)
        doc.update_review(review)
        self._changed(selected)
        self.toast.show_message("Regelpriorität für dieses Feld zurückgesetzt.")

    def _changed(self, selected=None) -> None:
        self._drafts_changed([self._document()], selected)

    def _drafts_changed(self, documents: list[Document], selected: list[FieldRef] | None = None) -> None:
        self._editing = False
        for doc in documents:
            doc.xml = doc.pdfa = doc.fidelity = "ungeprüft"
            doc.refresh_readiness()
        self.refresh(selected)
        self.changed.emit()

    def _confirm(self, title: str, message: str) -> bool:
        return QMessageBox.question(self, title, message, QMessageBox.StandardButton.Yes |
                                    QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def confirm_field(self) -> None:
        doc = self._document()
        selected = self._selection()
        if not selected:
            raise InvoiceError("Zuerst ein Feld auswählen.")
        entered = self.value.currentText().strip()
        updates, omitted = [], set()
        if len(selected) > 1 and entered:
            parsers = {(HEADER if i < 0 else LINE)[k].parser for i, k in selected}
            if len(parsers) != 1:
                raise InvoiceError("Für gemeinsame Eingabe gleichartige Feldtypen auswählen.")
        for index, key in selected:
            values = doc.draft.header if index < 0 else doc.draft.lines[index]
            field = _field(doc, index, key)
            if (len(selected) == 1 and not entered and key not in values
                    and field.state == Status.AMBIGUOUS):
                raise InvoiceError(f"{key}: Vorschlag auswählen oder Wert eingeben.")
            if not entered and len(selected) > 1 and key in values:
                continue
            if not entered and index < 0 and not HEADER[key].required and not field.candidates:
                if key not in values:
                    omitted.add(key)
                    continue
            if not entered and len(selected) > 1:
                if not _single_suggestion(field):
                    raise InvoiceError(f"{key}: Nur eindeutige Vorschläge gemeinsam bestätigen.")
                text = field.candidates[0].text
            else:
                try:
                    text = canonical(entered, (HEADER if index < 0 else LINE)[key].parser)
                except ValueError as exc:
                    raise InvoiceError(f"{key}: Eingabeformat prüfen.") from exc
            updates.append((index, key, chosen(text, field)))
        priorities = set()
        if len(updates) == 1:
            index, key, value = updates[0]
            field = _field(doc, index, key)
            if (field.state == Status.AMBIGUOUS
                    and any(candidate.text == value.text for candidate in field.candidates)
                    and self._prioritize_choice(doc, index, key, value, field)):
                priorities.add(key)
        for index, key, value in updates:
            (doc.draft.header if index < 0 else doc.draft.lines[index])[key] = value
            if index < 0:
                doc.ignored.discard(key)
                doc.learned_ignored.discard(key)
                doc.empty_ignored.discard(key)
        doc.ignored.update(omitted)
        doc.empty_ignored.update(omitted)
        if updates or omitted:
            self._changed(selected)
            if any((index, key) in doc.invalid_fields for index, key, _ in updates):
                self.toast.show_message(doc.message)
                return
            saved = self._learn_confirmed_edits(doc, [(i, k) for i, k, _ in updates])
            if saved:
                reload = proposals(doc.rows, [rule for _, rule in self.store.list()], None,
                                   self.store.preferences())
                for index, key, _ in updates:
                    rule = saved.get(key)
                    lines = reload.lines
                    field = (reload.header.get(key, EMPTY) if index < 0 else
                             lines[index].get(key, EMPTY) if index < len(lines) else EMPTY)
                    value = (doc.draft.header if index < 0 else doc.draft.lines[index])[key]
                    losers = {loser for candidate in field.candidates if candidate.text != value.text
                              for loser in evidence(candidate) or ()} - {rule}
                    if (rule and field.state == Status.AMBIGUOUS and losers and any(
                            rule in candidate.rule_ids and candidate.text == value.text
                            for candidate in field.candidates)):
                        self.store.prefer_many(key, {rule}, losers)
                        priorities.add(key)
            if updates:
                count = len(updates)
                self.toast.show_message(
                    ("Wert bestätigt." if count == 1 else f"{count} Werte bestätigt.")
                    + (" Regelpriorität gespeichert." if priorities else "")
                )
            else:
                self.toast.show_message("Optionales Feld ausgelassen.")

    def _learn_confirmed_edits(self, doc: Document, updated: list[tuple[int, str]]) -> dict[str, str]:
        if doc.review is None or doc.source is None:
            return {}
        eligible = {}
        for index, key in updated:
            value = (doc.draft.header if index < 0 else doc.draft.lines[index])[key]
            manual = doc.manual_mappings.get(key)
            if (manual is None and value.source.kind == "manual"
                    and len({candidate.source for candidate in _field(doc, index, key).candidates
                             if candidate.text == value.text}) > 1):
                continue
            if manual is not None or value.source.kind == "manual":
                eligible.setdefault(key, (index, manual))
        if not eligible:
            return {}
        doc.source.unchanged()
        saved, pending = {}, []
        for key, (index, manual) in sorted(eligible.items()):
            try:
                rule = learn_selected(doc.rows, doc.review, doc.draft, manual, [(index, key)])
            except InvoiceError:
                pending.append(key)
                continue
            saved[key] = self.store.remember(rule)
        messages = []
        if saved:
            messages.append("Lokal als Regel gespeichert: " + ", ".join(saved) + ".")
        if pending:
            messages.append("Nur für diesen Beleg bestätigt, keine eindeutige Regel: "
                            + ", ".join(pending) + ".")
        if messages and doc is self.document:
            self.summary.setText(" ".join(messages))
        return saved

    def clear_field(self) -> None:
        doc, selected = self._document(), self._selection()
        if not selected:
            raise InvoiceError("Zuerst ein Feld auswählen.")
        for index, key in selected:
            (doc.draft.header if index < 0 else doc.draft.lines[index]).pop(key, None)
            if index < 0:
                doc.ignored.add(key)
                doc.learned_ignored.discard(key)
                doc.empty_ignored.discard(key)
        self._changed(selected)

    def confirm_unique(self) -> None:
        selected = self._selected_documents() if self._selected_documents is not None else [self._document()]
        documents = [doc for doc in selected if doc.review is not None]
        if not documents:
            raise InvoiceError("Zuerst einen Beleg mit lesbarem Text auswählen.")
        changed: list[tuple[Document, list[FieldRef]]] = []
        for doc in documents:
            updates = []
            for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
                for key in HEADER if index < 0 else LINE:
                    field = _field(doc, index, key)
                    if (key not in values and _single_suggestion(field)
                            and not (index < 0 and key in doc.ignored)):
                        updates.append((index, key, chosen(field.candidates[0].text, field)))
            if updates:
                for index, key, value in updates:
                    (doc.draft.header if index < 0 else doc.draft.lines[index])[key] = value
                changed.append((doc, [(index, key) for index, key, _ in updates]))
        if changed:
            self._drafts_changed([doc for doc, _ in changed])
            for doc, fields in changed:
                self._learn_confirmed_edits(doc, fields)
            count = sum(len(fields) for _, fields in changed)
            scope = (
                " in 1 Beleg" if len(changed) == 1 else f" in {len(changed)} Belegen"
            ) if len(selected) > 1 else ""
            message = (
                f"Ein eindeutiger Vorschlag{scope} bestätigt." if count == 1
                else f"{count} eindeutige Vorschläge{scope} bestätigt."
            )
        else:
            message = "Keine offenen eindeutigen Vorschläge."
            if any(doc.state == State.REVIEW for doc in documents):
                message += " Weitere Prüfungen sind erforderlich."
        skipped = len(selected) - len(documents)
        if skipped:
            subject = "1 Beleg" if skipped == 1 else f"{skipped} Belege"
            message += f" {subject} ohne lesbaren Text übersprungen."
        self.toast.show_message(message)

    def add_line(self) -> None:
        doc = self._document()
        if len(doc.draft.lines) >= 500:
            raise InvoiceError("Höchstens 500 Positionen im Pilot.")
        rules = [rule for _, rule in self.store.list()]
        if doc.imported is not None:
            rules.append(doc.imported)
        review = Review(doc.review.header, (*doc.review.lines, *(
            {} for _ in range(len(doc.draft.lines) + 1 - len(doc.review.lines)))),
            doc.review.notes)
        doc.update_review(apply_line_defaults(review, doc.rows, rules, self.store.preferences()))
        doc.draft = Draft(doc.draft.header, (*doc.draft.lines, {}))
        self._changed([(len(doc.draft.lines) - 1, "BT-126")])

    def remove_line(self) -> None:
        doc, selected = self._document(), self._selection()
        if not selected or any(i < 0 or i >= len(doc.draft.lines) for i, _ in selected):
            raise InvoiceError("Nur Felder vorhandener Positionen auswählen.")
        positions = {i for i, _ in selected}
        if not self._confirm("Position entfernen", "Positionen " +
                             ", ".join(str(i + 1) for i in sorted(positions)) + " entfernen?"):
            return
        doc.draft = Draft(doc.draft.header, tuple(line for i, line in enumerate(doc.draft.lines)
                                                  if i not in positions))
        doc.review = Review(doc.review.header, tuple(line for i, line in enumerate(doc.review.lines)
                                                     if i not in positions), doc.review.notes)
        self._changed([])

    def map_region(self, page: int, box: Box) -> None:
        doc, selected = self._document(), self._selection()
        if len(selected) != 1:
            raise InvoiceError("Für die Zuordnung genau ein Feld auswählen.")
        index, key = selected[0]
        if doc.source is None:
            raise InvoiceError("Zuerst ein PDF mit lesbarem Text auswählen.")
        doc.source.unchanged()
        rules = [rule for _, rule in self.store.list()]
        base = doc.imported or next((rule for rule in rules if matches(doc.rows, rule)), None)
        mapping = extract_map_region(doc.rows, doc.draft, base, key, page, box)
        review = apply_line_defaults(proposals(doc.rows, imported=mapping), doc.rows, rules,
                                     self.store.preferences())
        if index < 0 and not review.header[key].candidates:
            raise InvoiceError("Mapping liefert keinen Wert; Bereich und Format prüfen.")
        manual = deepcopy(mapping)
        manual["fields"] = {key: mapping["fields"][key]} if index < 0 and key in mapping["fields"] else {}
        manual["lines"] = [
            {**table, "columns": {key: table["columns"][key]}}
            for table in mapping["lines"] if index >= 0 and key in table["columns"]
        ]
        manual = parse_mapping(mapping_bytes(manual))
        if ((index < 0 and key in doc.draft.header) or
                (index >= 0 and (any(doc.draft.lines) or
                                 len(doc.draft.lines) != len(review.lines)))):
            if not self._confirm("Zuordnung ersetzt Angaben",
                                 "Bisherige bestätigte Angaben für die Zuordnung verwerfen?"):
                return
        if not self._discard_edit():
            return
        doc.imported = mapping
        doc.update_review(review)
        doc.manual_mappings[key] = manual
        if index < 0:
            doc.draft.header.pop(key, None)
            doc.ignored.discard(key)
            doc.learned_ignored.discard(key)
            doc.empty_ignored.discard(key)
        else:
            doc.draft = Draft(doc.draft.header, tuple({} for _ in review.lines))
        self._changed([(index, key)])

    def load_mapping(self) -> None:
        self._document()
        path, _ = QFileDialog.getOpenFileName(self, "Mapping laden", "", "JSON (*.json)")
        if path:
            self.apply_imported_mapping(import_mapping(Path(path)))

    def apply_imported_mapping(self, mapping: Mapping) -> None:
        """Apply an imported mapping after explicit approval of any replaced entries."""
        if not self._discard_edit():
            return
        self.apply_mapping(mapping)

    def apply_mapping(self, mapping: Mapping) -> None:
        doc = self._document()
        if (doc.draft.header or doc.draft.lines or doc.ignored) and not self._confirm(
            "Vorschau ersetzt Angaben", "Neue Vorschau laden und bisherige Eingaben verwerfen?"
        ):
            return
        learned = [rule for _, rule in self.store.list()]
        review = proposals(doc.rows, learned, mapping, self.store.preferences())
        doc.imported = mapping
        doc.apply_review(review)
        doc.apply_omission_rules(learned)
        self._changed([])

    @staticmethod
    def _learnable_omissions(doc: Document) -> set[str]:
        if doc.review is None:
            return set()
        return {key for key in doc.ignored if key in HEADER and not HEADER[key].required
                and key not in doc.draft.header
                and not doc.review.header.get(key, EMPTY).candidates}

    def remember(self, replace: str | None = None) -> None:
        doc = self._document()
        mapping = learn(doc.rows, doc.review, doc.draft, doc.imported, confirmed_only=True,
                        omitted=self._learnable_omissions(doc))
        if replace is None and doc.imported is not None:
            existing = self.store.list()
            same = [(key, previous) for key, previous in existing
                    if previous["selector"] == mapping["selector"]]
            if len(same) == 1 and all(previous != mapping for _, previous in existing):
                key, previous = same[0]
                if improves_rule(previous, mapping, (item.rows for item in self.documents if item.review)):
                    replace = key
        self.store.remember(mapping, replace=replace)
        self.summary.setText("Layoutregel lokal gemerkt.")
        self.toast.show_message("Layoutregel lokal gemerkt.")

    def remember_field(self) -> None:
        doc, selected = self._document(), self._selection()
        if not selected:
            raise InvoiceError("Zuerst Felder auswählen.")
        defaults = [item for item in selected if item[1] in {"BT-3", "BT-152"}]
        layout = [item for item in selected if item not in defaults]
        if defaults:
            default_mapping = learn_defaults(doc.rows, doc.draft, defaults)
            if layout:
                mapping = learn_selected(doc.rows, doc.review, doc.draft, doc.imported, layout,
                                         self._learnable_omissions(doc))
                if mapping["selector"]["issuer"] != default_mapping["selector"]["issuer"]:
                    raise InvoiceError("Ausgewählte Regeln haben unterschiedliche Ausstelleranker.")
                mapping["defaults"] = default_mapping["defaults"]
                mapping = parse_mapping(mapping_bytes(mapping))
            else:
                mapping = default_mapping
        else:
            mapping = learn_selected(doc.rows, doc.review, doc.draft, doc.imported, selected,
                                     self._learnable_omissions(doc))
        self.store.remember(mapping)
        message = ("Regel für 1 ausgewähltes Feld lokal gemerkt." if len(selected) == 1 else
                   f"Regel für {len(selected)} ausgewählte Felder lokal gemerkt.")
        self.summary.setText(message)
        self.toast.show_message(message)
