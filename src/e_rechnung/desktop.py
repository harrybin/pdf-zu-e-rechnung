"""Tk desktop for local per-invoice confirmation and approved batch export."""

import logging
import re
import sys
import tkinter as tk
import webbrowser
from collections.abc import Callable
from copy import deepcopy
from decimal import Decimal
from importlib.resources import as_file, files
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk
from iso4217 import Currency
from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP, TkinterDnD

from .ai import (
    CopilotAbortError,
    CopilotDeviceCode,
    VisualInput,
    copilot_device_login,
    mapping_diff,
    suggest_visual_batch,
)
from .batch import Canceled, Document, State, check_canceled, chosen, inspect_batch, queue_documents
from .cii import XmlValidator, manifest
from .extract import (
    Box, Candidate, FieldReview, Review, apply_line_defaults, improves_rule, learn, learn_defaults, learn_selected,
    map_region, matches,
    merge_ai_suggestions, proposals, rule_gaps,
)
from .invoice import (
    HEADER, LINE, Draft, FieldRef, FieldValidationError, InvoiceError, Origin, Status, Value, canonical,
)
from .mappings import (
    Mapping, RuleStore, import_bundle, import_mapping, mapping_bundle, mapping_bytes, parse_mapping,
)
from .pdf import (
    PdfTools, VisualReviewResult, app_directory, clear_ignored_text_pages, export, ignored_text_pages,
    local_directory, preview_pair, publish, recover_work,
)
from .preview import PdfPreview
from .runtime import runtime as _runtime
from .runtime import set_windows_app_id as _set_windows_app_id

logger = logging.getLogger(__name__)
EMPTY = FieldReview(Status.MISSING)
EMPTY_GUIDANCE = (
    "Ziehen Sie textbasierte PDFs hierher oder wählen Sie sie aus. "
    "Prüfen Sie die erkannten Werte vor dem Speichern."
)
FIELD_OPTIONS = {
    "BT-3": ("380",),
    "BT-5": tuple(sorted(currency.name for currency in Currency if currency.exponent == 2)),
    "BT-81": ("30", "58"),
    "BT-151": ("S", "Z"),
}


def _sort_key(value: str) -> tuple:
    value = value.strip().casefold()
    if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", value):
        return (0, Decimal(value.replace(",", ".")))
    return (1, tuple(
        (1, int(part)) if part.isdecimal() else (0, part)
        for part in re.split(r"(\d+)", value)
    ))


def _responsive_buttons(
    frame: ttk.Frame, buttons: list[ttk.Button | ttk.Menubutton], horizontal_padding: int = 0,
) -> None:
    columns = 0

    def arrange(event: tk.Event) -> None:
        nonlocal columns
        available = max(1, event.width - horizontal_padding)
        widths = [button.winfo_reqwidth() + 6 for button in buttons]
        for count in range(len(buttons), 0, -1):
            column_widths = [
                max(widths[index::count]) for index in range(count)
            ]
            if sum(column_widths) <= available or count == 1:
                break
        if count == columns:
            return
        columns = count
        for index in range(len(buttons)):
            frame.columnconfigure(index, weight=int(index < count))
        for index, button in enumerate(buttons):
            column = index % count
            span = count - column if index == len(buttons) - 1 else 1
            button.grid(row=index // count, column=column, columnspan=span,
                        padx=3, pady=2, sticky=tk.EW)

    frame.bind("<Configure>", arrange, add="+")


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
        self.ai_signed_in = False
        self.busy_status = tk.StringVar(value="Keine PDFs gewählt.")
        self.info = tk.StringVar(value=EMPTY_GUIDANCE)
        self.info_summary = tk.StringVar(value=EMPTY_GUIDANCE)
        self.info_details = tk.StringVar()
        self.editor_label = tk.StringVar()
        self.value = tk.StringVar()
        self.batch_count = tk.StringVar(value="0 / 50 PDFs")
        self.commands: list[ttk.Button | ttk.Menubutton] = []
        self.workflow_steps: list[tuple[ttk.Frame, ttk.Label, ttk.Label, ttk.Label]] = []
        self.drag_field = ""
        self.drag_ghost: tk.Label | None = None
        self.preview_mappings: list[Mapping] = []
        self.field_sort_column: str | None = None
        self.field_sort_reverse = False
        self._layout()
        if recovered:
            self.busy_status.set(f"{recovered} verwaiste(r) Arbeitsordner mit unbekannten Dateien "
                                 f"in {self.work} bitte manuell prüfen.")
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(70, self._drain)

    def _layout(self) -> None:
        self.root.title("PDF zu E-Rechnung – lokaler EN-16931-Pilot")
        with as_file(files("e_rechnung").joinpath("app-icon.png")) as path:
            self._window_icon = tk.PhotoImage(master=self.root, file=str(path))
            self.root.iconphoto(True, self._window_icon)
        if sys.platform == "win32":
            with as_file(files("e_rechnung").joinpath("app-icon.ico")) as path:
                self.root.iconbitmap(str(path))
                self.root.iconbitmap(default=str(path))
        self.root.geometry("1220x780")
        self.root.minsize(1000, 700)
        self._configure_theme()

        workspace = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        workspace.pack(fill=tk.BOTH, expand=True)
        left = ttk.Frame(workspace, width=450)
        left.pack_propagate(False)
        workspace.add(left, weight=1)
        self.preview = PdfPreview(
            workspace, self._action, self._map_region, self._select_field_row,
            lambda: self._show_preview(self._document()),
        )
        workspace.add(self.preview, weight=1)

        def initial_split(event: tk.Event) -> None:
            if event.width > 100:
                workspace.sashpos(0, event.width // 2)
                workspace.unbind("<Configure>", split_binding)

        split_binding = workspace.bind("<Configure>", initial_split)

        header = ttk.Frame(left, style="Hero.TFrame", padding=(18, 8))
        header.pack(fill=tk.X)
        self._header_icon = self._window_icon.subsample(6, 6)
        ttk.Label(header, image=self._header_icon, style="Hero.TLabel").pack(
            side=tk.LEFT, padx=(0, 10),
        )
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

        workflow = ttk.Frame(left, style="Surface.TFrame", padding=(10, 4))
        workflow.pack(fill=tk.X, padx=14, pady=(10, 8))
        for column in range(3):
            workflow.columnconfigure(column, weight=1, uniform="workflow")
        for column, (number, title, detail) in enumerate((
            ("1", "PDFs auswählen", "Bis zu 50 PDFs pro Stapel"),
            ("2", "Angaben prüfen", "Vorschläge bleiben unbestätigt"),
            ("3", "Vorschau & Speichern", "Werte gemeinsam bestätigen"),
        )):
            self._workflow_step(workflow, column, number, title, detail)

        bar = ttk.Frame(left, style="Surface.TFrame", padding=(10, 7))
        bar.pack(fill=tk.X, padx=14, pady=(0, 8))

        bar_buttons: list[ttk.Button | ttk.Menubutton] = []

        def add_action(label: str, action: Callable[[], None], style: str = "TButton") -> None:
            button = ttk.Button(
                bar, text=label, style=style,
                command=lambda fn=action: self._action(fn),
            )
            bar_buttons.append(button)
            self.commands.append(button)

        add_action("PDFs wählen…", self.open_batch, "Primary.TButton")
        add_action("KI-Zuordnung vorschlagen", self.ai_mapping, "Primary.TButton")
        more = ttk.Menubutton(bar, text="Zuordnungen & Regeln")
        menu = tk.Menu(more, tearoff=False)
        for label, action in (
            ("Zuordnung für diesen Beleg importieren…", self.load_mapping),
            ("Zuordnung dieses Belegs exportieren…", self.export_mapping),
            ("Regeln oder ZIP importieren…", self.import_rules),
            ("Zuordnung und Regeln als ZIP exportieren…", self.export_rules),
            ("Regeln verwalten", self.manage),
            ("Regeln aus bestätigten Feldern…", self.remember),
        ):
            menu.add_command(label=label, command=lambda fn=action: self._action(fn))
        menu.add_separator()
        menu.add_command(label="PDF-Text anzeigen", command=lambda: self._action(self.show_text))
        menu.add_command(label="GitHub Copilot anmelden…",
                         command=lambda: self._action(self.copilot_setup))
        more.configure(menu=menu)
        self.commands.append(more)
        menu.add_command(label="Mehrere Hybrid-PDFs freigeben…",
                         command=lambda: self._action(lambda: self.start_export(False)))
        add_action("E-Rechnung speichern…", self.save_selected, "Primary.TButton")
        self.cancel_button = ttk.Button(bar, text="Abbrechen", command=self.cancel.set)
        bar_buttons.append(self.cancel_button)
        bar_buttons.append(more)
        _responsive_buttons(bar, bar_buttons, horizontal_padding=20)
        guide = ttk.Frame(left)
        guide.pack(fill=tk.X, padx=14)
        guide_header = ttk.Frame(guide)
        guide_header.pack(fill=tk.X)
        self.guide_toggle = ttk.Button(
            guide_header, text="Ablauf & Begriffe anzeigen", command=self._toggle_guide,
        )
        self.guide_toggle.pack(side=tk.RIGHT)
        disclosure = ttk.Label(
            guide_header, text="Ablauf: PDF → optional KI → Werte prüfen → optional Regel → Export.\n"
            "KI: Text, mögliche Seitenbilder und passende Regeln des Stapels gehen an GitHub Copilot.",
            padding=(12, 0),
        )
        disclosure.pack(side=tk.LEFT, fill=tk.X, expand=True)
        disclosure.bind("<Configure>", lambda event: disclosure.configure(
            wraplength=max(1, event.width - 24),
        ))
        self.guide_details = ttk.Label(
            guide, padding=(12, 6), justify=tk.LEFT,
            text=(
                "1. PDF auswählen.  2. Optional KI-Zuordnung vorschlagen oder Felder im PDF "
                "zuordnen.  3. Werte prüfen und bestätigen.  4. Optional Regeln aus bestätigten "
                "Feldern speichern.  5. Gewünschtes Ausgabeformat freigeben.\n"
                "Zuordnung (Mapping): Vorlage für Fundstellen im ausgewählten Beleg; "
                "Vorschläge müssen geprüft werden.\n"
                "Regel: bestätigte Zuordnung, lokal für passende zukünftige Belege gespeichert. "
                "Bestätigte manuelle PDF-Zuordnungen werden als lokale Regeln gespeichert, wenn sie eindeutig sind.\n"
                "Unter »Zuordnungen & Regeln« einzeln als JSON oder zusammen als ZIP "
                "austauschen. Importierte Regeln werden lokal gespeichert und bei passenden "
                "PDFs automatisch als ungeprüfte Vorschau geladen."
            ),
        )
        self.guide_details.bind("<Configure>", lambda event: self.guide_details.configure(
            wraplength=max(1, event.width - 24),
        ))

        self.ai_progress_frame = ttk.Frame(left, padding=(12, 4))
        self.ai_progress_text = tk.StringVar()
        ttk.Label(self.ai_progress_frame, textvariable=self.ai_progress_text).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        self.ai_progress = ttk.Progressbar(
            self.ai_progress_frame, mode="indeterminate", length=160,
        )
        self.ai_progress.pack(side=tk.LEFT)
        listing = ttk.Frame(left, style="Surface.TFrame", padding=(10, 4))
        self.listing = listing
        listing.pack(fill=tk.X, padx=14, pady=(0, 8))
        listing_heading = ttk.Frame(listing, style="Surface.TFrame")
        listing_heading.pack(fill=tk.X, pady=(0, 5))
        self.remove_pdf_button = ttk.Button(
            listing_heading, text="PDF entfernen…", state="disabled",
            command=lambda: self._action(self.remove_document),
        )
        self.remove_pdf_button.pack(side=tk.RIGHT, padx=(8, 0))
        self.commands.append(self.remove_pdf_button)
        ttk.Label(
            listing_heading, textvariable=self.batch_count, style="SectionMeta.TLabel",
        ).pack(side=tk.RIGHT)
        ttk.Label(listing_heading, text="Belegstapel - PDFs hierher ziehen", style="SectionTitle.TLabel").pack(
            side=tk.LEFT
        )
        self.batch = self._tree(listing, (
            ("file", "PDF", 290), ("state", "Status", 125), ("xml", "CII", 110),
            ("pdfa", "PDF/A-3b", 100), ("fidelity", "Inhaltstreue", 120), ("msg", "Hinweis", 350),
        ), 3)
        for target in (listing, listing_heading, *listing_heading.winfo_children(), self.batch,
                       self.preview.canvas):
            target.drop_target_register(DND_FILES)
            target.dnd_bind("<<Drop>>", self._drop_pdfs)
        self.batch.bind("<<TreeviewSelect>>", lambda _: self._show_document())
        self.batch.bind("<Button-3>", self._fidelity_context_menu)
        info_box = ttk.Frame(left, style="Surface.TFrame")
        info_box.pack(fill=tk.X, padx=14, pady=(0, 8))
        info_header = ttk.Frame(info_box, style="Surface.TFrame")
        info_header.pack(fill=tk.X)
        self.info_toggle = ttk.Button(info_header, text="Hinweise anzeigen", command=self._toggle_info)
        self.info_toggle.pack(side=tk.RIGHT, padx=4)
        self.info_summary_label = ttk.Label(
            info_header, textvariable=self.info_summary, style="Info.TLabel",
            wraplength=500, padding=(12, 7),
        )
        self.info_summary_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.info_detail_label = ttk.Label(
            info_box, textvariable=self.info_details, style="Info.TLabel",
            wraplength=500, padding=(12, 7),
        )

        fields = ttk.Frame(left, style="Surface.TFrame", padding=(10, 8))
        fields.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 8))
        fields_heading = ttk.Frame(fields, style="Surface.TFrame")
        fields_heading.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(fields_heading, text="Angaben & Positionen", style="SectionTitle.TLabel").pack(
            side=tk.LEFT
        )
        ttk.Label(
            fields_heading, text="Spalten anklicken zum Sortieren · Quelle und Prüfstatus beachten",
            style="SectionMeta.TLabel",
        ).pack(side=tk.RIGHT)
        fields_table = ttk.Frame(fields, style="Surface.TFrame")
        self.fields = self._tree(fields_table, (
            ("field", "Feld / Position", 230), ("state", "Prüfstatus", 110),
            ("text", "Wert / Vorschlag", 180), ("source", "Herkunft / Seite", 140),
            ("mapping", "Zuordnung", 115),
        ), 6)
        self.fields.tag_configure("invalid", background="#fde9e8", foreground="#8f3535")
        self.field_column_labels = {
            column: self.fields.heading(column, "text") for column in self.fields["columns"]
        }
        for column in self.field_column_labels:
            self.fields.heading(column, command=lambda key=column: self._sort_fields(key))
        self.fields.configure(selectmode="extended")
        self.fields.bind("<<TreeviewSelect>>", lambda _: self._show_field())
        self.fields.bind("<Control-a>", self._select_all_fields)
        self.fields.bind("<Control-A>", self._select_all_fields)
        self.fields.bind("<KeyPress>", self._type_into_field, add="+")
        self.fields.bind("<ButtonPress-1>", self._drag_start, add="+")
        self.fields.bind("<B1-Motion>", self._drag_motion, add="+")
        self.fields.bind("<ButtonRelease-1>", self._drag_release, add="+")
        editor_label = ttk.Label(
            fields, textvariable=self.editor_label, style="SectionMeta.TLabel",
            wraplength=500, padding=(2, 6),
        )
        editor = ttk.Frame(fields, style="Surface.TFrame")
        self.entry = ttk.Combobox(editor, textvariable=self.value, width=48)
        self.entry.pack(fill=tk.X, expand=True)
        self.entry.bind("<Return>", self._confirm_field_on_enter)
        self.entry.bind("<KP_Enter>", self._confirm_field_on_enter)
        actions = ttk.Frame(fields, style="Surface.TFrame")
        field_buttons: list[ttk.Button | ttk.Menubutton] = []
        for label, fn in (
            ("Auswahl bestätigen", self.confirm_field), ("Wert auslassen", self.clear_field),
            ("Position hinzufügen", self.add_line),
            ("Feld im PDF zuordnen", self.start_region_selection),
        ):
            style = "Primary.TButton" if label == "Auswahl bestätigen" else "TButton"
            button = ttk.Button(
                actions, text=label, style=style,
                command=lambda action=fn: self._action(action),
            )
            field_buttons.append(button)
            self.commands.append(button)
        field_more = ttk.Menubutton(actions, text="Weitere Aktionen")
        field_menu = tk.Menu(field_more, tearoff=False)
        for label, fn in (
            ("Alles bestätigen…", self.confirm_unique),
            ("Position entfernen…", self.remove_line),
            ("Regel für Auswahl…", self.remember_field),
            ("Steuerkategorien…", self.show_tax_categories),
        ):
            field_menu.add_command(label=label, command=lambda action=fn: self._action(action))
        field_more.configure(menu=field_menu)
        field_buttons.append(field_more)
        self.commands.append(field_more)
        _responsive_buttons(actions, field_buttons)
        actions.pack(side=tk.BOTTOM, fill=tk.X)
        editor.pack(side=tk.BOTTOM, fill=tk.X)
        editor_label.pack(side=tk.BOTTOM, fill=tk.X)
        fields_table.pack(fill=tk.BOTH, expand=True)
        self._update_workflow()

    def _toggle_info(self) -> None:
        if self.info_detail_label.winfo_manager():
            self.info_detail_label.pack_forget()
            self.info_toggle.configure(text="Hinweise anzeigen")
        else:
            self.info_detail_label.pack(fill=tk.X)
            self.info_toggle.configure(text="Hinweise ausblenden")

    def _toggle_guide(self) -> None:
        if self.guide_details.winfo_manager():
            self.guide_details.pack_forget()
            self.guide_toggle.configure(text="Ablauf & Begriffe anzeigen")
        else:
            self.guide_details.pack(fill=tk.X)
            self.guide_toggle.configure(text="Ablauf & Begriffe ausblenden")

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
        style.configure(".", font=("Segoe UI", 10), foreground=colors["ink"])
        style.configure("TFrame", background=colors["canvas"])
        style.configure(
            "Surface.TFrame", background=colors["surface"], relief="solid",
            borderwidth=1, bordercolor=colors["line"],
        )
        style.configure("Hero.TFrame", background=colors["navy"])
        style.configure("Hero.TLabel", background=colors["navy"])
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
            "Warning.TLabel", background=colors["ambiguous_bg"], foreground=colors["ambiguous_ink"],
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
        style.map("TCombobox", fieldbackground=[
            ("invalid", "!disabled", colors["ambiguous_bg"]),
            *style.map("TCombobox", "fieldbackground"),
        ])
        style.configure(
            "Treeview", background=colors["surface"], fieldbackground=colors["surface"],
            foreground=colors["ink"], rowheight=26, borderwidth=0,
        )
        style.map(
            "Treeview",
            background=[("selected", colors["blue"])],
            foreground=[("selected", "#ffffff")],
        )
        style.map("Invalid.Treeview", background=[("selected", colors["ambiguous_ink"])])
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
                                 font=("Segoe UI", 9))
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
        horizontal = ttk.Scrollbar(parent, orient=tk.HORIZONTAL, command=tree.xview)
        tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        for key, label, width in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=width, stretch=False)
        tree.tag_configure("confirmed", background="#e4f5ef", foreground="#17644f")
        tree.tag_configure("suggested", background="#fff3d8", foreground="#76500b")
        tree.tag_configure("ambiguous", background="#fde9e8", foreground="#8f3535")
        tree.tag_configure("missing", background="#fde9e8", foreground="#8f3535")
        tree.tag_configure("unmapped", background="#fff3d8", foreground="#76500b")
        tree.tag_configure("ready", foreground="#17644f")
        tree.tag_configure("failed", foreground="#8f3535")
        horizontal.pack(side=tk.BOTTOM, fill=tk.X)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        return tree

    def _sort_fields(self, column: str) -> None:
        self.field_sort_reverse = (
            not self.field_sort_reverse if self.field_sort_column == column else False
        )
        self.field_sort_column = column
        for key, label in self.field_column_labels.items():
            marker = (" ▼" if self.field_sort_reverse else " ▲") if key == column else ""
            self.fields.heading(key, text=label + marker)
        self._apply_field_sort()

    def _select_all_fields(self, _event: tk.Event | None = None) -> str:
        items = self.fields.get_children()
        if items:
            self.fields.selection_set(items)
        return "break"

    def _type_into_field(self, event: tk.Event) -> str | None:
        if (len(self.fields.selection()) != 1 or not event.char
                or not event.char.isprintable() or self.entry.instate(["disabled"])):
            return None
        self.value.set(event.char)
        self.entry.focus_set()
        self.entry.icursor(tk.END)
        return "break"

    def _confirm_field_on_enter(self, _event: tk.Event) -> str:
        if self.worker is None and not self.entry.instate(["disabled"]):
            self._action(self.confirm_field)
        return "break"

    def _apply_field_sort(self) -> None:
        if self.field_sort_column is None:
            return
        column = self.field_sort_column
        items = self.fields.get_children()
        populated = [item for item in items if self.fields.set(item, column).strip()]
        empty = [item for item in items if not self.fields.set(item, column).strip()]
        populated.sort(key=lambda item: _sort_key(self.fields.set(item, column)),
                       reverse=self.field_sort_reverse)
        for index, item in enumerate((*populated, *empty)):
            self.fields.move(item, "", index)

    def _action(self, action: Callable[[], None]) -> bool:
        try:
            action()
            return True
        except InvoiceError as exc:
            messagebox.showwarning("Lokale Prüfung", str(exc), parent=self.root)
            if isinstance(exc, FieldValidationError):
                self._focus_validation_field(exc.fields)
        except OSError:
            messagebox.showerror("Lokaler Zugriff", "Datei oder Ordner nicht zugänglich.", parent=self.root)
        return False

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
        self.cancel_button.configure(text="Abbrechen", command=self.cancel.set)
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

    def _drop_pdfs(self, event) -> str:
        def load() -> None:
            try:
                paths = tuple(Path(path) for path in self.root.tk.splitlist(event.data))
            except tk.TclError as exc:
                raise InvoiceError("Die abgelegten Dateien konnten nicht gelesen werden.") from exc
            if not paths or any(path.suffix.casefold() != ".pdf" for path in paths):
                raise InvoiceError("Bitte ausschließlich PDF-Dateien ablegen; keine Datei übernommen.")
            self.load_paths(paths)

        return COPY if self._action(load) else REFUSE_DROP

    def load_paths(self, paths: tuple[Path, ...]) -> None:
        """Start the same inspection path for a concrete file selection."""
        if self.worker is not None:
            raise InvoiceError("Ein Stapel läuft bereits.")
        documents = queue_documents(paths)
        learned = [mapping for _, mapping in self.store.list()]
        imports = [mapping for _, mapping in self.store.pending()]
        preferences = self.store.preferences()
        self.documents = documents
        self._render_batch(0)
        self._run(lambda: inspect_batch(
            documents, learned, self.cancel,
            lambda index, _doc: self.jobs.put(lambda i=index: self._update_row(i, "Einlesen")),
            imports, preferences,
        ))

    def remove_document(self) -> None:
        """Remove the selected document from the batch without touching any files."""
        if self.worker is not None:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        selection = self.batch.selection()
        if not selection:
            raise InvoiceError("Zuerst ein PDF im Belegstapel auswählen.")
        documents = self.documents
        index = int(selection[0])
        if not messagebox.askyesno(
            "PDF aus Belegstapel entfernen",
            f"»{documents[index].path.name}« aus dem Belegstapel entfernen?\n\n"
            "Der Prüfstand dieses Belegs geht verloren. Die Originaldatei bleibt unverändert.",
            parent=self.root,
        ):
            return
        if self.worker is not None or self.documents is not documents:
            raise InvoiceError("Der Belegstapel wurde geändert. Bitte erneut auswählen.")
        documents.pop(index)
        self._render_batch(index)
        if not documents:
            self._show_document()

    def _render_batch(self, selected: int) -> None:
        self.batch.delete(*self.batch.get_children())
        for index, document in enumerate(self.documents):
            values, tags = self._batch_row(document)
            self.batch.insert("", tk.END, iid=str(index), values=values, tags=tags)
        if self.documents:
            item = str(min(selected, len(self.documents) - 1))
            self.batch.selection_set(item)
            self.batch.focus(item)
            self.batch.see(item)
        self._update_workflow()

    def _fidelity_context_menu(self, event) -> None:
        row = self.batch.identify_row(event.y)
        if not row or not row.isdigit():
            return
        index = int(row)
        if not 0 <= index < len(self.documents):
            return
        source = self.documents[index].source
        if source is None:
            return
        try:
            pages = ignored_text_pages(source.path, source.digest, self.work)
        except InvoiceError as exc:
            messagebox.showerror("Vergleichseinstellungen", str(exc), parent=self.root)
            return
        if not pages:
            return
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(
            label=f"Textvergleichsausnahmen zurücksetzen (Seiten {', '.join(map(str, pages))})",
            command=lambda: self._clear_fidelity_exclusions(source.path, source.digest),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _clear_fidelity_exclusions(self, path: Path, digest: str) -> None:
        try:
            clear_ignored_text_pages(path, digest, self.work)
            messagebox.showinfo(
                "Vergleichseinstellungen", "Seitenvergleich prüft für dieses PDF wieder alle Texte.",
                parent=self.root,
            )
        except InvoiceError as exc:
            messagebox.showerror("Vergleichseinstellungen", str(exc), parent=self.root)

    @staticmethod
    def _batch_row(document: Document) -> tuple[tuple[str, ...], tuple[str, ...]]:
        values = (document.path.name, document.state, document.xml,
                  document.pdfa, document.fidelity, document.message)
        tags = (
            ("ready",) if document.state in {State.APPROVABLE, State.EXPORTED} else
            ("failed",) if document.state in {State.FAILED, State.CANCELED} else ()
        )
        return values, tags

    def _update_row(self, index: int, step: str = "") -> None:
        values, tags = self._batch_row(self.documents[index])
        self.batch.item(str(index), values=values, tags=tags)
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
        self.info_summary_label.configure(style="Info.TLabel")
        self.entry["values"] = ()
        self.value.set("")
        self.editor_label.set("")
        selection = self.batch.selection()
        self.remove_pdf_button.state(
            ["!disabled" if selection and self.worker is None else "disabled"]
        )
        self.preview_mappings = []
        if not selection:
            self.info.set(EMPTY_GUIDANCE)
            self.info_summary.set(EMPTY_GUIDANCE)
            self.info_details.set("")
            self.preview.show(None, (), [])
            return
        doc = self.documents[int(selection[0])]
        if doc.review is None:
            self.info.set(doc.message or "Extraktion läuft…")
            self.info_summary.set(self.info.get())
            self.info_details.set("")
            self.preview.show(None, (), [])
            return
        generated = any(
            (value := line.get("BT-126")) is not None and value.source.kind == "generated"
            or any(candidate.source.kind == "generated"
                   for candidate in self._field(doc, index, "BT-126").candidates)
            for index, line in enumerate(doc.draft.lines)
        )
        details = " · ".join((
            *doc.review.notes,
            "Positionsnummern aus der Reihenfolge sind nicht im PDF belegt; bitte prüfen."
            if generated else "",
        )).strip(" ·")
        no_positions = not doc.draft.lines
        if no_positions:
            self.info_summary_label.configure(style="Warning.TLabel")
        self.info_summary.set(
            doc.message + (" · Positionsnummern nicht im PDF belegt." if generated else "")
            + (" · Keine Position vorhanden: Position hinzufügen und prüfen." if no_positions else "")
        )
        self.info_details.set(details)
        self.info.set(" · ".join((doc.message, details)).strip(" ·"))
        self.preview_mappings = [
            rule for rule in ([doc.imported] if doc.imported is not None else
                              [rule for _, rule in self.store.list()])
            if matches(doc.rows, rule)
        ]
        invalid_fields = set(doc.invalid_fields)
        for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
            for key, spec in (HEADER if index == -1 else LINE).items():
                field = self._field(doc, index, key)
                confirmed = values.get(key)
                candidate = field.candidates[0] if field.candidates else None
                origin = confirmed.source if confirmed else candidate.source if candidate else None
                location = (
                    "KI (prüfen)" if origin and origin.kind == "ai" else
                    "Standard (prüfen)" if origin and origin.kind == "default" else
                    "Reihenfolge (nicht im PDF)" if origin and origin.kind == "generated" else
                    f"{origin.kind}, S. {origin.page}" if origin and origin.page else
                    "manuell" if confirmed else ""
                )
                name = f"{key} {spec.label}" if index == -1 else f"Pos. {index + 1}: {key} {spec.label}"
                tag = (
                    "confirmed" if confirmed else
                    "suggested" if field.state == Status.SUGGESTED else
                    "ambiguous" if field.state == Status.AMBIGUOUS else
                    "missing" if spec.required and field.state == Status.MISSING else ""
                )
                mapped = self._has_mapping(index, key)
                invalid = (index, key) in invalid_fields
                tags = (tag,) if tag else ("unmapped",) if not mapped else ()
                if invalid and tag != "missing":
                    status = "prüfen"
                elif confirmed:
                    status = "automatisch (gelernt)" if confirmed.source.kind == "learned" else "bestätigt"
                elif index < 0 and key in doc.ignored:
                    status = "ausgelassen (Regel)" if key in doc.learned_ignored else "ausgelassen"
                else:
                    status = {
                        Status.MISSING: "fehlt" if spec.required else "optional",
                        Status.AMBIGUOUS: "mehrdeutig", Status.SUGGESTED: "Vorschlag",
                        Status.CONFIRMED: "Vorschlag",
                    }[field.state]
                if invalid:
                    tags = ("invalid", "missing") if tag == "missing" else ("invalid",)
                self.fields.insert(
                    "", tk.END, iid=f"{index}:{key}",
                    tags=tags,
                    values=(
                        name, status, confirmed.text if confirmed else candidate.text if candidate else "",
                        location, "zugeordnet" if mapped else "nicht zugeordnet",
                    ),
                )
        self._apply_field_sort()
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

    def _select_field_row(self, field: str) -> None:
        if self.fields.exists(field):
            self.fields.selection_set(field)
            self.fields.see(field)

    def _focus_validation_field(self, fields: tuple[FieldRef, ...]) -> None:
        def select_editor_text(item: str) -> None:
            if self.fields.selection() == (item,):
                self.entry.focus_set()
                self.entry.selection_range(0, tk.END)

        for index, key in fields:
            item = f"{index}:{key}"
            if self.fields.exists(item):
                self._select_field_row(item)
                self.fields.focus(item)
                # The selection event loads the value before the editor text is selected.
                self.root.after_idle(select_editor_text, item)
                return

    def _drag_start(self, event: tk.Event) -> None:
        self.drag_field = self.fields.identify_row(event.y)

    def _drag_motion(self, event: tk.Event) -> None:
        if self.drag_field:
            self.fields.configure(cursor="hand2")
            if self.drag_ghost is None:
                name = self.fields.item(self.drag_field, "values")[0]
                self.drag_ghost = tk.Label(
                    self.root, text=name, background="#e8f1ff", foreground="#17243b",
                    relief=tk.SOLID, borderwidth=1, padx=6, pady=3,
                )
            self.drag_ghost.place(
                x=event.x_root - self.root.winfo_rootx() + 16,
                y=event.y_root - self.root.winfo_rooty() + 16,
            )
            self.drag_ghost.lift()

    def _drag_release(self, event: tk.Event) -> None:
        field, self.drag_field = self.drag_field, ""
        if self.drag_ghost is not None:
            self.drag_ghost.destroy()
            self.drag_ghost = None
        self.fields.configure(cursor="")
        canvas = self.preview.canvas
        x, y = event.x_root - canvas.winfo_rootx(), event.y_root - canvas.winfo_rooty()
        if field and 0 <= x < canvas.winfo_width() and 0 <= y < canvas.winfo_height():
            self.fields.selection_set(field)
            self.preview.focused = field
            self._action(lambda: self.preview.drop(x, y))

    def start_region_selection(self) -> None:
        """Guide the user from a selected field to a PDF text location."""
        doc, index, key = self._selected_field()
        if doc.source is None:
            raise InvoiceError("Zuerst ein PDF mit lesbarem Text auswählen.")
        self.preview.begin_pick(f"{index}:{key}")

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
        review = apply_line_defaults(
            review, doc.rows, (rule for _, rule in self.store.list()), self.store.preferences()
        )
        if index < 0 and not review.header[key].candidates:
            raise InvoiceError("Mapping liefert keinen Wert; Bereich und Format prüfen.")
        doc.imported = mapping
        doc.update_review(review)
        manual = deepcopy(mapping)
        manual["fields"] = {key: mapping["fields"][key]} if index < 0 and key in mapping["fields"] else {}
        manual["lines"] = [
            {**table, "columns": {key: table["columns"][key]}}
            for table in mapping["lines"] if index >= 0 and key in table["columns"]
        ]
        doc.manual_mappings[key] = parse_mapping(mapping_bytes(manual))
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
            field = doc.review.header.get(key, EMPTY)
            default = {
                "BT-3": "380", "BT-5": "EUR", "BT-40": "DE", "BT-55": "DE",
                "BT-81": "58", "BT-115": "0",
            }.get(key)
            if field.state == Status.MISSING and default is not None:
                return FieldReview(Status.SUGGESTED, (
                    Candidate(default, Origin("default"), 0, "Standardannahme, fachlich prüfen"),
                ))
            return field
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
                known = values.get("BT-126")
                other_review = doc.review.lines[other] if other < len(doc.review.lines) else {}
                if (known is not None and known.text == number
                        or any(candidate.text == number for candidate in
                               other_review.get("BT-126", EMPTY).candidates)):
                    return field
            return FieldReview(Status.SUGGESTED, (
                Candidate(number, Origin("generated"), 0, "Reihenfolge; nicht im PDF belegt"),
            ))
        if field.state == Status.MISSING and key in {"BT-130", "BT-151"}:
            rate = doc.draft.lines[index].get("BT-152") if index < len(doc.draft.lines) else None
            rate_field = line.get("BT-152", EMPTY)
            if key == "BT-151" and (
                rate is not None and rate.text == "0"
                or rate is None and any(candidate.text == "0" for candidate in rate_field.candidates)
            ):
                return field
            value = "HUR" if key == "BT-130" else "S"
            return FieldReview(Status.SUGGESTED, (
                Candidate(value, Origin("default"), 0, "Standardannahme, fachlich prüfen"),
            ))
        return field

    def _selected_field(self) -> tuple[Document, int, str]:
        doc = self._document()
        selected = self.fields.selection()
        if not selected:
            raise InvoiceError("Zuerst ein Feld auswählen.")
        if len(selected) != 1:
            raise InvoiceError("Für diese Aktion genau ein Feld auswählen.")
        index, key = selected[0].split(":")
        return doc, int(index), key

    def _show_field(self) -> None:
        selection = self.fields.selection()
        invalid = len(selection) == 1 and self.fields.tag_has("invalid", selection[0])
        self.fields.configure(style="Invalid.Treeview" if invalid else "Treeview")
        self.entry.state(["invalid" if invalid else "!invalid"])
        if self.preview.pick_field and selection != (self.preview.pick_field,):
            self.preview.cancel_pick()
        if not selection:
            self.entry.configure(state="normal")
            return
        if len(selection) > 1:
            fields = [
                (int(index), key, (HEADER if int(index) < 0 else LINE)[key])
                for item in selection for index, key in [item.split(":")]
            ]
            if len({spec.parser for _, _, spec in fields}) == 1:
                self.entry.configure(state="normal", values=())
                existing = [
                    (self._document().draft.header if index < 0
                     else self._document().draft.lines[index]).get(key)
                    for index, key, _ in fields
                ]
                self.value.set(existing[0].text if existing[0] is not None and all(
                    value is not None and value.text == existing[0].text for value in existing
                ) else "")
                self.editor_label.set(
                    f"{len(selection)} Felder ausgewählt. Gemeinsamen Wert eingeben und "
                    "bestätigen; ohne Eingabe werden nur eindeutige Vorschläge bestätigt."
                )
            else:
                self.entry.configure(state="disabled", values=())
                self.value.set("")
                self.editor_label.set(
                    f"{len(selection)} Felder mit unterschiedlichen Feldtypen ausgewählt. "
                    "Nur eindeutige Vorschläge werden bestätigt."
                )
            self._show_preview(self._document())
            return
        self.entry.configure(state="normal")
        doc, index, key = self._selected_field()
        values = doc.draft.header if index < 0 else doc.draft.lines[index]
        field = self._field(doc, index, key)
        self.entry["values"] = tuple(dict.fromkeys((
            *(candidate.text for candidate in field.candidates),
            *FIELD_OPTIONS.get(key, ()),
        )))
        self.value.set(values[key].text if key in values else (
            field.candidates[0].text if field.state == Status.SUGGESTED else ""
        ))
        sources = []
        for candidate in field.candidates[:4]:
            if candidate.source.kind == "ai":
                sources.append(f"{candidate.text} / KI-Vorschlag, ohne PDF-Fundstelle")
                continue
            if candidate.source.kind == "default":
                sources.append(f"{candidate.text} / Standardannahme, ohne PDF-Fundstelle")
                continue
            if candidate.source.kind == "generated":
                sources.append(f"{candidate.text} / aus Reihenfolge; nicht im PDF sichtbar")
                continue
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
        selected = self.fields.selection()
        if len(selected) > 1:
            doc = self._document()
            entered = self.value.get().strip()
            if entered:
                fields = [
                    (int(index), key, (HEADER if int(index) < 0 else LINE)[key])
                    for item in selected for index, key in [item.split(":")]
                ]
                parsers = {spec.parser for _, _, spec in fields}
                if len(parsers) != 1:
                    raise InvoiceError("Für eine gemeinsame Eingabe gleichartige Feldtypen auswählen.")
                try:
                    value = canonical(entered, next(iter(parsers)))
                except ValueError as exc:
                    raise InvoiceError("Eingabeformat für die ausgewählten Felder prüfen.") from exc
                updates = []
                for index, key, _ in fields:
                    values = doc.draft.header if index < 0 else doc.draft.lines[index]
                    updates.append((index, values, key, chosen(value, self._field(doc, index, key))))
                for index, values, key, confirmed in updates:
                    values[key] = confirmed
                    if index < 0:
                        doc.ignored.discard(key)
                        doc.learned_ignored.discard(key)
                        doc.empty_ignored.discard(key)
                self._draft_changed(doc)
                self.fields.selection_set(selected)
                self._learn_confirmed_edits(doc, [(index, key) for index, _, key, _ in updates])
                return
            updates = []
            omitted = set()
            for item in selected:
                index_text, key = item.split(":")
                index = int(index_text)
                values = doc.draft.header if index < 0 else doc.draft.lines[index]
                if key in values:
                    continue
                field = self._field(doc, index, key)
                if index < 0 and not HEADER[key].required and not field.candidates:
                    omitted.add(key)
                    continue
                if field.state != Status.SUGGESTED or len(field.candidates) != 1:
                    raise InvoiceError(
                        f"{key}: Nur eindeutige Vorschläge gemeinsam bestätigen; "
                        "fehlende oder mehrdeutige Felder einzeln prüfen."
                    )
                updates.append((index, values, key, chosen(field.candidates[0].text, field)))
            for index, values, key, value in updates:
                values[key] = value
                if index < 0:
                    doc.ignored.discard(key)
                    doc.learned_ignored.discard(key)
                    doc.empty_ignored.discard(key)
            new_omissions = omitted - doc.ignored
            doc.ignored.update(omitted)
            doc.empty_ignored.update(omitted)
            if updates or new_omissions:
                self._draft_changed(doc)
                self.fields.selection_set(selected)
                self._learn_confirmed_edits(doc, [(index, key) for index, _, key, _ in updates])
            else:
                self.busy_status.set("Keine offenen Felder zum Bestätigen oder Auslassen.")
            return
        doc, index, key = self._selected_field()
        values = doc.draft.header if index < 0 else doc.draft.lines[index]
        field = self._field(doc, index, key)
        if (index < 0 and not HEADER[key].required and key not in values
                and not field.candidates and not self.value.get().strip()):
            if key not in doc.ignored:
                doc.ignored.add(key)
                doc.empty_ignored.add(key)
                self._draft_changed(doc, f"{index}:{key}")
            self.busy_status.set("Optionales Feld ohne Wert ausgelassen.")
            return
        try:
            value = canonical(self.value.get(), (HEADER if index < 0 else LINE)[key].parser)
        except ValueError as exc:
            raise InvoiceError(f"{key}: Eingabeformat prüfen.") from exc
        values[key] = chosen(value, field)
        if index < 0:
            doc.ignored.discard(key)
            doc.learned_ignored.discard(key)
            doc.empty_ignored.discard(key)
        self._draft_changed(doc, f"{index}:{key}")
        self._learn_confirmed_edits(doc, [(index, key)])

    def _learn_confirmed_edits(self, doc: Document, updated: list[tuple[int, str]]) -> None:
        if doc.review is None or doc.source is None:
            return
        eligible: dict[str, tuple[int, Mapping | None]] = {}
        for index, key in updated:
            values = doc.draft.header if index < 0 else doc.draft.lines[index]
            value = values[key]
            manual = doc.manual_mappings.get(key)
            if manual is not None or value.source.kind == "manual":
                eligible.setdefault(key, (index, manual))
        if not eligible:
            return
        doc.source.unchanged()
        messages = []
        saved = []
        pending = []
        for key, (index, manual) in sorted(eligible.items()):
            try:
                rule = learn_selected(doc.rows, doc.review, doc.draft, manual, [(index, key)])
            except InvoiceError:
                pending.append(key)
                continue
            self.store.remember(rule)
            saved.append(key)
        if saved:
            messages.append("Lokal als Regel gespeichert: " + ", ".join(saved) + ".")
        if pending:
            messages.append("Nur für diesen Beleg bestätigt, keine eindeutige Regel: " + ", ".join(pending) + ".")
        self.busy_status.set(" ".join(messages))

    def clear_field(self) -> None:
        """Clear a field without confirming or learning the displayed proposal."""
        selected = self.fields.selection()
        if not selected:
            raise InvoiceError("Zuerst ein Feld auswählen.")
        doc = self._document()
        for item in selected:
            index_text, key = item.split(":")
            index = int(index_text)
            (doc.draft.header if index < 0 else doc.draft.lines[index]).pop(key, None)
            if index < 0:
                doc.ignored.add(key)
                doc.learned_ignored.discard(key)
                doc.empty_ignored.discard(key)
        self._draft_changed(doc, selected[0] if len(selected) == 1 else None)
        if len(selected) > 1:
            self.fields.selection_set(selected)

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
                    updates.append((index, values, key, chosen(field.candidates[0].text, field)))
        if not updates:
            self.busy_status.set("Keine offenen eindeutigen Vorschläge vorhanden.")
            return
        if self._confirm_suggestions([
            (index, key, value.text) for index, _, key, value in updates
        ]):
            for _, values, key, value in updates:
                values[key] = value
            self._draft_changed(doc)
            self._learn_confirmed_edits(doc, [(index, key) for index, _, key, _ in updates])

    def _confirm_suggestions(self, suggestions: list[tuple[int, str, str]]) -> bool:
        window = tk.Toplevel(self.root)
        window.title("Eindeutige Vorschläge prüfen")
        window.geometry("760x480")
        window.transient(self.root)
        window.grab_set()
        ttk.Label(
            window, text=f"{len(suggestions)} eindeutige Vorschläge für dieses PDF prüfen:",
            padding=8,
        ).pack(fill=tk.X)
        frame = ttk.Frame(window, padding=8)
        frame.pack(fill=tk.BOTH, expand=True)
        table = self._tree(frame, (
            ("field", "Feld / Position", 340), ("value", "Vorschlag", 360),
        ), 12)
        for index, key, value in suggestions:
            label = (HEADER if index < 0 else LINE)[key].label
            prefix = "" if index < 0 else f"Pos. {index + 1}: "
            table.insert("", tk.END, values=(f"{prefix}{key} {label}", value))
        accepted = False

        def accept() -> None:
            nonlocal accepted
            accepted = True
            window.destroy()

        actions = ttk.Frame(window, padding=8)
        actions.pack(fill=tk.X)
        ttk.Button(actions, text="Vorschläge bestätigen", command=accept).pack(side=tk.LEFT)
        ttk.Button(actions, text="Abbrechen", command=window.destroy).pack(side=tk.LEFT, padx=4)
        self.root.wait_window(window)
        return accepted

    def add_line(self) -> None:
        """Add one unconfirmed position for a row not segmented automatically."""
        doc = self._document()
        if len(doc.draft.lines) >= 500:
            raise InvoiceError("Höchstens 500 Positionen im Pilot.")
        if doc.review is not None:
            rules = [rule for _, rule in self.store.list()]
            if doc.imported is not None:
                rules.append(doc.imported)
            review = Review(
                doc.review.header,
                (*doc.review.lines, *({} for _ in range(len(doc.draft.lines) + 1 - len(doc.review.lines)))),
                doc.review.notes,
            )
            doc.update_review(apply_line_defaults(review, doc.rows, rules, self.store.preferences()))
        doc.draft = Draft(doc.draft.header, (*doc.draft.lines, {}))
        self._draft_changed(doc, f"{len(doc.draft.lines) - 1}:BT-126")

    def remove_line(self) -> None:
        """Explicitly remove a position and its aligned proposal, if present."""
        selected = self.fields.selection()
        if not selected:
            raise InvoiceError("Felder der zu entfernenden Position auswählen.")
        doc = self._document()
        positions = set()
        for item in selected:
            index_text, _ = item.split(":")
            index = int(index_text)
            if index < 0:
                raise InvoiceError("Nur Positionsfelder zum Entfernen auswählen.")
            if index >= len(doc.draft.lines):
                raise InvoiceError("Ausgewählte Position nicht mehr vorhanden; Beleg neu laden.")
            positions.add(index)
        ordered = sorted(positions)
        label = "Position" if len(ordered) == 1 else "Positionen"
        numbers = ", ".join(str(index + 1) for index in ordered)
        if messagebox.askyesno(
            "Position entfernen", f"{label} {numbers} entfernen?", parent=self.root
        ):
            doc.draft = Draft(
                doc.draft.header,
                tuple(line for index, line in enumerate(doc.draft.lines) if index not in positions),
            )
            if doc.review is not None:
                old = doc.review
                doc.review = type(old)(
                    old.header,
                    tuple(line for index, line in enumerate(old.lines) if index not in positions),
                    old.notes,
                )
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

    def show_tax_categories(self) -> None:
        messagebox.showinfo(
            "Steuerkategorien",
            "S – Standard rate: über 0 %, z. B. 19 % oder 7 %; reguläre und ermäßigte Umsätze.\n\n"
            "Z – Zero rated: 0 %; steuerpflichtige Umsätze zum Nullsatz, z. B. bestimmte Solaranlagen.\n\n"
            "E – Exempt from tax: 0 %; steuerbefreite Umsätze, z. B. Kleinunternehmer oder Ärzte.\n\n"
            "AE – Reverse Charge: 0 %; Umkehr der Steuerschuldnerschaft, z. B. bestimmte Bauleistungen.\n\n"
            "K – Intra-community: 0 %; steuerfreie innergemeinschaftliche Lieferung.\n\n"
            "Der Pilot unterstützt beim Export nur S und Z. E, AE und K sind nicht freigabefähig. "
            "Ein Nullsatz allein bestimmt nicht die richtige Steuerkategorie.",
            parent=self.root,
        )

    def load_mapping(self) -> None:
        """Bind an imported mapping preview only to the selected document."""
        doc = self._document()
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")], parent=self.root)
        if not path:
            return
        mapping = import_mapping(Path(path))
        self._apply_imported_mapping(doc, mapping)

    def _apply_imported_mapping(self, doc: Document, mapping: Mapping) -> None:
        if any(doc.draft.header) or any(doc.draft.lines):
            if not messagebox.askyesno("Vorschau ersetzt Angaben",
                                      "Neue Vorschau laden und die bisherigen Eingaben verwerfen?",
                                      parent=self.root):
                return
        learned = [rule for _, rule in self.store.list()]
        review = proposals(doc.rows, learned, mapping, self.store.preferences())
        doc.imported = mapping
        doc.apply_review(review)
        doc.apply_omission_rules(learned)
        self._draft_changed(doc)

    def _export_mapping_file(self, payload: bytes, suffix: str) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=suffix, filetypes=[(suffix.upper()[1:], f"*{suffix}")],
            parent=self.root,
        )
        if not path:
            return
        destination = Path(path)
        if destination.suffix.lower() != suffix:
            raise InvoiceError(f"Bitte eine {suffix}-Datei wählen.")
        publish(payload, destination, None, lambda: None, self.work)
        self.busy_status.set("Zuordnung lokal exportiert; bestehende Dateien bleiben unverändert.")

    def export_mapping(self) -> None:
        """Export the current unconfirmed mapping preview as JSON."""
        mapping = self._document().imported
        if mapping is None:
            raise InvoiceError("Für dieses PDF ist keine Mapping-Vorschau vorhanden.")
        self._export_mapping_file(mapping_bytes(mapping), ".json")

    def import_rules(self) -> None:
        """Stage a JSON rule or exchange archive without trusting its contents."""
        path = filedialog.askopenfilename(
            filetypes=[("Mapping oder Regelarchiv", "*.json *.zip")], parent=self.root,
        )
        if not path:
            return
        source = Path(path)
        if source.suffix.lower() == ".json":
            mappings = [import_mapping(source)]
        elif source.suffix.lower() == ".zip":
            preview, rules = import_bundle(source)
            mappings = ([preview] if preview else []) + rules
        else:
            raise InvoiceError("Bitte eine JSON- oder ZIP-Datei auswählen.")
        count = self.store.stage(mappings)
        self.busy_status.set(
            "Importe lokal gespeichert; passende PDFs erhalten sie künftig als ungeprüfte Vorschau."
        )
        messagebox.showinfo(
            "Import gespeichert",
            f"{count} neue Zuordnungen im Benutzerverzeichnis gespeichert. "
            "Ab dem nächsten Einlesen werden sie bei passendem Aussteller automatisch als "
            "ungeprüfte Vorschau geladen; Werte bleiben bis zur Bestätigung offen. "
            "Unter »Regeln verwalten« lassen sie sich prüfen oder entfernen.",
            parent=self.root,
        )

    def export_rules(self) -> None:
        """Export the selected preview and current stored rules in one ZIP archive."""
        selected = self.batch.selection()
        preview = self.documents[int(selected[0])].imported if selected else None
        rules = [mapping for _, mapping in (*self.store.list(), *self.store.pending())]
        self._export_mapping_file(mapping_bundle(preview, rules), ".zip")

    def remember(self, replace: str | None = None) -> None:
        """Persist only layout rules after separate explicit consent."""
        doc = self._document()
        if doc.review is None:
            return
        omitted = self._learnable_omissions(doc)
        mapping = learn(doc.rows, doc.review, doc.draft, doc.imported,
                        confirmed_only=True, omitted=omitted)
        improvement = False
        if replace is None and doc.imported is not None:
            existing = self.store.list()
            same_layout = [(key, previous) for key, previous in existing
                           if previous["selector"] == mapping["selector"]]
            if len(same_layout) == 1 and all(previous != mapping for _, previous in existing):
                key, previous = same_layout[0]
                if improves_rule(previous, mapping, (item.rows for item in self.documents if item.review)):
                    replace, improvement = key, True
        action = "Gewählte Regel durch das aktuelle Layout ersetzen?" if replace else (
            "Bestätigte Layoutregeln und den Ausstelleranker lokal speichern?"
        )
        if improvement:
            action = ("Geprüfte Verbesserung als neue Version speichern? Auf den passenden "
                      "Belegen im aktuellen Stapel werden mehr Felder eindeutig erkannt, "
                      "ohne bisherige eindeutige Ergebnisse zu ändern.")
        if messagebox.askyesno("Zuordnung lokal merken", action + " "
                              f"{len(mapping['fields'])} Kopffelder und "
                              f"{sum(len(table['columns']) for table in mapping['lines'])} "
                              f"Positionsspalten und {len(mapping.get('omitted', []))} "
                              "Auslassungen werden gespeichert. Nicht bestätigte oder nicht "
                              "eindeutig zugeordnete Felder bleiben ausgeschlossen. "
                              "Rechnungsnummern, Beträge und Entwürfe werden nicht gespeichert.",
                              parent=self.root):
            self.store.remember(mapping, replace=replace)
            self.busy_status.set("Layoutregel lokal gemerkt.")

    def remember_field(self) -> None:
        """Store selected layout rules and explicitly approved standard values."""
        doc = self._document()
        if doc.review is None:
            raise InvoiceError("Zuerst ein PDF mit lesbarem Text auswählen.")
        selected = [(int(index), key) for item in self.fields.selection()
                    for index, key in [item.split(":")]]
        default_selected = [item for item in selected if item[1] in {"BT-3", "BT-152"}]
        layout_selected = [item for item in selected if item not in default_selected]
        if default_selected:
            defaults = learn_defaults(doc.rows, doc.draft, default_selected)
            if layout_selected:
                mapping = learn_selected(
                    doc.rows, doc.review, doc.draft, doc.imported, layout_selected,
                    self._learnable_omissions(doc),
                )
                if mapping["selector"]["issuer"] != defaults["selector"]["issuer"]:
                    raise InvoiceError("Ausgewählte Regeln haben unterschiedliche Ausstelleranker.")
                mapping["defaults"] = defaults["defaults"]
                mapping = parse_mapping(mapping_bytes(mapping))
            else:
                mapping = defaults
        else:
            mapping = learn_selected(doc.rows, doc.review, doc.draft, doc.imported, selected,
                                     self._learnable_omissions(doc))
        names = [
            f"{'Pos. ' + str(index + 1) + ': ' if index >= 0 else ''}"
            f"{key} {(HEADER if index < 0 else LINE)[key].label}"
            for index, key in selected
        ]
        if messagebox.askyesno(
            "Ausgewählte Regeln lokal merken",
            f"Regeln für folgende Felder und den Ausstelleranker lokal speichern?\n\n"
            f"{chr(10).join(names)}\n\n"
            + (
                "Ausgewählte Standardwerte: " + ", ".join(
                    f"{key} = {value}" for key, value in mapping.get("defaults", {}).items()
                ) + ". Sie werden später nur als Vorschlag angezeigt."
                if mapping.get("defaults") else "Rechnungswerte werden nicht gespeichert."
            ),
            parent=self.root,
        ):
            self.store.remember(mapping)
            self.busy_status.set(f"Regel für {len(selected)} ausgewählte Felder lokal gemerkt.")

    @staticmethod
    def _learnable_omissions(doc: Document) -> set[str]:
        if doc.review is None:
            return set()
        return {
            key for key in doc.ignored if key in HEADER and not HEADER[key].required
            and key not in doc.draft.header and not doc.review.header.get(key, EMPTY).candidates
        }

    def manage(self) -> None:
        """Compare, restore and remove local rule revisions."""
        rules = self.store.list()
        window = tk.Toplevel(self.root)
        window.title("Gespeicherte Regeln")
        window.geometry("1100x700")
        listing = ttk.Frame(window)
        listing.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(listing, highlightthickness=0)
        scrollbar = ttk.Scrollbar(listing, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        content = ttk.Frame(canvas)
        content_window = canvas.create_window((0, 0), window=content, anchor=tk.NW)
        content.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(content_window, width=event.width))
        retention = tk.StringVar(value=str(self.store.retention()))
        setting = ttk.Frame(content, padding=8)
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
        imports = self.store.pending()
        if imports:
            pending = ttk.LabelFrame(content, text="Importe – ungeprüft", padding=6)
            pending.pack(fill=tk.X, padx=8, pady=4)
            for key, mapping in imports:
                row = ttk.Frame(pending)
                row.pack(fill=tk.X)
                ttk.Label(row, text=f"{mapping['selector']['issuer']['text']} · {key[:12]}").pack(
                    side=tk.LEFT
                )

                def preview_import(candidate=mapping) -> None:
                    self._action(lambda: self._apply_imported_mapping(self._document(), candidate))

                def remove_import(import_key=key) -> None:
                    if messagebox.askyesno("Import entfernen", "Ungeprüften Import entfernen?",
                                           parent=window):
                        self.store.remove_pending(import_key)
                        window.destroy()
                        self.manage()

                ttk.Button(row, text="Im PDF prüfen…", command=preview_import).pack(side=tk.LEFT, padx=4)
                ttk.Button(row, text="Import entfernen…", command=remove_import).pack(side=tk.LEFT, padx=4)
        for key, mapping in rules:
            versions = self.store.versions(key)
            group = ttk.LabelFrame(
                content,
                text=f"{mapping['selector']['issuer']['text']} · {key[:12]} "
                     f"· {len(versions)} Version(en)",
                padding=6,
            )
            group.pack(fill=tk.X, padx=8, pady=4)
            ttk.Button(
                group, text="JSON exportieren…",
                command=lambda candidate=mapping: self._action(
                    lambda: self._export_mapping_file(mapping_bytes(candidate), ".json")
                ),
            ).pack(side=tk.LEFT, padx=4)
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
            ttk.Label(content, text="Keine bestätigten Layoutregeln gespeichert.").pack(
                padx=10, pady=10
            )

    def ai_mapping(self) -> None:
        """Create separate, unconfirmed proposals in bounded shared contexts."""
        if self.worker is not None:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        relevant = [mapping for _, mapping in self.store.list()]
        inputs = [
            (doc, VisualInput(source, doc.rows, tuple(
                mapping for mapping in (*doc.manual_mappings.values(), *relevant)
                if matches(doc.rows, mapping)
            )))
            for doc in self.documents if (source := doc.source) is not None and doc.review is not None
        ]
        if not inputs:
            raise InvoiceError("Zuerst mindestens ein PDF mit lesbarem Text laden.")
        skipped = len(self.documents) - len(inputs)
        if not messagebox.askyesno(
            "KI-Zuordnung für den Stapel",
            f"Text und, wenn das Modell es unterstützt, Seitenbilder von {len(inputs)} geprüften "
            "PDFs sowie passende Regeln in Teilstapeln von höchstens 5 PDFs an GitHub Copilot senden? "
            f"Nicht verarbeitbare PDFs: {skipped}. Nur zustimmen, wenn diese Übertragung zulässig ist.",
            parent=self.root,
        ):
            return
        self.busy_status.set("KI-Zuordnung für den Stapel läuft…")
        self.cancel_button.configure(
            text="KI-Aufruf abbrechen", command=self._cancel_ai_mapping,
        )
        self.ai_progress_text.set("KI-Mapping wird gestartet…")
        self.ai_progress_frame.pack(fill=tk.X, padx=14, before=self.listing)
        self.ai_progress.start(12)

        def task() -> None:
            try:
                suggestions = suggest_visual_batch(
                    tuple(item for _, item in inputs), self.cancel,
                    lambda text: self.jobs.put(lambda: self.ai_progress_text.set(text)),
                )
            except InvoiceError as exc:
                if not self.cancel.is_set() or isinstance(exc, CopilotAbortError):
                    self.jobs.put(lambda error=str(exc): self._ai_error(error))
                return
            failures = []
            proposed = 0
            # Every batch rule is replayed locally on every PDF; the best-covering rule wins.
            pool = list({mapping_bytes(s.mapping): s.mapping for s in suggestions
                         if not isinstance(s, InvoiceError) and s.mapping is not None}.values())
            for index, ((doc, item), suggestion) in enumerate(zip(inputs, suggestions, strict=True), 1):
                if self.cancel.is_set():
                    return
                try:
                    if isinstance(suggestion, InvoiceError):
                        raise suggestion
                    item.source.unchanged()
                    own = mapping_bytes(suggestion.mapping) if suggestion.mapping is not None else None
                    scored = sorted(
                        (gaps, mapping_bytes(candidate) != own, position, candidate)
                        for position, candidate in enumerate(pool)
                        if (gaps := rule_gaps(doc.rows, candidate)) is not None
                    )
                    mapping = scored[0][3] if scored else doc.imported
                    review = proposals(doc.rows, relevant, mapping, self.store.preferences())
                    notes = list(review.notes)
                    if not scored:
                        notes.append("KI-Mapping passt nicht eindeutig und wurde nicht übernommen."
                                     if own is not None else
                                     "KI lieferte keine wiederverwendbare Layoutregel für dieses PDF.")
                    else:
                        if scored[0][1]:
                            notes.append("Regel eines anderen Stapel-PDFs deckt dieses PDF besser ab.")
                        notes.append(f"Lokaler Regeltest ohne KI-Feldwerte: {scored[0][0]} "
                                     "Pflichtangabe(n) nicht eindeutig." if scored[0][0] else
                                     "Lokaler Regeltest: Regel findet alle Pflichtangaben ohne KI.")
                    if any(doc.draft.lines) and doc.review is not None:
                        notes.append("Bestehende Positionen bleiben unverändert; KI-Tabelle prüfen.")
                        review = Review(review.header, doc.review.lines, review.notes)
                    review = merge_ai_suggestions(
                        Review(review.header, review.lines, tuple(notes)),
                        doc.draft, suggestion.header, suggestion.lines, suggestion.common_line,
                    )
                    review = apply_line_defaults(
                        review, doc.rows, [*relevant, *([mapping] if mapping is not None else [])],
                        self.store.preferences(),
                    )
                except InvoiceError as exc:
                    failures.append(f"Stapelbeleg {index}: {exc}")
                    continue
                proposed += 1
                self.jobs.put(lambda d=doc, m=mapping, r=review: self._apply_ai_mapping(d, m, r))
            self.jobs.put(lambda: self.busy_status.set(
                f"KI-Vorschläge für {proposed} von {len(inputs)} geprüften PDFs; {skipped} nicht verarbeitet."
            ))
            if failures:
                self.jobs.put(lambda: self._ai_error("\n".join(failures)))
        def guarded_task() -> None:
            try:
                task()
            finally:
                self.jobs.put(self._finish_ai_progress)
        self._run(guarded_task)

    def _cancel_ai_mapping(self) -> None:
        self.cancel.set()
        self.busy_status.set("KI-Aufruf wird abgebrochen…")

    def _finish_ai_progress(self) -> None:
        self.ai_progress.stop()
        self.ai_progress_frame.pack_forget()

    def _apply_ai_mapping(self, doc: Document, mapping: Mapping | None, review: Review) -> None:
        if doc not in self.documents or doc.review is None:
            return
        if not any(doc.draft.lines):
            doc.draft = Draft(doc.draft.header, tuple({} for _ in review.lines))
        doc.update_review(review)
        doc.imported = mapping
        self._draft_changed(doc)

    def copilot_setup(self) -> None:
        """Provide optional Copilot account setup."""
        if self.worker is not None:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        window = tk.Toplevel(self.root)
        window.title("GitHub Copilot einrichten")
        window.transient(self.root)
        window.grab_set()
        ttk.Label(
            window,
            text=("Bei Bedarf bei GitHub anmelden. Das KI-Mapping startet direkt "
                  "über den Hauptbutton und sendet PDF-Text und mögliche Seitenbilder an GitHub Copilot."),
            wraplength=650,
            justify=tk.LEFT,
        ).grid(row=0, column=0, columnspan=3, sticky=tk.W, padx=8, pady=8)
        status = tk.StringVar()
        ttk.Label(window, textvariable=status).grid(
            row=1, column=0, columnspan=2, sticky=tk.W, padx=8, pady=4
        )
        window.columnconfigure(1, weight=1)

        def update_status() -> None:
            status.set(
                "GitHub-Konto im Copilot SDK angemeldet"
                if self.ai_signed_in else "GitHub-Anmeldung wird vom Copilot SDK verwaltet."
            )
            login_button.state(["!disabled"])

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
                if window.winfo_exists():
                    update_status()
                self.busy_status.set("GitHub-Anmeldung im Copilot SDK abgeschlossen.")

            def fail_login(error: str) -> None:
                if auth_window.winfo_exists():
                    auth_window.destroy()
                if window.winfo_exists():
                    update_status()
                    self._ai_error(error)

            def finish_cancel() -> None:
                if auth_window.winfo_exists():
                    auth_window.destroy()
                if window.winfo_exists():
                    update_status()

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
                        self.jobs.put(finish_cancel)

            login_button.state(["disabled"])
            self._run(task)

        login_button = ttk.Button(window, text="Mit GitHub anmelden…", command=login_github)
        login_button.grid(row=1, column=2, padx=8, pady=4, sticky=tk.E)
        update_status()

    def _ai_error(self, message: str) -> None:
        messagebox.showwarning("KI-Regelvorschlag", message, parent=self.root)

    def save_selected(self) -> None:
        """Review and release the selected document in one explicit confirmation."""
        doc = self._document()
        if self.worker is not None:
            raise InvoiceError("Zuerst den laufenden Vorgang beenden.")
        if doc.state == State.EXPORTED:
            raise InvoiceError("Dieser Beleg wurde bereits exportiert. Für einen neuen Export erneut laden.")
        rows, updates = self._save_preview(doc)
        if not self._confirm_save_preview(doc, rows):
            return
        for index, key, value in updates:
            values = doc.draft.header if index < 0 else doc.draft.lines[index]
            values[key] = value
        self._draft_changed(doc)
        if doc.state != State.APPROVABLE:
            message = "Noch nicht speicherbar: " + doc.message
            if not doc.draft.lines:
                message += " Bitte eine Position hinzufügen und prüfen."
            if doc.invalid_fields:
                raise FieldValidationError(message, *doc.invalid_fields)
            raise InvoiceError(message)
        tools = PdfTools.discover(self.runtime)
        result = filedialog.askdirectory(parent=self.root)
        if not result:
            return
        destination = local_directory(Path(result))
        index = self.documents.index(doc)
        self._run(lambda: self._export_all([(index, doc)], destination, tools, False))

    def _save_preview(
        self, doc: Document,
    ) -> tuple[list[tuple[str, str, str]], list[tuple[int, str, Value]]]:
        """Collect the exact values to display and the unconfirmed unique proposals."""
        rows = []
        updates = []
        origins = {
            "learned": "gelernte Regel", "imported": "importierte Regel",
            "label": "PDF-Fundstelle", "manual": "manuell", "ai": "KI-Vorschlag",
            "default": "Standardannahme", "generated": "Zeilenreihenfolge, nicht im PDF",
        }
        for index, values in [(-1, doc.draft.header), *enumerate(doc.draft.lines)]:
            for key, spec in (HEADER if index < 0 else LINE).items():
                label = f"{'Pos. ' + str(index + 1) + ': ' if index >= 0 else ''}{key} {spec.label}"
                field = self._field(doc, index, key)
                if key in values:
                    value = values[key]
                    rows.append((label, value.text, f"bestätigt · {origins[value.source.kind]}"))
                elif index < 0 and key in doc.ignored:
                    rows.append((label, "—", "ausgelassen"))
                elif field.state == Status.SUGGESTED and len(field.candidates) == 1:
                    candidate = field.candidates[0]
                    updates.append((index, key, chosen(candidate.text, field)))
                    rows.append((label, candidate.text, f"prüfen · {origins[candidate.source.kind]}"))
                elif field.state == Status.AMBIGUOUS or field.candidates:
                    rows.append((label, " / ".join(candidate.text for candidate in field.candidates),
                                 "mehrdeutig · einzeln klären"))
                elif spec.required:
                    rows.append((label, "—", "fehlt · einzeln ergänzen"))
        if not doc.draft.lines:
            rows.append(("Positionen", "—", "fehlt · Position hinzufügen"))
        return rows, updates

    def _confirm_save_preview(self, doc: Document, rows: list[tuple[str, str, str]]) -> bool:
        window = tk.Toplevel(self.root)
        window.title("E-Rechnung prüfen und speichern")
        window.geometry("1200x700")
        window.transient(self.root)
        window.grab_set()
        ttk.Label(
            window, padding=10, wraplength=900,
            text=(f"{doc.path.name}\nVergleichen Sie alle Werte und Positionen mit dem Original. "
                  "Die Bestätigung übernimmt eindeutige Vorschläge einschließlich Standardannahmen. "
                  "Fehlende oder mehrdeutige Angaben müssen einzeln geklärt werden."),
        ).pack(fill=tk.X)
        workspace = ttk.Panedwindow(window, orient=tk.HORIZONTAL)
        workspace.pack(fill=tk.BOTH, expand=True)
        frame = ttk.Frame(workspace, padding=8)
        workspace.add(frame, weight=1)
        preview = PdfPreview(
            workspace, self._action, lambda _page, _box: None, lambda _field: None,
            lambda: preview.show(doc.source, doc.rows, []),
        )
        workspace.add(preview, weight=1)
        preview._toggle_legend()
        preview.show(doc.source, doc.rows, [])
        if preview.image is None:
            window.destroy()
            raise InvoiceError("PDF-Vorschau konnte nicht angezeigt werden; keine Freigabe.")
        table_frame = ttk.Frame(frame)
        table_frame.pack(fill=tk.BOTH, expand=True)
        table = self._tree(table_frame, (
            ("field", "Angabe", 330), ("value", "Erkannter Wert", 300),
            ("state", "Herkunft / Status", 250),
        ), 18)
        for row in rows:
            table.insert("", tk.END, values=row)
        accepted = False

        def accept() -> None:
            nonlocal accepted
            if preview.image is None:
                messagebox.showwarning("PDF-Vorschau", "PDF-Seite konnte nicht angezeigt werden.",
                                       parent=window)
                return
            accepted = True
            window.destroy()

        actions = ttk.Frame(window, padding=8)
        actions.pack(fill=tk.X)
        ttk.Button(actions, text="Geprüft – weiter zum Speichern", command=accept,
                   style="Primary.TButton").pack(side=tk.LEFT)
        ttk.Button(actions, text="Zurück zur Bearbeitung", command=window.destroy).pack(
            side=tk.LEFT, padx=4,
        )
        self.root.wait_window(window)
        return accepted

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
            selection = self.batch.selection()
            selected = self.documents[int(selection[0])] if selection else None
            detail = f"\nAusgewählter Beleg: {selected.message}" if selected and selected.message else ""
            if selected and selected.review is not None and not selected.draft.lines:
                detail += ("\nKeine Position vorhanden: »Position hinzufügen« wählen und "
                           "alle Pflichtangaben der Position mit dem PDF abgleichen und bestätigen.")
            message = "Keine freigabefähigen Belege. Andere Belege müssen nicht fertig sein." + detail
            if selected and selected.invalid_fields:
                raise FieldValidationError(message, *selected.invalid_fields)
            raise InvoiceError(message)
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
            chosen = [item for variable, item in selected if variable.get()]
            if not chosen:
                messagebox.showwarning(
                    "Keine Belege ausgewählt",
                    "Bitte mindestens einen Beleg anhaken oder den Vorgang abbrechen.",
                    parent=window,
                )
                return
            decision.extend(chosen)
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
        succeeded = failed = canceled = 0
        failures: list[tuple[str, str]] = []
        for index, doc in ready:
            if doc.source is None:
                doc.state, doc.message = State.FAILED, "Original nicht mehr verfügbar; neu laden."
                failed += 1
                failures.append((doc.path.name, doc.message))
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
                succeeded += 1
                doc.message = ("CII geprüft, kein PDF: " if xml_only else "Hybrid geprüft: ") + result.path.name
                warnings = (*result.xml.profile_warnings, *result.xml.cen_warnings)
                if warnings:
                    doc.xml = "bestanden mit Warnungen"
                    doc.message += f" · Warnungen: {', '.join(warnings[:8])}"
            except Canceled:
                doc.state, doc.message = State.CANCELED, "Abgebrochen; keine neue Datei."
                canceled += 1
            except InvoiceError as exc:
                doc.state = State.FAILED
                doc.message = str(exc)
                failed += 1
                failures.append((doc.path.name, doc.message))
            except Exception as exc:
                logger.error("document_error stage=export type=%s", type(exc).__name__)
                doc.state, doc.message = State.FAILED, "Prüfung fehlgeschlagen; keine neue Datei."
                failed += 1
                failures.append((doc.path.name, doc.message))
            self.jobs.put(lambda i=index: self._update_row(i, "Export"))
        text_mismatch = any(
            doc.state == State.FAILED
            and doc.message.startswith("Inhaltstreue fehlgeschlagen: Text unterscheidet sich")
            for _, doc in ready
        )
        self.jobs.put(lambda: self._report_export(
            succeeded, failed, canceled, text_mismatch, tuple(failures),
        ))

    def _report_export(
        self, succeeded: int, failed: int, canceled: int, text_mismatch: bool,
        failures: tuple[tuple[str, str], ...] = (),
    ) -> None:
        summary = f"{succeeded} erstellt · {failed} fehlgeschlagen · {canceled} abgebrochen."
        if failed:
            message = summary
            if text_mismatch:
                message += (
                    "\nBeim Inhaltsvergleich wurde eine Textabweichung festgestellt; "
                    "dafür wurde kein PDF ausgegeben."
                )
            if failures:
                message += "\n\nFehlgeschlagene Belege:\n" + "\n".join(
                    f"{name}: {error}" for name, error in failures
                )
            messagebox.showwarning("Export nicht vollständig", message, parent=self.root)
        else:
            messagebox.showinfo("Export abgeschlossen", summary, parent=self.root)

    def _visual_review(
        self, before: Path, after: Path, pages: int, text_mismatch_pages: tuple[int, ...],
    ) -> VisualReviewResult:
        answer: Queue[VisualReviewResult] = Queue()
        self.jobs.put(lambda: self._visual_dialog(before, after, pages, answer, text_mismatch_pages))
        while True:
            try:
                decision = answer.get(timeout=.2)
                break
            except Empty:
                # Abbrechen must end the export even if the dialog never answers.
                check_canceled(self.cancel)
        check_canceled(self.cancel)
        return decision

    def _visual_dialog(
        self, before: Path, after: Path, pages: int, answer: Queue[VisualReviewResult],
        text_mismatch_pages: tuple[int, ...],
    ) -> None:
        try:
            self._visual_window(before, after, pages, answer, text_mismatch_pages)
        except Exception as exc:
            logger.error("document_error stage=visual type=%s", type(exc).__name__)
            answer.put(VisualReviewResult(False))

    def _visual_window(
        self, before: Path, after: Path, pages: int, answer: Queue[VisualReviewResult],
        text_mismatch_pages: tuple[int, ...],
    ) -> None:
        if self.cancel.is_set():
            answer.put(VisualReviewResult(False))
            return
        window = tk.Toplevel(self.root)
        window.title("Visueller Abgleich – Original (links) / Ausgabedatei (rechts)")
        window.geometry("1140x820")
        text_exclusion_list = None
        if text_mismatch_pages:
            ttk.Label(
                window,
                text=("Der automatische Textvergleich hat auf den aufgeführten Seiten Abweichungen erkannt. "
                      "Prüfen Sie alle Seiten sorgfältig. Optional können Sie einzelne Textvergleiche "
                      "für dieses PDF künftig auslassen; der Bildvergleich bleibt aktiv."),
                wraplength=1100,
            ).pack(fill=tk.X, padx=8, pady=6)
            choices = ttk.Frame(window)
            choices.pack(fill=tk.X, padx=8, pady=4)
            text_exclusion_list = tk.Listbox(
                choices, selectmode=tk.MULTIPLE, height=min(len(text_mismatch_pages), 4),
                exportselection=False,
            )
            scrollbar = ttk.Scrollbar(choices, orient=tk.VERTICAL, command=text_exclusion_list.yview)
            text_exclusion_list.configure(yscrollcommand=scrollbar.set)
            for page in text_mismatch_pages:
                text_exclusion_list.insert(
                    tk.END, f"Textvergleich für Seite {page} dieses PDFs künftig auslassen"
                )
            text_exclusion_list.pack(side=tk.LEFT, fill=tk.X, expand=True)
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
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
                ignored_pages = tuple(
                    text_mismatch_pages[index] for index in text_exclusion_list.curselection()
                ) if value and text_exclusion_list is not None else ()
                answer.put(VisualReviewResult(value, ignored_pages))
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


def main() -> None:
    """Start the local graphical pilot."""
    _set_windows_app_id()
    root = TkinterDnD.Tk()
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
