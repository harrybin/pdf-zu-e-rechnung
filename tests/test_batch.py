"""Validate batch limits, failure isolation and the native Windows UI start path."""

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
from e_rechnung.invoice import InvoiceError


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
