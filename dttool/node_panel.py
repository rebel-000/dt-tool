"""A node's heading and its table of properties."""

from __future__ import annotations

from collections.abc import Callable

from .common import STATUS, Row, keep_in_view, name_markup, on_right_click, set_status_class, value_markup
from .diff import NodeDiff
from .inline_edit import EditableCell
from .model import Change, Node, Tree

from gi.repository import Adw, Gio, GObject, Gtk, Pango

_DIFF_ORDER = {"changed": 0, "added": 1, "removed": 2, "unchanged": 3}


class _PropertyRow(Row):
    """One table row; ``left`` is unused outside comparisons."""

    __gtype_name__ = "DtToolPropertyRow"

    def __init__(self, data, name: str, status: str,
                 left: Change | None, right: Change | None):
        super().__init__(data)
        self.name, self.status, self.left, self.right = name, status, left, right

    def take(self, other: _PropertyRow) -> None:
        self.data, self.status = other.data, other.status
        self.left, self.right = other.left, other.right


class NodePanel(Gtk.Box):
    __gtype_name__ = "DtToolNodePanel"
    __gsignals__ = {
        "link": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # a Property, a PropertyDiff, or None when only the node is selected
        "property-selected": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # "name", "labels", "property" or "value" was double-clicked or activated
        "edit-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "layer-chosen": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "menu": (GObject.SignalFlags.RUN_FIRST, None, (float, float)),
    }

    def __init__(self, comparing: bool):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._comparing = comparing
        self._node = None
        self._left: Tree | None = None
        self._right: Tree | None = None
        self._resolve = lambda label, path: None
        self._layers: list[int | None] = [None]
        self._choices: list[str] = []
        self._show_macros = True
        self._updating = False
        self._bound: dict[tuple, tuple] = {}        # (column, list item) -> binder
        self._clicked_column = "value"

        self._name = EditableCell()
        self._name.label.set_wrap(False)
        self._name.label.set_ellipsize(Pango.EllipsizeMode.END)
        self._name.label.add_css_class("title-3")
        self._status = Gtk.Label(valign=Gtk.Align.CENTER, hexpand=True, xalign=0)
        self._status.add_css_class("caption-heading")
        self._path = Gtk.Label(xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.START)
        self._path.add_css_class("dim-label")
        self._labels = EditableCell()
        self._labels.set_valign(Gtk.Align.CENTER)
        self._labels.label.set_wrap(False)
        self._labels.label.set_ellipsize(Pango.EllipsizeMode.END)
        self._labels.label.add_css_class("dim-label")
        title = Gtk.Box(spacing=12)
        title.append(self._name)
        title.append(self._status)
        where = Gtk.Box(spacing=6)
        where.append(self._path)
        self._dot = Gtk.Label(label="·")
        self._dot.add_css_class("dim-label")
        where.append(self._dot)
        where.append(self._labels)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        text.append(title)
        text.append(where)
        for cell, what in ((self._name, "name"), (self._labels, "labels")):
            if not comparing:
                cell.label.set_tooltip_text("Double-click to edit")
            click = Gtk.GestureClick()
            click.connect("pressed", self._on_heading_pressed, what)
            cell.label.add_controller(click)

        self._layer_choice = Gtk.DropDown(
            valign=Gtk.Align.CENTER, tooltip_text="Look at the values after an earlier step")
        self._layer_choice.connect("notify::selected", self._on_layer_chosen)
        self.add_button = Gtk.Button(
            icon_name="list-add-symbolic", valign=Gtk.Align.CENTER, visible=not comparing,
            action_name="edit.property-add", tooltip_text="Add a property")
        header = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_top=9, margin_bottom=9)
        header.append(text)
        header.append(self._layer_choice)
        header.append(self.add_button)

        self._store = Gio.ListStore(item_type=_PropertyRow)
        self._selection = Gtk.SingleSelection(model=self._store, autoselect=False, can_unselect=True)
        self._selection.connect("notify::selected", self._on_selected)
        self.table = Gtk.ColumnView(model=self._selection, show_row_separators=True)
        self.table.add_css_class("data-table")
        self.table.connect("activate", lambda *_: self.emit("edit-requested", self._clicked_column))
        on_right_click(self.table, self._on_background_menu)

        self._name_column = self._add_column("property", "Property", self._bind_name, width=210)
        if comparing:
            self._add_column("value", "Value  (left │ right where they differ)",
                             self._bind_pair, expand=True)
        else:
            self._add_column("value", "Value", self._bind_value, expand=True)
            self._source_column = self._add_column("source", "Source", self._bind_source, width=210)

        self._empty = Adw.StatusPage(title="No Properties")
        self._empty.add_css_class("compact")
        on_right_click(self._empty, lambda x, y: self._menu_at(self._empty, x, y))
        self._stack = Gtk.Stack(vexpand=True)
        self._stack.add_named(Gtk.ScrolledWindow(child=self.table), "table")
        self._stack.add_named(self._empty, "empty")

        self.append(header)
        self.append(Gtk.Separator())
        self.append(self._stack)

    # ── Public ───────────────────────────────────────────────────────────────

    def reset(self, left: Tree | None, right: Tree, resolve: Callable) -> None:
        """Set the tree(s) that shown nodes belong to."""
        self._left, self._right, self._resolve = left, right, resolve

    def show_node(self, node: Node | NodeDiff) -> None:
        """Show a node, keeping the selected property if it still exists."""
        same = self._node is not None and self._node.path == node.path
        selected = self.selected_name() if same else None
        self._node = node
        self._name.stop()
        self._labels.stop()
        self._name.label.set_markup(name_markup(node.name, node.status))
        self._path.set_text(node.path)
        self._labels.label.set_text(", ".join(node.labels) or "no label")
        for widget in (self._dot, self._labels):        # "no label" is there to click on
            widget.set_visible(bool(node.labels) or not self._comparing)
        shown = node.status not in ("original", "unchanged")
        self._status.set_text(STATUS[node.status][2] if shown else "")
        set_status_class(self._status, node.status)

        layers, choices = [None], ["All steps"]
        if isinstance(node, Node):
            for layer in dict.fromkeys(touch.layer for touch in node.touches):
                layers.append(layer.index)
                choices.append(f"Up to {layer}")
        self._updating = True
        self._layers = layers
        if choices != self._choices or not same:
            self._choices = choices
            self._layer_choice.set_model(Gtk.StringList.new(choices))
            self._layer_choice.set_selected(0)
            self._layer_choice.set_visible(len(choices) > 2)
        self._updating = False
        self._fill(selected)

    @property
    def shows_all_layers(self) -> bool:
        return self._layer_choice.get_selected() in (0, Gtk.INVALID_LIST_POSITION)

    def set_show_macros(self, show: bool) -> None:
        self._show_macros = show
        self._rebind()

    def set_show_source(self, show: bool) -> None:
        self._source_column.set_visible(show)
        narrow, wide = 150, 210         # leave a width chosen by hand alone
        if self._name_column.get_fixed_width() in (narrow, wide):
            self._name_column.set_fixed_width(wide if show else narrow)

    def selected_name(self) -> str | None:
        row = self._selection.get_selected_item()
        return row.name if row else None

    def select(self, name: str | None) -> None:
        for position, row in enumerate(self._store):
            if row.name == name:
                self.table.scroll_to(position, None, Gtk.ListScrollFlags.SELECT, None)
                return

    def edit_heading(self, what: str, text: str, commit: Callable) -> None:
        (self._name if what == "name" else self._labels).edit(text, commit)

    def edit_property(self, column: str, name: str, text: str, commit: Callable,
                      complete: Callable, closed: Callable | None = None) -> None:
        """Turn the cell of a property into a text field; column as for signals."""
        self.select(name)
        frames = 0

        def attempt(*_args) -> bool:        # the row may still have to scroll into view
            nonlocal frames
            frames += 1
            for (kind, item), _bind in self._bound.items():
                if kind == column and item.get_item().name == name:
                    item.get_child().edit(text, commit, complete, column == "value", closed)
                    keep_in_view(self.table, item)
                    return False
            return frames < 20

        self.table.add_tick_callback(attempt)

    # ── Contents ─────────────────────────────────────────────────────────────

    def _fill(self, selected: str | None = None) -> None:
        rows = []
        if isinstance(self._node, NodeDiff):
            for prop in sorted(self._node.properties, key=lambda p: _DIFF_ORDER[p.status]):
                rows.append(_PropertyRow(prop, prop.name, prop.status, prop.left, prop.right))
        else:
            layer = self._layers[self._layer_choice.get_selected()] if len(self._layers) > 1 else None
            for prop in self._node.properties.values():
                change = prop.as_of(layer)
                if change:
                    rows.append(_PropertyRow(prop, prop.name, prop.status, None, change))
        self._updating = True
        if [row.name for row in rows] == [row.name for row in self._store]:
            for shown, new in zip(self._store, rows):   # keeps the scroll position
                shown.take(new)
            self._rebind()
        else:
            self._store.splice(0, self._store.get_n_items(), rows)
        position = next((i for i, row in enumerate(rows) if row.name == selected),
                        Gtk.INVALID_LIST_POSITION)
        self._selection.set_selected(position)
        self._updating = False
        self._stack.set_visible_child_name("table" if rows else "empty")
        self._on_selected()

    def _on_selected(self, *_args) -> None:
        if not self._updating:
            row = self._selection.get_selected_item()
            self.emit("property-selected", row.data if row else None)

    def _on_layer_chosen(self, *_args) -> None:
        if not self._updating and self._node is not None:
            self._fill(self.selected_name())
            self.emit("layer-chosen")

    def _on_heading_pressed(self, _gesture, presses: int, _x, _y, what: str) -> None:
        if presses == 2:
            self.emit("edit-requested", what)

    def _menu_at(self, widget: Gtk.Widget, x: float, y: float) -> None:
        self.emit("menu", *(widget.translate_coordinates(self, x, y) or (x, y)))

    def _on_background_menu(self, x: float, y: float) -> None:
        """Right-click on a row lands here too, after the cell selected it."""
        self._menu_at(self.table, x, y)

    # ── Columns ──────────────────────────────────────────────────────────────

    def _add_column(self, kind: str, title: str, bind: Callable, width: int = -1,
                    expand: bool = False) -> Gtk.ColumnViewColumn:
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_cell, kind)
        factory.connect("bind", self._on_bind, kind, bind)
        factory.connect("unbind", self._on_unbind, kind)
        column = Gtk.ColumnViewColumn(
            title=title, factory=factory, resizable=True, expand=expand, fixed_width=width)
        self.table.append_column(column)
        return column

    def _setup_cell(self, _factory, item, kind: str) -> None:
        if kind == "value" and self._comparing:
            box = Gtk.Box(homogeneous=True, spacing=12)
            box.append(self._new_cell())
            box.append(self._new_cell())
            item.set_child(box)
        else:
            item.set_child(self._new_cell())

        def pressed(gesture, _presses, _x, _y) -> None:
            self._clicked_column = "property" if kind == "property" else "value"
            if gesture.get_current_button() == 3:
                self._selection.set_selected(item.get_position())

        click = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", pressed)
        item.get_child().add_controller(click)

    def _new_cell(self) -> EditableCell:
        return EditableCell(on_link=lambda uri: self.emit("link", uri))

    def _on_bind(self, _factory, item, kind: str, bind: Callable) -> None:
        self._bound[kind, item] = bind
        bind(item.get_item(), item.get_child())

    def _on_unbind(self, _factory, item, kind: str) -> None:
        self._bound.pop((kind, item), None)
        if isinstance(item.get_child(), EditableCell):
            item.get_child().stop()

    def _rebind(self) -> None:
        for (_kind, item), bind in list(self._bound.items()):
            bind(item.get_item(), item.get_child())

    def _bind_name(self, row: _PropertyRow, cell: EditableCell) -> None:
        mark = STATUS[row.status][1]
        cell.label.set_markup(
            name_markup(row.name, row.status) + (f"  <small>{mark}</small>" if mark else ""))
        set_status_class(cell.label, row.status)
        cell.set_tooltip_text(STATUS[row.status][2])

    def _bind_value(self, row: _PropertyRow, cell: EditableCell) -> None:
        self._show_value(cell, row.right, self._right)

    def _bind_pair(self, row: _PropertyRow, box: Gtk.Box) -> None:
        """One centred value when both sides agree, otherwise two halves."""
        left = box.get_first_child()
        right = left.get_next_sibling()
        same = row.status == "unchanged"
        self._show_value(left, row.left, self._left)
        right.set_visible(not same)
        for label in (left.label, left.note):
            label.set_halign(Gtk.Align.CENTER if same else Gtk.Align.FILL)
        if not same:
            self._show_value(right, row.right, self._right)

    def _show_value(self, cell: EditableCell, change: Change | None, tree: Tree) -> None:
        cell.label.add_css_class("monospace")
        cell.label.remove_css_class("error")
        cell.set_tooltip_text(None)
        if change is None:
            cell.label.set_markup('<span alpha="50%">—</span>')
            cell.set_note("")
            return
        cell.label.set_markup(value_markup(change.value, self._resolve))
        if change.deleted:
            cell.label.add_css_class("error")
        macros = tree.macros_in(change.value)
        if macros:
            cell.set_tooltip_text("\n".join(
                f"{m.signature} = {m.value}  ({m.location})" for m in macros))
        # No-break spaces keep each "NAME = value" on one line.
        cell.set_note("   ".join(f"{m.signature}\u00a0=\u00a0{m.value}" for m in macros)
                      if self._show_macros else "")

    def _bind_source(self, row: _PropertyRow, cell: EditableCell) -> None:
        location = row.right.location
        cell.label.set_text(str(location))
        cell.label.add_css_class("dim-label")
        cell.set_tooltip_text(f"{location.file}:{location.line}\nin {row.right.layer.target}")
