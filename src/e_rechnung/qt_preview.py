"""Read-only Qt PDF preview and fail-closed, page-by-page visual consent.

Page controls use zero-based indices; regionSelected emits a one-based page and
a MediaBox-normalized (left, top, right, bottom) tuple. Overlay batches belong to
the current page and are cleared on navigation; repopulate them on pageChanged.
All widgets and confirm_pdf_fidelity must be called on the QApplication thread.

Field drags use only application/x-e-rechnung-field: UTF-8 JSON with exactly
{"index": -1, "key": "BT-1"}. Index -1 denotes HEADER; nonnegative, zero-based
indices denote LINE fields. No values or additional MIME formats are accepted.
Connect fieldSelected synchronously to the editor; its approved selection must
update set_focused before returning, or the drop is rejected.
"""

import json
from collections.abc import Callable, Iterable
from hashlib import sha256
from io import BytesIO
from math import isfinite, sqrt
from pathlib import Path
from threading import Event

from PIL import Image
from pypdf import PdfReader
from PySide6.QtCore import QEvent, QObject, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .extract import Box, Row
from .invoice import HEADER, LINE, InvoiceError
from .pdf import (
    MAX_PAGES, MAX_PDF_BYTES, PdfSource, VisualReviewResult, local_directory, preview_page, preview_pair,
)

ZOOM_LEVELS = (1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 4.0)
MAX_PREVIEW_PIXELS = 12_000_000
FIELD_MIME_TYPE = "application/x-e-rechnung-field"
MAX_FIELD_MIME_BYTES = 256
type Overlay = tuple[str, Box, str]


def _pixmap(image: Image.Image) -> QPixmap:
    rgba = image.convert("RGBA")
    data = rgba.tobytes()
    owned = QImage(data, rgba.width, rgba.height, rgba.width * 4,
                   QImage.Format.Format_RGBA8888).copy()
    return QPixmap.fromImage(owned)


def _button(text: str, callback: Callable, layout: QHBoxLayout) -> QPushButton:
    button = QPushButton(text)
    button.setAccessibleName(text)
    button.clicked.connect(callback)
    layout.addWidget(button)
    return button


def _tool_button(
    text: str, name: str, callback: Callable, layout: QHBoxLayout | QGridLayout,
) -> QToolButton:
    button = QToolButton()
    button.setText(text)
    button.setAccessibleName(name)
    button.setToolTip(name)
    button.clicked.connect(callback)
    layout.addWidget(button)
    return button


def _tool_group(name: str) -> tuple[QWidget, QHBoxLayout]:
    group = QWidget()
    group.setObjectName("toolbarGroup")
    group.setAccessibleName(name)
    group.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
    group.setStyleSheet(
        "QWidget#toolbarGroup { background: #dff3fa; border: 1px solid #81b9cd; "
        "border-radius: 8px; } QLabel { background: transparent; border: none; }"
    )
    layout = QHBoxLayout(group)
    layout.setContentsMargins(2, 2, 2, 2)
    layout.setSpacing(2)
    return group, layout


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _drag_field(mime) -> str | None:
    if mime.formats() != [FIELD_MIME_TYPE]:
        return None
    data = mime.data(FIELD_MIME_TYPE)
    if not 0 < len(data) <= MAX_FIELD_MIME_BYTES:
        return None
    try:
        field = json.loads(bytes(data).decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(field, dict) or set(field) != {"index", "key"}:
            return None
        index, key = field["index"], field["key"]
        if (type(index) is not int or not -1 <= index <= 2_147_483_647
                or not isinstance(key, str) or key not in (HEADER if index == -1 else LINE)):
            return None
        return f"{index}:{key}"
    except (ValueError, TypeError, RecursionError):
        return None


class _PageView(QGraphicsView):
    def __init__(self, owner: "QtPdfPreview"):
        super().__init__(owner.scene, owner)
        self.owner = owner
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QColor("#d7e0ed"))
        self.setAccessibleName("PDF-Seite und Auswahlbereiche")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        painter.save()
        painter.setPen(QColor("#a1b1c2"))
        font = painter.font()
        font.setPointSize(24)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "PDF zu E-Rechnung")
        painter.restore()

    def _field_drag(self, event) -> str | None:
        if self.owner.image is None or not event.possibleActions() & Qt.DropAction.CopyAction:
            return None
        return _drag_field(event.mimeData())

    def dragEnterEvent(self, event):
        event.ignore()
        if self._field_drag(event) is not None:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dragMoveEvent(self, event):
        event.ignore()
        if (self._field_drag(event) is not None
                and self.owner.point(event.position().x(), event.position().y()) is not None):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dropEvent(self, event):
        event.ignore()
        field = self._field_drag(event)
        x, y = event.position().x(), event.position().y()
        if field is None or self.owner.point(x, y) is None:
            return
        self.owner.fieldSelected.emit(field)
        # The editor can veto selection while uncommitted input is present.
        if self.owner.focused != field:
            return
        try:
            self.owner.drop(x, y)
        except InvoiceError as exc:
            self.owner.errorOccurred.emit(str(exc))
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.owner.resize_timer.start(80)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - event.angleDelta().y())
            event.accept()
        else:
            super().wheelEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.owner.start = self.owner.point(event.position().x(), event.position().y())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        self.owner._selection(self.owner.point(event.position().x(), event.position().y()))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.owner._release(event.position().x(), event.position().y())
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            for item in self.items(event.position().toPoint()):
                if field := item.data(0):
                    self.owner.fieldSelected.emit(field)
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.owner.cancel_pick()
            event.accept()
        else:
            super().keyPressEvent(event)


class QtPdfPreview(QWidget):
    """One rendered page, no PDF writes; public methods raise InvoiceError.

    regionSelected(int, object): one-based page, normalized Box.
    fieldSelected(str): double-clicked overlay or validated dropped field key.
    pageChanged(int): zero-based page, suitable for refreshing overlays.
    errorOccurred(str): failures from user gestures, controls or resize.
    """

    regionSelected = Signal(int, object)
    fieldSelected = Signal(str)
    pageChanged = Signal(int)
    errorOccurred = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.source: PdfSource | None = None
        self.page = self.count = self.render_limit = 0
        self.zoom = 1.5
        self.rows: tuple[Row, ...] = ()
        self.overlays: tuple[Overlay, ...] = ()
        self.focused = self.pick_field = ""
        self.image: Image.Image | None = None
        self.start: tuple[float, float] | None = None
        self.page_rect = QRectF()
        self.overlay_items = []
        self.selection_item = None
        self.scene = QGraphicsScene(self)
        self.resize_timer = QTimer(self)
        self.resize_timer.setSingleShot(True)
        self.resize_timer.timeout.connect(lambda: self._action(self._draw))
        self.view = _PageView(self)
        layout = QVBoxLayout(self)
        self.toolbar = QWidget()
        self.toolbar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.toolbar_layout = QGridLayout(self.toolbar)
        self.toolbar_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.toolbar_layout.setContentsMargins(0, 0, 0, 0)
        self.toolbar_layout.setSpacing(2)
        self.toolbar_layout.setColumnStretch(2, 1)
        self.navigation_toolbar = QWidget()
        self.navigation_toolbar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.zoom_toolbar = QWidget()
        self.zoom_toolbar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        controls = self.navigation_layout = QGridLayout(self.navigation_toolbar)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(2)
        zoom_controls = QHBoxLayout(self.zoom_toolbar)
        zoom_controls.setContentsMargins(0, 0, 0, 0)
        zoom_controls.setSpacing(14)
        self.toolbar_layout.addWidget(self.navigation_toolbar, 0, 0)
        self.toolbar_layout.addWidget(self.zoom_toolbar, 1, 0)
        layout.addWidget(self.toolbar)
        self.page_group, page_controls = _tool_group("Seitennavigation")
        controls.addWidget(self.page_group, 0, 0)
        self.previous_button = _tool_button("<", "Vorherige Seite", lambda: self._action(
            lambda: self.turn(-1)), page_controls)
        self.caption = QLabel("-/-")
        self.caption.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.caption.setMinimumWidth(self.caption.fontMetrics().horizontalAdvance("100/100") + 4)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        page_controls.addWidget(self.caption)
        self.next_button = _tool_button(">", "N\u00e4chste Seite", lambda: self._action(
            lambda: self.turn(1)), page_controls)
        self.zoom_group, zoom_group_layout = _tool_group("Vorschau-Zoom")
        zoom_controls.addWidget(self.zoom_group)
        self.zoom_out_button = _tool_button("-", "Verkleinern", lambda: self._action(
            lambda: self.change_zoom(-1)), zoom_group_layout)
        self.zoom_label = QLabel("150 %")
        self.zoom_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.zoom_label.setMinimumWidth(44)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        zoom_group_layout.addWidget(self.zoom_label)
        self.zoom_in_button = _tool_button("+", "Vergr\u00f6\u00dfern", lambda: self._action(
            lambda: self.change_zoom(1)), zoom_group_layout)
        self.fit_button = _tool_button("Einpassen", "Einpassen", lambda: self._action(
            self.fit), controls)
        self.legend_button = _tool_button("Legende", "Legende anzeigen",
                                         lambda: self.set_legend_visible(
            self.legend.isHidden()), zoom_controls)
        self.legend_button.setCheckable(True)
        self.legend = QLabel(
            "Blau durchgezogen: zugeordnet\nOrange gestrichelt: ohne Regel\n"
            "Rot gepunktet: Text ohne Zuordnung\nDick: ausgew\u00e4hltes Feld\n\n"
            "Feld auf Text ziehen oder Feld w\u00e4hlen und Bereich markieren. "
            "Doppelklick auf Markierung: Feld w\u00e4hlen.",
            self.view.viewport(),
        )
        self.legend.setWordWrap(True)
        self.legend.setAccessibleName("Legende zur PDF-Vorschau")
        self.legend.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.legend.setContentsMargins(10, 8, 10, 8)
        self.legend.setStyleSheet(
            "background: #ffffff; color: #1a1b24; border: 1px solid #81b9cd; "
            "border-radius: 8px;"
        )
        self.legend.hide()
        self.view.viewport().installEventFilter(self)
        self.pick_hint = QLabel()
        self.pick_hint.setWordWrap(True)
        self.pick_hint.hide()
        layout.addWidget(self.pick_hint)
        layout.addWidget(self.view, 1)
        self._controls()
        self._arrange_toolbar()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange_toolbar()

    def eventFilter(self, watched, event):
        if watched is self.view.viewport() and event.type() == QEvent.Type.Resize:
            self._position_legend()
        return super().eventFilter(watched, event)

    def _position_legend(self) -> None:
        viewport = self.view.viewport()
        width = max(1, min(320, viewport.width() - 16))
        height = max(1, min(self.legend.heightForWidth(width), viewport.height() - 16))
        self.legend.setGeometry(max(0, viewport.width() - width - 8), 8, width, height)

    def _arrange_toolbar(self) -> None:
        margins = self.layout().contentsMargins()
        available = self.width() - margins.left() - margins.right()
        navigation_width = (self.page_group.minimumSizeHint().width()
                            + self.fit_button.minimumSizeHint().width()
                            + self.navigation_layout.horizontalSpacing())
        navigation_fits = available >= navigation_width
        self.navigation_layout.addWidget(self.fit_button, 0 if navigation_fits else 1,
                                         1 if navigation_fits else 0)
        self.navigation_layout.setAlignment(self.fit_button, Qt.AlignmentFlag.AlignLeft)
        required = (navigation_width + self.zoom_toolbar.minimumSizeHint().width()
                    + self.toolbar_layout.horizontalSpacing())
        single_row = navigation_fits and available >= max(required, 360)
        self.toolbar_layout.setAlignment(self.navigation_toolbar, Qt.AlignmentFlag.AlignLeft)
        self.toolbar_layout.addWidget(self.zoom_toolbar, 0 if single_row else 1,
                                      1 if single_row else 0)
        self.toolbar_layout.setAlignment(self.zoom_toolbar, Qt.AlignmentFlag.AlignLeft)

    def _action(self, callback: Callable[[], None]) -> None:
        try:
            callback()
        except InvoiceError as exc:
            self.errorOccurred.emit(str(exc))

    def set_document(self, path: PdfSource | str | Path) -> None:
        """Prefer an extraction-time PdfSource; paths open a new read-only identity."""
        try:
            if isinstance(path, PdfSource):
                source = path
                source.unchanged()
            else:
                source, _ = PdfSource.open(Path(path))
            self.set_source(source)
        except InvoiceError:
            self.clear()
            raise

    def set_source(
        self, source: PdfSource | None, rows: Iterable[Row] = (),
        overlays: Iterable[Overlay] = (), *, focused: str = "",
    ) -> None:
        """Use the extraction-time identity; unchanged sources keep page and zoom."""
        if source is None:
            self.clear()
            return
        if source != self.source:
            self.clear()
            self.source = source
        self.set_rows(rows)
        if self.image is None:
            self._load_page()
        self.set_overlays(overlays, focused=focused)

    def clear(self) -> None:
        """Release page buffers, document identity, overlays and pending selection."""
        self.resize_timer.stop()
        self.cancel_pick()
        self.scene.clear()
        self.source = self.image = None
        self.page = self.count = self.render_limit = 0
        self.zoom = 1.5
        self.rows = self.overlays = ()
        self.focused = ""
        self.overlay_items = []
        self.page_rect = QRectF()
        self.view.resetTransform()
        self.view.setSceneRect(QRectF())
        self._controls()

    def set_rows(self, rows: Iterable[Row]) -> None:
        """Set extracted rows from all pages for click/drop snapping."""
        self.rows = tuple(rows)

    def set_overlays(self, overlays: Iterable[Overlay], *, focused: str = "") -> None:
        """Set current-page (field, normalized Box, mapped/unmapped/unknown) outlines."""
        batch = tuple(overlays)
        try:
            if any(
                not isinstance(field, str) or state not in {"mapped", "unmapped", "unknown"}
                or len(box) != 4 or not all(isfinite(v) for v in box)
                or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
                for field, box, state in batch
            ):
                raise ValueError
            batch = tuple((field, tuple(box), state) for field, box, state in batch)
        except (TypeError, ValueError, OverflowError) as exc:
            raise InvoiceError("PDF-Vorschau: Ung\u00fcltige Markierung.") from exc
        self.overlays = batch
        self.set_focused(focused)

    def set_focused(self, field: str) -> None:
        """Highlight the selected field without re-rendering PDF content."""
        if self.pick_field and field != self.pick_field:
            self.cancel_pick()
        self.focused = field
        self._draw_overlays()

    def set_legend_visible(self, visible: bool) -> None:
        if visible:
            self._position_legend()
        self.legend.setVisible(visible)
        if visible:
            self.legend.raise_()
        name = "Legende ausblenden" if visible else "Legende anzeigen"
        self.legend_button.setAccessibleName(name)
        self.legend_button.setToolTip(name)
        self.legend_button.setChecked(visible)

    def set_page(self, index: int) -> None:
        """Display a zero-based page; invalid indices raise, failed renders clear."""
        if self.source is None or not isinstance(index, int) or not 0 <= index < self.count:
            raise InvoiceError("PDF-Vorschau: Seite nicht vorhanden.")
        self.cancel_pick()
        self.page = index
        self.overlays = ()
        self.render_limit = 0
        self._load_page()
        self.pageChanged.emit(index)

    def turn(self, offset: int) -> None:
        """Navigate relative to the current page; out-of-range turns do nothing."""
        if self.source is not None and 0 <= self.page + offset < self.count:
            self.set_page(self.page + offset)

    def set_zoom(self, zoom: float) -> None:
        """Set viewport-fit-relative zoom in [1, 4], subject to the pixel budget."""
        if not isfinite(zoom) or not 1 <= zoom <= 4:
            raise InvoiceError("PDF-Vorschau: Ung\u00fcltiger Zoom.")
        self.zoom = float(zoom)
        self._draw()

    def change_zoom(self, direction: int) -> None:
        if self.image is None:
            return
        levels = ZOOM_LEVELS if direction > 0 else reversed(ZOOM_LEVELS)
        zoom = next((level for level in levels if (
            level > self.zoom + 1e-6 if direction > 0 else level < self.zoom - 1e-6
        )), 4.0 if direction > 0 else 1.0)
        self.set_zoom(zoom)

    def fit(self) -> None:
        """Reset zoom and both scrollbars."""
        self.set_zoom(1.0)
        self.view.horizontalScrollBar().setValue(0)
        self.view.verticalScrollBar().setValue(0)

    def _load_page(self) -> None:
        self.image = None
        self.scene.clear()
        self.overlay_items = []
        self.page_rect = QRectF()
        try:
            self.image, self.count = preview_page(self.source, self.page)
            self._draw()
        except Exception as exc:
            self._render_failed()
            if isinstance(exc, InvoiceError):
                raise
            raise InvoiceError("PDF-Vorschau konnte nicht lokal gerendert werden.") from exc
        self._controls()

    def _render_failed(self) -> None:
        self.cancel_pick()
        self.image = None
        self.scene.clear()
        self.overlay_items = []
        self.page_rect = QRectF()
        self.view.setSceneRect(QRectF())
        self.caption.setText("Fehler")
        self.caption.setAccessibleName("Darstellung fehlgeschlagen; keine Auswahl.")
        self.caption.setToolTip(self.caption.accessibleName())

    def _controls(self) -> None:
        self.caption.setText(f"{self.page + 1}/{self.count}" if self.image is not None else "-/-")
        self.caption.setAccessibleName(
            f"Seite {self.page + 1} / {self.count}" if self.image is not None else "Keine PDF-Vorschau"
        )
        self.caption.setToolTip(self.caption.accessibleName())
        self.zoom_label.setText(f"{self.zoom:.0%}".replace("%", " %"))
        self.previous_button.setEnabled(self.source is not None and self.page > 0)
        self.next_button.setEnabled(self.source is not None and self.page + 1 < self.count)

    def _draw(self) -> None:
        if self.image is None:
            self._controls()
            return
        width = max(1, self.view.viewport().width() - 2)
        height = max(1, self.view.viewport().height() - 2)
        fit = min(width / self.image.width, height / self.image.height)
        scale = min(fit * self.zoom, sqrt(
            MAX_PREVIEW_PIXELS / (self.image.width * self.image.height)))
        self.zoom = scale / fit
        longest, shortest = max(self.image.size), min(self.image.size)
        pixel_ratio = max(1.0, self.view.viewport().devicePixelRatioF())
        budget_limit = int(sqrt(MAX_PREVIEW_PIXELS * longest / shortest)) - 1
        target = min(3600, budget_limit, int((longest * scale * pixel_ratio + 399) // 400) * 400)
        if self.source is not None and target > max(self.image.size) and target > self.render_limit:
            try:
                self.image, self.count = preview_page(self.source, self.page, max_dimension=target)
                self.render_limit = target
            except Exception as exc:
                self._render_failed()
                if isinstance(exc, InvoiceError):
                    raise
                raise InvoiceError("PDF-Vorschau konnte nicht lokal gerendert werden.") from exc
            fit = min(width / self.image.width, height / self.image.height)
            scale = min(fit * self.zoom, sqrt(
                MAX_PREVIEW_PIXELS / (self.image.width * self.image.height)))
        self.scene.clear()
        self.selection_item = None
        self.overlay_items = []
        page = self.scene.addPixmap(_pixmap(self.image))
        page.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.page_rect = QRectF(0, 0, self.image.width, self.image.height)
        self.view.setSceneRect(self.page_rect)
        self.view.resetTransform()
        self.view.scale(scale, scale)
        self._draw_overlays()
        self._controls()

    def _draw_overlays(self) -> None:
        for item in self.overlay_items:
            self.scene.removeItem(item)
        self.overlay_items = []
        if self.image is None:
            return
        for field, box, state in self.overlays:
            color, style = {
                "mapped": ("#2459d3", Qt.PenStyle.SolidLine),
                "unmapped": ("#b86b00", Qt.PenStyle.DashLine),
                "unknown": ("#b62932", Qt.PenStyle.DotLine),
            }[state]
            pen = QPen(QColor(color))
            pen.setStyle(style)
            pen.setWidth(3 if field and field == self.focused else 1)
            pen.setCosmetic(True)
            item = self.scene.addRect(self._box_rect(box), pen)
            item.setData(0, field)
            self.overlay_items.append(item)

    def _box_rect(self, box: Box) -> QRectF:
        width, height = self.page_rect.width(), self.page_rect.height()
        return QRectF(box[0] * width, box[1] * height,
                      (box[2] - box[0]) * width, (box[3] - box[1]) * height)

    def point(self, x: float, y: float) -> tuple[float, float] | None:
        """Map viewport pixels to PDF coordinates, rejecting margins and offscreen drops."""
        viewport = self.view.viewport()
        if self.image is None or not 0 <= x < viewport.width() or not 0 <= y < viewport.height():
            return None
        point = self.view.mapToScene(int(x), int(y))
        if not self.page_rect.contains(point):
            return None
        return point.x() / self.page_rect.width(), point.y() / self.page_rect.height()

    def begin_pick(self, field: str) -> None:
        """Enable one click-to-map action; drag regions also work without pick mode."""
        self.pick_field = self.focused = field
        self.pick_hint.setText(
            f"{field.partition(':')[2] or field}: Text anklicken oder Bereich aufziehen. "
            "Esc bricht ab."
        )
        self.pick_hint.show()
        self.view.setCursor(Qt.CursorShape.CrossCursor)
        self.view.setFocus()
        self._draw_overlays()

    def cancel_pick(self) -> None:
        self.pick_field = ""
        self.start = None
        if self.selection_item is not None:
            self.scene.removeItem(self.selection_item)
            self.selection_item = None
        self.pick_hint.hide()
        self.view.unsetCursor()

    def drop(self, x: float, y: float) -> None:
        """Snap a viewport drop to a header row or a line-field word and emit a region."""
        point = self.point(x, y)
        if point is None:
            raise InvoiceError("Feld auf einen Textbereich innerhalb der PDF-Seite ziehen.")
        row = next((row for row in self.rows if row.page == self.page + 1
                    and row.box[0] <= point[0] <= row.box[2]
                    and row.box[1] - .004 <= point[1] <= row.box[3] + .004), None)
        if row is None:
            raise InvoiceError("Kein Text an dieser Stelle; Feld w\u00e4hlen und Bereich aufziehen.")
        box = row.box
        if self.focused and not self.focused.startswith("-1:"):
            word = next((word for word in row.words
                         if word.box[0] <= point[0] <= word.box[2]), None)
            if word is None:
                raise InvoiceError("Positionsfeld auf ein Wort bzw. eine Tabellenzelle ziehen.")
            box = word.box
        self.cancel_pick()
        self.regionSelected.emit(self.page + 1, (
            max(0, box[0] - .002), max(0, box[1] - .002),
            min(1, box[2] + .002), min(1, box[3] + .002),
        ))

    def _selection(self, point: tuple[float, float] | None) -> None:
        if self.selection_item is not None:
            self.scene.removeItem(self.selection_item)
            self.selection_item = None
        if self.start is not None and point is not None:
            box = (min(self.start[0], point[0]), min(self.start[1], point[1]),
                   max(self.start[0], point[0]), max(self.start[1], point[1]))
            pen = QPen(QColor("#2459d3"), 2)
            pen.setCosmetic(True)
            self.selection_item = self.scene.addRect(self._box_rect(box), pen)

    def _release(self, x: float, y: float) -> None:
        start, self.start = self.start, None
        self._selection(None)
        point = self.point(x, y)
        if start is None or point is None:
            return
        if abs(start[0] - point[0]) < .005 or abs(start[1] - point[1]) < .005:
            if self.pick_field:
                self._action(lambda: self.drop(x, y))
            return
        self.cancel_pick()
        self.regionSelected.emit(self.page + 1, (
            min(start[0], point[0]), min(start[1], point[1]),
            max(start[0], point[0]), max(start[1], point[1]),
        ))


def _review_snapshot(path: Path) -> tuple[Path, str, int]:
    """Allow generated attachments, but enforce local, bounded, readable review files."""
    path = Path(path).resolve(strict=True)
    local_directory(path.parent)
    if path.suffix.casefold() != ".pdf" or not path.is_file() or path.stat().st_size > MAX_PDF_BYTES:
        raise InvoiceError("Visueller Abgleich: Ung\u00fcltige PDF-Datei.")
    with path.open("rb") as stream:
        data = stream.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
        raise InvoiceError("Visueller Abgleich: Ung\u00fcltige PDF-Datei.")
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted or not 1 <= len(reader.pages) <= MAX_PAGES:
        raise InvoiceError("Visueller Abgleich: Ung\u00fcltige Seitenzahl oder Verschl\u00fcsselung.")
    return path, sha256(data).hexdigest(), len(reader.pages)


class _PairSignals(QObject):
    finished = Signal(int, int, object)


class _PairRender(QRunnable):
    def __init__(self, snapshots, index: int, generation: int):
        super().__init__()
        self.snapshots, self.index, self.generation = snapshots, index, generation
        self.signals = _PairSignals()

    def run(self):
        images = []
        try:
            if tuple(_review_snapshot(item[0]) for item in self.snapshots) != self.snapshots:
                raise InvoiceError("Visueller Abgleich: Datei ge\u00e4ndert.")
            images = preview_pair(self.snapshots[0][0], self.snapshots[1][0], self.index)
            if tuple(_review_snapshot(item[0]) for item in self.snapshots) != self.snapshots:
                images = []
        except Exception:
            # Render errors and file replacement never count as consent.
            images = []
        self.signals.finished.emit(self.index, self.generation, images)


class QtFidelityDialog(QDialog):
    """Asynchronous side-by-side review; each page needs its own explicit confirmation."""

    renderFinished = Signal()

    def __init__(
        self, before: Path, after: Path, pages: int, parent: QWidget | None = None,
        *, cancel: Event | None = None, text_mismatch_pages: tuple[int, ...] = (),
    ):
        super().__init__(parent)
        try:
            self.snapshots = (_review_snapshot(before), _review_snapshot(after))
            if (not isinstance(pages, int) or not 1 <= pages <= MAX_PAGES
                    or any(item[2] != pages for item in self.snapshots)):
                raise ValueError
        except Exception as exc:
            raise InvoiceError("Visueller Abgleich nicht verf\u00fcgbar; keine Freigabe.") from exc
        self.pages, self.page, self.generation = pages, 0, 0
        self.confirmed: set[int] = set()
        self.loading = False
        self.cancel = cancel
        self.pair_items = []
        self.text_exclusion_checks: dict[int, QCheckBox] = {}
        self.setWindowTitle("Visueller Abgleich - Original (links) / Ausgabedatei (rechts)")
        self.resize(1140, 820)
        layout = QVBoxLayout(self)
        self.text_mismatch_warning = None
        if text_mismatch_pages:
            self.text_mismatch_warning = QLabel(
                "Der automatische Textvergleich hat auf den aufgeführten Seiten Abweichungen erkannt. "
                "Prüfen Sie alle Seiten sorgfältig. Optional können Sie diese Textvergleiche "
                "für dieses PDF künftig auslassen; der Bildvergleich bleibt aktiv."
            )
            self.text_mismatch_warning.setWordWrap(True)
            layout.addWidget(self.text_mismatch_warning)
            choices = QWidget()
            choices_layout = QVBoxLayout(choices)
            choices_layout.setContentsMargins(0, 0, 0, 0)
            for page in text_mismatch_pages:
                check = QCheckBox(f"Textvergleich für Seite {page} dieses PDFs künftig auslassen")
                choices_layout.addWidget(check)
                self.text_exclusion_checks[page] = check
            exclusions = QScrollArea()
            exclusions.setWidgetResizable(True)
            exclusions.setMinimumHeight(min(32 * len(text_mismatch_pages), 80))
            exclusions.setMaximumHeight(min(32 * len(text_mismatch_pages), 120))
            exclusions.setWidget(choices)
            layout.addWidget(exclusions)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.previous_button = _button("Zur\u00fcck", lambda: self.set_page(self.page - 1), bar)
        self.next_button = _button("Weiter", lambda: self.set_page(self.page + 1), bar)
        self.mark_button = _button("Seite inhaltlich gleich", self.confirm_page, bar)
        self.accept_button = _button("Alle Seiten freigeben", self.accept, bar)
        self.accept_button.setAutoDefault(False)
        self.mark_button.setAutoDefault(False)
        _button("Nicht freigeben", self.reject, bar)
        self.caption = QLabel()
        layout.addWidget(self.caption)
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setAccessibleName("Original links, Ausgabedatei rechts")
        layout.addWidget(self.view, 1)
        self.cancel_timer = QTimer(self)
        self.cancel_timer.timeout.connect(self._check_cancel)
        if cancel is not None:
            self.cancel_timer.start(70)
        self.set_page(0)

    def _check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            self.reject()

    def set_page(self, index: int) -> None:
        """Navigate or retry a zero-based page, discarding stale asynchronous results."""
        if not 0 <= index < self.pages:
            return
        self.page = index
        self.generation += 1
        self.loading = True
        self.scene.clear()
        self.pair_items = []
        self._controls()
        worker = _PairRender(self.snapshots, index, self.generation)
        worker.signals.finished.connect(self._rendered, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(worker)

    @Slot(int, int, object)
    def _rendered(self, index: int, generation: int, images) -> None:
        if index != self.page or generation != self.generation:
            return
        self.loading = False
        self.scene.clear()
        self.pair_items = []
        try:
            if len(images) != 2 or any(image.width <= 0 or image.height <= 0 for image in images):
                raise ValueError
            left = self.scene.addPixmap(_pixmap(images[0]))
            right = self.scene.addPixmap(_pixmap(images[1]))
            right.setPos(images[0].width + 12, 0)
            self.pair_items = [left, right]
            self.view.setSceneRect(self.scene.itemsBoundingRect())
            self.view.horizontalScrollBar().setValue(0)
            self.view.verticalScrollBar().setValue(0)
        except Exception:
            self.scene.clear()
            self.pair_items = []
            self.confirmed.discard(index)
        self._controls()
        self.renderFinished.emit()

    def _controls(self) -> None:
        ready = not self.loading and len(self.pair_items) == 2
        self.mark_button.setEnabled(ready)
        self.accept_button.setEnabled(ready and len(self.confirmed | {self.page}) == self.pages)
        self.previous_button.setEnabled(self.page > 0)
        self.next_button.setEnabled(self.page + 1 < self.pages)
        state = "Darstellung l\u00e4dt" if self.loading else (
            "" if ready else "Darstellung fehlgeschlagen; keine Freigabe.")
        self.caption.setText(
            f"Seite {self.page + 1}/{self.pages} | {len(self.confirmed)} best\u00e4tigt | {state}"
        )

    def confirm_page(self) -> None:
        """Confirm only the successfully rendered current pair, never finalize consent."""
        if not self.loading and len(self.pair_items) == 2:
            self.confirmed.add(self.page)
            self._controls()

    def accept(self) -> None:
        if (self.loading or len(self.pair_items) != 2
                or len(self.confirmed | {self.page}) != self.pages
                or self.cancel is not None and self.cancel.is_set()):
            return
        self.confirmed.add(self.page)
        self.done(QDialog.DialogCode.Accepted)

    def done(self, result: int) -> None:
        if result == QDialog.DialogCode.Accepted:
            if (self.loading or len(self.pair_items) != 2 or len(self.confirmed) != self.pages
                    or self.cancel is not None and self.cancel.is_set()):
                return
            try:
                if tuple(_review_snapshot(item[0]) for item in self.snapshots) != self.snapshots:
                    raise ValueError
            except Exception:
                self.confirmed.clear()
                self.scene.clear()
                self.pair_items = []
                self._controls()
                return
        self.cancel_timer.stop()
        self.generation += 1
        super().done(result)


def confirm_pdf_fidelity(
    before: Path, after: Path, pages: int, parent: QWidget | None = None,
    *, cancel: Event | None = None, text_mismatch_pages: tuple[int, ...] = (),
) -> VisualReviewResult:
    """Return an explicit page review decision; close/error/cancel never approves.

    Generated PDFs may contain the expected XML attachment. This visual gate does
    not replace independent XML, PDF/A, attachment or automated fidelity checks.
    """
    if cancel is not None and cancel.is_set():
        return VisualReviewResult(False)
    try:
        dialog = QtFidelityDialog(
            before, after, pages, parent, cancel=cancel, text_mismatch_pages=text_mismatch_pages,
        )
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            ignored = tuple(
                page for page, check in dialog.text_exclusion_checks.items() if check.isChecked()
            )
            return VisualReviewResult(accepted, ignored if accepted else ())
        finally:
            dialog.deleteLater()
    except Exception:
        return VisualReviewResult(False)
