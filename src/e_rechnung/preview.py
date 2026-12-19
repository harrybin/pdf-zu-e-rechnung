"""Local PDF canvas with normalized overlays and field-to-region gestures."""

import tkinter as tk
from collections.abc import Callable
from importlib.resources import files
from math import sqrt
from tkinter import ttk

from PIL import Image, ImageTk

from .extract import Box, Row
from .invoice import InvoiceError
from .pdf import PdfSource, preview_page

ZOOM_LEVELS = (1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 4.0)
MAX_PREVIEW_PIXELS = 12_000_000


class PdfPreview(ttk.Frame):
    """Keep only the current rendered page in memory; never write PDF content."""

    def __init__(
        self, parent: tk.Widget, action: Callable[[Callable[[], None]], None],
        mapped: Callable[[int, Box], None], selected: Callable[[str], None],
        changed: Callable[[], None],
    ):
        super().__init__(parent, padding=2)
        self.action, self.mapped, self.selected = action, mapped, selected
        self.changed = changed
        self.source: PdfSource | None = None
        self.page, self.count = 0, 0
        self.rows: tuple[Row, ...] = ()
        self.overlays: list[tuple[str, Box, str]] = []
        self.image: Image.Image | None = None
        self.photo: ImageTk.PhotoImage | None = None
        self.extent = (0, 0, 1, 1)
        self.start: tuple[float, float] | None = None
        self.pick_field = ""
        self.pending_resize: str | None = None
        self.zoom = 1.0
        self.zoom_label = tk.StringVar(value="100 %")
        self.render_limit = 0
        self.caption = tk.StringVar(value="Keine PDF-Vorschau")
        toolbar = tk.Canvas(self, highlightthickness=0, borderwidth=0, height=1)
        toolbar.pack(fill=tk.X)
        toolbar_scroll = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=toolbar.xview)
        toolbar_scroll.pack(fill=tk.X)
        toolbar.configure(xscrollcommand=toolbar_scroll.set)
        controls = ttk.Frame(toolbar)
        toolbar.create_window(0, 0, anchor=tk.NW, window=controls)
        controls.bind("<Configure>", lambda event: toolbar.configure(
            height=event.height, scrollregion=(0, 0, event.width, event.height),
        ))
        ttk.Button(controls, text="Vorherige Seite",
                   command=lambda: action(lambda: self.turn(-1))).pack(side=tk.LEFT)
        ttk.Label(controls, textvariable=self.caption).pack(side=tk.LEFT, padx=4)
        ttk.Button(controls, text="Nächste Seite",
                   command=lambda: action(lambda: self.turn(1))).pack(side=tk.LEFT)
        ttk.Button(controls, text="Verkleinern",
                   command=lambda: self._change_zoom(-1)).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Label(controls, textvariable=self.zoom_label, width=6, anchor=tk.CENTER).pack(side=tk.LEFT)
        ttk.Button(controls, text="Vergrößern",
                   command=lambda: self._change_zoom(1)).pack(side=tk.LEFT)
        ttk.Button(controls, text="Einpassen", command=self._fit).pack(side=tk.LEFT, padx=4)
        self.legend_visible = True
        self.legend_button = ttk.Button(
            controls, text="Legende ausblenden", command=self._toggle_legend,
        )
        self.legend_button.pack(side=tk.LEFT)
        for button in (widget for widget in controls.winfo_children() if isinstance(widget, ttk.Button)):
            button.bind("<FocusIn>", lambda _event, widget=button: toolbar.xview_moveto(
                widget.winfo_x() / max(1, controls.winfo_width()),
            ), add="+")
        viewport = ttk.Frame(self)
        viewport.pack(fill=tk.BOTH, expand=True)
        viewport.rowconfigure(0, weight=1)
        viewport.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(
            viewport, background="#d7e0ed", highlightthickness=0, borderwidth=0, width=420,
        )
        with files("e_rechnung").joinpath("app-relief.png").open("rb") as resource:
            with Image.open(resource) as relief:
                self.relief = ImageTk.PhotoImage(
                    relief.resize((320, 320), Image.Resampling.LANCZOS), master=self.canvas,
                )
        self.canvas.grid(row=0, column=0, sticky=tk.NSEW)
        vertical = ttk.Scrollbar(viewport, orient=tk.VERTICAL, command=self.canvas.yview)
        vertical.grid(row=0, column=1, sticky=tk.NS)
        horizontal = ttk.Scrollbar(viewport, orient=tk.HORIZONTAL, command=self.canvas.xview)
        horizontal.grid(row=1, column=0, sticky=tk.EW)
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.viewport = viewport
        self.legend = tk.Label(
            viewport, justify=tk.LEFT, anchor=tk.NW, background="#ffffed",
            relief=tk.SOLID, borderwidth=1, padx=6, pady=4, wraplength=190,
            text="Blau durchgezogen: zugeordnet\nOrange gestrichelt: ohne Regel\n"
            "Rot gepunktet: Text ohne Zuordnung\nDick: ausgewähltes Feld\n\n"
            "Feld auf Text ziehen oder Feld wählen und Bereich markieren. "
            "Doppelklick auf Markierung: Feld wählen.",
        )
        self.legend.place(relx=1, x=-20, y=4, anchor=tk.NE)
        self.pick_hint = tk.Label(
            self.canvas, justify=tk.LEFT, background="#e8f1ff", relief=tk.SOLID,
            borderwidth=1, padx=6, pady=4, wraplength=230,
        )
        self.canvas.bind("<Configure>", self._resize)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Shift-MouseWheel>", self._wheel_horizontal)
        self.canvas.bind("<Escape>", lambda _event: self.cancel_pick())
        self.focused = ""

    def begin_pick(self, field: str) -> None:
        """Enable a single explicit click-to-map action."""
        self.pick_field = field
        self.focused = field
        self.pick_hint.configure(
            text=f"{field.split(':', 1)[1]}: Text im PDF anklicken oder Bereich aufziehen. Esc bricht ab."
        )
        self.pick_hint.place(x=4, y=4, anchor=tk.NW)
        self.canvas.configure(cursor="crosshair")
        self.canvas.focus_set()

    def cancel_pick(self) -> None:
        self.pick_field = ""
        self.pick_hint.place_forget()
        self.canvas.configure(cursor="")

    def _change_zoom(self, direction: int) -> None:
        if self.image is None:
            return
        if direction > 0:
            self.zoom = next((level for level in ZOOM_LEVELS if level > self.zoom + 1e-6), ZOOM_LEVELS[-1])
        else:
            self.zoom = next((level for level in reversed(ZOOM_LEVELS) if level < self.zoom - 1e-6), 1.0)
        self.draw()

    def _fit(self) -> None:
        self.zoom = 1.0
        self.draw()
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)

    def _wheel(self, event: tk.Event) -> str:
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _wheel_horizontal(self, event: tk.Event) -> str:
        self.canvas.xview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _toggle_legend(self) -> None:
        self.legend_visible = not self.legend_visible
        if self.legend_visible:
            self.legend.place(relx=1, x=-20, y=4, anchor=tk.NE)
        else:
            self.legend.place_forget()
        self.legend_button.configure(
            text="Legende ausblenden" if self.legend_visible else "Legende anzeigen"
        )

    def show(
        self, source: PdfSource | None, rows: tuple[Row, ...],
        overlays: list[tuple[str, Box, str]], focused: str = "",
    ) -> None:
        """Refresh overlays without re-rendering an unchanged page."""
        changed = source != self.source
        self.source, self.rows, self.overlays, self.focused = source, rows, overlays, focused
        if changed:
            self.cancel_pick()
            self.page, self.count, self.image = 0, 0, None
            self.zoom, self.render_limit = 1.0, 0
        if source is not None and self.image is None:
            self.photo = None
            self.render_limit = 0
            try:
                self.image, self.count = preview_page(source, self.page)
            except InvoiceError as exc:
                self.caption.set(str(exc))
                self.canvas.delete("all")
                return
        self.caption.set(f"Seite {self.page + 1} / {self.count}" if self.image else "Keine PDF-Vorschau")
        self.draw()

    def turn(self, offset: int) -> None:
        """Navigate within the original PDF."""
        if self.source is not None and 0 <= self.page + offset < self.count:
            self.page += offset
            self.image = None
            self.render_limit = 0
            self.changed()

    def _resize(self, _event: tk.Event) -> None:
        if self.pending_resize:
            self.after_cancel(self.pending_resize)
        self.pending_resize = self.after(80, self.draw)

    def draw(self) -> None:
        """Fit the page and draw non-obscuring positional outlines."""
        self.pending_resize = None
        self.canvas.delete("all")
        width, height = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        self.canvas.create_image(
            width // 2, height // 2, image=self.relief, tags=("background_relief",),
        )
        if self.image is None:
            self.canvas.configure(scrollregion=(0, 0, 0, 0))
            self.zoom_label.set(f"{self.zoom:.0%}".replace("%", " %"))
            return
        fit = min(width / self.image.width, height / self.image.height)
        scale = min(fit * self.zoom, sqrt(MAX_PREVIEW_PIXELS / (self.image.width * self.image.height)))
        self.zoom = scale / fit
        self.zoom_label.set(f"{self.zoom:.0%}".replace("%", " %"))
        size = (max(1, int(self.image.width * scale)), max(1, int(self.image.height * scale)))
        target = min(3600, ((max(size) + 399) // 400) * 400)
        if (self.source is not None and target > max(self.image.size)
                and target > self.render_limit):
            try:
                self.image, self.count = preview_page(
                    self.source, self.page, max_dimension=target,
                )
                self.render_limit = target
            except InvoiceError as exc:
                self.image = self.photo = None
                self.caption.set(str(exc))
                self.canvas.configure(scrollregion=(0, 0, 0, 0))
                return
        self.photo = ImageTk.PhotoImage(
            self.image.resize(size, Image.Resampling.LANCZOS), master=self.canvas,
        )
        left, top = max(0, (width - size[0]) // 2), max(0, (height - size[1]) // 2)
        self.extent = (left, top, size[0], size[1])
        self.canvas.configure(scrollregion=(0, 0, max(width, size[0]), max(height, size[1])))
        self.canvas.create_image(left, top, image=self.photo, anchor=tk.NW)
        for field, box, state in self.overlays:
            x0, y0, x1, y1 = box
            color = {"mapped": "#2459d3", "unmapped": "#b86b00", "unknown": "#b62932"}[state]
            item = self.canvas.create_rectangle(
                left + x0 * size[0], top + y0 * size[1],
                left + x1 * size[0], top + y1 * size[1], outline=color,
                width=3 if field and field == self.focused else 1,
                dash={"mapped": (), "unmapped": (4, 2), "unknown": (1, 3)}[state],
                tags=("overlay", field),
            )
            if field:
                self.canvas.tag_bind(item, "<Double-Button-1>",
                                     lambda _event, key=field: self.selected(key))

    def point(self, x: float, y: float) -> tuple[float, float] | None:
        """Translate widget coordinates, rejecting drops outside the rendered page."""
        left, top, width, height = self.extent
        if (self.image is None or not 0 <= x < self.canvas.winfo_width()
                or not 0 <= y < self.canvas.winfo_height()):
            return None
        x, y = self.canvas.canvasx(x), self.canvas.canvasy(y)
        if not left <= x <= left + width or not top <= y <= top + height:
            return None
        return ((x - left) / width, (y - top) / height)

    def drop(self, x: float, y: float) -> None:
        """Snap a field dropped from the list onto the containing text row."""
        point = self.point(x, y)
        if point is None:
            raise InvoiceError("Feld auf einen Textbereich innerhalb der PDF-Seite ziehen.")
        row = next((row for row in self.rows if row.page == self.page + 1
                    and row.box[0] <= point[0] <= row.box[2]
                    and row.box[1] - .004 <= point[1] <= row.box[3] + .004), None)
        if row is None:
            raise InvoiceError("Kein Text an dieser Stelle; Feld wählen und Bereich aufziehen.")
        # Table cells use the word under the pointer; header regions use the full row.
        if self.focused and not self.focused.startswith("-1:"):
            word = next((word for word in row.words
                         if word.box[0] <= point[0] <= word.box[2]), None)
            if word is None:
                raise InvoiceError("Positionsfeld auf ein Wort bzw. eine Tabellenzelle ziehen.")
            box = word.box
        else:
            box = row.box
        self.mapped(self.page + 1, (
            max(0, box[0] - .002), max(0, box[1] - .002),
            min(1, box[2] + .002), min(1, box[3] + .002),
        ))

    def _press(self, event: tk.Event) -> None:
        self.start = self.point(event.x, event.y)

    def _motion(self, event: tk.Event) -> None:
        self.canvas.delete("selection")
        if self.start and (point := self.point(event.x, event.y)):
            left, top, width, height = self.extent
            self.canvas.create_rectangle(
                left + self.start[0] * width, top + self.start[1] * height,
                left + point[0] * width, top + point[1] * height,
                outline="#2459d3", width=2, tags="selection",
            )

    def _release(self, event: tk.Event) -> None:
        start, self.start = self.start, None
        self.canvas.delete("selection")
        point = self.point(event.x, event.y)
        if start is None or point is None:
            return
        if abs(start[0] - point[0]) < .005 or abs(start[1] - point[1]) < .005:
            if self.pick_field:
                self.cancel_pick()
                self.action(lambda: self.drop(event.x, event.y))
            return
        self.cancel_pick()
        box = (min(start[0], point[0]), min(start[1], point[1]),
               max(start[0], point[0]), max(start[1], point[1]))
        self.action(lambda: self.mapped(self.page + 1, box))
