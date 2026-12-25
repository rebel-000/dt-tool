"""The stack of files: the base source with overlays applied on top."""

from __future__ import annotations

import os

from .common import on_right_click

from gi.repository import Gdk, Gio, GObject, Gtk, Pango


class LayerPanel(Gtk.Box):
    __gtype_name__ = "DtToolLayerPanel"
    __gsignals__ = {
        "layer-selected": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        "layer-moved": (GObject.SignalFlags.RUN_FIRST, None, (int, int)),
        "menu": (GObject.SignalFlags.RUN_FIRST, None, (float, float)),  # for the selected layer
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._updating = False
        title = Gtk.Label(label="Layers", xalign=0, hexpand=True, margin_start=6)
        title.add_css_class("heading")
        title.set_tooltip_text("Edits go to the selected layer. The tree shows everything up to it.")
        menu = Gio.Menu()
        menu.append("New Overlay", "edit.layer-new")
        menu.append("Add Overlay File…", "edit.layer-add")
        add = Gtk.MenuButton(icon_name="list-add-symbolic", menu_model=menu,
                             tooltip_text="Add an overlay")
        add.add_css_class("flat")
        header = Gtk.Box(margin_start=6, margin_end=6, margin_top=3, margin_bottom=3)
        header.append(title)
        header.append(add)
        self.append(header)

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE)
        self.list.connect("row-selected", self._on_selected)
        self._scroller = Gtk.ScrolledWindow(child=self.list, propagate_natural_height=True,
                                            max_content_height=170)
        self.append(self._scroller)
        self.append(Gtk.Separator())

    def show(self, layers: tuple[str, ...], active: int, modified: list[str]) -> None:
        self._updating = True
        self.list.remove_all()
        for index, path in enumerate(layers):
            self.list.append(self._new_row(index, path, path in modified, index > active))
        self.list.select_row(self.list.get_row_at_index(active))
        # A scrollbar would reserve more height than a single row needs.
        many = len(layers) > 5
        self._scroller.set_policy(Gtk.PolicyType.NEVER,
                                  Gtk.PolicyType.AUTOMATIC if many else Gtk.PolicyType.NEVER)
        self._updating = False

    def _new_row(self, index: int, path: str, modified: bool, unused: bool) -> Gtk.ListBoxRow:
        name = Gtk.Label(label=os.path.basename(path), xalign=0, hexpand=True,
                         ellipsize=Pango.EllipsizeMode.MIDDLE)
        if unused:
            name.add_css_class("dim-label")
        box = Gtk.Box(spacing=6, margin_start=6, margin_end=6, margin_top=4, margin_bottom=4)
        kind = Gtk.Image(icon_name="view-list-symbolic" if index else "text-x-generic-symbolic")
        kind.add_css_class("dim-label")
        box.append(kind)
        box.append(name)
        if modified:
            dot = Gtk.Label(label="●", tooltip_text="Not saved yet")
            dot.add_css_class("caption")
            dot.add_css_class("accent")
            box.append(dot)
        row = Gtk.ListBoxRow(child=box, tooltip_text=path + (
            "\nAbove the selected layer, so not shown in the tree" if unused else ""))

        def on_menu(x: float, y: float) -> None:
            self.list.select_row(row)
            # Selecting rebuilds the rows, so aim at the one in its place now.
            current = self.list.get_row_at_index(index)
            point = current.translate_coordinates(self, x, y) if current else None
            self.emit("menu", *(point or (x, y)))

        on_right_click(row, on_menu)
        if index:                                   # overlays can be reordered
            drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
            drag.connect("prepare", lambda *_: Gdk.ContentProvider.new_for_value(index))
            drag.connect("drag-begin", lambda source, _drag: source.set_icon(
                Gtk.WidgetPaintable.new(row), 0, 0))
            row.add_controller(drag)
        drop = Gtk.DropTarget.new(GObject.TYPE_INT, Gdk.DragAction.MOVE)
        drop.connect("drop", self._on_drop, index)
        row.add_controller(drop)
        return row

    def _on_drop(self, _target, source: int, _x, _y, index: int) -> bool:
        if index == source:
            return False
        self.emit("layer-moved", source, max(index, 1))
        return True

    def _on_selected(self, _list, row) -> None:
        if row is not None and not self._updating:
            self.emit("layer-selected", row.get_index())
