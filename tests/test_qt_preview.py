"""Offscreen Qt tests using generated PDFs and synthetic text only."""

import os
import json
from threading import Event

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtCore import QEventLoop, QMimeData, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QGraphicsPixmapItem, QScrollArea, QToolButton
from pypdf import PdfReader, PdfWriter

from e_rechnung import qt_preview
from e_rechnung.extract import Row, Word
from e_rechnung.invoice import InvoiceError
from e_rechnung.pdf import PdfSource
from e_rechnung.qt_preview import QtFidelityDialog, QtPdfPreview, confirm_pdf_fidelity


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def pdfs(tmp_path):
    paths = []
    for name in ("synthetic-before.pdf", "synthetic-after.pdf"):
        path = tmp_path / name
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=300)
        writer.add_blank_page(width=300, height=200)
        with path.open("wb") as stream:
            writer.write(stream)
        paths.append(path)
    return paths


@pytest.fixture
def preview(app):
    widget = QtPdfPreview()
    widget.resize(700, 600)
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def position(widget, x, y):
    rect = widget.page_rect
    return widget.view.mapFromScene(rect.left() + x * rect.width(),
                                    rect.top() + y * rect.height())


def wait_render(dialog):
    if dialog.loading:
        # QSignalSpy.wait holds the GIL in this PySide build, blocking Python workers.
        loop = QEventLoop()
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        dialog.renderFinished.connect(loop.quit)
        deadline.start(5000)
        loop.exec()
        dialog.renderFinished.disconnect(loop.quit)
        assert not dialog.loading, "Synthetic PDF render exceeded the 5 second deadline"
        deadline.stop()
    assert not dialog.loading


def test_navigation_clear_and_zoom_never_write_originals(preview, pdfs):
    before = pdfs[0].read_bytes()
    assert preview.zoom == pytest.approx(1.5)
    assert preview.zoom_label.text() == "150 %"
    preview.set_document(pdfs[0])
    assert (preview.page, preview.count) == (0, 2)
    assert preview.zoom == pytest.approx(1.5)
    preview.set_zoom(2)
    assert preview.zoom == pytest.approx(2)
    preview.turn(1)
    assert preview.page == 1
    assert preview.image.width > preview.image.height
    preview.turn(1)
    assert preview.page == 1
    with pytest.raises(InvoiceError):
        preview.set_page(-1)
    preview.fit()
    assert preview.zoom == 1
    preview.clear()
    assert preview.image is None and preview.source is None and preview.count == 0
    assert preview.zoom == pytest.approx(1.5)
    assert preview.zoom_label.text() == "150 %"
    assert not preview.scene.items()
    assert pdfs[0].read_bytes() == before


@pytest.mark.parametrize("width", [320, 420])
def test_compact_toolbar_has_no_scroll_area_or_clipped_controls(preview, pdfs, app, width):
    preview.resize(width, 600)
    preview.set_document(pdfs[0])
    app.processEvents()
    assert preview.width() == width
    assert not preview.findChildren(QScrollArea)
    controls = preview.toolbar.findChildren(QToolButton)
    assert len(controls) == 6
    for control in controls:
        assert control.isVisible()
        bounds = QRect(control.mapTo(preview.toolbar, QPoint(0, 0)), control.size())
        assert preview.toolbar.rect().contains(bounds)
        assert control.accessibleName()
        assert control.toolTip() == control.accessibleName()
    assert preview.previous_button.text() == "<"
    assert preview.next_button.text() == ">"
    assert preview.zoom_out_button.text() == "-"
    assert preview.zoom_in_button.text() == "+"
    assert preview.zoom_out_button.mapTo(preview.zoom_toolbar, QPoint(0, 0)).x() < (
        preview.zoom_label.mapTo(preview.zoom_toolbar, QPoint(0, 0)).x()
    )
    assert preview.zoom_label.mapTo(preview.zoom_toolbar, QPoint(0, 0)).x() < (
        preview.zoom_in_button.mapTo(preview.zoom_toolbar, QPoint(0, 0)).x()
    )
    assert preview.caption.text() == "1/2"
    assert preview.caption.accessibleName() == "Seite 1 / 2"


def test_toolbar_wraps_groups_instead_of_forcing_a_wider_window(preview, app):
    preview.resize(900, 600)
    app.processEvents()
    assert preview.navigation_toolbar.y() == preview.zoom_toolbar.y()
    preview.resize(320, 600)
    app.processEvents()
    assert preview.width() == 320
    assert preview.zoom_toolbar.y() > preview.navigation_toolbar.y()


@pytest.mark.parametrize("width", [320, 420, 1300])
def test_page_controls_are_visually_grouped_in_order(preview, pdfs, app, width):
    preview.resize(width, 600)
    preview.set_document(pdfs[0])
    app.processEvents()
    previous = preview.previous_button.geometry()
    caption = preview.caption.geometry()
    following = preview.next_button.geometry()
    assert preview.previous_button.parentWidget() is preview.page_group
    assert preview.caption.parentWidget() is preview.page_group
    assert preview.next_button.parentWidget() is preview.page_group
    assert previous.right() < caption.left() < caption.right() < following.left()
    assert caption.left() - previous.right() <= preview.page_group.layout().spacing() + 1
    assert following.left() - caption.right() <= preview.page_group.layout().spacing() + 1
    if preview.fit_button.y() == preview.page_group.y():
        assert preview.page_group.geometry().right() < preview.fit_button.geometry().left()
    else:
        assert preview.fit_button.y() > preview.page_group.y()
    assert preview.caption.text() == "1/2"
    preview.next_button.click()
    assert preview.caption.text() == "2/2"


def test_zoom_controls_are_visually_grouped_in_order(preview, app):
    preview.resize(1300, 600)
    preview.show()
    app.processEvents()
    plus = preview.zoom_in_button.geometry()
    percent = preview.zoom_label.geometry()
    minus = preview.zoom_out_button.geometry()
    assert preview.zoom_out_button.parentWidget() is preview.zoom_group
    assert preview.zoom_label.parentWidget() is preview.zoom_group
    assert preview.zoom_in_button.parentWidget() is preview.zoom_group
    assert preview.legend_button.parentWidget() is preview.zoom_toolbar
    assert minus.right() < percent.left() < percent.right() < plus.left()
    assert percent.left() - minus.right() <= preview.zoom_group.layout().spacing() + 1
    assert plus.left() - percent.right() <= preview.zoom_group.layout().spacing() + 1
    assert preview.legend_button.geometry().left() - preview.zoom_group.geometry().right() >= 12


def test_compact_buttons_preserve_navigation_zoom_fit_and_legend(preview, pdfs, app):
    preview.set_document(pdfs[0])
    assert preview.previous_button.accessibleName() == "Vorherige Seite"
    assert preview.next_button.accessibleName() == "N\u00e4chste Seite"
    assert preview.zoom_in_button.accessibleName() == "Vergr\u00f6\u00dfern"
    assert preview.zoom_out_button.accessibleName() == "Verkleinern"
    preview.next_button.click()
    assert preview.page == 1 and preview.caption.text() == "2/2"
    preview.previous_button.click()
    assert preview.page == 0
    assert preview.zoom == pytest.approx(1.5)
    preview.zoom_in_button.click()
    assert preview.zoom == pytest.approx(2.0)
    preview.zoom_out_button.click()
    assert preview.zoom == pytest.approx(1.5)
    preview.set_zoom(4)
    app.processEvents()
    assert preview.view.horizontalScrollBar().maximum() > 0
    assert preview.view.verticalScrollBar().maximum() > 0
    preview.fit_button.click()
    assert preview.zoom == 1
    assert preview.view.horizontalScrollBar().value() == 0
    assert preview.view.verticalScrollBar().value() == 0
    assert preview.legend.isHidden() and not preview.legend_button.isChecked()
    assert preview.legend_button.toolTip() == "Legende anzeigen"
    preview.legend_button.click()
    assert not preview.legend.isHidden() and preview.legend_button.isChecked()
    assert preview.legend_button.toolTip() == "Legende ausblenden"
    preview.legend_button.click()
    assert preview.legend.isHidden() and not preview.legend_button.isChecked()
    assert preview.legend_button.text() == "Legende"
    assert preview.legend_button.toolTip() == "Legende anzeigen"


def test_legend_overlays_right_without_reducing_preview(preview, pdfs, app):
    preview.set_document(pdfs[0])
    app.processEvents()
    viewport = preview.view.viewport()
    original_size = viewport.size()
    preview.legend_button.click()
    app.processEvents()
    assert preview.legend.parentWidget() is viewport
    assert viewport.size() == original_size
    assert viewport.rect().contains(preview.legend.geometry())
    assert viewport.width() - preview.legend.geometry().right() <= 10
    QTest.mouseClick(preview.legend, Qt.MouseButton.LeftButton, pos=preview.legend.rect().center())
    assert preview.start is None
    preview.resize(320, 600)
    app.processEvents()
    assert viewport.rect().contains(preview.legend.geometry())
    assert viewport.width() - preview.legend.geometry().right() <= 10
    preview.legend_button.click()
    assert preview.legend.isHidden()


@pytest.mark.parametrize("zoom", [0, -1, float("nan"), float("inf"), 4.1])
def test_invalid_zoom_cannot_corrupt_transform(preview, pdfs, zoom):
    preview.set_document(pdfs[0])
    with pytest.raises(InvoiceError):
        preview.set_zoom(zoom)
    assert preview.zoom == pytest.approx(1.5)


def test_overlay_refresh_does_not_render_or_retain_mutable_input(preview, pdfs, monkeypatch):
    preview.set_document(pdfs[0])
    monkeypatch.setattr(qt_preview, "preview_page",
                        lambda *_args, **_kwargs: pytest.fail("Overlay refresh rendered PDF"))
    overlays = [
        ("-1:BT-1", (.1, .1, .3, .2), "mapped"),
        ("0:BT-153", (.1, .3, .3, .4), "unmapped"),
        ("", (.1, .5, .3, .6), "unknown"),
    ]
    preview.set_overlays(overlays, focused="-1:BT-1")
    overlays.clear()
    pens = [item.pen() for item in preview.overlay_items]
    assert len(pens) == 3
    assert len({pen.style() for pen in pens}) == 3
    assert pens[0].widthF() > pens[1].widthF()
    assert all(item.brush().style() == Qt.BrushStyle.NoBrush for item in preview.overlay_items)
    preview.set_legend_visible(False)
    assert preview.legend.isHidden()
    preview.set_legend_visible(True)
    assert not preview.legend.isHidden()
    spy = QSignalSpy(preview.fieldSelected)
    QTest.mouseDClick(preview.view.viewport(), Qt.MouseButton.LeftButton,
                     pos=position(preview, .1, .15))
    assert spy.count() == 1 and spy.at(0) == ["-1:BT-1"]


@pytest.mark.parametrize("box,state", [
    ((-.1, 0, .2, .2), "mapped"),
    ((.4, 0, .2, .2), "mapped"),
    ((0, 0, float("nan"), .2), "mapped"),
    ((0, 0, .2, .2), "invalid"),
])
def test_invalid_overlay_is_rejected_atomically(preview, box, state):
    with pytest.raises(InvoiceError):
        preview.set_overlays([("field", box, state)])
    assert preview.overlays == ()


def test_reverse_drag_emits_one_based_normalized_region(preview, pdfs):
    preview.set_document(pdfs[0])
    preview.fit()
    spy = QSignalSpy(preview.regionSelected)
    viewport = preview.view.viewport()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=position(preview, .8, .7))
    QTest.mouseMove(viewport, position(preview, .2, .3))
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=position(preview, .2, .3))
    assert spy.count() == 1
    page, box = spy.at(0)
    assert page == 1
    assert box == pytest.approx((.2, .3, .8, .7), abs=.005)


def test_selection_uses_scroll_transform_and_rejects_viewport_margin(preview, pdfs, app):
    preview.set_document(pdfs[0])
    assert preview.point(0, 0) is None
    preview.set_zoom(4)
    app.processEvents()
    preview.view.horizontalScrollBar().setValue(100)
    preview.view.verticalScrollBar().setValue(200)
    preview.view.centerOn(preview.page_rect.center())
    pos = position(preview, .5, .5)
    assert preview.view.horizontalScrollBar().value() > 0
    assert preview.view.verticalScrollBar().value() > 0
    assert preview.point(pos.x(), pos.y()) == pytest.approx((.5, .5), abs=.005)
    assert preview.point(-1, 10) is None
    spy = QSignalSpy(preview.regionSelected)
    QTest.mousePress(preview.view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QTest.mouseRelease(preview.view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(-1, 10))
    assert spy.count() == 0


def test_click_pick_snaps_header_row_and_line_word_and_escape_cancels(preview, pdfs):
    preview.set_document(pdfs[0])
    row = Row(1, (Word("Synthetic", (.1, .2, .3, .3)), Word("value", (.4, .2, .6, .3))))
    preview.set_rows((row,))
    spy = QSignalSpy(preview.regionSelected)
    preview.begin_pick("-1:BT-1")
    QTest.mouseClick(preview.view.viewport(), Qt.MouseButton.LeftButton,
                     pos=position(preview, .2, .25))
    assert spy.at(0)[1] == pytest.approx((.098, .198, .602, .302))
    preview.begin_pick("0:BT-153")
    preview.drop(*position(preview, .2, .25).toTuple())
    assert spy.at(1)[1] == pytest.approx((.098, .198, .302, .302))
    with pytest.raises(InvoiceError):
        preview.drop(*position(preview, .35, .25).toTuple())
    preview.begin_pick("-1:BT-1")
    QTest.keyClick(preview.view, Qt.Key.Key_Escape)
    assert not preview.pick_field


def field_mime(payload, *, extra_format=False):
    mime = QMimeData()
    mime.setData("application/x-e-rechnung-field", payload)
    if extra_format:
        mime.setText("synthetic forbidden value")
    return mime


def drag_events(preview, mime, pos, *, actions=Qt.DropAction.CopyAction):
    viewport = preview.view.viewport()
    enter = QDragEnterEvent(pos, actions, mime, Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(viewport, enter)
    move = QDragMoveEvent(pos, actions, mime, Qt.MouseButton.LeftButton,
                          Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(viewport, move)
    drop = QDropEvent(QPointF(pos), actions, mime, Qt.MouseButton.LeftButton,
                      Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(viewport, drop)
    return enter, move, drop


@pytest.mark.parametrize("index,key,expected", [
    (-1, "BT-1", (.098, .198, .602, .302)),
    (0, "BT-153", (.098, .198, .302, .302)),
])
def test_field_drag_selects_before_mapping_and_uses_viewport_coordinates(
    preview, pdfs, index, key, expected,
):
    preview.set_document(pdfs[0])
    preview.set_rows((Row(1, (
        Word("Synthetic", (.1, .2, .3, .3)), Word("value", (.4, .2, .6, .3)),
    )),))
    preview.set_focused("-1:BT-2")
    events = []

    def select(field):
        events.append(("selected", field))
        preview.set_focused(field)

    preview.fieldSelected.connect(select)
    preview.regionSelected.connect(lambda page, box: events.append(("mapped", page, box)))
    payload = json.dumps({"index": index, "key": key}).encode("utf-8")
    mime = field_mime(payload)
    pos = position(preview, .2, .25)
    enter, move, drop = drag_events(preview, mime, pos)
    assert enter.isAccepted() and move.isAccepted() and drop.isAccepted()
    assert drop.dropAction() == Qt.DropAction.CopyAction
    assert events[0] == ("selected", f"{index}:{key}")
    assert events[1][0:2] == ("mapped", 1)
    assert events[1][2] == pytest.approx(expected)
    assert mime.formats() == ["application/x-e-rechnung-field"]
    assert json.loads(bytes(mime.data(mime.formats()[0]))) == {"index": index, "key": key}


def test_rejected_editor_selection_never_maps_the_old_focused_field(preview, pdfs):
    preview.set_document(pdfs[0])
    preview.set_focused("-1:BT-2")
    selected = QSignalSpy(preview.fieldSelected)
    mapped = QSignalSpy(preview.regionSelected)
    calls = []
    preview.drop = lambda x, y: calls.append((x, y))
    # The editor refuses selection and deliberately leaves focus unchanged.
    preview.fieldSelected.connect(lambda _field: None)
    _, _, drop = drag_events(
        preview, field_mime(b'{"index":-1,"key":"BT-1"}'), position(preview, .2, .25),
    )
    assert selected.count() == 1 and selected.at(0) == ["-1:BT-1"]
    assert preview.focused == "-1:BT-2"
    assert not drop.isAccepted() and calls == [] and mapped.count() == 0


@pytest.mark.parametrize("payload", [
    b"not-json",
    b"\xff",
    b'{"index":true,"key":"BT-1"}',
    b'{"index":-1.0,"key":"BT-1"}',
    b'{"index":"-1","key":"BT-1"}',
    b'{"index":-2,"key":"BT-1"}',
    b'{"index":2147483648,"key":"BT-153"}',
    b'{"index":-1,"key":"BT-153"}',
    b'{"index":0,"key":"BT-1"}',
    b'{"index":-1,"key":"BT-999999"}',
    b'{"index":-1,"key":null}',
    b'{"index":-1}',
    b'{"index":-1,"key":"BT-1","value":"synthetic"}',
    b'{"index":-1,"index":0,"key":"BT-1"}',
    b'{"index":-1,"key":"BT-1","key":"BT-2"}',
    b'[["index",-1],["key","BT-1"]]',
    b'{"index":-1,"key":"BT-1"}' + b" " * 256,
])
def test_invalid_field_drag_is_rejected_without_selection_or_mapping(preview, pdfs, payload):
    preview.set_document(pdfs[0])
    selected = QSignalSpy(preview.fieldSelected)
    mapped = QSignalSpy(preview.regionSelected)
    enter, move, drop = drag_events(preview, field_mime(payload), position(preview, .2, .25))
    assert not enter.isAccepted() and not move.isAccepted() and not drop.isAccepted()
    assert selected.count() == mapped.count() == 0


def test_drag_with_additional_value_mime_or_noncopy_action_is_rejected(preview, pdfs):
    preview.set_document(pdfs[0])
    selected = QSignalSpy(preview.fieldSelected)
    payload = b'{"index":-1,"key":"BT-1"}'
    for mime, action in (
        (field_mime(payload, extra_format=True), Qt.DropAction.CopyAction),
        (field_mime(payload), Qt.DropAction.MoveAction),
    ):
        enter, _, drop = drag_events(preview, mime, position(preview, .2, .25), actions=action)
        assert not enter.isAccepted() and not drop.isAccepted()
    assert selected.count() == 0


def test_drop_revalidates_changed_mime_and_rejects_offpage_or_empty_preview(preview, pdfs):
    preview.set_document(pdfs[0])
    selected = QSignalSpy(preview.fieldSelected)
    mapped = QSignalSpy(preview.regionSelected)
    mime = field_mime(b'{"index":-1,"key":"BT-1"}')
    pos = position(preview, .2, .25)
    enter = QDragEnterEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(preview.view.viewport(), enter)
    assert enter.isAccepted()
    mime.setData("application/x-e-rechnung-field", b'{"index":false,"key":"BT-1"}')
    drop = QDropEvent(QPointF(pos), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                      Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(preview.view.viewport(), drop)
    assert not drop.isAccepted()
    mime = field_mime(b'{"index":-1,"key":"BT-1"}')
    _, move, drop = drag_events(preview, mime, QPoint(0, 0))
    assert not move.isAccepted() and not drop.isAccepted()
    preview.clear()
    enter, _, drop = drag_events(preview, mime, QPoint(10, 10))
    assert not enter.isAccepted() and not drop.isAccepted()
    assert selected.count() == mapped.count() == 0


def test_valid_field_drop_on_missing_text_emits_error_but_no_mapping(preview, pdfs):
    preview.set_document(pdfs[0])
    preview.fieldSelected.connect(preview.set_focused)
    error = QSignalSpy(preview.errorOccurred)
    mapped = QSignalSpy(preview.regionSelected)
    _, _, drop = drag_events(
        preview, field_mime(b'{"index":-1,"key":"BT-1"}'), position(preview, .2, .25),
    )
    assert not drop.isAccepted()
    assert error.count() == 1 and mapped.count() == 0


def test_failed_document_switch_clears_stale_page_and_mapping(preview, pdfs, tmp_path):
    preview.set_document(pdfs[0])
    preview.set_overlays([("field", (.1, .1, .2, .2), "mapped")])
    preview.begin_pick("-1:BT-1")
    broken = tmp_path / "synthetic-broken.pdf"
    broken.write_bytes(b"not a PDF")
    with pytest.raises(InvoiceError):
        preview.set_document(broken)
    assert preview.source is None and preview.image is None
    assert preview.overlays == () and not preview.pick_field


def test_changed_original_fails_render_without_stale_selectable_image(preview, pdfs):
    preview.set_document(pdfs[0])
    pdfs[0].write_bytes(pdfs[1].read_bytes() + b"\n% synthetic change\n")
    with pytest.raises(InvoiceError):
        preview.set_page(1)
    assert preview.image is None and preview.point(10, 10) is None


def test_set_document_preserves_extraction_identity_and_rejects_replaced_original(preview, pdfs):
    source, _ = PdfSource.open(pdfs[0])
    preview.set_document(source)
    assert preview.source is source
    pdfs[0].write_bytes(pdfs[0].read_bytes() + b"\n% synthetic replacement\n")
    preview.clear()
    with pytest.raises(InvoiceError):
        preview.set_document(source)
    assert preview.source is None and preview.image is None


def test_encrypted_input_uses_existing_security_gate(preview, tmp_path):
    path = tmp_path / "synthetic-encrypted.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    writer.encrypt("synthetic-password")
    with path.open("wb") as stream:
        writer.write(stream)
    with pytest.raises(InvoiceError):
        preview.set_document(path)
    assert preview.image is None


def test_zoom_rerender_is_bounded_and_overlays_survive_resize(preview, pdfs, monkeypatch, app):
    calls = []
    real = qt_preview.preview_page

    def render(source, index, *, max_dimension=None):
        calls.append(max_dimension)
        return real(source, index, max_dimension=max_dimension)

    monkeypatch.setattr(qt_preview, "preview_page", render)
    preview.set_document(pdfs[0])
    preview.set_overlays([("field", (.1, .1, .2, .2), "mapped")])
    preview.resize(1800, 1400)
    app.processEvents()
    preview.set_zoom(4)
    assert any(value is not None for value in calls)
    assert all(value is None or value <= 3600 for value in calls)
    assert preview.page_rect.width() * preview.page_rect.height() * (
        preview.view.transform().m11() ** 2
    ) <= qt_preview.MAX_PREVIEW_PIXELS + 1
    assert len(preview.overlay_items) == 1


def test_zoom_renders_for_high_density_display_and_preserves_mapping(preview, sample, monkeypatch):
    preview.set_document(sample)
    preview.set_zoom(2)
    before = max(preview.image.size)
    preview.set_overlays([("field", (.1, .1, .2, .2), "mapped")])
    monkeypatch.setattr(preview.view.viewport(), "devicePixelRatioF", lambda: 2.0)
    preview._draw()
    assert max(preview.image.size) > before
    assert preview.image.width * preview.image.height <= qt_preview.MAX_PREVIEW_PIXELS
    assert max(preview.image.size) >= max(preview.page_rect.width(), preview.page_rect.height()) * (
        preview.view.transform().m11() * 2
    )
    page = next(item for item in preview.scene.items() if isinstance(item, QGraphicsPixmapItem))
    assert page.transformationMode() == Qt.TransformationMode.SmoothTransformation
    assert len(preview.overlay_items) == 1
    point = position(preview, .15, .15)
    mapped = preview.point(point.x(), point.y())
    assert mapped == pytest.approx((.15, .15), abs=.005)


def test_unexpected_zoom_render_error_blocks_save_preview_and_mapping(preview, pdfs, monkeypatch):
    preview.set_document(pdfs[0])

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic unexpected renderer failure")

    monkeypatch.setattr(qt_preview, "preview_page", fail)
    with pytest.raises(InvoiceError):
        preview.set_zoom(4)
    assert preview.image is None and preview.point(100, 100) is None
    assert not preview.scene.items()


def test_fidelity_approval_confirms_current_page_only_after_other_pages(app, pdfs):
    original = [path.read_bytes() for path in pdfs]
    dialog = QtFidelityDialog(*pdfs, 2)
    dialog.show()
    try:
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Rejected
        wait_render(dialog)
        assert len(dialog.pair_items) == 2
        assert dialog.pair_items[0].sceneBoundingRect().right() < (
            dialog.pair_items[1].sceneBoundingRect().left()
        )
        assert not dialog.accept_button.isEnabled()
        dialog.accept()
        assert not dialog.confirmed
        dialog.confirm_page()
        assert not dialog.accept_button.isEnabled()
        dialog.set_page(1)
        wait_render(dialog)
        assert dialog.accept_button.isEnabled()
        assert dialog.confirmed == {0}
        assert dialog.result() == QDialog.DialogCode.Rejected
        dialog.accept_button.click()
        assert dialog.confirmed == {0, 1}
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert [path.read_bytes() for path in pdfs] == original
    finally:
        dialog.close()


def test_text_mismatch_review_offers_optional_pdf_specific_page_exclusion(app, sample, tmp_path):
    output = tmp_path / "synthetic-output.pdf"
    output.write_bytes(sample.read_bytes())
    dialog = QtFidelityDialog(sample, output, 1, text_mismatch_pages=(1,))
    try:
        assert dialog.text_mismatch_warning is not None
        assert "Bildvergleich bleibt aktiv" in dialog.text_mismatch_warning.text()
        assert not dialog.text_exclusion_checks[1].isChecked()
        assert "künftig auslassen" in dialog.text_exclusion_checks[1].text()
    finally:
        dialog.close()


def test_single_page_fidelity_approval_needs_only_one_click(app, sample, tmp_path):
    output = tmp_path / "synthetic-output.pdf"
    output.write_bytes(sample.read_bytes())
    dialog = QtFidelityDialog(sample, output, 1)
    try:
        dialog.show()
        wait_render(dialog)
        assert dialog.accept_button.isEnabled()
        assert not dialog.confirmed
        dialog.accept_button.click()
        assert dialog.confirmed == {0}
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.close()


def test_fidelity_render_failure_removes_old_pair_and_retry_restores_gate(app, pdfs, monkeypatch):
    real = qt_preview.preview_pair
    fail = False

    def render(before, after, index):
        if fail:
            raise InvoiceError("Synthetic render failure")
        return real(before, after, index)

    monkeypatch.setattr(qt_preview, "preview_pair", render)
    dialog = QtFidelityDialog(*pdfs, 2)
    try:
        wait_render(dialog)
        dialog.confirm_page()
        fail = True
        dialog.set_page(1)
        wait_render(dialog)
        assert dialog.pair_items == []
        assert not dialog.mark_button.isEnabled()
        dialog.confirm_page()
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Rejected
        fail = False
        dialog.set_page(1)
        wait_render(dialog)
        dialog.confirm_page()
        assert dialog.accept_button.isEnabled()
    finally:
        dialog.reject()


def test_fidelity_stale_result_cannot_confirm_new_page(app, pdfs):
    dialog = QtFidelityDialog(*pdfs, 2)
    try:
        dialog.set_page(1)
        dialog._rendered(0, 0, [Image.new("RGB", (10, 10))] * 2)
        assert dialog.page == 1 and dialog.loading
        assert not dialog.mark_button.isEnabled()
        wait_render(dialog)
        assert len(dialog.pair_items) == 2
    finally:
        dialog.reject()


def test_fidelity_changed_file_invalidates_final_consent(app, pdfs):
    dialog = QtFidelityDialog(*pdfs, 2)
    try:
        wait_render(dialog)
        dialog.confirm_page()
        dialog.set_page(1)
        wait_render(dialog)
        dialog.confirm_page()
        pdfs[1].write_bytes(pdfs[1].read_bytes() + b"\n% synthetic change\n")
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Rejected
    finally:
        dialog.reject()


def test_fidelity_generated_attachment_is_allowed_but_page_count_mismatch_is_not(app, pdfs):
    writer = PdfWriter(clone_from=PdfReader(pdfs[1]))
    writer.add_attachment("synthetic.xml", b"<synthetic/>")
    with pdfs[1].open("wb") as stream:
        writer.write(stream)
    dialog = QtFidelityDialog(*pdfs, 2)
    wait_render(dialog)
    assert dialog.mark_button.isEnabled()
    dialog.reject()
    with pytest.raises(InvoiceError):
        QtFidelityDialog(*pdfs, 1)


def test_fidelity_function_returns_false_on_close_cancel_or_invalid_pdf(app, pdfs, tmp_path):
    def close_dialog():
        for widget in app.topLevelWidgets():
            if isinstance(widget, QtFidelityDialog):
                widget.close()

    QTimer.singleShot(0, close_dialog)
    assert not confirm_pdf_fidelity(*pdfs, 2).approved
    canceled = Event()
    canceled.set()
    assert not confirm_pdf_fidelity(*pdfs, 2, cancel=canceled).approved
    assert not confirm_pdf_fidelity(pdfs[0], tmp_path / "missing.pdf", 2).approved


def test_fidelity_consumer_returns_true_only_after_page_and_final_approval(app, pdfs):
    deadline = QTimer()
    deadline.setSingleShot(True)

    def drive():
        dialog = next(widget for widget in app.topLevelWidgets()
                      if isinstance(widget, QtFidelityDialog) and widget.isVisible())

        def rendered():
            dialog.confirm_page()
            if dialog.page == 0:
                dialog.set_page(1)
            else:
                dialog.accept()

        dialog.renderFinished.connect(rendered)
        deadline.timeout.connect(dialog.reject)
        if not dialog.loading:
            rendered()

    QTimer.singleShot(0, drive)
    deadline.start(5000)
    assert confirm_pdf_fidelity(*pdfs, 2).approved
    deadline.stop()


def test_fidelity_cancel_during_modal_review_returns_false(app, pdfs):
    cancel = Event()
    QTimer.singleShot(0, cancel.set)
    assert not confirm_pdf_fidelity(*pdfs, 2, cancel=cancel).approved
