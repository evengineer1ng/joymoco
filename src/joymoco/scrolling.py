"""Scrollable container scoped to the Devices tab, preserving widget wheel behavior."""
import tkinter as tk
from tkinter import ttk

class ScrollableDevicePage(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, yscrollincrement=20, xscrollincrement=20)
        vertical = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        horizontal = ttk.Scrollbar(self, orient='horizontal', command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        vertical.grid(row=0, column=1, sticky='ns'); horizontal.grid(row=1, column=0, sticky='ew')
        self.rowconfigure(0, weight=1); self.columnconfigure(0, weight=1)
        self.body = ttk.Frame(self.canvas)
        self.item = self.canvas.create_window(0, 0, window=self.body, anchor='nw')
        self.body.bind('<Configure>', self.resize)
        self.canvas.bind('<Configure>', self.resize)
        self.top = self.winfo_toplevel()
        self.wheel_binding = self.top.bind('<MouseWheel>', self.wheel, add='+')
        self.bind('<Destroy>', self.cleanup, add='+')

    def resize(self, event=None):
        self.canvas.itemconfigure(self.item, width=max(self.canvas.winfo_width(), self.body.winfo_reqwidth()))
        self.canvas.configure(scrollregion=self.canvas.bbox('all'))

    def wheel(self, event):
        widget = event.widget
        # Combobox popups and tables retain their own native scrolling/selection.
        if widget.winfo_class() in ('TCombobox', 'Listbox', 'Treeview', 'TSpinbox', 'Spinbox'): return
        ancestor = widget
        while ancestor is not None and ancestor is not self:
            ancestor = getattr(ancestor, 'master', None)
        if ancestor is not self or not event.delta: return
        units = -int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
        if event.state & 1: self.canvas.xview_scroll(units * 3, 'units')
        else: self.canvas.yview_scroll(units * 3, 'units')
        return 'break'

    def cleanup(self, event):
        if event.widget is self:
            self.top.unbind('<MouseWheel>', self.wheel_binding)
