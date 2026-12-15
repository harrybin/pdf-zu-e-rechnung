"""Tk desktop for local per-invoice confirmation and approved batch export."""

import json
import logging
import os
import tkinter as tk
import webbrowser
from collections.abc import Callable
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

from .ai import (
    COPILOT_PROVIDER,
    AISuggestion,
    CopilotDeviceCode,
    SYSTEM_PROMPT,
    copilot_device_login,
    list_models,
    mapping_diff,
    rule_context,
    suggest_mapping,
)
from .batch import Canceled, Document, State, check_canceled, chosen, inspect_batch, queue_documents
from .cii import XmlValidator, manifest
from .extract import Box, FieldReview, learn, map_region, matches, proposals
from .invoice import HEADER, LINE, Draft, InvoiceError, Status, canonical
from .mappings import Mapping, RuleStore, import_mapping
from .pdf import PdfTools, app_directory, export, local_directory, preview_pair, recover_work
from .preview import PdfPreview

logger = logging.getLogger(__name__)
EMPTY = FieldReview(Status.MISSING)
EMPTY_GUIDANCE = (
    "Wählen Sie bis zu 50 textbasierte PDFs. Prüfen Sie Vorschläge und Fundstellen, "
    "bevor Sie den Export einzeln freigeben."
)


class Desktop:
    """Keep Tk on its owning thread; exchange only permission and progress with workers."""

    def __init__(self, root: tk.Tk, app_data: Path, runtime: Path):
        self.root = root
        self.runtime = runtime
        self.work = app_data / "work"
        self.work.mkdir(mode=0o700, exist_ok=True)
        if self.work.is_symlink() or self.work.resolve() != self.work:
            raise InvoiceError("Der PDF-Arbeitsordner darf nicht umgeleitet sein.")
        recovered = recover_work(self.work)
        self.store = RuleStore(app_data / "mappings.sqlite")
        self.validator = XmlValidator(runtime)
        self.documents: list[Document] = []
        self.jobs: Queue[Callable[[], None]] = Queue()
        self.cancel = Event()
        self.worker: Thread | None = None
        self.active_index = 0
        self.ai_keys: dict[str, str] = {}
        self.ai_models: dict[str, list[str]] = {}
        self.ai_signed_in = False
        self.busy_status = tk.StringVar(value="Keine PDFs gewählt.")
        self.info = tk.StringVar(value=EMPTY_GUIDANCE)
        self.editor_label = tk.StringVar()
        self.value = tk.StringVar()
        self.batch_count = tk.StringVar(value="0 / 50 PDFs")
        self.commands: list[ttk.Button] = []
        self.workflow_steps: list[tuple[ttk.Frame, ttk.Label, ttk.Label, ttk.Label]] = []
        self.drag_field = ""
        self.preview_mappings: list[Mapping] = []
        self._layout()
        if recovered:
            self.busy_status.set(f"{recovered} verwaiste(r) Arbeitsordner mit unbekannten Dateien "
                                 f"in {self.work} bitte manuell prüfen.")
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(70, self._drain)

    def _layout(self) -> None:
        self.root.title("PDF zu E-Rechnung – lokaler EN-16931-Pilot")
        self.root.geometry("1220x780")
        self.root.minsize(1000, 700)
        self._configure_theme()

        header = ttk.Frame(self.root, style="Hero.TFrame", padding=(18, 12))
        header.pack(fill=tk.X)
        identity = ttk.Frame(header, style="Hero.TFrame")
        identity.pack(side=tk.LEFT)
        ttk.Label(identity, text="PDF zu E-Rechnung", style="HeroTitle.TLabel").pack(anchor=tk.W)
        ttk.Label(
            identity, text="PDF prüfen. Werte bestätigen. Export bewusst freigeben.",
            style="HeroSubtitle.TLabel",
        ).pack(anchor=tk.W, pady=(2, 0))
        ttk.Label(
            header, text=f"LOKALER PILOT  ·  {manifest()['profile']}",
            style="HeroBadge.TLabel", padding=(10, 7),
        ).pack(side=tk.RIGHT, anchor=tk.CENTER)

        workflow = ttk.Frame(self.root, style="Surface.TFrame", padding=(10, 8))
        workflow.pack(fill=tk.X, padx=14, pady=(10, 8))
        for column in range(3):
            workflow.columnconfigure(column, weight=1, uniform="workflow")
        for column, (number, title, detail) in enumerate((
            ("1", "PDFs auswählen", "Bis zu 50 PDFs pro Stapel"),
            ("2", "Angaben prüfen", "Vorschläge bleiben unbestätigt"),
            ("3", "Export freigeben", "Jeden Beleg einzeln auswählen"),
        )):
            self._workflow_step(workflow, column, number, title, detail)

        bar = ttk.Frame(self.root, style="Surface.TFrame", padding=(10, 7))
        bar.pack(fill=tk.X, padx=14, pady=(0, 8))

        def add_action(label: str, action: Callable[[], None], style: str = "TButton") -> None:
            button = ttk.Button(
                bar, text=label, style=style,
                command=lambda fn=action: self._action(fn),
            )
            button.pack(side=tk.LEFT, padx=3)
            self.commands.append(button)

        add_action("PDFs wählen…", self.open_batch, "Primary.TButton")
        add_action("PDF-Text", self.show_text)
        add_action("Mapping importieren…", self.load_mapping)
        add_action("Zuordnung merken…", self.remember)
        add_action("Regeln verwalten", self.manage)
        add_action("Mappings per KI erstellen…", self.ai_mapping)
        ttk.Separator(bar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=7)
        add_action("CII-XML freigeben…", lambda: self.start_export(True), "Export.TButton")
        add_action("Hybrid-PDF freigeben…", lambda: self.start_export(False), "Primary.TButton")
        ttk.Button(bar, text="Abbrechen", command=self.cancel.set).pack(side=tk.RIGHT, padx=3)

        listing = ttk.Frame(self.root, style="Surface.TFrame", padding=(10, 8))
        listing.pack(fill=tk.X, padx=14, pady=(0, 8))
        listing_heading = ttk.Frame(listing, style="Surface.TFrame")
        listing_heading.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(listing_heading, text="Belegstapel", style="SectionTitle.TLabel").pack(
            side=tk.LEFT
        )
        ttk.Label(
            listing_heading, textvariable=self.batch_count, style="SectionMeta.TLabel",
        ).pack(side=tk.RIGHT)
        self.batch = self._tree(listing, (
            ("file", "PDF", 290), ("state", "Status", 125), ("xml", "CII", 110),
            ("pdfa", "PDF/A-3b", 100), ("fidelity", "Inhaltstreue", 120), ("msg", "Hinweis", 350),
        ), 3)
        self.batch.bind("<<TreeviewSelect>>", lambda _: self._show_document())
        ttk.Label(
            self.root, textvariable=self.info, style="Info.TLabel",
            wraplength=1170, padding=(12, 7),
        ).pack(fill=tk.X, padx=14, pady=(0, 8))

        fields = ttk.Frame(self.root, style="Surface.TFrame", padding=(10, 8))
        fields.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 8))
        fields_heading = ttk.Frame(fields, style="Surface.TFrame")
        fields_heading.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(fields_heading, text="Angaben & Positionen", style="SectionTitle.TLabel").pack(
            side=tk.LEFT
        )
        ttk.Label(
            fields_heading, text="Quelle und Prüfstatus je Feld beachten",
            style="SectionMeta.TLabel",
        ).pack(side=tk.RIGHT)
        split = ttk.Panedwindow(fields, orient=tk.HORIZONTAL)
        split.pack(fill=tk.BOTH, expand=True)
        fields_table = ttk.Frame(split, style="Surface.TFrame")
        split.add(fields_table, weight=3)
        self.fields = self._tree(fields_table, (
            ("field", "Feld / Position", 230), ("state", "Prüfstatus", 110),
            ("text", "Wert / Vorschlag", 180), ("source", "Herkunft / Seite", 140),
            ("mapping", "Mapping", 95),
        ), 6)
        self.fields.bind("<<TreeviewSelect>>", lambda _: self._show_field())
        self.fields.bind("<ButtonPress-1>", self._drag_start, add="+")
        self.fields.bind("<B1-Motion>", self._drag_motion, add="+")
        self.fields.bind("<ButtonRelease-1>", self._drag_release, add="+")
        self.preview = PdfPreview(
            split, self._action, self._map_region, self._select_overlay,
            lambda: self._show_preview(self._document()),
        )
        split.add(self.preview, weight=2)
        ttk.Label(
            fields, textvariable=self.editor_label, style="SectionMeta.TLabel",
            wraplength=1180, padding=(2, 6),
        ).pack(fill=tk.X)
        editor = ttk.Frame(fields, style="Surface.TFrame")
        editor.pack(fill=tk.X)
        self.entry = ttk.Combobox(editor, textvariable=self.value, width=48)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        for label, fn in (
            ("Wert bestätigen", self.confirm_field), ("Wert auslassen", self.clear_field),
            ("Eindeutige Vorschläge bestätigen…", self.confirm_unique),
            ("Position hinzufügen", self.add_line), ("Position entfernen…", self.remove_line),
        ):
            style = "Primary.TButton" if label == "Wert bestätigen" else "TButton"
            button = ttk.Button(
                editor, text=label, style=style,
                command=lambda action=fn: self._action(action),
            )
            button.pack(side=tk.LEFT, padx=2)
            self.commands.append(button)
        self._update_workflow()

    def _configure_theme(self) -> None:
        """Apply a high-contrast color system without changing native widget behavior."""
        colors = {
            "canvas": "#edf2fa",
            "surface": "#ffffff",
            "ink": "#17243b",
            "muted": "#53647d",
            "navy": "#172b4d",
            "blue": "#2459d3",
            "blue_hover": "#1947b3",
            "teal": "#087f74",
            "teal_hover": "#06665e",
            "line": "#d7e0ed",
            "info_bg": "#e8f1ff",
            "info_ink": "#244a82",
            "confirmed_bg": "#e4f5ef",
            "confirmed_ink": "#17644f",
            "suggested_bg": "#fff3d8",
            "suggested_ink": "#76500b",
            "ambiguous_bg": "#fde9e8",
            "ambiguous_ink": "#8f3535",
        }
        self.root.configure(background=colors["canvas"])
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 9), foreground=colors["ink"])
        style.configure("TFrame", background=colors["canvas"])
        style.configure(
            "Surface.TFrame", background=colors["surface"], relief="solid",
            borderwidth=1, bordercolor=colors["line"],
        )
        style.configure("Hero.TFrame", background=colors["navy"])
        style.configure(
            "HeroTitle.TLabel", background=colors["navy"], foreground="#ffffff",
            font=("Segoe UI", 18, "bold"),
        )
        style.configure(
            "HeroSubtitle.TLabel", background=colors["navy"], foreground="#d9e6ff",
            font=("Segoe UI", 9),
        )
        style.configure(
            "HeroBadge.TLabel", background="#d7f4ee", foreground="#155b53",
            font=("Segoe UI", 8, "bold"),
        )
        style.configure(
            "SectionTitle.TLabel", background=colors["surface"], foreground=colors["navy"],
            font=("Segoe UI", 11, "bold"),
        )
        style.configure(
            "SectionMeta.TLabel", background=colors["surface"], foreground=colors["muted"],
        )
        style.configure(
            "Info.TLabel", background=colors["info_bg"], foreground=colors["info_ink"],
        )
        style.configure(
            "Step.TFrame", background=colors["surface"], relief="solid",
            borderwidth=1, bordercolor=colors["line"],
        )
        style.configure(
            "StepCurrent.TFrame", background="#e8efff", relief="solid",
            borderwidth=1, bordercolor="#b6caff",
        )
        style.configure(
            "StepComplete.TFrame", background="#e4f5ef", relief="solid",
            borderwidth=1, bordercolor="#b9e2d4",
        )
        for name, background in (
            ("Step.TLabel", colors["surface"]),
            ("StepCurrent.TLabel", "#e8efff"),
            ("StepComplete.TLabel", "#e4f5ef"),
        ):
            style.configure(name, background=background, foreground=colors["ink"])
        style.configure(
            "StepNumber.TLabel", background=colors["surface"], foreground=colors["blue"],
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "StepCurrentNumber.TLabel", background="#e8efff", foreground=colors["blue"],
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "StepCompleteNumber.TLabel", background="#e4f5ef", foreground=colors["teal"],
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "TButton", background=colors["surface"], foreground=colors["navy"],
            padding=(8, 5), borderwidth=1,
        )
        style.map(
            "TButton",
            background=[("disabled", "#e6ebf2"), ("active", "#e6edfb")],
            foreground=[("disabled", "#8995a8")],
        )
        style.configure(
            "Primary.TButton", background=colors["blue"], foreground="#ffffff",
            font=("Segoe UI", 9, "bold"), padding=(11, 6), borderwidth=0,
        )
        style.map(
            "Primary.TButton",
            background=[("disabled", "#b8c5dd"), ("active", colors["blue_hover"])],
            foreground=[("disabled", "#f7f9fc")],
        )
        style.configure(
            "Export.TButton", background=colors["teal"], foreground="#ffffff",
            font=("Segoe UI", 9, "bold"), padding=(10, 6), borderwidth=0,
        )
        style.map(
            "Export.TButton",
            background=[("disabled", "#b9d1cc"), ("active", colors["teal_hover"])],
            foreground=[("disabled", "#f7f9fc")],
        )
        style.configure(
            "TEntry", fieldbackground=colors["surface"], foreground=colors["ink"],
            padding=5,
        )
        style.configure(
            "TCombobox", fieldbackground=colors["surface"], foreground=colors["ink"],
            padding=5,
        )
        style.configure(
            "Treeview", background=colors["surface"], fieldbackground=colors["surface"],
            foreground=colors["ink"], rowheight=23, borderwidth=0,
        )
        style.map(
            "Treeview",
            background=[("selected", colors["blue"])],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Treeview.Heading", background="#e8eef7", foreground=colors["navy"],
            font=("Segoe UI", 9, "bold"), relief="flat", padding=(5, 6),
        )
        style.map("Treeview.Heading", background=[("active", "#dce6f5")])
    def _workflow_step(self, parent: ttk.Frame, column: int, number: str,
                       title: str, detail: str) -> None:
        frame = ttk.Frame(parent, style="Step.TFrame", padding=(10, 7))
        frame.grid(row=0, column=column, sticky="ew", padx=3)
        frame.columnconfigure(1, weight=1)
        number_label = ttk.Label(frame, text=number, style="StepNumber.TLabel")
        number_label.grid(row=0, column=0, rowspan=2, sticky=tk.N, padx=(0, 8))
        title_label = ttk.Label(frame, text=title, style="Step.TLabel",
                                font=("Segoe UI", 9, "bold"))
        title_label.grid(row=0, column=1, sticky=tk.W)
        detail_label = ttk.Label(frame, text=detail, style="Step.TLabel",
                                 font=("Segoe UI", 8))
        detail_label.grid(row=1, column=1, sticky=tk.W, pady=(1, 0))
        self.workflow_steps.append((frame, number_label, title_label, detail_label))

    def _update_workflow(self) -> None:
        """Keep the three-step guide aligned with the actual per-document states."""
        total = len(self.documents)
        needs_attention = sum(
            document.state in {State.PENDING, State.REVIEW, State.FAILED, State.CANCELED}
            for document in self.documents
        )
        ready = sum(document.state == State.APPROVABLE for document in self.documents)
        exported = sum(document.state == State.EXPORTED for document in self.documents)
        self.batch_count.set(f"{total} / 50 PDFs")
        open_label = "Beleg" if needs_attention == 1 else "Belege"
        ready_label = "Beleg" if ready == 1 else "Belege"
        self.workflow_steps[0][3].configure(
            text=f"{total} ausgewählt" if total else "Bis zu 50 PDFs pro Stapel"
        )
        self.workflow_steps[1][3].configure(
            text=(f"{needs_attention} {open_label} offen · {ready} freigabefähig" if total
                  else "Vorschläge prüfen und bestätigen")
        )
        self.workflow_steps[2][3].configure(
            text=(f"{ready} {ready_label} bereit · Einzelfreigabe" if ready else
                  f"{exported} exportiert" if exported else
                  "Nach vollständiger Prüfung")
        )

        active = 0 if not total else 1 if needs_attention else 2
        for index, (frame, number, title, detail) in enumerate(self.workflow_steps):
            if index < active:
                frame_style, label_style, number_style = (
                    "StepComplete.TFrame", "StepComplete.TLabel", "StepCompleteNumber.TLabel"
                )
            elif index == active:
                frame_style, label_style, number_style = (
                    "StepCurrent.TFrame", "StepCurrent.TLabel", "StepCurrentNumber.TLabel"
                )
            else:
                frame_style, label_style, number_style = (
                    "Step.TFrame", "Step.TLabel", "StepNumber.TLabel"
                )
            frame.configure(style=frame_style)
            number.configure(style=number_style)
            title.configure(style=label_style)
            detail.configure(style=label_style)

    @staticmethod
    def _tree(parent: ttk.Frame, columns: tuple, height: int) -> ttk.Treeview:
        tree = ttk.Treeview(parent, columns=[key for key, _, _ in columns], show="headings",
                            selectmode="browse", height=height)
        scroll = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        for key, label, width in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width)
        tree.tag_configure("confirmed", background="#e4f5ef", foreground="#17644f")
        tree.tag_configure("suggested", background="#fff3d8", foreground="#76500b")
        tree.tag_configure("ambiguous", background="#fde9e8", foreground="#8f3535")
        tree.tag_configure("unmapped", background="#fff3d8", foreground="#76500b")
        tree.tag_configure("ready", foreground="#17644f")
        tree.tag_configure("failed", foreground="#8f3535")
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        return tree

    def _action(self, action: Callable[[], None]) -> None:
        try:
            action()
        except InvoiceError as exc:
            messagebox.showwarning("Lokale Prüfung", str(exc), parent=self.root)
        except OSError:
            messagebox.showerror("Lokaler Zugriff", "Datei oder Ordner nicht zugänglich.", parent=self.root)

    def _drain(self) -> None:
        try:
            while True:
                try:
                    action = self.jobs.get_nowait()
                except Empty:
                    break
                try:
                    action()
                except Exception as exc:  # A failing UI callback must not stop the event pump.
                    logger.error("document_error stage=ui type=%s", type(exc).__name__)
        finally:
            self.root.after(70, self._drain)

    def _close(self) -> None:
        if self.worker is not None:
            self.cancel.set()
            self.busy_status.set("Breche an nächster sicherer Stelle ab…")
            return
        self.root.destroy()

    def _run(self, task: Callable[[], None]) -> None:
        self.cancel.clear()
        for button in self.commands:
            button.state(["disabled"])

        def guarded() -> None:
            try:
                task()
            except Exception as exc:
                logger.error("document_error stage=worker type=%s", type(exc).__name__)
                self.jobs.put(lambda: messagebox.showerror(
                    "Lokale Verarbeitung", "Vorgang fehlgeschlagen; Ergebnisse pro Datei prüfen.",
                    parent=self.root,
                ))
            finally:
                self.jobs.put(self._finished)

        self.worker = Thread(target=guarded, daemon=False)
        self.worker.start()

    def _finished(self) -> None:
        self.worker = None
        for button in self.commands:
            button.state(["!disabled"])
        self.busy_status.set("Abgebrochen." if self.cancel.is_set() else "Bereit.")
        self._update_workflow()
        self._show_document()

    def open_batch(self) -> None:
        """Select a complete batch, then extract in one background worker."""
        selected = filedialog.askopenfilenames(filetypes=[("PDF", "*.pdf")], parent=self.root)
        if selected:
            self.load_paths(tuple(Path(path) for path in selected))

    def load_paths(self, paths: tuple[Path, ...]) -> None:
        """Start the same inspection path for a concrete file selection."""
        if self.worker is not None:
            raise InvoiceError("Ein Stapel läuft bereits.")
        documents = queue_documents(paths)
        learned = [mapping for _, mapping in self.store.list()]
        self.documents = documents
        self.batch.delete(*self.batch.get_children())
        for index, document in enumerate(documents):
            self.batch.insert("", tk.END, iid=str(index), values=(document.path.name, document.state))
        self.batch.selection_set("0")
        self._update_workflow()
        self._run(lambda: inspect_batch(
            documents, learned, self.cancel,
            lambda index, _doc: self.jobs.put(lambda i=index: self._update_row(i, "Einlesen")),
        ))

    def _update_row(self, index: int, step: str = "") -> None:
        document = self.documents[index]
        self.batch.item(str(index), values=(document.path.name, document.state, document.xml,
                                           document.pdfa, document.fidelity, document.message),
                        tags=("ready",) if document.state in {State.APPROVABLE, State.EXPORTED}
                        else ("failed",) if document.state in {State.FAILED, State.CANCELED}
                        else ())
        self._update_workflow()
        if step:
            self.busy_status.set(f"{step}: Datei {index + 1} von {len(self.documents)}")
        if self.batch.selection() == (str(index),):
            self._show_document()

    def _document(self) -> Document:
        selected = self.batch.selection()
        if not selected or (document := self.documents[int(selected[0])]).review is None:
            raise InvoiceError("Zuerst ein PDF mit lesbarem Text auswählen.")
        return document

    def _show_document(self, selected: str | None = None) -> None:
        self.fields.delete(*self.fields.get_children())
        self.entry["values"] = ()
        self.value.set("")
        self.editor_label.set("")
        selection = self.batch.selection()
        if not selection:
            self.info.set(EMPTY_GUIDANCE)
            self.preview.show(None, (), [])
            return
        doc = self.documents[int(selection[0])]
        if doc.review is None:
            self.info.set(doc.message or "Extraktion läuft…")
            self.preview.show(None, (), [])
            return
        self.info.set(" · ".join((doc.message, *doc.review.notes)).strip(" ·"))
        self.preview_mappings = [
            rule for rule in ([doc.imported] if doc.imported is not None else
                              [rule for _, rule in self.store.list()])
            if matches(doc.rows, rule)
        ]
        for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
            for key, spec in (HEADER if index == -1 else LINE).items():
                field = self._field(doc, index, key)
                confirmed = values.get(key)
                candidate = field.candidates[0] if field.candidates else None
                origin = confirmed.source if confirmed else candidate.source if candidate else None
                location = f"{origin.kind}, S. {origin.page}" if origin and origin.page else (
                    "manuell" if confirmed else ""
                )
                name = f"{key} {spec.label}" if index == -1 else f"Pos. {index + 1}: {key} {spec.label}"
                tag = (
                    "confirmed" if confirmed else
                    "suggested" if field.state == Status.SUGGESTED else
                    "ambiguous" if field.state == Status.AMBIGUOUS else ""
                )
                mapped = self._has_mapping(index, key)
                self.fields.insert("", tk.END, iid=f"{index}:{key}",
                    tags=(tag,) if tag else ("unmapped",) if not mapped else (),
                    values=(
                    name, ("automatisch (gelernt)" if confirmed.source.kind == "learned" else "bestätigt")
                    if confirmed else "ausgelassen" if (
                        index < 0 and key in doc.ignored
                    ) else {
                        Status.MISSING: "fehlt" if spec.required else "optional",
                        Status.AMBIGUOUS: "mehrdeutig", Status.SUGGESTED: "Vorschlag",
                        Status.CONFIRMED: "Vorschlag",
                    }[field.state], confirmed.text if confirmed else candidate.text if candidate else "",
                    location, "Regel" if mapped else "Ohne Regel",
                ))
        if selected is not None and self.fields.exists(selected):
            self.fields.selection_set(selected)
            self.fields.see(selected)
        self._show_preview(doc)

    def _has_mapping(self, index: int, key: str) -> bool:
        return any((
            key in rule["fields"] if index < 0 else
            any(key in table["columns"] for table in rule["lines"])
        ) for rule in self.preview_mappings)

    def _show_preview(self, doc: Document) -> None:
        overlays = []
        covered = set()
        page = self.preview.page + 1 if self.preview.source == doc.source else 1
        for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
            for key in HEADER if index < 0 else LINE:
                field = self._field(doc, index, key)
                sources = [candidate.source for candidate in field.candidates]
                if key in values:
                    sources.append(values[key].source)
                for source in set(sources):
                    if source.page == page and source.box:
                        box = source.box
                        mapped = (
                            source.kind in {"imported", "learned"}
                            and self._has_mapping(index, key)
                        )
                        if index < 0:
                            rule = next((mapping["fields"][key] for mapping in self.preview_mappings
                                         if key in mapping["fields"]
                                         and mapping["fields"][key]["page"] == source.page
                                         and mapping["fields"][key]["box"][1] < box[3]
                                         and mapping["fields"][key]["box"][3] > box[1]), None)
                            if rule is not None:
                                box = tuple(rule["box"])
                                mapped = True
                        overlays.append((
                            f"{index}:{key}", box,
                            "mapped" if mapped else "unmapped",
                        ))
                        covered.add((source.page, box))
        for row in doc.rows:
            if row.page == page:
                for word in row.words:
                    if not any(
                        source_page == row.page
                        and box[0] <= (word.box[0] + word.box[2]) / 2 <= box[2]
                        and box[1] <= (word.box[1] + word.box[3]) / 2 <= box[3]
                        for source_page, box in covered
                    ):
                        overlays.append(("", word.box, "unknown"))
        selected = self.fields.selection()
        self.preview.show(doc.source, doc.rows, overlays, selected[0] if selected else "")

    def _select_overlay(self, field: str) -> None:
        if self.fields.exists(field):
            self.fields.selection_set(field)
            self.fields.see(field)

    def _drag_start(self, event: tk.Event) -> None:
        self.drag_field = self.fields.identify_row(event.y)

    def _drag_motion(self, _event: tk.Event) -> None:
        if self.drag_field:
            self.fields.configure(cursor="hand2")

    def _drag_release(self, event: tk.Event) -> None:
        field, self.drag_field = self.drag_field, ""
        self.fields.configure(cursor="")
        canvas = self.preview.canvas
        x, y = event.x_root - canvas.winfo_rootx(), event.y_root - canvas.winfo_rooty()
        if field and 0 <= x < canvas.winfo_width() and 0 <= y < canvas.winfo_height():
            self.fields.selection_set(field)
            self.preview.focused = field
            self._action(lambda: self.preview.drop(x, y))

    def _map_region(self, page: int, box: Box) -> None:
        if self.worker is not None:
            raise InvoiceError("Bitte die laufende Verarbeitung abwarten.")
        doc, index, key = self._selected_field()
        if doc.source is None:
            raise InvoiceError("Zuerst ein PDF mit lesbarem Text auswählen.")
        doc.source.unchanged()
        base = doc.imported
        if base is None:
            base = next((rule for _, rule in self.store.list() if matches(doc.rows, rule)), None)
        mapping = map_region(doc.rows, doc.draft, base, key, page, box)
        review = proposals(doc.rows, imported=mapping)
        if index < 0 and not review.header[key].candidates:
            raise InvoiceError("Mapping liefert keinen Wert; Bereich und Format prüfen.")
        if not messagebox.askyesno(
            "PDF-Bereich als Regel übernehmen",
            f"{key} auf Seite {page} als lokale Mapping-Vorschau übernehmen?\n"
            "Der betroffene Wert bleibt unbestätigt. Bei Positionsfeldern werden alle "
            "Positionen neu vorgeschlagen.\n"
            "Dauerhaft speichern: Werte prüfen und »Zuordnung merken« wählen.",
            parent=self.root,
        ):
            return
        doc.imported, doc.review = mapping, review
        if index < 0:
            doc.draft.header.pop(key, None)
            doc.ignored.discard(key)
        else:
            doc.draft = Draft(doc.draft.header, tuple({} for _ in review.lines))
        self._draft_changed(doc, f"{index}:{key}")

    @staticmethod
    def _field(doc: Document, index: int, key: str) -> FieldReview:
        if doc.review is None:
            return EMPTY
        if index < 0:
            return doc.review.header.get(key, EMPTY)
        return doc.review.lines[index].get(key, EMPTY) if index < len(doc.review.lines) else EMPTY

    def _selected_field(self) -> tuple[Document, int, str]:
        doc = self._document()
        selected = self.fields.selection()
        if not selected:
            raise InvoiceError("Zuerst ein Feld auswählen.")
        index, key = selected[0].split(":")
        return doc, int(index), key

    def _show_field(self) -> None:
        if not self.fields.selection():
            return
        doc, index, key = self._selected_field()
        values = doc.draft.header if index < 0 else doc.draft.lines[index]
        field = self._field(doc, index, key)
        self.entry["values"] = tuple(candidate.text for candidate in field.candidates)
        self.value.set(values[key].text if key in values else (
            field.candidates[0].text if field.state == Status.SUGGESTED else ""
        ))
        sources = []
        for candidate in field.candidates[:4]:
            box = ", ".join(f"{coordinate:.3f}" for coordinate in candidate.source.box or ())
            sources.append(f"{candidate.text} / S. {candidate.source.page} [{box}] / {candidate.score}: {candidate.reason}")
        self.editor_label.set(" | ".join(sources) if sources else
                              "Manuell prüfen. Datum JJJJ-MM-TT, Zahlen ohne Gruppierung mit Dezimalpunkt.")
        if field.candidates and (page := field.candidates[0].source.page):
            if self.preview.source == doc.source and self.preview.page != page - 1:
                self.preview.page, self.preview.image = page - 1, None
        self._show_preview(doc)

    def _draft_changed(self, doc: Document, selected: str | None = None) -> None:
        doc.xml = doc.pdfa = doc.fidelity = "ungeprüft"
        doc.refresh_readiness()
        index = self.documents.index(doc)
        self._update_row(index)
        if selected and self.fields.exists(selected):
            self.fields.selection_set(selected)
            self.fields.see(selected)

    def confirm_field(self) -> None:
        """Confirm the selected value, retaining unique evidence where applicable."""
        doc, index, key = self._selected_field()
        try:
            value = canonical(self.value.get(), (HEADER if index < 0 else LINE)[key].parser)
        except ValueError as exc:
            raise InvoiceError(f"{key}: Eingabeformat prüfen.") from exc
        values = doc.draft.header if index < 0 else doc.draft.lines[index]
        values[key] = chosen(value, self._field(doc, index, key))
        if index < 0:
            doc.ignored.discard(key)
        self._draft_changed(doc, f"{index}:{key}")

    def clear_field(self) -> None:
        """Clear a field without confirming or learning the displayed proposal."""
        doc, index, key = self._selected_field()
        (doc.draft.header if index < 0 else doc.draft.lines[index]).pop(key, None)
        if index < 0:
            doc.ignored.add(key)
        self._draft_changed(doc, f"{index}:{key}")

    def confirm_unique(self) -> None:
        """Confirm shown single candidates for the selected invoice, never ambiguities."""
        doc = self._document()
        updates = []
        for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
            for key in HEADER if index < 0 else LINE:
                field = self._field(doc, index, key)
                if key not in values and field.state == Status.SUGGESTED and not (
                    index < 0 and key in doc.ignored
                ):
                    updates.append((values, key, chosen(field.candidates[0].text, field)))
        shown = "\n".join(f"• {key}: {value.text[:60]}" for _, key, value in updates[:15])
        more = f"\n… und {len(updates) - 15} weitere" if len(updates) > 15 else ""
        if updates and messagebox.askyesno("Vorschläge geprüft?",
                f"{len(updates)} sichtbare eindeutige Vorschläge für dieses PDF bestätigen?\n\n{shown}{more}",
                parent=self.root):
            for values, key, value in updates:
                values[key] = value
            self._draft_changed(doc)

    def add_line(self) -> None:
        """Add one unconfirmed position for a row not segmented automatically."""
        doc = self._document()
        if len(doc.draft.lines) >= 500:
            raise InvoiceError("Höchstens 500 Positionen im Pilot.")
        doc.draft = Draft(doc.draft.header, (*doc.draft.lines, {}))
        self._draft_changed(doc, f"{len(doc.draft.lines) - 1}:BT-126")

    def remove_line(self) -> None:
        """Explicitly remove a position and its aligned proposal, if present."""
        doc, index, _ = self._selected_field()
        if index < 0:
            raise InvoiceError("Feld in der zu entfernenden Position auswählen.")
        if messagebox.askyesno("Position entfernen", f"Position {index + 1} entfernen?",
                               parent=self.root):
            doc.draft = Draft(doc.draft.header, doc.draft.lines[:index] + doc.draft.lines[index + 1:])
            if doc.review is not None and index < len(doc.review.lines):
                old = doc.review
                doc.review = type(old)(old.header, old.lines[:index] + old.lines[index + 1:], old.notes)
            self._draft_changed(doc)

    def show_text(self) -> None:
        """Display extracted original text locally, with original page boundaries."""
        doc = self._document()
        window = tk.Toplevel(self.root)
        window.title("PDF-Text (lokal)")
        text = tk.Text(window, wrap=tk.WORD, width=105, height=28)
        text.pack(fill=tk.BOTH, expand=True)
        for row in doc.rows:
            text.insert(tk.END, f"S. {row.page}: {row.text}\n")
        text.configure(state=tk.DISABLED)

    def load_mapping(self) -> None:
        """Bind an imported mapping preview only to the selected document."""
        doc = self._document()
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")], parent=self.root)
        if not path:
            return
        mapping = import_mapping(Path(path))
        if any(doc.draft.header) or any(doc.draft.lines):
            if not messagebox.askyesno("Vorschau ersetzt Angaben",
                                      "Neue Vorschau laden und die bisherigen Eingaben verwerfen?",
                                      parent=self.root):
                return
        learned = [rule for _, rule in self.store.list()]
        review = proposals(doc.rows, learned, mapping)
        doc.imported = mapping
        doc.apply_review(review)
        self._draft_changed(doc)

    def remember(self, replace: str | None = None) -> None:
        """Persist only layout rules after separate explicit consent."""
        doc = self._document()
        if doc.review is None:
            return
        mapping = learn(doc.rows, doc.review, doc.draft, doc.imported)
        action = "Gewählte Regel durch das aktuelle Layout ersetzen?" if replace else (
            "Bestätigte Layoutregeln und den Ausstelleranker lokal speichern?"
        )
        if messagebox.askyesno("Zuordnung lokal merken", action + " "
                              "Rechnungsnummern, Beträge und Entwürfe werden nicht gespeichert.",
                              parent=self.root):
            self.store.remember(mapping, replace=replace)
            self.busy_status.set("Layoutregel lokal gemerkt.")

    def manage(self) -> None:
        """Compare, restore and remove local rule revisions."""
        rules = self.store.list()
        window = tk.Toplevel(self.root)
        window.title("Gespeicherte Regeln")
        retention = tk.StringVar(value=str(self.store.retention()))
        setting = ttk.Frame(window, padding=8)
        setting.pack(fill=tk.X)
        ttk.Label(setting, text="Versionen je Regel aufbewahren (3–20):").pack(side=tk.LEFT)
        ttk.Spinbox(setting, from_=3, to=20, width=4, textvariable=retention).pack(
            side=tk.LEFT, padx=4
        )

        def save_retention() -> None:
            try:
                count = int(retention.get())
            except ValueError:
                messagebox.showwarning("Regelversionen", "Eine ganze Zahl von 3 bis 20 eingeben.",
                                       parent=window)
                return
            self._action(lambda: self.store.set_retention(count))

        ttk.Button(setting, text="Aufbewahrung speichern", command=save_retention).pack(
            side=tk.LEFT, padx=4
        )
        for key, mapping in rules:
            versions = self.store.versions(key)
            group = ttk.LabelFrame(
                window,
                text=f"{mapping['selector']['issuer']['text']} · {key[:12]} "
                     f"· {len(versions)} Version(en)",
                padding=6,
            )
            group.pack(fill=tk.X, padx=8, pady=4)
            revision_labels = tuple(str(version.revision) for version in versions)
            first_revision = tk.StringVar(
                value=revision_labels[-2] if len(revision_labels) > 1 else revision_labels[-1]
            )
            second_revision = tk.StringVar(value=revision_labels[-1])
            ttk.Label(group, text="Vergleichen:").pack(side=tk.LEFT)
            first = ttk.Combobox(group, textvariable=first_revision, values=revision_labels,
                                 state="readonly", width=5)
            first.pack(side=tk.LEFT, padx=3)
            ttk.Label(group, text="mit").pack(side=tk.LEFT)
            second = ttk.Combobox(group, textvariable=second_revision, values=revision_labels,
                                  state="readonly", width=5)
            second.pack(side=tk.LEFT, padx=3)

            def compare(
                rule_versions=versions, old=first_revision, new=second_revision
            ) -> None:
                selected = {version.revision: version for version in rule_versions}
                try:
                    before = selected[int(old.get())]
                    after = selected[int(new.get())]
                except (ValueError, KeyError):
                    messagebox.showwarning("Regelversionen", "Zwei vorhandene Versionen auswählen.",
                                           parent=window)
                    return
                diff = mapping_diff(before.mapping, after.mapping)
                view = tk.Toplevel(window)
                view.title(f"Regelvergleich: Version {before.revision} → {after.revision}")
                text = tk.Text(view, wrap=tk.NONE, width=100, height=32)
                scroll = ttk.Scrollbar(view, orient=tk.VERTICAL, command=text.yview)
                text.configure(yscrollcommand=scroll.set)
                scroll.pack(side=tk.RIGHT, fill=tk.Y)
                text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
                if diff:
                    text.insert("1.0", diff)
                else:
                    text.insert("1.0", "Keine Unterschiede zwischen den Versionen.")
                text.configure(state=tk.DISABLED)

            ttk.Button(group, text="Vergleichen", command=compare).pack(side=tk.LEFT, padx=4)
            ttk.Label(group, text="Wiederherstellen:").pack(side=tk.LEFT, padx=(8, 2))
            restore_revision = tk.StringVar(value=revision_labels[-1])
            restore = ttk.Combobox(group, textvariable=restore_revision, values=revision_labels,
                                   state="readonly", width=5)
            restore.pack(side=tk.LEFT)

            def restore_version(rule_id=key, selected_revision=restore_revision) -> None:
                try:
                    revision = int(selected_revision.get())
                    self.store.restore(rule_id, revision)
                except (InvoiceError, ValueError) as exc:
                    messagebox.showwarning("Regelversionen", str(exc), parent=window)
                    return
                window.destroy()
                self.manage()

            ttk.Button(group, text="Als neue Version wiederherstellen…",
                       command=restore_version).pack(side=tk.LEFT, padx=4)

            def remove(rule_id=key) -> None:
                if messagebox.askyesno("Regel entfernen", f"Zuordnung {rule_id[:12]} löschen?",
                                       parent=window):
                    try:
                        self.store.remove(rule_id)
                    except InvoiceError as exc:
                        messagebox.showwarning("Regel entfernen", str(exc), parent=window)
                        return
                    window.destroy()
                    self.manage()

            ttk.Button(group, text="Alle Versionen entfernen…", command=remove).pack(
                side=tk.LEFT, padx=4
            )

            def replace(rule_id=key) -> None:
                self._action(lambda: self.remember(rule_id))
                window.destroy()

            ttk.Button(group, text="Durch aktuelles Layout ersetzen…", command=replace).pack(
                side=tk.LEFT, padx=4
            )
        if not rules:
            ttk.Label(window, text="Keine bestätigten Layoutregeln gespeichert.").pack(
                padx=10, pady=10
            )

    def ai_mapping(self) -> None:
        """Preview rule-only context before an explicit provider request."""
        if self.worker is not None:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        self._document()
        window = tk.Toplevel(self.root)
        window.title("Mappings per KI erstellen")
        window.transient(self.root)
        window.grab_set()
        providers = {
            "OpenAI": "openai",
            "Anthropic": "anthropic",
            "GitHub Copilot": COPILOT_PROVIDER,
        }
        provider = tk.StringVar(value="OpenAI")
        api_key = tk.StringVar()
        model = tk.StringVar()
        ttk.Label(window, text="Anbieter").grid(row=0, column=0, sticky=tk.W, padx=8, pady=4)
        provider_box = ttk.Combobox(
            window, textvariable=provider,
            values=tuple(providers), state="readonly",
            width=24,
        )
        provider_box.grid(row=0, column=1, sticky=tk.W, padx=8, pady=4)
        key_label = ttk.Label(window, text="API-Key")
        key_label.grid(row=1, column=0, sticky=tk.W, padx=8, pady=4)
        key_entry = ttk.Entry(window, textvariable=api_key, show="*", width=48)
        key_entry.grid(row=1, column=1, sticky=tk.EW, padx=8, pady=4)
        help_text = tk.StringVar(
            value="Der Schlüssel bleibt bis Programmende im Arbeitsspeicher."
        )
        ttk.Label(window, textvariable=help_text).grid(
            row=2, column=0, columnspan=3, sticky=tk.W, padx=8, pady=2
        )
        ttk.Label(window, text="Modell").grid(row=3, column=0, sticky=tk.W, padx=8, pady=4)
        model_box = ttk.Combobox(
            window, textvariable=model, values=(), state="readonly", width=48
        )
        model_box.grid(row=3, column=1, sticky=tk.EW, padx=8, pady=4)
        window.columnconfigure(1, weight=1)

        def selected_provider() -> str:
            return providers[provider.get()]

        def update_provider(_event=None) -> None:
            selected = selected_provider()
            if selected == COPILOT_PROVIDER:
                key_label.configure(text="GitHub-Status")
                key_entry.configure(state="readonly", show="")
                api_key.set(
                    "GitHub-Konto im Copilot SDK angemeldet"
                    if self.ai_signed_in else "Anmeldung und Konto werden vom SDK verwaltet"
                )
                help_text.set(
                    "Die App startet die Geräteanmeldung und lädt die SDK-Laufzeit bei Bedarf."
                )
                login_button.state(["!disabled"])
                login_button.configure(text="Mit GitHub anmelden…")
            else:
                key_label.configure(text="API-Key")
                key_entry.configure(state="normal", show="*")
                api_key.set(self.ai_keys.get(selected, ""))
                help_text.set("Der Schlüssel bleibt bis Programmende im Arbeitsspeicher.")
                login_button.state(["disabled"])
            models = self.ai_models.get(selected, [])
            model_box.configure(values=models)
            model.set(models[0] if models else "")

        def login_github() -> None:
            auth_window = tk.Toplevel(window)
            auth_window.title("GitHub-Geräteanmeldung")
            auth_window.transient(window)
            auth_window.grab_set()
            status = tk.StringVar(
                value="Copilot-Laufzeit wird geprüft und bei Bedarf installiert…"
            )
            code = tk.StringVar(value="")
            ttk.Label(auth_window, textvariable=status, wraplength=440, padding=8).pack(fill=tk.X)
            ttk.Label(auth_window, text="Bestätigungscode", padding=(8, 4)).pack(anchor=tk.W)
            ttk.Label(auth_window, textvariable=code, font=("TkDefaultFont", 18, "bold"),
                      padding=(8, 4)).pack(anchor=tk.W)
            actions = ttk.Frame(auth_window, padding=8)
            actions.pack(fill=tk.X)
            open_button = ttk.Button(
                actions, text="GitHub-Anmeldung öffnen",
                command=lambda: webbrowser.open(flow.verification_uri) if flow else None,
                state=tk.DISABLED,
            )
            open_button.pack(side=tk.LEFT)

            def copy_code() -> None:
                if flow is not None:
                    auth_window.clipboard_clear()
                    auth_window.clipboard_append(flow.user_code)
                    status.set("Code kopiert. Auf GitHub bestätigen.")

            copy_button = ttk.Button(
                actions, text="Code kopieren", command=copy_code, state=tk.DISABLED
            )
            copy_button.pack(side=tk.LEFT, padx=4)

            def cancel_login() -> None:
                self.cancel.set()
                status.set("Anmeldung wird abgebrochen…")

            ttk.Button(actions, text="Abbrechen", command=cancel_login).pack(side=tk.RIGHT)
            auth_window.protocol("WM_DELETE_WINDOW", cancel_login)
            flow = None

            def show_flow(device_flow: CopilotDeviceCode) -> None:
                nonlocal flow
                if not auth_window.winfo_exists():
                    return
                flow = device_flow
                code.set(device_flow.user_code)
                status.set(
                    f"Öffne {device_flow.verification_uri} und bestätige den Code. "
                    "Die Anmeldung läuft danach automatisch weiter."
                )
                open_button.state(["!disabled"])
                copy_button.state(["!disabled"])

            def finish_login() -> None:
                if auth_window.winfo_exists():
                    auth_window.destroy()
                self.ai_signed_in = True
                if window.winfo_exists() and selected_provider() == COPILOT_PROVIDER:
                    update_provider()
                self.busy_status.set("GitHub-Anmeldung im Copilot SDK abgeschlossen.")

            def fail_login(error: str) -> None:
                if auth_window.winfo_exists():
                    auth_window.destroy()
                if window.winfo_exists():
                    update_provider()
                    self._ai_error(error)

            def task() -> None:
                try:
                    copilot_device_login(
                        self.cancel,
                        lambda device_flow: self.jobs.put(
                            lambda: show_flow(device_flow)
                        ),
                    )
                except InvoiceError as exc:
                    self.jobs.put(lambda error=str(exc): fail_login(error))
                else:
                    if not self.cancel.is_set():
                        self.jobs.put(finish_login)
                    else:
                        self.jobs.put(lambda: auth_window.destroy()
                                      if auth_window.winfo_exists() else None)

            login_button.state(["disabled"])
            self._run(task)

        def load_models() -> None:
            if self.worker is not None:
                return
            selected = selected_provider()
            secret = (
                self.ai_keys.get(selected, "")
                if selected == COPILOT_PROVIDER else api_key.get()
            )
            if selected != COPILOT_PROVIDER and not secret.strip():
                message = (
                    "API-Key eingeben."
                )
                messagebox.showwarning("KI-Anmeldung", message, parent=window)
                return
            if selected != COPILOT_PROVIDER:
                self.ai_keys[selected] = secret
            fetch_button.state(["disabled"])

            def task() -> None:
                try:
                    models = list_models(selected, secret)
                except InvoiceError as exc:
                    if not self.cancel.is_set():
                        self.jobs.put(lambda error=str(exc): self._ai_error(error))
                else:
                    if not self.cancel.is_set():
                        self.jobs.put(lambda: update_models(selected, models))
                finally:
                    self.jobs.put(
                        lambda: fetch_button.state(["!disabled"])
                        if window.winfo_exists() else None
                    )

            def update_models(provider_id: str, available: list[str]) -> None:
                self.ai_models[provider_id] = available
                if provider_id == COPILOT_PROVIDER:
                    self.ai_signed_in = True
                if window.winfo_exists() and selected_provider() == provider_id:
                    model_box.configure(values=available)
                    model.set(available[0])
                    if provider_id == COPILOT_PROVIDER:
                        update_provider()
                    provider_name = next(
                        name for name, value in providers.items() if value == provider_id
                    )
                    self.busy_status.set(f"{len(available)} Modelle von {provider_name} geladen.")

            self._run(task)

        def preview_and_send() -> None:
            if self.worker is not None:
                return
            selected, selected_model = selected_provider(), model.get()
            secret = (
                self.ai_keys.get(selected, "")
                if selected == COPILOT_PROVIDER else api_key.get()
            )
            if (
                selected != COPILOT_PROVIDER and not secret.strip()
            ) or selected_model not in self.ai_models.get(selected, []):
                message = (
                    "Modellliste abrufen."
                    if selected == COPILOT_PROVIDER else "API-Key eingeben und Modellliste abrufen."
                )
                messagebox.showwarning(
                    "KI-Regelvorschlag", message, parent=window,
                )
                return
            doc = self._document()
            if doc.review is None:
                raise InvoiceError("Zuerst ein PDF mit lesbarem Text auswählen.")
            current = learn(doc.rows, doc.review, doc.draft, doc.imported)
            all_rules = [rule for _, rule in self.store.list()]
            issuer = current["selector"]["issuer"]["text"].casefold()
            relevant = [
                rule for rule in all_rules
                if rule["selector"]["issuer"]["text"].casefold() == issuer
            ]
            context = rule_context(current, relevant)
            if selected != COPILOT_PROVIDER:
                self.ai_keys[selected] = secret
            provider_name = next(name for name, value in providers.items() if value == selected)
            preview = tk.Toplevel(window)
            preview.title(f"KI-Regelvorschau – {provider_name} / {selected_model}")
            preview.transient(window)
            preview.grab_set()
            ttk.Label(
                preview, wraplength=800, padding=8,
                text=(f"Nur die folgende Systemanweisung und Regel-Spezifikation gehen an "
                      f"{provider_name}. "
                      "PDF, extrahierter PDF-Text und Rechnungsentwurf bleiben lokal. "
                      "Die Übertragung startet erst mit dem Button unten."),
            ).pack(fill=tk.X)
            content = tk.Text(preview, wrap=tk.NONE, width=110, height=34)
            vertical = ttk.Scrollbar(preview, orient=tk.VERTICAL, command=content.yview)
            horizontal = ttk.Scrollbar(preview, orient=tk.HORIZONTAL, command=content.xview)
            content.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
            vertical.pack(side=tk.RIGHT, fill=tk.Y)
            horizontal.pack(side=tk.BOTTOM, fill=tk.X)
            content.pack(fill=tk.BOTH, expand=True)
            content.insert(
                "1.0", "Systemanweisung:\n" + SYSTEM_PROMPT + "\n\nRegelkontext:\n"
                + json.dumps(context, ensure_ascii=False, indent=2)
            )
            content.configure(state=tk.DISABLED)
            actions = ttk.Frame(preview, padding=8)
            actions.pack(fill=tk.X)

            def send() -> None:
                preview.destroy()
                window.destroy()

                def task() -> None:
                    try:
                        if self.cancel.is_set():
                            return
                        result = suggest_mapping(selected, secret, selected_model, context)
                    except InvoiceError as exc:
                        if not self.cancel.is_set():
                            self.jobs.put(lambda error=str(exc): self._ai_error(error))
                    else:
                        if not self.cancel.is_set():
                            self.jobs.put(lambda: self._show_ai_diff(
                                doc, current, relevant, result, selected, selected_model
                            ))

                self._run(task)

            ttk.Button(actions, text=f"Regeln an {provider_name} senden",
                       command=send).pack(side=tk.LEFT)
            ttk.Button(actions, text="Abbrechen", command=preview.destroy).pack(
                side=tk.LEFT, padx=4
            )

        fetch_button = ttk.Button(window, text="Modelle abrufen…", command=load_models)
        fetch_button.grid(row=4, column=0, padx=8, pady=8, sticky=tk.W)
        ttk.Button(window, text="Regelvorschau…", command=preview_and_send).grid(
            row=4, column=1, padx=8, pady=8, sticky=tk.E
        )
        login_button = ttk.Button(window, text="Mit GitHub anmelden…", command=login_github)
        login_button.grid(row=1, column=2, padx=8, pady=4, sticky=tk.E)
        provider_box.bind("<<ComboboxSelected>>", update_provider)
        update_provider()

    def _ai_error(self, message: str) -> None:
        messagebox.showwarning("KI-Regelvorschlag", message, parent=self.root)

    def _show_ai_diff(
        self, doc: Document, current: Mapping, relevant: list[Mapping],
        suggestion: AISuggestion, provider: str, model: str,
    ) -> None:
        """Show model changes as plain text and require explicit local acceptance."""
        window = tk.Toplevel(self.root)
        window.geometry("980x700")
        duplicate_count = sum(
            mapping_diff(current, rule) == ""
            for rule in relevant
        )
        provider_name = "GitHub Copilot" if provider == COPILOT_PROVIDER else provider
        window.title(f"KI-Diff – {provider_name} / {model}")
        message = f"Anbieter: {provider_name} · Modell: {model}"
        if duplicate_count:
            message += f" · {duplicate_count} identische Bestandsregel(n) erkannt"
        message += "\nKI-Hinweise (ungeprüft): " + (
            " | ".join(suggestion.notes) if suggestion.notes else "keine"
        )
        ttk.Label(window, text=message, wraplength=950, padding=8).pack(fill=tk.X)
        applicable = matches(doc.rows, suggestion.mapping)
        if not applicable:
            ttk.Label(
                window, text="Der Vorschlag passt nicht eindeutig zum ausgewählten PDF; "
                "er kann nicht übernommen werden.", padding=8,
            ).pack(fill=tk.X)
        content = tk.Text(window, wrap=tk.NONE, width=110, height=32)
        vertical = ttk.Scrollbar(window, orient=tk.VERTICAL, command=content.yview)
        horizontal = ttk.Scrollbar(window, orient=tk.HORIZONTAL, command=content.xview)
        content.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side=tk.RIGHT, fill=tk.Y)
        horizontal.pack(side=tk.BOTTOM, fill=tk.X)
        content.pack(fill=tk.BOTH, expand=True)
        diff = mapping_diff(current, suggestion.mapping)
        content.insert("1.0", diff or "Keine Regeländerungen vorgeschlagen.")
        content.configure(state=tk.DISABLED)
        actions = ttk.Frame(window, padding=8)
        actions.pack(fill=tk.X)

        def accept() -> None:
            if any(doc.draft.header.values()) or any(doc.draft.lines):
                if not messagebox.askyesno(
                    "Vorschau ersetzen",
                    "Den KI-Vorschlag als neue Mapping-Vorschau verwenden und bisherige "
                    "Bestätigungen für dieses PDF verwerfen?",
                    parent=window,
                ):
                    return
            try:
                review = proposals(doc.rows, relevant, suggestion.mapping)
            except InvoiceError as exc:
                self._ai_error(str(exc))
                return
            doc.imported = suggestion.mapping
            doc.apply_review(review)
            self.batch.selection_set(str(self.documents.index(doc)))
            self._draft_changed(doc)
            window.destroy()

        def accept_and_remember() -> None:
            if not messagebox.askyesno(
                "Vollständiges KI-Mapping merken",
                "Eindeutige Vorschläge prüfen und das vollständige Mapping samt Layoutregel "
                "lokal speichern? Mehrdeutige oder fehlende Werte werden nicht bestätigt.",
                parent=window,
            ):
                return
            if any(doc.draft.header.values()) or any(doc.draft.lines):
                if not messagebox.askyesno(
                    "Vorschau ersetzen",
                    "Bestehende Bestätigungen für dieses PDF vor dem KI-Mapping verwerfen?",
                    parent=window,
                ):
                    return
                doc.draft = Draft({}, ())
            try:
                review = proposals(doc.rows, relevant, suggestion.mapping)
                doc.imported = suggestion.mapping
                doc.apply_review(review)

                updates = []
                for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
                    for key in HEADER if index < 0 else LINE:
                        field = self._field(doc, index, key)
                        if key not in values and field.state == Status.SUGGESTED:
                            updates.append((values, key, chosen(field.candidates[0].text, field)))
                for values, key, value in updates:
                    values[key] = value
                self._draft_changed(doc)

                mapping = learn(doc.rows, doc.review, doc.draft, doc.imported)
                self.store.remember(mapping)
                learned = [rule for _, rule in self.store.list()]
                doc.imported = None
                doc.apply_review(proposals(doc.rows, learned))
                self.batch.selection_set(str(self.documents.index(doc)))
                self._draft_changed(doc)
            except InvoiceError as exc:
                self._ai_error(str(exc))
                return
            self.busy_status.set(
                "Vollständiges KI-Mapping geprüft und Layoutregel lokal gespeichert. "
                "Der nächste Durchlauf kann die Regel ohne KI verwenden."
            )
            window.destroy()

        use_button = ttk.Button(
            actions, text="Für dieses PDF als Vorschau übernehmen", command=accept
        )
        use_button.pack(side=tk.LEFT)
        if not applicable or not diff:
            use_button.state(["disabled"])
        remember_button = ttk.Button(
            actions,
            text="Als vollständige Regel übernehmen und speichern",
            command=accept_and_remember,
        )
        remember_button.pack(side=tk.LEFT, padx=4)
        if not applicable or not diff:
            remember_button.state(["disabled"])
        ttk.Button(actions, text="Nicht übernehmen", command=window.destroy).pack(
            side=tk.LEFT, padx=4
        )

    def start_export(self, xml_only: bool) -> None:
        """Confirm each eligible document individually and choose a local destination."""
        for doc in self.documents:
            if doc.state in {State.FAILED, State.CANCELED} and doc.review is not None:
                previous = doc.message
                doc.refresh_readiness()
                if doc.state == State.APPROVABLE:
                    doc.message = f"Erneuter Versuch; zuvor: {previous}"
        ready = [(index, doc) for index, doc in enumerate(self.documents) if doc.state == State.APPROVABLE]
        if not ready:
            raise InvoiceError("Keine freigabefähigen Belege; fehlende Angaben und Positionen prüfen.")
        tools = None if xml_only else PdfTools.discover(self.runtime)
        mode = "CII-XML (kein ZUGFeRD, keine XRechnung)" if xml_only else "Hybrid-PDF"
        chosen_documents = self._approve_batch(ready, mode)
        if not chosen_documents:
            return
        result = filedialog.askdirectory(parent=self.root)
        if not result:
            return
        destination = local_directory(Path(result))
        self._run(lambda: self._export_all(chosen_documents, destination, tools, xml_only))

    def _approve_batch(self, ready: list[tuple[int, Document]], mode: str) -> list[tuple[int, Document]]:
        """Show every eligible PDF with its automatic share; the user releases each one explicitly."""
        window = tk.Toplevel(self.root)
        window.title(f"Stapel freigeben – {mode}")
        window.transient(self.root)
        ttk.Label(window, padding=8, wraplength=760, text=(
            "Nur Belege anhaken, deren Daten, Sonderfälle und Positionszahl mit dem PDF abgeglichen sind. "
            "„automatisch“ zählt Werte, die aus gelernten Regeln ohne Rückfrage übernommen wurden."
        )).pack(fill=tk.X)
        listing = ttk.Frame(window)
        listing.pack(fill=tk.BOTH, expand=True, padx=8)
        canvas = tk.Canvas(listing, highlightthickness=0)
        scrollbar = ttk.Scrollbar(listing, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        rows = ttk.Frame(canvas)
        rows_window = canvas.create_window((0, 0), window=rows, anchor=tk.NW)
        rows.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(rows_window, width=event.width))

        selected: list[tuple[tk.BooleanVar, tuple[int, Document]]] = []
        for item in ready:
            _, doc = item
            values = [*doc.draft.header.values(), *(v for line in doc.draft.lines for v in line.values())]
            automatic = sum(value.source.kind == "learned" for value in values)
            variable = tk.BooleanVar(value=False)
            ttk.Checkbutton(rows, variable=variable, text=(
                f"{doc.path.name} · {len(doc.draft.lines)} Position(en) · {automatic} automatisch"
                + (f" · {doc.message}" if doc.message.startswith("Erneuter") else "")
            )).pack(anchor=tk.W, padx=10)
            selected.append((variable, item))
        decision: list[tuple[int, Document]] = []

        def release() -> None:
            decision.extend(item for variable, item in selected if variable.get())
            window.destroy()

        bar = ttk.Frame(window, padding=8)
        bar.pack(fill=tk.X)
        ttk.Button(bar, text="Angehakte freigeben", command=release).pack(side=tk.LEFT)
        ttk.Button(bar, text="Abbrechen", command=window.destroy).pack(side=tk.LEFT, padx=4)
        window.update_idletasks()
        width = min(max(window.winfo_reqwidth(), 560), window.winfo_screenwidth() - 40)
        height = min(window.winfo_reqheight(), window.winfo_screenheight() - 120)
        window.geometry(f"{max(1, width)}x{max(1, height)}")
        window.grab_set()
        self.root.wait_window(window)
        return decision

    def _export_all(self, ready: list[tuple[int, Document]], destination: Path,
                    tools: PdfTools | None, xml_only: bool) -> None:
        for index, doc in ready:
            if doc.source is None:
                doc.state, doc.message = State.FAILED, "Original nicht mehr verfügbar; neu laden."
                self.jobs.put(lambda i=index: self._update_row(i, "Export"))
                continue

            def progress(text: str, i=index, current=doc) -> None:
                if text.startswith("CII geprüft"):
                    current.xml = "bestanden"
                elif text.startswith("PDF/A-3b: "):
                    current.pdfa = text.split(": ", 1)[1]
                elif text.startswith("Inhaltstreue: "):
                    current.fidelity = text.split(": ", 1)[1]
                self.jobs.put(lambda: self._update_row(i, "Normprüfung"))

            try:
                doc.xml = doc.pdfa = doc.fidelity = "ungeprüft"
                result = export(doc.source, doc.draft, destination, self.validator, tools=tools,
                                xml_only=xml_only, work_directory=self.work, progress=progress,
                                check_cancel=lambda: check_canceled(self.cancel),
                                review=self._visual_review)
                doc.state = State.EXPORTED
                doc.message = ("CII geprüft, kein PDF: " if xml_only else "Hybrid geprüft: ") + result.path.name
                warnings = (*result.xml.profile_warnings, *result.xml.cen_warnings)
                if warnings:
                    doc.xml = "bestanden mit Warnungen"
                    doc.message += f" · Warnungen: {', '.join(warnings[:8])}"
            except Canceled:
                doc.state, doc.message = State.CANCELED, "Abgebrochen; keine neue Datei."
            except InvoiceError as exc:
                doc.state = State.FAILED
                doc.message = str(exc)
            except Exception as exc:
                logger.error("document_error stage=export type=%s", type(exc).__name__)
                doc.state, doc.message = State.FAILED, "Prüfung fehlgeschlagen; keine neue Datei."
            self.jobs.put(lambda i=index: self._update_row(i, "Export"))

    def _visual_review(self, before: Path, after: Path, pages: int) -> bool:
        answer: Queue[bool] = Queue()
        self.jobs.put(lambda: self._visual_dialog(before, after, pages, answer))
        while True:
            try:
                decision = answer.get(timeout=.2)
                break
            except Empty:
                # Abbrechen must end the export even if the dialog never answers.
                check_canceled(self.cancel)
        check_canceled(self.cancel)
        return decision

    def _visual_dialog(self, before: Path, after: Path, pages: int, answer: Queue[bool]) -> None:
        try:
            self._visual_window(before, after, pages, answer)
        except Exception as exc:
            logger.error("document_error stage=visual type=%s", type(exc).__name__)
            answer.put(False)

    def _visual_window(self, before: Path, after: Path, pages: int, answer: Queue[bool]) -> None:
        if self.cancel.is_set():
            answer.put(False)
            return
        window = tk.Toplevel(self.root)
        window.title("Visueller Abgleich – Original (links) / Ausgabedatei (rechts)")
        window.geometry("1140x820")
        bar = ttk.Frame(window)
        bar.pack(fill=tk.X)
        canvas = tk.Canvas(window)
        vertical = ttk.Scrollbar(window, orient=tk.VERTICAL, command=canvas.yview)
        horizontal = ttk.Scrollbar(window, orient=tk.HORIZONTAL, command=canvas.xview)
        canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side=tk.RIGHT, fill=tk.Y)
        horizontal.pack(side=tk.BOTTOM, fill=tk.X)
        canvas.pack(fill=tk.BOTH, expand=True)
        cursor = 0
        visited: set[int] = set()
        label = tk.StringVar()
        render_result: Queue[tuple[int, list]] = Queue()
        images = []
        closed = False
        pending = 0
        closing: bool | None = None

        def close(value: bool) -> None:
            nonlocal closed, closing
            if pending:
                closing = value
                return
            if not closed:
                closed = True
                answer.put(value)
                window.destroy()

        def load_image(index: int) -> None:
            try:
                output = preview_pair(before, after, index)
            except Exception:  # Any render failure means: no approval for this page.
                output = []
            render_result.put((index, output))

        def show(index: int) -> None:
            nonlocal cursor, pending
            if closing is not None or not 0 <= index < pages:
                return
            cursor = index
            pending += 1
            label.set(f"Seite {cursor + 1}/{pages} · {len(visited)} bestätigt · Darstellung lädt")
            mark.state(["disabled"])
            Thread(target=load_image, args=(index,), daemon=True).start()

        def poll() -> None:
            nonlocal images, pending
            if closed:
                return
            if self.cancel.is_set():
                close(False)
                if closed:
                    return
            try:
                index, output = render_result.get_nowait()
                pending -= 1
                if closing is not None and not pending:
                    close(closing)
                    return
                if index == cursor:
                    if not output:
                        label.set("Darstellung fehlgeschlagen; keine Freigabe.")
                    else:
                        canvas.delete("all")
                        images = [ImageTk.PhotoImage(image) for image in output]
                        canvas.create_image(2, 2, anchor=tk.NW, image=images[0])
                        canvas.create_image(12 + images[0].width(), 2, anchor=tk.NW, image=images[1])
                        canvas.configure(scrollregion=canvas.bbox("all"))
                        canvas.yview_moveto(0)
                        mark.state(["!disabled"])
                        label.set(f"Seite {cursor + 1}/{pages} · {len(visited)} bestätigt")
            except Empty:
                pass
            window.after(70, poll)

        def accept_page() -> None:
            visited.add(cursor)
            label.set(f"Seite {cursor + 1}/{pages} · {len(visited)} bestätigt")
            if len(visited) == pages:
                accept.state(["!disabled"])

        ttk.Button(bar, text="Zurück", command=lambda: show(cursor - 1)).pack(side=tk.LEFT)
        ttk.Button(bar, text="Weiter", command=lambda: show(cursor + 1)).pack(side=tk.LEFT)
        mark = ttk.Button(bar, text="Seite inhaltlich gleich", command=accept_page)
        mark.pack(side=tk.LEFT)
        accept = ttk.Button(bar, text="Alle Seiten freigeben", command=lambda: close(True))
        accept.pack(side=tk.LEFT)
        accept.state(["disabled"])
        ttk.Button(bar, text="Nicht freigeben", command=lambda: close(False)).pack(side=tk.LEFT)
        ttk.Label(bar, textvariable=label).pack(side=tk.LEFT, padx=6)
        window.protocol("WM_DELETE_WINDOW", lambda: close(False))
        show(0)
        poll()


def _runtime() -> Path:
    """Locate validation resources independently of the current working directory."""
    if configured := os.environ.get("ERECHNUNG_RESOURCES"):
        return Path(configured).resolve()
    candidates = (Path.cwd() / ".runtime", Path(__file__).resolve().parents[2] / ".runtime")
    return next((path.resolve() for path in candidates if path.is_dir()), candidates[0].resolve())


def main() -> None:
    """Start the local graphical pilot."""
    root = tk.Tk()
    try:
        root_path = app_directory()
        runtime = _runtime()
        Desktop(root, root_path, runtime)
    except (InvoiceError, OSError) as exc:
        messagebox.showerror("Start fehlgeschlagen",
                             str(exc) if isinstance(exc, InvoiceError) else "Lokale Appdaten nicht zugänglich.",
                             parent=root)
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
