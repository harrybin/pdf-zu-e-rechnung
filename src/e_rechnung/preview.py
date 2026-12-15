"""Local PDF canvas with normalized overlays and field-to-region gestures."""

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from PIL import Image, ImageTk

from .extract import Box, Row
from .invoice import InvoiceError
from .pdf import PdfSource, preview_page


class PdfPreview(ttk.Frame):
    """Keep only the current rendered page in memory; never write PDF content."""

    def __init__(
        self, parent: tk.Widget, action: Callable[[Callable[[], None]], None],
        mapped: Callable[[int, Box], None], selected: Callable[[str], None],
        changed: Callable[[], None],
    ):
        super().__init__(parent, padding=6)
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
        self.pending_resize: str | None = None
        self.caption = tk.StringVar(value="Keine PDF-Vorschau")
        controls = ttk.Frame(self)
        controls.pack(fill=tk.X)
        ttk.Button(controls, text="◀", width=3,
                   command=lambda: action(lambda: self.turn(-1))).pack(side=tk.LEFT)
        ttk.Label(controls, textvariable=self.caption).pack(side=tk.LEFT, padx=4)
        ttk.Button(controls, text="▶", width=3,
                   command=lambda: action(lambda: self.turn(1))).pack(side=tk.LEFT)
        ttk.Label(
            self, text="Blau: zugeordnet · Orange gestrichelt: ohne Regel\n"
            "Rot: Text ohne Zuordnung · Dick: ausgewähltes Feld\n"
            "Feld auf Text ziehen oder Feld wählen und Rechteck aufziehen.\n"
            "Vorher Verkäufername (BT-27) bestätigen. Doppelklick auf Markierung: Feld wählen.",
            wraplength=420,
        ).pack(fill=tk.X, pady=4)
        self.canvas = tk.Canvas(self, background="#d7e0ed", highlightthickness=0, width=420)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", self._resize)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.focused = ""

    def show(
        self, source: PdfSource | None, rows: tuple[Row, ...],
        overlays: list[tuple[str, Box, str]], focused: str = "",
    ) -> None:
        """Refresh overlays without re-rendering an unchanged page."""
        changed = source != self.source
        self.source, self.rows, self.overlays, self.focused = source, rows, overlays, focused
        if changed:
            self.page, self.count, self.image = 0, 0, None
        if source is not None and self.image is None:
            self.photo = None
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
            self.changed()

    def _resize(self, _event: tk.Event) -> None:
        if self.pending_resize:
            self.after_cancel(self.pending_resize)
        self.pending_resize = self.after(80, self.draw)

    def draw(self) -> None:
        """Fit the page and draw non-obscuring positional outlines."""
        self.pending_resize = None
        self.canvas.delete("all")
        if self.image is None:
            return
        width, height = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        scale = min(width / self.image.width, height / self.image.height)
        size = (max(1, int(self.image.width * scale)), max(1, int(self.image.height * scale)))
        self.photo = ImageTk.PhotoImage(
            self.image.resize(size, Image.Resampling.LANCZOS), master=self.canvas,
        )
        left, top = (width - size[0]) // 2, (height - size[1]) // 2
        self.extent = (left, top, size[0], size[1])
        self.canvas.create_image(left, top, image=self.photo, anchor=tk.NW)
        for field, box, state in self.overlays:
            x0, y0, x1, y1 = box
            color = {"mapped": "#2459d3", "unmapped": "#b86b00", "unknown": "#b62932"}[state]
            item = self.canvas.create_rectangle(
                left + x0 * size[0], top + y0 * size[1],
                left + x1 * size[0], top + y1 * size[1], outline=color,
                width=3 if field and field == self.focused else 1,
                dash=(4, 2) if state != "mapped" else (),
                tags=("overlay", field),
            )
            if field:
                self.canvas.tag_bind(item, "<Double-Button-1>",
                                     lambda _event, key=field: self.selected(key))

    def point(self, x: float, y: float) -> tuple[float, float] | None:
        """Translate widget coordinates, rejecting drops outside the rendered page."""
        left, top, width, height = self.extent
        if self.image is None or not left <= x <= left + width or not top <= y <= top + height:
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
            return
        box = (min(start[0], point[0]), min(start[1], point[1]),
               max(start[0], point[0]), max(start[1], point[1]))
        self.action(lambda: self.mapped(self.page + 1, box))
