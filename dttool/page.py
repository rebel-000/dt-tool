"""What every tab has in common."""

from __future__ import annotations

import os

from . import common  # noqa: F401  (selects the GTK version first)

from gi.repository import Gio, GLib, GObject, Gtk


class Page(Gtk.Box):
    """Base of the tab contents.

    ``commands`` maps names of window actions to handlers; the window enables an
    action only while the current page lists it and ``can`` agrees.
    """

    __gtype_name__ = "DtToolPage"
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}

    title = "New Tab"
    subtitle = ""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.commands = {}

    def can(self, _command: str) -> bool:
        return True

    def set_option(self, name: str, value: bool) -> None:
        """React to a window-wide switch: graph, details or macros."""

    def modified_files(self) -> list[str]:
        return []

    def problems(self) -> list:
        """(tree, problem) pairs to list in the header bar."""
        return []

    def show_problem(self, tree, problem) -> None:
        pass

    def toast(self, message: str, undo: bool = False) -> None:
        window = self.get_root()
        if window:
            window.toast(message, undo)


def short_path(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def _finish(window, call, done):
    def finished(dialog, result) -> None:
        try:
            file = call(dialog, result)
        except GLib.Error as error:
            if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                window.toast(error.message)
            return
        done(file.get_path())
    return finished


def _folder(near: str | None) -> Gio.File | None:
    folder = os.path.dirname(near) if near else ""
    return Gio.File.new_for_path(folder) if os.path.isdir(folder) else None


def choose_source(window, title: str, near: str | None, done) -> None:
    """Ask for a device tree file; ``done(path)`` runs unless cancelled."""
    sources = Gtk.FileFilter(name="Device tree sources")
    for pattern in ("*.dts", "*.dtsi", "*.dtso", "*.overlay"):
        sources.add_pattern(pattern)
    everything = Gtk.FileFilter(name="All files")
    everything.add_pattern("*")
    filters = Gio.ListStore(item_type=Gtk.FileFilter)
    filters.append(sources)
    filters.append(everything)
    dialog = Gtk.FileDialog(title=title, filters=filters, initial_folder=_folder(near))
    dialog.open(window, None, _finish(window, Gtk.FileDialog.open_finish, done))


def choose_folder(window, title: str, near: str | None, done) -> None:
    dialog = Gtk.FileDialog(title=title, initial_folder=_folder(near))
    dialog.select_folder(window, None, _finish(window, Gtk.FileDialog.select_folder_finish, done))


def choose_destination(window, title: str, suggested: str, done) -> None:
    dialog = Gtk.FileDialog(title=title, initial_folder=_folder(suggested),
                            initial_name=os.path.basename(suggested))
    dialog.save(window, None, _finish(window, Gtk.FileDialog.save_finish, done))
