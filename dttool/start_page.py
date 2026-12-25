"""A new tab: one field to open a file, both to compare two."""

from __future__ import annotations

import os

from . import APP_ID
from .page import Page, choose_source

from gi.repository import Adw, Gdk, GObject, Gtk


class StartPage(Page):
    __gtype_name__ = "DtToolStartPage"
    __gsignals__ = {
        # path, and a second path or "" when only opening
        "open": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
    }

    def __init__(self, near: str | None = None, first: str = ""):
        super().__init__()
        self._near = near
        self._first = self._new_row("File", first)
        self._second = self._new_row("Compare with (optional)")
        group = Adw.PreferencesGroup()
        group.add(self._first)
        group.add(self._second)

        self._open = Gtk.Button(label="Open")
        self._open.connect("clicked", lambda *_: self._submit(False))
        self._compare = Gtk.Button(label="Compare")
        self._compare.connect("clicked", lambda *_: self._submit(True))
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, homogeneous=True)
        for button in (self._open, self._compare):
            button.add_css_class("pill")
            buttons.append(button)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        content.append(group)
        content.append(buttons)
        status = Adw.StatusPage(
            icon_name=APP_ID, title="Open a Device Tree", vexpand=True,
            description="Choose a source file, or two to compare. You can also drop them here.",
            child=Adw.Clamp(child=content, maximum_size=640))
        self.append(status)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)
        self._update()

    def _new_row(self, title: str, text: str = "") -> Adw.EntryRow:
        row = Adw.EntryRow(title=title, text=text)
        browse = Gtk.Button(icon_name="document-open-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text="Browse…")
        browse.add_css_class("flat")
        browse.connect("clicked", lambda *_: self._browse(row))
        row.add_suffix(browse)
        row.connect("changed", lambda *_: self._update())
        row.connect("entry-activated", lambda *_: self._submit(bool(self._path(self._second))))
        return row

    @staticmethod
    def _path(row: Adw.EntryRow) -> str:
        text = row.get_text().strip().removeprefix("file://")
        return os.path.abspath(os.path.expanduser(text)) if text else ""

    def focus(self) -> None:
        (self._second if self._path(self._first) else self._first).grab_focus()

    def browse(self) -> None:
        self._browse(self._first)

    def _browse(self, row: Adw.EntryRow) -> None:
        near = self._path(row) or self._path(self._first) or self._near
        choose_source(self.get_root(), "Choose a File" if row is self._first else "Compare With",
                      near, row.set_text)

    def _update(self) -> None:
        if not hasattr(self, "_compare"):
            return
        ready = []
        for row in (self._first, self._second):
            path = self._path(row)
            exists = os.path.isfile(path)
            (row.add_css_class if path and not exists else row.remove_css_class)("error")
            ready.append(exists)
        self._open.set_sensitive(ready[0])
        self._compare.set_sensitive(all(ready))
        # Highlight what pressing Enter will do.
        for button, on in ((self._open, not ready[1]), (self._compare, ready[1])):
            (button.add_css_class if on else button.remove_css_class)("suggested-action")

    def _submit(self, compare: bool) -> None:
        button = self._compare if compare else self._open
        if button.get_sensitive():
            self.emit("open", self._path(self._first), self._path(self._second) if compare else "")

    def _on_drop(self, _target, files, _x, _y) -> bool:
        paths = [file.get_path() for file in files.get_files() if file.get_path()]
        if len(paths) == 1 and self._path(self._first):
            self._second.set_text(paths[0])
        elif len(paths) in (1, 2):
            for row, path in zip((self._first, self._second), paths):
                row.set_text(path)
        else:
            self.toast("Drop one file to open it, or two to compare them")
            return False
        return True
