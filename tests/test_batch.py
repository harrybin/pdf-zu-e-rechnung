"""Validate batch limits, failure isolation and the native Windows UI start path."""

import gc
import shutil
import time
import tkinter as tk
from tkinter import ttk
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from reportlab.pdfgen import canvas

from e_rechnung.batch import State, inspect_batch, queue_documents
from e_rechnung.desktop import Desktop
from e_rechnung.invoice import InvoiceError, Origin, Status, Value


def test_batch_50_and_51_are_handled_without_partial_intake(sample, tmp_path):
    inputs = []
    for index in range(50):
        target = tmp_path / f"source-{index}.pdf"
        if index == 15:
            target.write_bytes(b"invalid")
        else:
            shutil.copyfile(sample, target)
        inputs.append(target)
    with pytest.raises(InvoiceError, match="1 bis 50"):
        queue_documents(inputs + [tmp_path / "must-not-open.pdf"])
    docs = queue_documents(inputs)
    updates = []
    inspect_batch(docs, [], Event(), lambda index, record: updates.append((index, record.state)))
    assert len(updates) == 50 and updates[15] == (15, State.FAILED)
    assert updates[-1] == (49, State.REVIEW) and docs[-1].review.header["BT-1"].candidates


def test_blank_page_is_not_an_invoice(tmp_path):
    path = tmp_path / "blank.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.showPage()
    pdf.save()
    [document] = queue_documents([path])
    inspect_batch([document], [], Event(), lambda *_: None)
    assert document.state == State.FAILED and "Textlayer" in document.message


@pytest.mark.ui
def test_native_desktop_loads_a_synthetic_pdf(sample, tmp_path):
    root = tk.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        assert "textbasierte PDFs" in app.info.get()
        assert any(
            button.cget("text").startswith("Mappings per KI erstellen")
            for button in app.commands
        )
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        assert app.batch.item("0")["values"][1] == State.REVIEW
        assert app.batch_count.get() == "1 / 50 PDFs"
        assert app.preview.image is not None
        assert app.preview.count == 1
        assert any(state == "unmapped" for _, _, state in app.preview.overlays)
        assert any(state == "unknown" for _, _, state in app.preview.overlays)
        assert app.workflow_steps[0][0].cget("style") == "StepComplete.TFrame"
        assert app.workflow_steps[1][0].cget("style") == "StepCurrent.TFrame"
        assert app.workflow_steps[1][3].cget("text") == (
            "1 Beleg offen · 0 freigabefähig"
        )
        assert any(
            "suggested" in app.fields.item(item, "tags")
            for item in app.fields.get_children()
        )
        app.fields.selection_set("-1:BT-1")
        root.update()
        assert app.value.get() == "SYN-001"
        app.confirm_field()
        assert app.documents[0].draft.header["BT-1"].text == "SYN-001"
        assert app.documents[0].state == State.REVIEW
        assert "confirmed" in app.fields.item("-1:BT-1", "tags")
        ran = []
        app.jobs.put(lambda: 1 / 0)
        app.jobs.put(lambda: ran.append(True))
        deadline = time.monotonic() + 2
        while not ran and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert ran, "a failing UI callback must not stop the event pump"
    finally:
        root.destroy()


@pytest.mark.ui
def test_pdf_field_drop_rectangle_cancel_and_rule_persistence(sample, tmp_path, monkeypatch):
    gc.collect()
    root = tk.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        original = sample.read_bytes()
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        root.deiconify()
        root.update()
        doc = app.documents[0]
        doc.draft.header["BT-27"] = Value(
            "Musterwerk GmbH", Origin("manual"), Status.CONFIRMED,
        )
        app.fields.selection_set("-1:BT-1")
        root.update()
        row = next(row for row in doc.rows if "Invoice Number:" in row.text)
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_kw: False)
        app._map_region(1, row.box)
        assert doc.imported is None
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_kw: True)
        app.preview.draw()
        left, top, width, height = app.preview.extent
        x = left + (row.box[0] + row.box[2]) / 2 * width
        y = top + (row.box[1] + row.box[3]) / 2 * height
        _, row_y, _, row_height = app.fields.bbox("-1:BT-1")
        drop_x = round(x + app.preview.canvas.winfo_rootx() - app.fields.winfo_rootx())
        drop_y = round(y + app.preview.canvas.winfo_rooty() - app.fields.winfo_rooty())
        app.fields.event_generate("<ButtonPress-1>", x=40, y=row_y + row_height // 2)
        app.fields.event_generate("<B1-Motion>", x=drop_x, y=drop_y)
        app.fields.event_generate("<ButtonRelease-1>", x=drop_x, y=drop_y)
        root.update()
        assert doc.imported["fields"]["BT-1"]["page"] == 1
        assert doc.review.header["BT-1"].state == Status.SUGGESTED
        assert "BT-1" not in doc.draft.header
        assert app.fields.item("-1:BT-1", "values")[2] == "SYN-001"
        assert app.value.get() == "SYN-001"
        assert doc.draft.header["BT-27"].text == "Musterwerk GmbH"
        assert any(field == "-1:BT-1" and state == "mapped"
                   for field, _, state in app.preview.overlays)
        assert app.store.list() == []
        app.confirm_field()
        app.remember()
        assert len(app.store.list()) == 1
        assert sample.read_bytes() == original
        assert app.preview.point(-1, -1) is None
        with pytest.raises(InvoiceError, match="innerhalb"):
            app.preview.drop(-1, -1)

        # A value-only rectangle creates a separate, still unconfirmed header rule.
        app.fields.selection_set("-1:BT-2")
        root.update()
        date_row = next(row for row in doc.rows if "Invoice Date:" in row.text)
        box = date_row.words[-1].box
        left, top, width, height = app.preview.extent
        app.preview._press(SimpleNamespace(x=left + box[0] * width, y=top + box[1] * height))
        app.preview._release(SimpleNamespace(x=left + box[2] * width, y=top + box[3] * height))
        assert "BT-2" in doc.imported["fields"]
        assert "BT-2" not in doc.draft.header
        assert app.fields.item("-1:BT-2", "values")[2] == "2026-11-05"
        assert doc.draft.header["BT-1"].text == "SYN-001"
    finally:
        root.destroy()


@pytest.mark.ui
def test_preview_page_navigation_selection_and_failed_document_clear(sample, tmp_path):
    from pypdf import PdfReader, PdfWriter

    second = tmp_path / "synthetic-second-page.pdf"
    pdf = canvas.Canvas(str(second), pagesize=(600, 800))
    pdf.drawString(40, 740, "Buyer reference: SECOND")
    pdf.save()
    writer = PdfWriter()
    writer.add_page(PdfReader(sample).pages[0])
    writer.add_page(PdfReader(second).pages[0])
    multi = tmp_path / "synthetic-multipage.pdf"
    writer.write(multi)
    broken = tmp_path / "synthetic-invalid.pdf"
    broken.write_bytes(b"synthetic invalid input")
    gc.collect()
    root = tk.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((multi, broken))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.preview.count == 2
        app.preview.turn(1)
        assert app.preview.page == 1
        assert any(field == "-1:BT-10" for field, _, _ in app.preview.overlays)
        assert not any(field == "-1:BT-1" for field, _, _ in app.preview.overlays)
        app.fields.selection_set("-1:BT-1")
        root.update()
        assert app.preview.page == 0
        assert app.preview.focused == "-1:BT-1"
        app.batch.selection_set("1")
        root.update()
        assert app.preview.image is None
        assert not app.preview.canvas.find_all()
    finally:
        root.destroy()


@pytest.mark.ui
def test_release_dialog_keeps_50_documents_and_actions_reachable(tmp_path):
    root = tk.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        root.geometry("320x120+0+0")
        root.deiconify()
        ready = [
            (index, SimpleNamespace(
                path=tmp_path / f"invoice-{index:02}.pdf",
                draft=SimpleNamespace(header={}, lines=()),
                message="",
            ))
            for index in range(50)
        ]
        result: list[object] = []
        failures: list[Exception] = []

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        def inspect_dialog():
            window = next((child for child in root.winfo_children()
                           if isinstance(child, tk.Toplevel)), None)
            try:
                assert window is not None
                root.update_idletasks()
                widgets = list(descendants(window))
                canvases = [widget for widget in widgets if isinstance(widget, tk.Canvas)]
                checks = [widget for widget in widgets
                          if isinstance(widget, ttk.Checkbutton)]
                buttons = [widget for widget in widgets if isinstance(widget, ttk.Button)]
                canvas = canvases[0]
                release = next(button for button in buttons
                               if button.cget("text") == "Angehakte freigeben")
                cancel = next(button for button in buttons if button.cget("text") == "Abbrechen")
                assert len(checks) == 50 and canvas.winfo_height() < canvas.bbox("all")[3]
                assert window.winfo_rooty() + window.winfo_height() <= window.winfo_screenheight()
                canvas.yview_moveto(1)
                root.update_idletasks()
                assert checks[-1].winfo_rooty() < canvas.winfo_rooty() + canvas.winfo_height()
                assert release.winfo_ismapped() and cancel.winfo_ismapped()
                checks[-1].invoke()
                release.invoke()
            except Exception as exc:
                failures.append(exc)
                if window is not None and window.winfo_exists():
                    window.destroy()

        root.after(100, inspect_dialog)
        result = app._approve_batch(ready, "Hybrid-PDF")
        assert not failures, failures
        assert result == [ready[-1]]
    finally:
        root.destroy()


@pytest.mark.ui
@pytest.mark.norm
def test_native_desktop_exports_an_approved_one_file_batch(sample, draft, tmp_path, monkeypatch):
    root = tk.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, Path(".runtime").resolve())
        app.load_paths((sample,))

        def finish():
            deadline = time.monotonic() + 55
            while app.worker is not None and time.monotonic() < deadline:
                root.update()
                time.sleep(.025)
            assert app.worker is None

        finish()
        doc = app.documents[0]
        assert doc.state == State.REVIEW
        doc.draft = draft
        doc.refresh_readiness()
        assert doc.state == State.APPROVABLE
        monkeypatch.setattr("e_rechnung.desktop.filedialog.askdirectory", lambda **_: str(tmp_path))
        monkeypatch.setattr(app, "_approve_batch", lambda ready, _mode: ready)
        monkeypatch.setattr(app, "_visual_review", lambda *_: True)
        app.start_export(False)
        finish()
        assert doc.state == State.EXPORTED, doc.message
        assert doc.pdfa == "bestanden" and (tmp_path / "synthetic.zugferd.pdf").is_file()
    finally:
        root.destroy()
