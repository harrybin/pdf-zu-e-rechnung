"""Synthetic regression tests for desktop presentation and navigation."""

import gc
import tkinter as tk
from tkinter import ttk

import pytest
from PIL import Image

from e_rechnung.desktop import Desktop
from e_rechnung.preview import PdfPreview


@pytest.mark.ui
def test_wide_table_columns_remain_readable_and_horizontally_scrollable():
    root = tk.Tk()
    try:
        root.geometry("360x240")
        frame = ttk.Frame(root)
        frame.pack(fill=tk.BOTH, expand=True)
        tree = Desktop._tree(frame, (("first", "First", 240), ("last", "Last", 240)), 3)
        tree.insert("", "end", values=("synthetic first", "synthetic last"))
        root.update()
        scrollbars = [child for child in frame.winfo_children() if isinstance(child, ttk.Scrollbar)]
        horizontal = next(bar for bar in scrollbars if str(bar.cget("orient")) == "horizontal")
        assert tree.column("first", "width") >= 240
        assert tree.xview()[1] < 1
        horizontal.set(*tree.xview())
        root.tk.call(horizontal.cget("command"), "moveto", 1)
        root.update()
        assert tree.xview()[1] == 1
    finally:
        root.destroy()


@pytest.mark.ui
def test_preview_legend_toggle_and_overlay_patterns_differ():
    gc.collect()
    root = tk.Tk()
    try:
        root.geometry("600x500")
        preview = PdfPreview(root, lambda fn: fn(), lambda *_: None, lambda *_: None, lambda: None)
        preview.pack(fill=tk.BOTH, expand=True)
        preview.image = Image.new("RGB", (200, 300), "white")
        preview.overlays = [
            ("", (0.1, 0.1, 0.2, 0.2), "mapped"),
            ("", (0.2, 0.2, 0.3, 0.3), "unmapped"),
            ("", (0.3, 0.3, 0.4, 0.4), "unknown"),
        ]
        root.update()
        preview.draw()
        assert preview.legend.master is not preview.canvas
        patterns = [preview.canvas.itemcget(item, "dash")
                    for item in preview.canvas.find_withtag("overlay")]
        assert len(set(patterns)) == 3
        preview.legend_button.invoke()
        assert not preview.legend.winfo_manager()
        preview.legend_button.invoke()
        assert preview.legend.winfo_manager()
    finally:
        root.destroy()


@pytest.mark.ui
def test_preview_navigation_controls_name_their_actions():
    gc.collect()
    root = tk.Tk()
    try:
        preview = PdfPreview(root, lambda fn: fn(), lambda *_: None, lambda *_: None, lambda: None)
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        controls = [widget.cget("text") for widget in descendants(preview)
                    if isinstance(widget, ttk.Button)]
        assert "Vorherige Seite" in controls
        assert "Nächste Seite" in controls
        assert "Verkleinern" in controls
        assert "Vergrößern" in controls
    finally:
        root.destroy()
