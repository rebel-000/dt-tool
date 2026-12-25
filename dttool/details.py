"""The bottom pane: where a value comes from, shown in its source file."""

from __future__ import annotations

import os

from collections.abc import Callable

from .common import on_right_click, on_theme_changed, value_markup
from .inline_edit import EditableCell
from .model import Change, Node, Property
from .preprocessor import Location, read_file

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, GtkSource, Pango

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

_languages = GtkSource.LanguageManager()
_languages.set_search_path([*_languages.get_search_path(), DATA_DIR])


class SourcePane(Gtk.Box):
    """Read-only source files, one shown at a time and scrolled to a line.

    Files keep their buffer, but every switch makes a new view. GTK loses track
    of a view's scrollbars when its buffer is replaced or when it was hidden.
    """

    __gtype_name__ = "DtToolSourcePane"

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._buffers: dict[str, GtkSource.Buffer] = {}
        self._texts: dict[str, str] = {}
        self._view: GtkSource.View | None = None
        self.read: Callable[[str], str] = read_file
        self._location: Location | None = None

        self._title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.START)
        self._title.add_css_class("caption-heading")
        self._open = Gtk.Button(
            icon_name="adw-external-link-symbolic", tooltip_text="Open this file in your text editor")
        self._open.add_css_class("flat")
        self._open.connect("clicked", self._on_open)
        header = Gtk.Box(spacing=6, margin_start=12, margin_end=6, margin_top=3, margin_bottom=3)
        header.append(self._title)
        header.append(self._open)
        self.append(header)
        self.append(Gtk.Separator())

        self._message = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER,
                                  margin_start=12, margin_end=12)
        self._message.add_css_class("dim-label")
        self._body = Adw.Bin(vexpand=True, hexpand=True)
        self.append(self._body)
        on_theme_changed(self, self._restyle)
        self.show_message("")

    def forget_files(self) -> None:
        self.show_message("")
        self._buffers.clear()
        self._texts.clear()

    def update_files(self) -> None:
        """Bring loaded files up to date after an edit, touching only what changed."""
        for path, buffer in self._buffers.items():
            try:
                text = _displayable(self.read(path))
            except OSError:
                continue
            old = self._texts[path]
            if text == old:
                continue
            start = len(os.path.commonprefix((old, text)))
            tail = len(os.path.commonprefix((old[start:][::-1], text[start:][::-1])))
            begin = buffer.get_iter_at_offset(start)
            buffer.delete(begin, buffer.get_iter_at_offset(len(old) - tail))
            buffer.insert(buffer.get_iter_at_offset(start), text[start:len(text) - tail])
            self._texts[path] = text

    def show_message(self, text: str, title: str = "") -> None:
        self._location = None
        self._title.set_text(title)
        self._title.set_tooltip_text(None)
        self._open.set_visible(False)
        self._message.set_text(text)
        self._view = None
        self._body.set_child(self._message)

    def show_location(self, location: Location, prefix: str = "") -> None:
        title = f"{prefix}{location}"
        buffer = self._buffer(location.file)
        if buffer is None:
            self.show_message("This file cannot be displayed.", title)
            return
        self._location = location
        self._title.set_text(title)
        self._title.set_tooltip_text(location.file)
        self._open.set_visible(True)
        if self._view is None or self._view.get_buffer() is not buffer:
            self._view = self._new_view(buffer)
            self._body.set_child(Gtk.ScrolledWindow(child=self._view))

        _found, start = buffer.get_iter_at_line(max(location.line - 1, 0))
        buffer.remove_source_marks(*buffer.get_bounds(), "target")
        mark = buffer.create_source_mark(None, "target", start)
        self._scroll_to(self._view, mark)

    def _scroll_to(self, view: GtkSource.View, mark: GtkSource.Mark) -> None:
        """Bring a line into view, waiting for a new view to be laid out.

        Until then there is nothing to scroll, and while line heights are still
        being worked out the line can move again. So repeat until it stays put.
        """
        deadline, last = GLib.get_monotonic_time() + 500_000, None      # half a second

        def attempt(*_args) -> bool:
            nonlocal last
            if view is not self._view or mark.get_deleted():
                return GLib.SOURCE_REMOVE
            if view.get_height() <= 1:
                return GLib.SOURCE_CONTINUE
            line = view.get_iter_location(view.get_buffer().get_iter_at_mark(mark))
            shown = view.get_visible_rect()
            position = line.y - shown.y
            settled = position == last and 0 <= position <= shown.height - line.height
            last = position
            if settled or GLib.get_monotonic_time() > deadline:
                return GLib.SOURCE_REMOVE
            view.scroll_to_mark(mark, 0.0, True, 0.0, 0.35)
            return GLib.SOURCE_CONTINUE

        view.add_tick_callback(attempt)

    @staticmethod
    def _new_view(buffer: GtkSource.Buffer) -> GtkSource.View:
        view = GtkSource.View(
            buffer=buffer, editable=False, cursor_visible=False, monospace=True,
            show_line_numbers=True, tab_width=8, left_margin=6)
        marked = GtkSource.MarkAttributes()
        marked.set_background(Gdk.RGBA(0.21, 0.52, 0.89, 0.25))
        view.set_mark_attributes("target", marked, 0)
        return view

    def _buffer(self, path: str) -> GtkSource.Buffer | None:
        if path not in self._buffers:
            try:
                text = _displayable(self.read(path))
            except OSError:
                return None
            is_header = path.endswith((".h", ".hpp"))
            buffer = GtkSource.Buffer(
                language=_languages.get_language("c" if is_header else "dt-tool-dts"))
            buffer.set_text(text)
            self._buffers[path] = buffer
            self._texts[path] = text
            self._restyle()
        return self._buffers[path]

    def _restyle(self) -> None:
        dark = Adw.StyleManager.get_default().get_dark()
        scheme = GtkSource.StyleSchemeManager.get_default().get_scheme(
            "Adwaita-dark" if dark else "Adwaita")
        for buffer in self._buffers.values():
            buffer.set_style_scheme(scheme)

    def _on_open(self, _button) -> None:
        open_externally(self, self._location.file)


def _displayable(text: str) -> str:
    """Stand-ins for bytes that are not UTF-8, and plain line ends."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace").replace("\r\n", "\n")


def open_externally(widget: Gtk.Widget, path: str) -> None:
    """Open a file in the default text editor."""
    window = widget.get_root()
    if not os.path.exists(path):
        window.toast("Save this file first")
        return
    editor = (Gio.AppInfo.get_default_for_type("text/x-devicetree-source", False)
              or Gio.AppInfo.get_default_for_type("text/plain", False))
    try:
        if editor is None:
            raise GLib.Error("no text editor is installed")
        editor.launch([Gio.File.new_for_path(path)], widget.get_display().get_app_launch_context())
    except GLib.Error as error:
        window.toast(f"Could not open the file: {error.message}")


class DetailsPane(Gtk.Box):
    """History plus source for a single tree, two sources for a comparison."""

    __gtype_name__ = "DtToolDetailsPane"
    __gsignals__ = {
        "link": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "menu": (GObject.SignalFlags.RUN_FIRST, None, (float, float)),  # for a history row
        "edit-definition": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__()
        self._resolve = lambda label, path: None
        self._entries: list[tuple] = []     # as in _show_history, newest first

        self._heading = Gtk.Label(xalign=0, margin_start=12, margin_end=12, margin_top=9,
                                  margin_bottom=9, ellipsize=Pango.EllipsizeMode.END)
        self._heading.add_css_class("caption-heading")
        self._history = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE)
        self._history.set_activate_on_single_click(False)
        self._history.connect("row-selected", self._on_history_selected)
        self._history.connect("row-activated", lambda *_: self.emit("edit-definition"))
        history = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        history.append(self._heading)
        history.append(Gtk.Separator())
        history.append(Gtk.ScrolledWindow(
            child=self._history, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))

        self.left, self.right = SourcePane(), SourcePane()
        self._start = Gtk.Stack(hexpand=True)
        self._start.add_named(history, "history")
        self._start.add_named(self.left, "left")
        self._paned = Gtk.Paned(start_child=self._start, end_child=self.right, hexpand=True,
                                shrink_start_child=False, shrink_end_child=False)
        self.append(self._paned)

    def reset(self, comparing: bool, resolve, read=read_file) -> None:
        self._resolve = resolve
        self.left.read = self.right.read = read
        self._start.set_visible_child_name("left" if comparing else "history")
        self._paned.set_resize_start_child(comparing)
        width = self._paned.get_width() or 900
        self._paned.set_position(width // 2 if comparing else 340)
        self._heading.set_text("")
        self._history.remove_all()
        for pane in (self.left, self.right):
            pane.forget_files()
            pane.show_message("Select a property to see where it is defined.")

    def update_files(self) -> None:
        self.left.update_files()
        self.right.update_files()

    # ── Single tree ──────────────────────────────────────────────────────────

    def show_node(self, node: Node) -> None:
        entries = [(GLib.markup_escape_text(
                        f"{'Extended by' if index else 'Defined in'} {touch.layer.target}"),
                    str(touch.location), touch.location, None, None)
                   for index, touch in enumerate(node.touches)]
        if node.deletion:
            entries.append((GLib.markup_escape_text(f"Deleted by {node.deletion.layer.target}"),
                            str(node.deletion.location), node.deletion.location, "error", None))
        self._show_history(f"History of {node.name}", entries)

    def show_property(self, prop: Property) -> None:
        self._show_history(f"History of {prop.name}", [
            (value_markup(change.value, self._resolve),
             f"{change.layer.target}  ·  {change.location}",
             change.location, "error" if change.deleted else None, change)
            for change in prop.history])

    def selected_change(self) -> Change | None:
        """The definition behind the selected row, if it is a property's."""
        row = self._history.get_selected_row()
        return self._entries[row.get_index()][4] if row else None

    def edit_selected(self, text: str, commit, complete) -> None:
        row = self._history.get_selected_row()
        row.get_child().get_first_child().edit(text, commit, complete, multiline=True)

    def _show_history(self, heading: str, entries) -> None:
        """Entries are (markup, subtitle, location, style class, change), oldest first."""
        self._heading.set_text(heading)
        self._entries = []                  # removing rows reports selections
        self._history.remove_all()
        self._entries = list(reversed(entries))
        for index, (markup, subtitle, _location, style, _change) in enumerate(self._entries):
            text = EditableCell(on_link=lambda uri: self.emit("link", uri))
            text.label.set_lines(6)
            text.label.set_ellipsize(Pango.EllipsizeMode.END)
            text.label.set_markup(markup)
            text.label.add_css_class("monospace")
            if style:
                text.label.add_css_class(style)
            elif index:
                text.label.add_css_class("dim-label")   # replaced by a later layer
            source = Gtk.Label(label=subtitle, xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
            source.add_css_class("caption")
            source.add_css_class("dim-label")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_start=6,
                          margin_end=6, margin_top=6, margin_bottom=6)
            box.append(text)
            box.append(source)
            row = Gtk.ListBoxRow(child=box)
            on_right_click(row, lambda x, y, row=row: self._on_menu(row, x, y))
            self._history.append(row)
        if entries:
            self._history.select_row(self._history.get_row_at_index(0))
        else:
            self.right.show_message("Not defined in the loaded files.")

    def _on_menu(self, row, x: float, y: float) -> None:
        self._history.select_row(row)
        self.emit("menu", *(row.translate_coordinates(self, x, y) or (x, y)))

    def _on_history_selected(self, _list, row) -> None:
        if row is not None and row.get_index() < len(self._entries):
            self.right.show_location(self._entries[row.get_index()][2])

    # ── Comparison ───────────────────────────────────────────────────────────

    def show_sides(self, left: Location | None, right: Location | None) -> None:
        for pane, location, side in ((self.left, left, "Left"), (self.right, right, "Right")):
            if location:
                pane.show_location(location, f"{side}  ·  ")
            else:
                pane.show_message("Not present on this side.", side)
