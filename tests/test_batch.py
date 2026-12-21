"""Validate batch limits, failure isolation and the native Windows UI start path."""

import gc
import shutil
import sys
import time
import tkinter as tk
from tkinter import ttk
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from reportlab.pdfgen import canvas
from tkinterdnd2 import TkinterDnD

from e_rechnung.ai import VisualSuggestion
from e_rechnung.batch import Document, State, inspect_batch, queue_documents
from e_rechnung.desktop import Desktop
from e_rechnung.extract import (
    Candidate, FieldReview, Review, geometry, learn_defaults, map_region, proposals,
)
from e_rechnung.invoice import HEADER, Draft, InvoiceError, Origin, Status, Value
from e_rechnung.mappings import RuleStore, parse_mapping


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


def test_stored_import_is_reloaded_as_unconfirmed_preview(sample, tmp_path):
    rows = geometry(sample.read_bytes())
    draft = Draft({"BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)}, ())
    row = next(row for row in rows if "Invoice Number:" in row.text)
    mapping = map_region(rows, draft, None, "BT-1", row.page, row.box)
    RuleStore(tmp_path / "rules.sqlite").stage([mapping])
    restarted = RuleStore(tmp_path / "rules.sqlite")
    [document] = queue_documents([sample])
    inspect_batch([document], [], Event(), lambda *_: None,
                  [stored for _, stored in restarted.pending()])
    assert document.imported == mapping
    assert document.review.header["BT-1"].state != Status.CONFIRMED
    assert any(c.source.kind == "imported" for c in document.review.header["BT-1"].candidates)
    assert "BT-1" not in document.draft.header and restarted.list() == []


def test_blank_page_is_not_an_invoice(tmp_path):
    path = tmp_path / "blank.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.showPage()
    pdf.save()
    [document] = queue_documents([path])
    inspect_batch([document], [], Event(), lambda *_: None)
    assert document.state == State.FAILED and "Textlayer" in document.message


def test_missing_position_defaults_are_unconfirmed_and_do_not_conflict():
    doc = Document(Path("synthetic.pdf"))
    doc.draft = Draft({}, ({}, {}))
    doc.review = Review({}, ({}, {}), ())
    number = Desktop._field(doc, 0, "BT-126")
    assert number.candidates[0].text == "1"
    assert number.candidates[0].source.kind == "generated"
    assert Desktop._field(doc, 1, "BT-126").candidates[0].text == "2"
    assert Desktop._field(doc, 0, "BT-130").candidates[0].text == "HUR"
    assert Desktop._field(doc, 0, "BT-151").candidates[0].text == "S"
    for key, text in (("BT-5", "EUR"), ("BT-40", "DE"), ("BT-55", "DE")):
        candidate = Desktop._field(doc, -1, key).candidates[0]
        assert candidate.text == text and candidate.source.kind == "default"
    assert Desktop._field(doc, -1, "BT-3").candidates[0].text == "380"
    assert not doc.draft.header
    assert not any(doc.draft.lines)

    doc.draft.lines[1]["BT-126"] = Value("1", Origin("manual"), Status.CONFIRMED)
    assert Desktop._field(doc, 0, "BT-126").state == Status.MISSING
    doc.draft.lines[0]["BT-152"] = Value("0", Origin("manual"), Status.CONFIRMED)
    assert Desktop._field(doc, 0, "BT-151").state == Status.MISSING
    explicit = Candidate("C62", Origin("label", 1, (0.1, 0.1, 0.2, 0.2)), 2, "label")
    doc.review.lines[0]["BT-130"] = FieldReview(Status.SUGGESTED, (explicit,))
    assert Desktop._field(doc, 0, "BT-130").candidates[0] == explicit
    currency = Candidate("USD", Origin("label", 1, (0.1, 0.1, 0.2, 0.2)), 2, "label")
    doc.review.header["BT-5"] = FieldReview(Status.SUGGESTED, (currency,))
    assert Desktop._field(doc, -1, "BT-5").candidates[0] == currency


def test_missing_amount_due_defaults_to_zero_without_overriding_evidence():
    doc = Document(Path("synthetic.pdf"))
    doc.review = Review({}, (), ())
    field = Desktop._field(doc, -1, "BT-115")
    assert field.state == Status.SUGGESTED
    assert field.candidates[0].text == "0"
    assert field.candidates[0].source.kind == "default"
    assert "BT-115" not in doc.draft.header

    candidate = Candidate("142.80", Origin("label", 1, (0.1, 0.1, 0.2, 0.2)), 2, "label")
    doc.review.header["BT-115"] = FieldReview(Status.SUGGESTED, (candidate,))
    assert Desktop._field(doc, -1, "BT-115").candidates == (candidate,)
    doc.review.header["BT-115"] = FieldReview(Status.AMBIGUOUS, (candidate,))
    assert Desktop._field(doc, -1, "BT-115").state == Status.AMBIGUOUS


def test_missing_payment_method_suggests_sepa_without_overriding_evidence():
    doc = Document(Path("synthetic.pdf"))
    doc.review = Review({}, (), ())
    field = Desktop._field(doc, -1, "BT-81")
    assert field.state == Status.SUGGESTED
    assert field.candidates[0].text == "58"
    assert field.candidates[0].source.kind == "default"
    assert "BT-81" not in doc.draft.header

    candidate = Candidate("30", Origin("default"), 0, "Regel")
    doc.review.header["BT-81"] = FieldReview(Status.SUGGESTED, (candidate,))
    assert Desktop._field(doc, -1, "BT-81").candidates == (candidate,)
    explicit = Candidate("30", Origin("imported", 1, (0.1, 0.1, 0.2, 0.2)), 2, "PDF")
    doc.review.header["BT-81"] = FieldReview(Status.SUGGESTED, (explicit,))
    assert Desktop._field(doc, -1, "BT-81").candidates == (explicit,)
    doc.review.header["BT-81"] = FieldReview(Status.AMBIGUOUS, (candidate, explicit))
    assert Desktop._field(doc, -1, "BT-81").state == Status.AMBIGUOUS


def test_confirm_unique_does_not_replace_confirmed_or_omitted_payment_method():
    doc = Document(Path("synthetic.pdf"))
    doc.review = Review({}, (), ())
    app = SimpleNamespace(
        _document=lambda: doc,
        _field=Desktop._field,
        _confirm_suggestions=lambda _suggestions: True,
        _draft_changed=lambda _doc: None,
        _learn_confirmed_edits=lambda _doc, _updated: None,
    )
    confirmed = Value("30", Origin("manual"), Status.CONFIRMED)
    doc.draft.header["BT-81"] = confirmed
    Desktop.confirm_unique(app)
    assert doc.draft.header["BT-81"] == confirmed
    doc.draft.header.pop("BT-81")
    doc.ignored.add("BT-81")
    doc.draft.header.pop("BT-3")
    Desktop.confirm_unique(app)
    assert "BT-81" not in doc.draft.header


def test_save_preview_distinguishes_confirmed_suggested_ambiguous_and_omitted():
    doc = Document(Path("synthetic.pdf"))
    confirmed = Value("SYN-001", Origin("learned", 1), Status.CONFIRMED)
    doc.draft = Draft({"BT-1": confirmed}, ({},))
    doc.ignored.add("BT-10")
    doc.review = Review({
        "BT-2": FieldReview(Status.SUGGESTED, (
            Candidate("2026-11-05", Origin("imported", 1), 1, "PDF"),
        )),
        "BT-27": FieldReview(Status.AMBIGUOUS, (
            Candidate("A", Origin("label", 1), 1, "PDF"),
            Candidate("B", Origin("label", 1), 1, "PDF"),
        )),
    }, ({},), ())
    app = SimpleNamespace(_field=Desktop._field)
    rows, updates = Desktop._save_preview(app, doc)
    by_id = {row[0].split()[0]: row for row in rows if not row[0].startswith("Pos.")}
    assert by_id["BT-1"][1:] == ("SYN-001", "bestätigt · gelernte Regel")
    assert by_id["BT-2"][1:] == ("2026-11-05", "prüfen · importierte Regel")
    assert by_id["BT-10"][2] == "ausgelassen"
    assert by_id["BT-27"][1:] == ("A / B", "mehrdeutig · einzeln klären")
    assert all(key not in {"BT-1", "BT-10", "BT-27"} for _, key, _ in updates)
    assert not doc.draft.lines[0] and doc.draft.header == {"BT-1": confirmed}


def test_save_selected_cancel_and_incomplete_document_never_export(monkeypatch, tmp_path):
    doc = Document(Path("synthetic.pdf"), review=Review({}, (), ()))
    changes = []
    approved = [False]
    app = SimpleNamespace(
        _document=lambda: doc, worker=None, documents=[doc], root=None, runtime=tmp_path,
        _field=Desktop._field, _save_preview=lambda current: Desktop._save_preview(app, current),
        _confirm_save_preview=lambda *_: approved[0],
        _draft_changed=lambda current: (changes.append(True), current.refresh_readiness()),
    )
    monkeypatch.setattr("e_rechnung.desktop.PdfTools.discover",
                        lambda *_: pytest.fail("tools must not be discovered"))
    Desktop.save_selected(app)
    assert not doc.draft.header and not changes
    approved[0] = True
    with pytest.raises(InvoiceError, match="Noch nicht speicherbar"):
        Desktop.save_selected(app)
    assert doc.draft.header["BT-3"].status == Status.CONFIRMED
    assert doc.state == State.REVIEW


def test_save_selected_approves_only_selected_document(draft, tmp_path, monkeypatch):
    number = draft.header.pop("BT-1")
    candidate = Candidate(number.text, Origin("imported", 1), 1, "PDF")
    doc = Document(Path("synthetic.pdf"), draft=draft, review=Review({
        "BT-1": FieldReview(Status.SUGGESTED, (candidate,)),
    }, (), ()))
    doc.refresh_readiness()
    other = Document(Path("other.pdf"))
    exported = []
    app = SimpleNamespace(
        _document=lambda: doc, worker=None, documents=[other, doc], root=None, runtime=tmp_path,
        _field=Desktop._field, _save_preview=lambda current: Desktop._save_preview(app, current),
        _confirm_save_preview=lambda *_: True,
        _draft_changed=lambda current: current.refresh_readiness(),
        _run=lambda task: task(),
        _export_all=lambda *args: exported.append(args),
    )
    tools = object()
    monkeypatch.setattr("e_rechnung.desktop.PdfTools.discover", lambda *_: tools)
    monkeypatch.setattr("e_rechnung.desktop.filedialog.askdirectory", lambda **_: str(tmp_path))
    monkeypatch.setattr("e_rechnung.desktop.local_directory", lambda path: path)
    Desktop.save_selected(app)
    assert exported == [([(1, doc)], tmp_path, tools, False)]
    assert doc.draft.header["BT-1"] == Value(number.text, candidate.source, Status.CONFIRMED)
    assert other.state == State.PENDING


@pytest.mark.ui
def test_save_preview_shows_pdf_and_values_and_can_be_canceled(sample, tmp_path):
    gc.collect()
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        doc = app.documents[0]
        rows, _ = app._save_preview(doc)
        observed = []

        def cancel():
            window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
            workspace = next(w for w in window.winfo_children() if isinstance(w, ttk.Panedwindow))
            frame, preview = workspace.winfo_children()
            table_frame = next(w for w in frame.winfo_children() if isinstance(w, ttk.Frame))
            table = next(w for w in table_frame.winfo_children() if isinstance(w, ttk.Treeview))
            observed.extend(table.item(item, "values") for item in table.get_children())
            observed.append(("PDF", str(preview.image is not None)))
            actions = [w for w in window.winfo_children() if isinstance(w, ttk.Frame)][-1]
            next(w for w in actions.winfo_children() if isinstance(w, ttk.Button)
                 and w.cget("text") == "Zurück zur Bearbeitung").invoke()

        root.after(100, cancel)
        assert not app._confirm_save_preview(doc, rows)
        assert ("PDF", "True") in observed
        assert any(row[0].startswith("BT-1 ") and row[1] == "SYN-001" for row in observed)
        assert not doc.draft.header
    finally:
        root.destroy()
        del app
        gc.collect()


@pytest.mark.ui
def test_save_button_confirms_preview_before_export(sample, draft, tmp_path, monkeypatch):
    gc.collect()
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        assert app.preview.canvas.dnd_bind("<<Drop>>")
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        doc = app.documents[0]
        doc.draft, doc.review = draft, Review({}, (), ())
        doc.refresh_readiness()
        calls = []
        monkeypatch.setattr("e_rechnung.desktop.PdfTools.discover", lambda *_: None)
        monkeypatch.setattr("e_rechnung.desktop.filedialog.askdirectory",
                            lambda **_: calls.append("directory") or str(tmp_path))
        monkeypatch.setattr("e_rechnung.desktop.local_directory", lambda path: path)
        monkeypatch.setattr(app, "_run", lambda task: task())
        monkeypatch.setattr(app, "_export_all", lambda *args: calls.append(args))

        def accept():
            window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
            actions = [w for w in window.winfo_children() if isinstance(w, ttk.Frame)][-1]
            calls.append("preview")
            next(w for w in actions.winfo_children() if isinstance(w, ttk.Button)
                 and w.cget("text") == "Geprüft – weiter zum Speichern").invoke()

        root.after(100, accept)
        next(button for button in app.commands
             if button.cget("text") == "E-Rechnung speichern…").invoke()
        assert calls == ["preview", "directory", ([(0, doc)], tmp_path, None, False)]
    finally:
        root.destroy()


@pytest.mark.ui
def test_missing_required_fields_and_absent_positions_are_visible(tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        doc = Document(Path("synthetic.pdf"))
        doc.review = Review({}, ({},), ())
        doc.draft = Draft({"BT-1": Value("SYN-001", Origin("manual"), Status.CONFIRMED)}, ({},))
        doc.refresh_readiness()
        app.documents = [doc]
        app.batch.insert("", tk.END, iid="0")
        app.batch.selection_set("0")
        app._show_document()
        assert app.fields.item("-1:BT-2", "values")[1] == "fehlt"
        assert "missing" in app.fields.item("-1:BT-2", "tags")
        assert app.fields.tag_configure("missing")["background"] == "#fde9e8"
        assert "suggested" in app.fields.item("0:BT-129", "tags")
        assert "missing" in app.fields.item("0:BT-146", "tags")
        assert "missing" not in app.fields.item("-1:BT-10", "tags")
        assert "suggested" in app.fields.item("-1:BT-3", "tags")
        assert "confirmed" in app.fields.item("-1:BT-1", "tags")
        doc.draft = Draft(doc.draft.header, ())
        doc.review = Review({}, (), ())
        doc.refresh_readiness()
        app._show_document()
        assert "Position hinzufügen" in app.info_summary.get()
        assert app.info_summary_label.cget("style") == "Warning.TLabel"
        doc.draft = Draft(doc.draft.header, ({},))
        doc.review = Review({}, ({},), ())
        app._show_document()
        assert app.info_summary_label.cget("style") == "Info.TLabel"
    finally:
        root.destroy()


@pytest.mark.parametrize("xml_only", [True, False])
def test_export_offers_ready_document_even_when_other_documents_need_review(
    draft, tmp_path, monkeypatch, xml_only,
):
    ready = Document(Path("ready.pdf"), draft=draft, review=Review({}, (), ()))
    ready.refresh_readiness()
    incomplete = Document(Path("incomplete.pdf"), review=Review({}, (), ()))
    incomplete.refresh_readiness()
    assert ready.state == State.APPROVABLE and incomplete.state == State.REVIEW
    released = []
    exported = []

    def approve(documents, mode):
        released.append((documents, mode))
        return documents

    app = SimpleNamespace(
        documents=[incomplete, ready], root=None, runtime=tmp_path,
        _approve_batch=approve,
        _run=lambda task: task(),
        _export_all=lambda documents, destination, tools, xml_only: exported.append(
            (documents, destination, tools, xml_only)
        ),
    )
    monkeypatch.setattr("e_rechnung.desktop.filedialog.askdirectory", lambda **_: str(tmp_path))
    monkeypatch.setattr("e_rechnung.desktop.local_directory", lambda path: path)
    tools = object()
    monkeypatch.setattr("e_rechnung.desktop.PdfTools.discover", lambda _runtime: tools)
    Desktop.start_export(app, xml_only)
    mode = "CII-XML (kein ZUGFeRD, keine XRechnung)" if xml_only else "Hybrid-PDF"
    assert released == [([(1, ready)], mode)]
    assert exported == [([(1, ready)], tmp_path, None if xml_only else tools, xml_only)]


def test_export_explains_selected_document_missing_positions(draft):
    doc = Document(
        Path("incomplete.pdf"), draft=Draft(draft.header.copy(), ()), review=Review({}, (), ()),
    )
    doc.refresh_readiness()
    app = SimpleNamespace(documents=[doc], batch=SimpleNamespace(selection=lambda: ("0",)))
    with pytest.raises(InvoiceError, match="Position hinzufügen") as error:
        Desktop.start_export(app, True)
    assert "Andere Belege" in str(error.value)
    assert "Positionen" in str(error.value)


@pytest.mark.ui
@pytest.mark.parametrize(("index", "key", "changed", "corrected"), [
    (-1, "BT-106", "119", "120"),
    (1, "BT-131", "21", "20"),
])
def test_blocked_export_selects_and_scrolls_to_invalid_field(
    draft, tmp_path, monkeypatch, index, key, changed, corrected,
):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        values = draft.header if index < 0 else draft.lines[index]
        values[key] = Value(changed, Origin("manual"), Status.CONFIRMED)
        doc = Document(Path("synthetic.pdf"), draft=draft, review=Review({}, (), ()))
        doc.refresh_readiness()
        app.documents = [doc]
        app._render_batch(0)
        root.deiconify()
        root.update()
        app.fields.selection_set("-1:BT-1")
        app.fields.focus_force()
        root.update()
        target = f"{index}:{key}"
        assert not app.fields.bbox(target)

        warnings = []
        monkeypatch.setattr("e_rechnung.desktop.messagebox.showwarning",
                            lambda title, message, **_: warnings.append((title, message)))
        monkeypatch.setattr(app, "_confirm_save_preview", lambda *_args: True)
        release = next(b for b in app.commands if b.cget("text") == "E-Rechnung speichern…")
        release.invoke()
        root.update()

        assert warnings[0][0] == "Lokale Prüfung" and key in warnings[0][1]
        assert app.fields.selection() == (target,)
        assert app.fields.focus() == target and app.fields.bbox(target)
        assert app.fields.set(target, "state") == "prüfen"
        assert ttk.Style(root).lookup(app.fields.cget("style"), "background", ("selected",)) == "#8f3535"
        assert root.focus_get() == app.entry
        assert app.entry.instate(["invalid"])
        assert app.entry.selection_present()
        assert app.entry.index(tk.SEL_FIRST) == 0 and app.entry.index(tk.SEL_LAST) == len(changed)
        assert values[key].text == changed and values[key].status == Status.CONFIRMED

        app.value.set(corrected)
        app.confirm_field()
        root.update()
        assert doc.state == State.APPROVABLE
        assert app.fields.set(target, "state") == "bestätigt"
        assert "invalid" not in app.fields.item(target, "tags")
        assert app.entry.instate(["!invalid"])
    finally:
        root.destroy()


def test_confirm_selected_fields_applies_one_validated_value_to_each():
    doc = Document(Path("synthetic.pdf"))
    doc.draft = Draft({}, ({}, {}))
    doc.review = Review({}, (
        {"BT-152": FieldReview(Status.MISSING)},
        {"BT-152": FieldReview(Status.MISSING)},
    ), ())

    class Selection:
        selected = ("0:BT-152", "1:BT-152")

        def selection(self):
            return self.selected

        def selection_set(self, selected):
            self.selected = tuple(selected)

    fields = Selection()
    app = SimpleNamespace(
        fields=fields,
        value=SimpleNamespace(get=lambda: "19"),
        _document=lambda: doc,
        _field=Desktop._field,
        _draft_changed=lambda _doc: None,
        _learn_confirmed_edits=lambda _doc, _updated: None,
    )
    Desktop.confirm_field(app)
    assert [line["BT-152"] for line in doc.draft.lines] == [
        Value("19", Origin("manual"), Status.CONFIRMED),
        Value("19", Origin("manual"), Status.CONFIRMED),
    ]

    fields.selected = ("0:BT-152", "-1:BT-3")
    with pytest.raises(InvoiceError, match="gleichartige Feldtypen"):
        Desktop.confirm_field(app)
    assert "BT-3" not in doc.draft.header


def test_remove_selected_positions_deduplicates_fields_and_rejects_header_fields(monkeypatch):
    original_lines = (
        {"BT-129": Value("1", Origin("manual"), Status.CONFIRMED)},
        {"BT-129": Value("2", Origin("manual"), Status.CONFIRMED)},
        {"BT-129": Value("3", Origin("manual"), Status.CONFIRMED)},
    )
    review_lines = (
        {"BT-129": FieldReview(Status.MISSING)},
        {"BT-129": FieldReview(Status.SUGGESTED, (
            Candidate("2", Origin("label", 1, (0.1, 0.1, 0.2, 0.2)), 2, "label"),
        ))},
        {"BT-129": FieldReview(Status.AMBIGUOUS)},
    )
    doc = Document(Path("synthetic.pdf"))
    doc.draft = Draft({}, original_lines)
    doc.review = Review({}, review_lines, ())

    class Selection:
        selected = ("-1:BT-1",)

        def selection(self):
            return self.selected

    fields = Selection()
    app = SimpleNamespace(
        fields=fields,
        _document=lambda: doc,
        _draft_changed=lambda _doc: None,
        root=None,
    )
    confirmations = []
    monkeypatch.setattr(
        "e_rechnung.desktop.messagebox.askyesno",
        lambda _title, text, **_kwargs: confirmations.append(text) or True,
    )
    with pytest.raises(InvoiceError, match="Nur Positionsfelder"):
        Desktop.remove_line(app)
    assert not confirmations

    fields.selected = ("0:BT-129", "0:BT-131", "2:BT-152")
    Desktop.remove_line(app)
    assert confirmations == ["Positionen 1, 3 entfernen?"]
    assert doc.draft.lines == (original_lines[1],)
    assert doc.review.lines == (review_lines[1],)


@pytest.mark.ui
def test_native_desktop_loads_a_synthetic_pdf(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        icons = []
        bitmaps = []
        iconphoto, iconbitmap = root.iconphoto, root.iconbitmap

        def capture_icon(*args, **kwargs):
            icons.append((args, kwargs))
            return iconphoto(*args, **kwargs)

        def capture_bitmap(*args, **kwargs):
            bitmaps.append((args, kwargs))
            return iconbitmap(*args, **kwargs)

        monkeypatch.setattr(root, "iconphoto", capture_icon)
        monkeypatch.setattr(root, "iconbitmap", capture_bitmap)
        app = Desktop(root, tmp_path, tmp_path)
        assert icons == [((True, app._window_icon), {})]
        assert app._header_icon.width() > 0
        if sys.platform == "win32":
            assert len(bitmaps) == 2 and bitmaps[1][1]["default"].endswith("app-icon.ico")
        assert "textbasierte PDFs" in app.info.get()
        assert any(
            button.cget("text") == "KI-Zuordnung vorschlagen"
            for button in app.commands
        )
        assert not app.guide_details.winfo_manager()
        app.guide_toggle.invoke()
        assert app.guide_details.winfo_manager() == "pack"
        assert "Bestätigte manuelle PDF-Zuordnungen" in app.guide_details.cget("text")
        app.guide_toggle.invoke()
        assert not app.guide_details.winfo_manager()
        menu_button = next(button for button in app.commands
                           if button.cget("text") == "Zuordnungen & Regeln")
        assert not any(button.cget("text") == "CII-XML freigeben…" for button in app.commands)
        menu = root.nametowidget(menu_button.cget("menu"))
        assert "Zuordnung für diesen Beleg importieren" in menu.entrycget(0, "label")
        assert "Regeln oder ZIP importieren" in menu.entrycget(2, "label")
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        assert app.batch.item("0")["values"][1] == State.REVIEW
        assert app.batch_count.get() == "1 / 50 PDFs"
        assert app.preview.image is not None
        canvas_items = app.preview.canvas.find_all()
        relief = app.preview.canvas.find_withtag("background_relief")
        assert relief and canvas_items[0] == relief[0]
        assert any(app.preview.canvas.type(item) == "image" for item in canvas_items[1:])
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
        assert app.fields.heading("mapping")["text"] == "Zuordnung"
        field_items = app.fields.get_children()
        app.fields.selection_set(field_items[0])
        assert app.fields.bind("<Control-a>")
        app._select_all_fields()
        root.update()
        assert set(app.fields.selection()) == set(field_items)
        app.fields.selection_set("-1:BT-1")
        root.update()
        assert app.value.get() == "SYN-001"
        assert app.fields.bind("<KeyPress>")
        assert app._type_into_field(SimpleNamespace(char="x")) == "break"
        assert app.value.get() == "x"
        app.fields.selection_set("-1:BT-1")
        root.update()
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
def test_field_columns_sort_and_keep_selection_and_refresh(sample, tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        fields = app.fields
        fields.selection_set(("-1:BT-1", "-1:BT-2"))
        root.update()
        for item, value in (("-1:BT-1", "10"), ("-1:BT-2", "-2.50"),
                            ("-1:BT-3", "2,5")):
            fields.set(item, "text", value)

        def click_heading(column):
            root.tk.call(fields.heading(column, "command"))

        click_heading("text")
        order = fields.get_children()
        assert order.index("-1:BT-2") < order.index("-1:BT-3") < order.index("-1:BT-1")
        assert not fields.set(order[-1], "text")
        assert fields.heading("text", "text").endswith("▲")
        assert set(fields.selection()) == {"-1:BT-1", "-1:BT-2"}
        click_heading("text")
        order = fields.get_children()
        assert order.index("-1:BT-1") < order.index("-1:BT-3") < order.index("-1:BT-2")
        assert not fields.set(order[-1], "text")
        assert fields.heading("text", "text").endswith("▼")

        click_heading("field")
        assert fields.heading("field", "text").endswith("▲")
        assert fields.heading("text", "text") == "Wert / Vorschlag"
        app._show_document("-1:BT-1")
        assert fields.heading("field", "text").endswith("▲")
        assert fields.selection() == ("-1:BT-1",)
        assert fields.index("-1:BT-2") < fields.index("-1:BT-10")
        assert not app.documents[0].draft.header
    finally:
        root.destroy()


@pytest.mark.ui
def test_button_rows_reflow_and_fill_available_width(tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        root.geometry("1000x700")
        root.attributes("-alpha", 0.0)
        root.deiconify()
        root.update()
        app.preview.master.sashpos(0, 500)
        root.update()
        toolbar = next(button.master for button in app.commands
                       if button.cget("text") == "KI-Zuordnung vorschlagen")
        actions = next(button.master for button in app.commands
                       if button.cget("text") == "Weitere Aktionen")
        groups = [
            [widget for widget in frame.winfo_children()
             if isinstance(widget, (ttk.Button, ttk.Menubutton))]
            for frame in (toolbar, actions)
        ]
        for child in toolbar.master.winfo_children():
            if child not in (toolbar, actions.master) and child.winfo_manager() == "pack":
                child.pack_forget()
        root.update()
        assert [button.cget("text") for button in groups[1]] == [
            "Auswahl bestätigen", "Wert auslassen", "Position hinzufügen",
            "Feld im PDF zuordnen", "Weitere Aktionen",
        ]
        more = groups[1][-1]
        menu = root.nametowidget(more.cget("menu"))
        assert [menu.entrycget(index, "label") for index in range(menu.index("end") + 1)] == [
            "Alles bestätigen…", "Position entfernen…", "Regel für Auswahl…", "Steuerkategorien…",
        ]
        assert more in app.commands
        assert all(len({button.grid_info()["row"] for button in group}) > 1 for group in groups), (
            root.winfo_width(), toolbar.winfo_width(), actions.winfo_width(),
            [[button.grid_info()["row"] for button in group] for group in groups],
        )
        for group in groups:
            assert all(button.winfo_ismapped() and button.winfo_width() >= button.winfo_reqwidth()
                       for button in group)
            assert all(button.winfo_rootx() + button.winfo_width() <= app.preview.winfo_rootx()
                       for button in group)

        # Give the real button frames a wide layout area independent of screen resolution.
        for frame, group, padding in zip((toolbar, actions), groups, (20, 0)):
            width = sum(button.winfo_reqwidth() + 6 for button in group) + padding + 30
            frame.pack_forget()
            frame.place(x=0, y=0, width=width, height=120)
        root.update()
        wide_rows = [len({button.grid_info()["row"] for button in group}) for group in groups]
        assert wide_rows == [1, 1]
        assert max(groups[0], key=lambda button: button.grid_info()["column"]).cget("text") == (
            "Zuordnungen & Regeln"
        )
        for group in groups:
            assert all(button.winfo_ismapped() and button.winfo_width() >= button.winfo_reqwidth()
                       for button in group)
            rightmost = max(group, key=lambda button: button.winfo_x() + button.winfo_width())
            assert rightmost.winfo_x() + rightmost.winfo_width() >= rightmost.master.winfo_width() - 15
    finally:
        root.destroy()


@pytest.mark.ui
def test_preview_uses_full_right_side_and_legend_does_not_consume_height(sample, tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        root.geometry("1000x700")
        root.deiconify()
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        root.update()
        assert app.preview.winfo_rootx() > app.batch.winfo_rootx()
        assert app.preview.winfo_rooty() == root.winfo_rooty()
        assert (app.preview.winfo_rooty() + app.preview.winfo_height()
                == root.winfo_rooty() + root.winfo_height())
        assert (app.preview.winfo_rooty() + app.preview.winfo_height()
                >= app.fields.winfo_rooty() + app.fields.winfo_height())
        assert app.preview.canvas.winfo_height() > app.preview.winfo_height() - 70
        assert app.preview.legend.winfo_manager() == "place"
        app.preview.legend_button.invoke()
        assert not app.preview.legend.winfo_manager()
        app.preview.legend_button.invoke()
        assert app.preview.legend.winfo_manager() == "place"
        assert not app.info_detail_label.winfo_manager()
        app.info_toggle.invoke()
        assert app.info_detail_label.winfo_manager() == "pack"
        app.info_toggle.invoke()
        assert not app.info_detail_label.winfo_manager()
        for button in app.commands:
            assert button.winfo_rootx() + button.winfo_width() <= root.winfo_rootx() + root.winfo_width()
            assert button.winfo_rooty() + button.winfo_height() <= root.winfo_rooty() + root.winfo_height()
            assert button.winfo_rootx() + button.winfo_width() <= app.preview.winfo_rootx()
    finally:
        root.destroy()


@pytest.mark.ui
def test_zoom_scrolling_preserves_mapping_coordinates(sample, tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        root.geometry("1000x700")
        root.deiconify()
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        preview = app.preview
        preview.legend_button.invoke()
        initial_width = preview.extent[2]
        for _ in range(6):
            preview._change_zoom(1)
        root.update()
        assert preview.zoom == pytest.approx(4.0)
        assert preview.extent[2] > initial_width * 3.9
        assert preview.image.width > 900
        preview.canvas.xview_moveto(.25)
        preview.canvas.yview_moveto(.25)
        root.update()
        assert preview.canvas.xview()[0] > 0
        assert preview.canvas.yview()[0] > 0

        x, y = 40, 40
        left, top, width, height = preview.extent
        expected = (
            (preview.canvas.canvasx(x) - left) / width,
            (preview.canvas.canvasy(y) - top) / height,
        )
        assert preview.point(x, y) == pytest.approx(expected)
        mapped = []
        preview.mapped = lambda page, box: mapped.append((page, box))
        end = preview.point(x + 50, y + 50)
        preview._press(SimpleNamespace(x=x, y=y))
        preview._release(SimpleNamespace(x=x + 50, y=y + 50))
        assert mapped[0][0] == 1
        assert mapped[0][1] == pytest.approx((*expected, *end))

        preview._fit()
        assert preview.zoom == pytest.approx(1.0)
        assert preview.canvas.xview()[0] == 0
        assert preview.canvas.yview()[0] == 0
    finally:
        root.destroy()


@pytest.mark.ui
def test_selected_fields_confirm_only_unambiguous_values(sample, tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        root.geometry("1400x900")
        root.deiconify()
        root.update()
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        doc = app.documents[0]
        app.fields.selection_set(("-1:BT-1", "-1:BT-2"))
        root.update()
        assert str(app.entry.cget("state")) == "disabled"
        app.confirm_field()
        assert doc.draft.header["BT-1"].text == "SYN-001"
        assert doc.draft.header["BT-2"].text == "2026-11-05"
        assert doc.draft.header["BT-1"].source.kind == "label"
        assert "BT-5" not in doc.draft.header

        app.fields.selection_set(("-1:BT-5", "-1:BT-10"))
        app.confirm_field()
        assert doc.draft.header["BT-5"].text == "EUR"
        assert "BT-10" in doc.ignored and "BT-10" not in doc.draft.header
        assert app.fields.item("-1:BT-10", "values")[1] == "ausgelassen"
        app.fields.selection_set("-1:BT-3")
        root.update()
        assert app.value.get() == "380"
        app.confirm_field()
        assert doc.draft.header["BT-3"].text == "380"
        app.fields.selection_set("-1:BT-20")
        root.update()
        app.confirm_field()
        assert "BT-20" in doc.ignored

        app.fields.selection_set(("-1:BT-9", "-1:BT-35"))
        with pytest.raises(InvoiceError, match="eindeutige"):
            app.confirm_field()
        assert "BT-9" not in doc.draft.header
        app.clear_field()
        assert "BT-9" not in doc.draft.header and "BT-35" not in doc.draft.header
        assert {"BT-9", "BT-35"} <= doc.ignored
        assert set(app.fields.selection()) == {"-1:BT-9", "-1:BT-35"}
        app.fields.selection_set(("0:BT-152", "1:BT-152"))
        root.update()
        assert str(app.entry.cget("state")) != "disabled"
        app.value.set("19")
        app.entry.focus_force()
        root.update()
        assert root.focus_get() == app.entry
        app.entry.event_generate("<Return>")
        assert all(line["BT-152"].text == "19" for line in doc.draft.lines)
        app.clear_field()
        assert all("BT-152" not in line for line in doc.draft.lines)
    finally:
        root.destroy()


@pytest.mark.ui
def test_selected_empty_optional_field_can_be_learned_as_omitted(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        doc = app.documents[0]
        doc.draft.header["BT-27"] = Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)
        app.fields.selection_set("-1:BT-10")
        root.update()
        app.confirm_field()
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_kw: True)
        app.remember_field()
        [(_, rule)] = app.store.list()
        assert rule["omitted"] == ["BT-10"]
        later = Document(sample, rows=doc.rows)
        later.apply_review(proposals(doc.rows, [rule]))
        later.apply_omission_rules([rule])
        assert later.ignored == later.learned_ignored == {"BT-10"}
    finally:
        root.destroy()


@pytest.mark.ui
def test_confirm_all_button_lists_field_names_and_respects_cancel(sample, tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        doc = app.documents[0]
        app.fields.selection_set("-1:BT-1")
        root.update()
        more = next(b for b in app.commands if b.cget("text") == "Weitere Aktionen")
        menu = root.nametowidget(more.cget("menu"))
        seen = []

        def respond(button_text):
            window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
            frames = [w for w in window.winfo_children() if isinstance(w, ttk.Frame)]
            table = next(w for frame in frames for w in frame.winfo_children()
                         if isinstance(w, ttk.Treeview))
            seen.append([table.item(item, "values") for item in table.get_children()])
            button = next(w for frame in frames for w in frame.winfo_children()
                          if isinstance(w, ttk.Button) and w.cget("text") == button_text)
            button.invoke()

        root.after(100, lambda: respond("Abbrechen"))
        menu.invoke("Alles bestätigen…")
        assert not doc.draft.header
        assert any(row[0] == f"BT-1 {HEADER['BT-1'].label}" and row[1] == "SYN-001"
                   for row in seen[-1])

        root.after(100, lambda: respond("Vorschläge bestätigen"))
        menu.invoke("Alles bestätigen…")
        assert doc.draft.header["BT-1"].text == "SYN-001"
        assert doc.draft.header["BT-3"].text == "380"
        assert doc.draft.lines[0]["BT-153"].text == "Montage"
        assert "BT-35" not in doc.draft.header
        assert seen[0] == seen[1]
    finally:
        root.destroy()


@pytest.mark.ui
def test_generated_position_numbers_warn_even_after_confirmation(sample, tmp_path):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        doc = app.documents[0]
        for line in doc.review.lines:
            line.pop("BT-126", None)
        app._show_document("0")
        root.update()
        assert "nicht im PDF" in app.info_summary.get()
        assert "nicht im PDF" in app.fields.item("0:BT-126", "values")[3]
        app.fields.selection_set("0:BT-126")
        root.update()
        app.confirm_field()
        assert doc.draft.lines[0]["BT-126"].source.kind == "generated"
        assert "nicht im PDF" in app.info_summary.get()
    finally:
        root.destroy()


@pytest.mark.ui
def test_mapping_exchange_ui_preserves_untrusted_imports(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        mapping = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
        app.documents[0].imported = mapping
        app.store.remember(mapping)
        target = tmp_path / "synthetic-mapping.json"
        monkeypatch.setattr("e_rechnung.desktop.filedialog.asksaveasfilename", lambda **_k: str(target))
        app.export_mapping()
        assert parse_mapping(target.read_bytes()) == mapping
        with pytest.raises(InvoiceError, match="bereits vorhanden"):
            app.export_mapping()

        target = tmp_path / "synthetic-bundle.zip"
        app.export_rules()
        assert target.exists()
        app.store = RuleStore(tmp_path / "imported.sqlite")
        monkeypatch.setattr("e_rechnung.desktop.filedialog.askopenfilename", lambda **_k: str(target))
        monkeypatch.setattr("e_rechnung.desktop.messagebox.showinfo", lambda *_a, **_k: None)
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_k: True)
        app.import_rules()
        assert not app.store.list() and len(app.store.pending()) == 1
        app.manage()
        root.update()
        window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        listing = next(w for w in window.winfo_children() if isinstance(w, ttk.Frame))
        canvas = next(w for w in listing.winfo_children() if isinstance(w, tk.Canvas))
        content = next(w for w in canvas.winfo_children() if isinstance(w, ttk.Frame))
        pending = next(w for w in content.winfo_children() if isinstance(w, ttk.LabelFrame))
        row = next(w for w in pending.winfo_children() if isinstance(w, ttk.Frame))
        next(w for w in row.winfo_children()
             if isinstance(w, ttk.Button) and w.cget("text") == "Im PDF prüfen…").invoke()
        assert app.documents[0].imported == mapping
        assert "BT-1" not in app.documents[0].draft.header
        assert not app.store.list()
    finally:
        root.destroy()


@pytest.mark.ui
def test_predefined_field_options_and_individual_confirmed_rule(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        doc = app.documents[0]
        app.fields.selection_set("-1:BT-3")
        root.update()
        assert "380" in app.entry["values"]
        app.fields.selection_set("-1:BT-5")
        root.update()
        assert "EUR" in app.entry["values"] and "JPY" not in app.entry["values"]

        doc.imported = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
        doc.draft.header["BT-27"] = Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)
        app.fields.selection_set("-1:BT-1")
        root.update()
        with pytest.raises(InvoiceError, match="Feld bestätigen"):
            app.remember_field()
        app.value.set("SYN-001")
        app.confirm_field()
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_kw: True)
        app.remember_field()
        [(_, mapping)] = app.store.list()
        assert set(mapping["fields"]) == {"BT-1"}
        assert not mapping["lines"]
        assert "SYN-001" not in str(mapping)

        app.fields.selection_set("-1:BT-2")
        root.update()
        app.value.set("2026-11-05")
        app.confirm_field()
        app.fields.selection_set(("-1:BT-1", "-1:BT-2"))
        root.update()
        more = next(button for button in app.commands
                    if button.cget("text") == "Weitere Aktionen")
        root.nametowidget(more.cget("menu")).invoke("Regel für Auswahl…")
        assert any(set(rule["fields"]) == {"BT-1", "BT-2"} for _, rule in app.store.list())

        doc.imported = None
        app.fields.selection_set("0:BT-153")
        for index, line in enumerate(doc.draft.lines):
            candidate = doc.review.lines[index]["BT-153"].candidates[0]
            line["BT-153"] = Value(candidate.text, candidate.source, Status.CONFIRMED)
            if index == 0:
                with pytest.raises(InvoiceError, match="Tabellenzuordnungen"):
                    app.remember_field()
        app.remember_field()
        tables = [rule for _, rule in app.store.list() if rule["lines"]]
        assert len(tables) == 1
        assert set(tables[0]["lines"][0]["columns"]) == {"BT-153"}
    finally:
        root.destroy()


@pytest.mark.ui
def test_pdf_field_drop_and_rectangle_learn_on_confirmation(sample, tmp_path, monkeypatch):
    gc.collect()
    root = TkinterDnD.Tk()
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
        confirmations = []
        monkeypatch.setattr(
            "e_rechnung.desktop.messagebox.askyesno",
            lambda title, _text, **_kw: confirmations.append(title) or True,
        )
        app.preview.draw()
        left, top, width, height = app.preview.extent
        x = left + (row.box[0] + row.box[2]) / 2 * width
        y = top + (row.box[1] + row.box[3]) / 2 * height
        app.fields.see("-1:BT-1")
        root.update_idletasks()
        _, row_y, _, row_height = app.fields.bbox("-1:BT-1")
        drop_x = round(x + app.preview.canvas.winfo_rootx() - app.fields.winfo_rootx())
        drop_y = round(y + app.preview.canvas.winfo_rooty() - app.fields.winfo_rooty())
        app.fields.event_generate("<ButtonPress-1>", x=40, y=row_y + row_height // 2)
        app.fields.event_generate("<B1-Motion>", x=drop_x, y=drop_y)
        assert app.drag_ghost is not None
        assert "BT-1" in app.drag_ghost.cget("text")
        app.fields.event_generate("<ButtonRelease-1>", x=drop_x, y=drop_y)
        assert app.drag_ghost is None
        root.update()
        assert doc.imported["fields"]["BT-1"]["page"] == 1
        assert set(doc.manual_mappings["BT-1"]["fields"]) == {"BT-1"}
        assert doc.review.header["BT-1"].state == Status.SUGGESTED
        assert "BT-1" not in doc.draft.header
        assert app.fields.item("-1:BT-1", "values")[2] == "SYN-001"
        assert app.value.get() == "SYN-001"
        assert doc.draft.header["BT-27"].text == "Musterwerk GmbH"
        assert any(field == "-1:BT-1" and state == "mapped"
                   for field, _, state in app.preview.overlays)
        assert app.store.list() == []
        app.confirm_field()
        assert not confirmations
        assert len(app.store.list()) == 1
        assert "BT-1" in app.busy_status.get()
        app.remember()
        assert len(confirmations) == 1
        assert len(app.store.list()) == 1
        assert sample.read_bytes() == original
        assert app.preview.point(-1, -1) is None
        with pytest.raises(InvoiceError, match="innerhalb"):
            app.preview.drop(-1, -1)

        # A value-only rectangle uses the neighboring label but still needs confirmation.
        app.fields.selection_set("-1:BT-2")
        root.update()
        date_row = next(row for row in doc.rows if "Invoice Date:" in row.text)
        box = date_row.words[-1].box
        left, top, width, height = app.preview.extent
        app.preview._press(SimpleNamespace(x=left + box[0] * width, y=top + box[1] * height))
        app.preview._release(SimpleNamespace(x=left + box[2] * width, y=top + box[3] * height))
        assert "BT-2" in doc.imported["fields"]
        assert len(confirmations) == 1
        assert set(doc.manual_mappings["BT-2"]["fields"]) == {"BT-2"}
        assert "BT-2" not in doc.draft.header
        assert app.fields.item("-1:BT-2", "values")[2] == "2026-11-05"
        assert doc.draft.header["BT-1"].text == "SYN-001"
        root.update()
        app.confirm_field()
        assert len(confirmations) == 1
        assert len(app.store.list()) == 2
    finally:
        root.destroy()


@pytest.mark.ui
def test_select_field_then_click_pdf_to_map(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        root.geometry("1000x700")
        root.deiconify()
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        doc = app.documents[0]
        doc.draft.header["BT-27"] = Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED)
        app.fields.selection_set("-1:BT-1")
        root.update()
        app.preview.legend_button.invoke()
        app.start_region_selection()
        assert app.preview.pick_field == "-1:BT-1"
        assert app.preview.pick_hint.winfo_manager() == "place"
        row = next(row for row in doc.rows if "Invoice Number:" in row.text)
        left, top, width, height = app.preview.extent
        x = left + (row.box[0] + row.box[2]) / 2 * width - app.preview.canvas.canvasx(0)
        y = top + (row.box[1] + row.box[3]) / 2 * height - app.preview.canvas.canvasy(0)
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_kw: False)
        app.preview._press(SimpleNamespace(x=x, y=y))
        app.preview._release(SimpleNamespace(x=x, y=y))
        assert doc.imported and "BT-1" in doc.imported["fields"]
        assert not app.preview.pick_field
        assert not app.preview.pick_hint.winfo_manager()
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
    root = TkinterDnD.Tk()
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
        assert app.preview.canvas.find_all() == app.preview.canvas.find_withtag("background_relief")
    finally:
        root.destroy()


@pytest.mark.ui
def test_drop_loads_multiple_pdfs_and_rejects_invalid_batches(sample, tmp_path, monkeypatch):
    gc.collect()
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        assert app.batch.dnd_bind("<<Drop>>")
        first = tmp_path / "first invoice.pdf"
        second = tmp_path / "second invoice.PDF"
        shutil.copyfile(sample, first)
        shutil.copyfile(sample, second)
        warnings = []
        monkeypatch.setattr(
            "e_rechnung.desktop.messagebox.showwarning",
            lambda _title, message, **_kwargs: warnings.append(message),
        )

        def drop(paths):
            data = root.tk.call("format", "%s", root.tk.call("list", *map(str, paths)))
            return app._drop_pdfs(SimpleNamespace(data=data))

        assert drop([first, second]) == "copy"
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        assert [doc.path for doc in app.documents] == [first, second]
        assert all(doc.state == State.REVIEW for doc in app.documents)

        assert drop([first, tmp_path / "not-a-pdf.txt"]) == "refuse_drop"
        assert drop([first, first]) == "refuse_drop"
        assert drop([tmp_path / f"{index}.pdf" for index in range(51)]) == "refuse_drop"
        assert len(warnings) == 3
        assert [doc.path for doc in app.documents] == [first, second]
        assert drop([first]) == "copy"
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        assert [doc.path for doc in app.documents] == [first]
        assert app.documents[0].state == State.REVIEW
    finally:
        root.destroy()


@pytest.mark.ui
def test_remove_pdf_from_batch_keeps_other_reviews_and_source_files(sample, tmp_path, monkeypatch):
    broken = tmp_path / "synthetic-invalid.pdf"
    broken.write_bytes(b"synthetic invalid input")
    remaining = tmp_path / "synthetic-remaining.pdf"
    shutil.copyfile(sample, remaining)
    paths = (sample, broken, remaining)
    originals = {path: path.read_bytes() for path in paths}
    decisions = iter((False, True, True, True))
    monkeypatch.setattr(
        "e_rechnung.desktop.messagebox.askyesno", lambda *_args, **_kwargs: next(decisions),
    )
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        assert app.remove_pdf_button.instate(["disabled"])
        app.load_paths(paths)
        assert app.remove_pdf_button.instate(["disabled"])
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None

        app.batch.selection_set("2")
        root.update()
        app.fields.selection_set("-1:BT-1")
        root.update()
        app.confirm_field()
        last_doc = app.documents[2]
        last_values = app.batch.item("2", "values")
        app.batch.selection_set("1")
        root.update()
        app.remove_pdf_button.invoke()
        assert tuple(doc.path for doc in app.documents) == paths
        app.remove_pdf_button.invoke()
        root.update()

        assert [doc.path for doc in app.documents] == [sample, remaining]
        assert app.batch.get_children() == ("0", "1")
        assert app.batch.selection() == ("1",)
        assert app.batch.item("1", "values") == last_values
        assert app._document() is last_doc
        assert app.preview.source == last_doc.source
        assert "confirmed" in app.fields.item("-1:BT-1", "tags")
        assert app.batch_count.get() == "2 / 50 PDFs"

        app.remove_pdf_button.invoke()
        root.update()
        assert app.batch.selection() == ("0",)
        app.remove_pdf_button.invoke()
        root.update()
        assert not app.documents and not app.batch.get_children()
        assert app.batch_count.get() == "0 / 50 PDFs"
        assert app.remove_pdf_button.instate(["disabled"])
        assert app.preview.image is None and not app.fields.get_children()
        assert all(path.read_bytes() == originals[path] for path in paths)
    finally:
        root.destroy()


@pytest.mark.ui
def test_mapping_a_field_keeps_matching_tax_default(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        doc = app.documents[0]
        doc.rows = tuple(replace(row, words=tuple(
            word for word in row.words if word.text != "19"
        )) for row in doc.rows)
        draft = Draft({
            "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
        }, ({"BT-152": Value("19", Origin("manual"), Status.CONFIRMED)},))
        rule = learn_defaults(doc.rows, draft, [(0, "BT-152")])
        app.store.remember(rule)
        doc.apply_review(proposals(doc.rows, [rule]))
        app.fields.selection_set("-1:BT-1")
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_kw: True)
        row = next(row for row in doc.rows if "Invoice Number:" in row.text)
        app._map_region(1, row.box)
        assert all(
            line["BT-152"].candidates[0].source.kind == "default"
            for line in doc.review.lines
        )
    finally:
        root.destroy()


@pytest.mark.ui
def test_stored_tax_default_applies_to_ai_and_manually_added_lines(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        doc = app.documents[0]
        rule = learn_defaults(doc.rows, Draft({
            "BT-27": Value("Musterwerk GmbH", Origin("manual"), Status.CONFIRMED),
        }, ({"BT-152": Value("19", Origin("manual"), Status.CONFIRMED)},)), [(0, "BT-152")])
        app.store.remember(rule)
        doc.rows = tuple(row for row in doc.rows if "Beschreibung" not in row.text)
        doc.apply_review(proposals(doc.rows, [rule]))
        assert not doc.review.lines
        monkeypatch.setattr(
            "e_rechnung.desktop.suggest_visual_batch",
            lambda *_args, **_kwargs: (VisualSuggestion(
                None, (), {}, ({"BT-153": "Montage"}, {"BT-153": "Beratung"}),
            ),),
        )
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_k: True)
        app.ai_mapping()
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        assert len(doc.draft.lines) == 2
        for index in range(2):
            field = app._field(doc, index, "BT-152")
            assert field.state == Status.SUGGESTED
            assert field.candidates[0].text == "19"
            assert field.candidates[0].source.kind == "default"
            assert "BT-152" not in doc.draft.lines[index]
        app.add_line()
        assert app._field(doc, 2, "BT-152").candidates[0].text == "19"
    finally:
        root.destroy()


@pytest.mark.ui
def test_copilot_mapping_flow_and_secondary_menu(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        doc = app.documents[0]
        confirmed = Value("SYN-001", Origin("manual"), Status.CONFIRMED)
        mapping = parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())
        doc.manual_mappings["BT-1"] = mapping
        calls = []

        release = Event()

        def fake_suggestion(documents, cancel, progress):
            progress("Copilot erstellt das Mapping…")
            calls.append([(item.source, item.layout_hints) for item in documents])
            assert release.wait(10)
            return (VisualSuggestion(mapping, (), {"BT-44": "Beispielkunde GmbH"}, ()),)

        monkeypatch.setattr("e_rechnung.desktop.suggest_visual_batch", fake_suggestion)
        monkeypatch.setattr("e_rechnung.desktop.messagebox.askyesno", lambda *_a, **_k: True)
        monkeypatch.setattr("e_rechnung.desktop.messagebox.showwarning", lambda *_a, **_k: pytest.fail("warning"))
        button = next(b for b in app.commands if b.cget("text") == "KI-Zuordnung vorschlagen")
        button.invoke()
        deadline = time.monotonic() + 10
        while app.ai_progress_text.get() != "Copilot erstellt das Mapping…" and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.ai_progress_frame.winfo_ismapped() or app.ai_progress_frame.winfo_manager() == "pack"
        assert app.ai_progress_text.get() == "Copilot erstellt das Mapping…"
        assert app.cancel_button.cget("text") == "KI-Aufruf abbrechen"
        release.set()
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert calls == [[(doc.source, (mapping,))]]
        assert doc.imported == mapping
        assert app.preview_mappings == [mapping]
        assert any(field == "-1:BT-1" and state == "mapped"
                   for field, _, state in app.preview.overlays)
        assert not doc.draft.header
        assert "BT-27" not in doc.draft.header
        assert doc.review.header["BT-44"].state == Status.SUGGESTED
        assert doc.review.header["BT-44"].candidates[0].source.kind == "ai"
        assert app.fields.item("-1:BT-44", "values")[3] == "KI (prüfen)"
        assert app.store.list() == []
        assert not app.ai_progress_frame.winfo_manager()
        assert app.cancel_button.cget("text") == "Abbrechen"
        assert not [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]

        doc.draft.header["BT-1"] = confirmed
        assert doc.draft.lines
        doc.draft.lines[0]["BT-153"] = Value("Montage", Origin("manual"), Status.CONFIRMED)
        old_lines = doc.review.lines
        button.invoke()
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert doc.draft.header["BT-1"] == confirmed
        assert doc.draft.lines[0]["BT-153"].text == "Montage"
        assert doc.review.lines == old_lines

        warnings = []
        monkeypatch.setattr(
            "e_rechnung.desktop.messagebox.showwarning",
            lambda _title, message, **_kwargs: warnings.append(message),
        )

        def fake_failure(_documents, _cancel, progress):
            progress("Copilot erstellt das Mapping…")
            raise InvoiceError("KI-Anfrage fehlgeschlagen.")

        monkeypatch.setattr("e_rechnung.desktop.suggest_visual_batch", fake_failure)
        button.invoke()
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert warnings == ["KI-Anfrage fehlgeschlagen."]
        assert not app.ai_progress_frame.winfo_manager()
        assert doc.imported == mapping
    finally:
        if "release" in locals():
            release.set()
        root.destroy()


@pytest.mark.ui
def test_release_dialog_keeps_50_documents_and_actions_reachable(tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        warnings = []
        monkeypatch.setattr("e_rechnung.desktop.messagebox.showwarning",
                            lambda _title, message, **_kwargs: warnings.append(message))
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
                release.invoke()
                assert window.winfo_exists() and len(warnings) == 1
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
def test_export_failure_is_reported_instead_of_silently_disappearing(sample, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        app = Desktop(root, tmp_path, tmp_path)
        app.load_paths((sample,))
        deadline = time.monotonic() + 10
        while app.worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(.025)
        assert app.worker is None
        warnings = []
        monkeypatch.setattr("e_rechnung.desktop.messagebox.showwarning",
                            lambda title, message, **_kwargs: warnings.append((title, message)))

        def fail(*_args, **_kwargs):
            raise InvoiceError("Inhaltstreue fehlgeschlagen: Text unterscheidet sich auf Seite 1.")

        monkeypatch.setattr("e_rechnung.desktop.export", fail)
        app._export_all([(0, app.documents[0])], tmp_path, None, False)
        while not app.jobs.empty():
            app.jobs.get_nowait()()
        assert app.documents[0].state == State.FAILED
        assert "Inhaltstreue" in app.documents[0].message
        assert warnings and "1 fehlgeschlagen" in warnings[0][1] and "Textabweichung" in warnings[0][1]
    finally:
        root.destroy()


@pytest.mark.ui
@pytest.mark.norm
def test_native_desktop_exports_an_approved_one_file_batch(sample, draft, tmp_path, monkeypatch):
    root = TkinterDnD.Tk()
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
        monkeypatch.setattr("e_rechnung.desktop.messagebox.showinfo", lambda *_args, **_kwargs: None)
        app.start_export(False)
        finish()
        assert doc.state == State.EXPORTED, doc.message
        assert doc.pdfa == "bestanden" and (tmp_path / "synthetic.zugferd.pdf").is_file()
    finally:
        root.destroy()
