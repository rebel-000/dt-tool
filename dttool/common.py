"""Small pieces shared by the interface modules."""

from __future__ import annotations

import re
from collections.abc import Callable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")

from gi.repository import GLib, GObject  # noqa: E402

# status -> (style class from the theme, mark, description)
STATUS = {
    "original":   ("", "", "Original"),
    "overridden": ("accent", "●", "Overridden"),
    "deleted":    ("error", "✕", "Deleted"),
    "unresolved": ("warning", "?", "Not defined in the loaded files"),
    "unchanged":  ("", "", "Unchanged"),
    "changed":    ("accent", "●", "Changed"),
    "added":      ("success", "+", "Added"),
    "removed":    ("error", "−", "Removed"),
}
STATUS_CLASSES = ("accent", "error", "warning", "success")
STRUCK_OUT = ("deleted", "removed")

_REFERENCE = re.compile(r'"(?:\\.|[^"\\])*+"|&(?:(\w+)|\{([^}]+)\})')


class Row(GObject.Object):
    """Carries a plain Python object through a GListModel."""

    __gtype_name__ = "DtToolRow"

    def __init__(self, data):
        super().__init__()
        self.data = data


def set_status_class(widget, status: str) -> None:
    for name in STATUS_CLASSES:
        widget.remove_css_class(name)
    if STATUS[status][0]:
        widget.add_css_class(STATUS[status][0])


def name_markup(name: str, status: str) -> str:
    text = GLib.markup_escape_text(name)
    return f"<s>{text}</s>" if status in STRUCK_OUT else text


def value_markup(value: str | None, resolve: Callable[[str, str], str | None]) -> str:
    """Pango markup for a property value, with &references as links.

    ``resolve(label, path)`` returns the target node's path, or None.
    """
    if value is None:
        return "<i>deleted</i>"
    if value == "":
        return '<span alpha="60%"><i>true</i></span>'
    out, pos = [], 0
    for match in _REFERENCE.finditer(value):
        label, path = match.groups()
        target = resolve(label, path) if label or path else None
        if target:
            out.append(GLib.markup_escape_text(value[pos:match.start()]))
            out.append(f'<a href="{GLib.markup_escape_text(target)}">'
                       f"{GLib.markup_escape_text(match.group())}</a>")
            pos = match.end()
    out.append(GLib.markup_escape_text(value[pos:]))
    return "".join(out)


def popup_menu(widget, x: float, y: float, sections) -> None:
    """Show a context menu. Sections hold (label, action, accelerator or None)."""
    from gi.repository import Gdk, Gio, Gtk

    menu = Gio.Menu()
    for entries in sections:
        section = Gio.Menu()
        for label, action, accel in entries:
            item = Gio.MenuItem.new(label, action)
            if accel:
                item.set_attribute_value("accel", GLib.Variant.new_string(accel))
            section.append_item(item)
        menu.append_section(None, section)
    popover = Gtk.PopoverMenu(menu_model=menu, has_arrow=False, halign=Gtk.Align.START)
    popover.set_parent(widget)
    spot = Gdk.Rectangle()
    spot.x, spot.y, spot.width, spot.height = int(x), int(y), 1, 1
    popover.set_pointing_to(spot)
    # The chosen action runs after "closed", so detach a little later.
    popover.connect("closed", lambda p: GLib.timeout_add(200, lambda: p.unparent()))
    popover.popup()


def on_right_click(widget, handler: Callable[[float, float], None]) -> None:
    from gi.repository import Gdk, Gtk

    click = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)

    def pressed(gesture, _presses, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        handler(x, y)

    click.connect("pressed", pressed)
    widget.add_controller(click)


def add_shortcuts(widget, shortcuts: dict[str, str]) -> None:
    """Keys that trigger actions while the focus is inside a widget."""
    from gi.repository import Gtk

    controller = Gtk.ShortcutController()
    for keys, action in shortcuts.items():
        controller.add_shortcut(Gtk.Shortcut.new(
            Gtk.ShortcutTrigger.parse_string(keys), Gtk.NamedAction.new(action)))
    widget.add_controller(controller)


def on_theme_changed(widget, callback: Callable[[], None]) -> None:
    """Call back on changes of the theme's colours for as long as a widget is in use."""
    from gi.repository import Adw

    style = Adw.StyleManager.get_default()
    handlers = []

    def realized(_widget) -> None:
        handlers.extend(style.connect(f"notify::{name}", lambda *_: callback())
                        for name in ("dark", "accent-color"))
        callback()

    def unrealized(_widget) -> None:
        while handlers:
            style.disconnect(handlers.pop())

    widget.connect("realize", realized)
    widget.connect("unrealize", unrealized)


def keep_in_view(view, item) -> None:
    """Scroll a list or table so that a row which just grew is fully visible."""
    from gi.repository import Gtk

    frames = 0

    def scroll(*_args) -> bool:         # the new height is known a frame later
        nonlocal frames
        frames += 1
        if frames < 3:
            return True
        position = item.get_position()
        if position != Gtk.INVALID_LIST_POSITION:
            where = (position, None) if isinstance(view, Gtk.ColumnView) else (position,)
            view.scroll_to(*where, Gtk.ListScrollFlags.NONE, None)
        return False

    view.add_tick_callback(scroll)
