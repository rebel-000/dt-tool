"""Labels that turn into a text field in place, with completion."""

from __future__ import annotations

import re
from collections.abc import Callable

from .common import set_status_class  # noqa: F401  (selects the GTK version first)

from gi.repository import Gdk, GLib, Gtk, Pango

# commit(text) returns an error message to keep editing, or None when done.
Commit = Callable[[str], str | None]
# complete(text before the cursor) returns (characters to replace, candidates).
Complete = Callable[[str], tuple[int, list[str]]]

MAX_CANDIDATES = 200


def rank(candidates, typed: str) -> list[str]:
    """Candidates containing what was typed, those starting with it first."""
    typed = typed.lower()
    hits = [c for c in candidates if typed in c.lower() and c.lower() != typed]
    hits.sort(key=lambda c: not c.lower().startswith(typed))    # stable
    return hits[:MAX_CANDIDATES]


class _Field(Gtk.TextView):
    """A text view as tall as its text.

    GTK only finds out the height of a text view some time after showing it, so
    a new one starts out collapsed. This one measures the text itself.
    """

    __gtype_name__ = "DtToolInlineField"

    def __init__(self, multiline: bool):
        super().__init__(
            monospace=True, accepts_tab=False, hexpand=True, left_margin=4, right_margin=4,
            top_margin=2, bottom_margin=2,
            wrap_mode=Gtk.WrapMode.WORD_CHAR if multiline else Gtk.WrapMode.NONE)
        self._multiline = multiline
        self.get_buffer().connect("changed", lambda *_: self.queue_resize())

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 40, 160, -1, -1
        buffer = self.get_buffer()
        layout = self.create_pango_layout(buffer.get_text(*buffer.get_bounds(), False))
        if self._multiline and for_size > 0:
            width = for_size - self.get_left_margin() - self.get_right_margin()
            layout.set_width(max(width, 1) * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        height = layout.get_pixel_size()[1] + self.get_top_margin() + self.get_bottom_margin()
        return height, height, -1, -1


class _Editor(Gtk.Box):
    """The text field: Enter commits, Escape cancels, leaving it commits."""

    __gtype_name__ = "DtToolInlineEditor"

    def __init__(self, text: str, commit: Commit, close: Callable[[bool], None],
                 complete: Complete | None, multiline: bool):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        self._original, self._commit, self._close = text, commit, close
        self._complete, self._multiline = complete, multiline
        self._busy = True               # ignore changes until set up
        self._replace = 0

        self.view = _Field(multiline)
        self._buffer = self.view.get_buffer()
        self._buffer.set_text(text)
        self._buffer.set_enable_undo(True)
        frame = Gtk.Frame(child=self.view)
        self._error = Gtk.Label(xalign=0, wrap=True, visible=False)
        self._error.add_css_class("error")
        self._error.add_css_class("caption")
        self.append(frame)
        self.append(self._error)

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.view.add_controller(keys)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: GLib.idle_add(self._on_focus_left))
        self.view.add_controller(focus)

        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE, can_focus=False)
        self._list.connect("row-activated", lambda _list, row: self._accept(row))
        self._scroller = Gtk.ScrolledWindow(
            child=self._list, propagate_natural_height=True, propagate_natural_width=True,
            max_content_height=220, max_content_width=420, can_focus=False)
        self._popover = Gtk.Popover(
            autohide=False, has_arrow=False, can_focus=False, position=Gtk.PositionType.BOTTOM,
            halign=Gtk.Align.START, child=self._scroller)
        self._popover.set_parent(self)

        self._buffer.connect("changed", lambda *_: self._on_changed())

    def start(self) -> None:
        self.view.grab_focus()
        self._buffer.select_range(*self._buffer.get_bounds())
        self._busy = False
        if not self._original:
            self._suggest()

    def dispose_popover(self) -> None:
        self._busy = True
        self._popover.unparent()

    def text(self) -> str:
        return self._buffer.get_text(*self._buffer.get_bounds(), False)

    # ── Finishing ────────────────────────────────────────────────────────────

    def _finish(self, commit: bool, leaving: bool = False) -> None:
        if self._busy:
            return
        self._busy = True
        self._popover.popdown()
        text = self.text()
        if not commit:
            self._close(False)
            return
        error = self._commit(text)
        if error is None:
            self._close(True)
        elif leaving:
            self._close(False)
            root = self.get_root()
            if root:
                root.toast(error)
        else:
            self._error.set_text(error)
            self._error.set_visible(True)
            self._busy = False

    def _on_focus_left(self) -> bool:
        if not self._busy and not self.view.has_focus():
            root = self.get_root()
            # Switching to another window is not a decision about the text.
            if root is None or root.is_active():
                self._finish(self.text() != self._original, leaving=True)
        return GLib.SOURCE_REMOVE

    def _on_key(self, _controller, key: int, _code, modifiers) -> bool:
        completing = self._popover.get_visible()
        if key == Gdk.KEY_Escape:
            if completing:
                self._popover.popdown()
            else:
                self._finish(False)
            return True
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if self._multiline and modifiers & Gdk.ModifierType.SHIFT_MASK:
                return False
            if completing and self._list.get_selected_row() and self._chosen:
                self._accept(self._list.get_selected_row())
            else:
                self._finish(True)
            return True
        if key == Gdk.KEY_Tab:
            if completing:
                self._accept(self._list.get_selected_row() or self._list.get_row_at_index(0))
            else:
                self._finish(True)
            return True
        if completing and key in (Gdk.KEY_Down, Gdk.KEY_Up):
            self._move(1 if key == Gdk.KEY_Down else -1)
            return True
        if key == Gdk.KEY_space and modifiers & Gdk.ModifierType.CONTROL_MASK:
            self._suggest()
            return True
        return False

    # ── Completion ───────────────────────────────────────────────────────────

    _chosen = False     # did the user move into the list?

    def _on_changed(self) -> None:
        if self._busy:
            return
        self._error.set_visible(False)
        if not self._multiline and "\n" in self.text():
            self._busy = True
            self._buffer.set_text(" ".join(self.text().split()))
            self._busy = False
        self._suggest()

    def _suggest(self) -> None:
        if self._complete is None:
            return
        cursor = self._buffer.get_iter_at_mark(self._buffer.get_insert())
        before = self._buffer.get_text(self._buffer.get_start_iter(), cursor, False)
        self._replace, candidates = self._complete(before)
        self._list.remove_all()
        self._chosen = False
        for candidate in candidates:
            label = Gtk.Label(label=candidate, xalign=0, margin_start=6, margin_end=6,
                              ellipsize=Pango.EllipsizeMode.END)
            label.add_css_class("monospace")
            self._list.append(Gtk.ListBoxRow(child=label, can_focus=False))
        if not candidates:
            self._popover.popdown()
            return
        # A scrollbar would reserve more height than a few entries need.
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
                                  if len(candidates) > 5 else Gtk.PolicyType.NEVER)
        word = cursor.copy()
        word.backward_chars(min(self._replace, cursor.get_line_offset()))
        area = self.view.get_cursor_locations(word)[0]
        x, y = self.view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, area.x, area.y)
        spot = Gdk.Rectangle()
        spot.x, spot.y, spot.width, spot.height = x, y, 1, area.height + 4
        self._popover.set_pointing_to(spot)
        self._popover.popup()

    def _move(self, step: int) -> None:
        row = self._list.get_selected_row()
        index = row.get_index() + step if row and self._chosen else 0 if step > 0 else -1
        target = self._list.get_row_at_index(max(index, 0))
        if target:
            self._chosen = True
            self._list.select_row(target)
            adjustment = self._list.get_adjustment()
            _ok, bounds = target.compute_bounds(self._list)
            if adjustment:
                adjustment.clamp_page(bounds.get_y(), bounds.get_y() + bounds.get_height())

    def _accept(self, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        text = row.get_child().get_text()
        self._busy = True
        end = self._buffer.get_iter_at_mark(self._buffer.get_insert())
        start = end.copy()
        start.backward_chars(self._replace)
        self._buffer.delete(start, end)
        self._buffer.insert_at_cursor(text)
        self._busy = False
        self._popover.popdown()


class EditableCell(Gtk.Box):
    """A label with an optional note below it, editable on request."""

    __gtype_name__ = "DtToolEditableCell"

    def __init__(self, on_link: Callable[[str], None] | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.START)
        self.label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        if on_link:
            self.label.connect("activate-link", lambda _label, uri: on_link(uri) or True)
        self.note = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, visible=False)
        self.note.add_css_class("caption")
        self.note.add_css_class("dim-label")
        self.append(self.label)
        self.append(self.note)
        self._editor: _Editor | None = None

    def set_note(self, text: str) -> None:
        self.note.set_text(text)
        self.note.set_visible(bool(text) and not self.editing)

    @property
    def editing(self) -> bool:
        return self._editor is not None

    def edit(self, text: str, commit: Commit, complete: Complete | None = None,
             multiline: bool = False, closed: Callable[[bool], None] | None = None) -> None:
        """``closed(committed)`` runs after the field is gone."""
        self.stop()

        def close(committed: bool) -> None:
            self.stop()
            if closed:
                closed(committed)

        self._editor = _Editor(text, commit, close, complete, multiline)
        self.label.set_visible(False)
        self.note.set_visible(False)
        self.append(self._editor)
        self._editor.start()

    def stop(self) -> None:
        """Drop the field without saving. Harmless when not editing."""
        if self._editor:
            editor, self._editor = self._editor, None
            editor.dispose_popover()
            self.remove(editor)
            self.label.set_visible(True)
            self.note.set_visible(bool(self.note.get_text()))


# ── Completion sources ───────────────────────────────────────────────────────

_WORD = re.compile(r"&?[A-Za-z_][\w]*$|&$")


def value_completer(labels, macros, known_values: list[str]) -> Complete:
    """Complete a property value: whole known values, &labels and macros."""

    def complete(before: str) -> tuple[int, list[str]]:
        if before.count('"') % 2:                           # inside a string
            typed = before[before.rfind('"'):]
            simple = [v for v in known_values if v.startswith('"')]
            return len(typed), rank(simple, typed) if before.lstrip() == typed else []
        match = _WORD.search(before)
        if match:
            typed = match.group()
            if typed[0] == "&":
                return len(typed), rank((f"&{label}" for label in labels), typed)
            if len(typed) >= 2 and "<" in before:
                return len(typed), rank(macros, typed)
        if "\n" not in before:
            return len(before), rank(known_values, before)
        return 0, []

    return complete


def name_completer(names) -> Complete:
    return lambda before: (len(before), rank(names, before) if before else [])
