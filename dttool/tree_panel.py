"""The sidebar: a searchable, filterable tree of nodes."""

from __future__ import annotations

from collections.abc import Callable

from .common import STATUS, Row, keep_in_view, name_markup, on_right_click, set_status_class
from .inline_edit import EditableCell

from gi.repository import Adw, Gio, GObject, Gtk


class TreePanel(Gtk.Box):
    """Shows either a parsed tree (Node) or a comparison (NodeDiff).

    Both offer name, path, status, labels and children, which is all it needs.
    """

    __gtype_name__ = "DtToolTreePanel"
    __gsignals__ = {
        "node-selected": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "menu": (GObject.SignalFlags.RUN_FIRST, None, (float, float)),  # for the selected node
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.root = None
        self.comparing = False
        self._parents = {}          # node -> parent node
        self._by_path = {}
        self._paths = {}            # node -> path
        self._rows: dict[str, Row] = {}
        self._bound = {}            # TreeExpander -> Gtk.ListItem on screen
        self._settling = False      # scrolling back after a rebuild
        self._model = None          # Gtk.TreeListModel
        self._selection = None
        self._selected = None       # selected node
        self._expanded = {"/"}      # paths open in the unfiltered tree
        self._filtered = False
        self._updating = False

        self.search = Gtk.SearchEntry(placeholder_text="Search nodes and labels", hexpand=True)
        self.search.connect("search-changed", lambda *_: self._rebuild())
        self.search.connect("activate", lambda *_: self._select_first_match())
        self.search.connect("stop-search", lambda *_: self.search.set_text(""))
        self._in_properties = Gtk.ToggleButton(
            icon_name="view-list-symbolic", tooltip_text="Also search property names and values")
        self._in_properties.connect("toggled", self._on_scope_toggled)
        row = Gtk.Box(spacing=6, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        row.append(self.search)
        row.append(self._in_properties)
        self.append(row)

        self._changes_only = Gtk.CheckButton(
            label="Only show differences", active=True,
            margin_start=6, margin_end=6, margin_bottom=6, visible=False)
        self._changes_only.connect("toggled", lambda *_: self._rebuild())
        self.append(self._changes_only)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_row)
        factory.connect("bind", self._bind_row)
        factory.connect("unbind", self._unbind_row)
        self._list = Gtk.ListView(factory=factory)
        self._list.connect("activate", self._on_activate)
        self.list = self._list

        self._empty = Adw.StatusPage(icon_name="edit-find-symbolic", title="No Matches")
        self._empty.add_css_class("compact")
        self._stack = Gtk.Stack(vexpand=True)
        self._stack.add_named(
            Gtk.ScrolledWindow(child=self._list, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC), "list")
        self._stack.add_named(self._empty, "empty")
        self.append(self._stack)

    # ── Public ───────────────────────────────────────────────────────────────

    def load(self, root, comparing: bool, keep_expanded: bool = False) -> None:
        """Show a tree from scratch."""
        if keep_expanded:
            self._remember_expanded()
        else:
            self._expanded = {"/"}
        self.comparing = comparing
        self._index(root)
        self._selected = None
        self._model = None
        self._updating = True
        self._changes_only.set_visible(comparing)
        self.search.set_text("")
        self._updating = False
        self._rebuild()

    def refresh(self, root, renamed: tuple[str, str] | None = None) -> None:
        """Show a new version of the same tree with as little change as possible."""
        before = list(self._by_path)
        selected = self._paths.get(self._selected)
        self._remember_expanded()
        self._index(root)
        if renamed:
            old, new = renamed
            self._expanded = {new + p[len(old):] if p == old or p.startswith(old + "/") else p
                              for p in self._expanded}
            if selected == old:
                selected = new
        self._selected = self._by_path.get(selected)
        if list(self._by_path) == before:
            for path, row in self._rows.items():
                row.data = self._by_path[path]
            for item in list(self._bound.values()):
                self._show_row(item)
            return
        scroll = self._list.get_vadjustment()
        position, frames = scroll.get_value(), 0

        def restore(*_args) -> bool:
            nonlocal frames
            frames += 1
            scroll.set_value(position)
            if frames < 3:
                return True
            self._settling = False
            selected = self._selection.get_selected()
            if selected != Gtk.INVALID_LIST_POSITION:
                self._list.scroll_to(selected, Gtk.ListScrollFlags.NONE, None)
            return False

        self._rebuild(remember=False)
        self._settling = True
        self._list.add_tick_callback(restore)

    def _index(self, root) -> None:
        self.root = root
        self._parents, self._by_path, self._paths = {root: None}, {}, {}
        for node in root.walk():
            path = node.path
            self._by_path[path] = node
            self._paths[node] = path
            for child in node.children.values():
                self._parents[child] = node

    def find(self, path: str):
        return self._by_path.get(path)

    def reveal(self, path: str) -> None:
        """Select a node, opening its ancestors and lifting filters if needed."""
        node = self._by_path.get(path)
        if node is None:
            return
        if self._position_of(node) is None:
            self._updating = True
            self.search.set_text("")
            if self.comparing and not node.has_changes:
                self._changes_only.set_active(False)
            self._updating = False
            self._rebuild()
        position = self._position_of(node)
        if position is not None:
            self._list.scroll_to(position, Gtk.ListScrollFlags.SELECT, None)

    def edit_name(self, text: str, commit: Callable, closed: Callable | None = None) -> None:
        """Turn the selected node's name into a text field."""
        frames = 0

        def attempt(*_args) -> bool:        # the row may still have to scroll into view
            nonlocal frames
            if self._settling:
                return True
            frames += 1
            for item in self._bound.values():
                if item.get_item().get_item().data is self._selected:
                    self._name_cell(item).edit(text, commit, closed=closed)
                    keep_in_view(self._list, item)
                    return False
            return frames < 20

        self._list.add_tick_callback(attempt)

    # ── Filtering ────────────────────────────────────────────────────────────

    def _matches(self, node, query: str) -> bool:
        if query in node.name.lower() or any(query in label.lower() for label in node.labels):
            return True
        if "/" in query and query in node.path.lower():
            return True
        if not self._in_properties.get_active():
            return False
        if self.comparing:
            return any(
                query in prop.name.lower()
                or any(query in (side.value or "").lower() for side in (prop.left, prop.right) if side)
                for prop in node.properties)
        return any(query in prop.name.lower() or query in (prop.current.value or "").lower()
                   for prop in node.properties.values())

    def _filter(self):
        """Return (visible paths or None for all, nodes to expand)."""
        query = self.search.get_text().strip().lower()
        changes_only = self.comparing and self._changes_only.get_active()
        if not query and not changes_only:
            return None, {self._by_path[p] for p in self._expanded if p in self._by_path}

        visible, expand = set(), set()

        def visit(node, below_match: bool) -> bool:
            if changes_only and not node.has_changes:
                return False
            hit = not query or self._matches(node, query)
            inner = False
            for child in node.children.values():
                inner |= visit(child, below_match or (hit and bool(query)))
            if hit or inner or below_match:
                visible.add(self._paths[node])
            # An added or removed subtree is one difference: leave it closed.
            if inner and (query or node.status not in ("added", "removed")):
                expand.add(node)
            return hit or inner

        visit(self.root, False)
        return visible, expand

    # ── Model ────────────────────────────────────────────────────────────────

    def _remember_expanded(self) -> None:
        if self._model is None or self._filtered:
            return
        rows = (self._model.get_row(i) for i in range(self._model.get_n_items()))
        self._expanded = {self._paths[row.get_item().data] for row in rows if row.get_expanded()}

    def _rebuild(self, remember: bool = True) -> None:
        if self.root is None or self._updating:
            return
        if remember:
            self._remember_expanded()
        self._rows = {}
        visible, expand = self._filter()
        self._filtered = visible is not None

        def children_of(row: Row):
            nodes = [n for n in row.data.children.values()
                     if visible is None or self._paths[n] in visible]
            return self._store(nodes) if nodes else None

        top = [self.root] if visible is None or "/" in visible else []
        self._model = Gtk.TreeListModel.new(self._store(top), False, False, children_of)
        index = 0
        while index < self._model.get_n_items():
            row = self._model.get_row(index)
            if row.get_item().data in expand:
                row.set_expanded(True)
            index += 1

        self._updating = True
        self._selection = Gtk.SingleSelection(model=self._model, autoselect=False, can_unselect=True)
        self._selection.set_selected(Gtk.INVALID_LIST_POSITION)
        self._selection.connect("notify::selected", self._on_selected)
        if not top and self._list.get_focus_child():
            self.search.grab_focus()    # the focused row is about to vanish
        self._list.set_model(self._selection)
        if self._selected is not None:
            position = self._position_of(self._selected, expand=False)
            if position is not None:
                self._selection.set_selected(position)
        self._updating = False

        if not top:
            searching = bool(self.search.get_text().strip())
            self._empty.set_title("No Matches" if searching else "No Differences")
        self._stack.set_visible_child_name("list" if top else "empty")

    def _position_of(self, node, expand: bool = True) -> int | None:
        """Row index of a node, optionally expanding its ancestors on the way."""
        chain = []
        while node is not None:
            chain.append(node)
            node = self._parents.get(node)
        row = self._model.get_row(0) if self._model else None
        if row is None:
            return None
        chain.reverse()
        for child in chain[1:]:
            if not row.get_expanded():
                if not expand:
                    return None
                row.set_expanded(True)
            siblings = row.get_children()
            for index in range(siblings.get_n_items() if siblings else 0):
                if siblings.get_item(index).data is child:
                    row = row.get_child_row(index)
                    break
            else:
                return None
        return row.get_position()

    # ── Events ───────────────────────────────────────────────────────────────

    def _on_scope_toggled(self, button) -> None:
        self.search.set_placeholder_text(
            "Search nodes and properties" if button.get_active() else "Search nodes and labels")
        if self.search.get_text():
            self._rebuild()

    def _on_selected(self, *_args) -> None:
        row = self._selection.get_selected_item()
        if self._updating or row is None:
            return
        self._selected = row.get_item().data
        self.emit("node-selected", self._selected)

    def _on_activate(self, _list, position: int) -> None:
        row = self._model.get_row(position)
        row.set_expanded(not row.get_expanded())

    def _select_first_match(self) -> None:
        query = self.search.get_text().strip().lower()
        if not query or self._model is None:
            return
        for index in range(self._model.get_n_items()):
            if self._matches(self._model.get_row(index).get_item().data, query):
                self._list.scroll_to(index, Gtk.ListScrollFlags.SELECT | Gtk.ListScrollFlags.FOCUS, None)
                return

    def _store(self, nodes) -> Gio.ListStore:
        rows = [Row(node) for node in nodes]
        self._rows.update((self._paths[row.data], row) for row in rows)
        store = Gio.ListStore(item_type=Row)
        store.splice(0, 0, rows)
        return store

    def _setup_row(self, _factory, item) -> None:
        box = Gtk.Box(spacing=6)
        label = Gtk.Label()
        label.add_css_class("dim-label")
        name = EditableCell()
        name.set_valign(Gtk.Align.CENTER)
        name.label.set_wrap(False)
        mark = Gtk.Label(margin_start=2)
        mark.add_css_class("caption")
        for widget in (label, name, mark):
            box.append(widget)
        expander = Gtk.TreeExpander(child=box)
        item.set_child(expander)

        def on_menu(x: float, y: float) -> None:
            self._selection.set_selected(item.get_position())
            point = expander.translate_coordinates(self, x, y)
            self.emit("menu", *(point or (x, y)))

        on_right_click(expander, on_menu)

    @staticmethod
    def _name_cell(item) -> EditableCell:
        return item.get_child().get_child().get_first_child().get_next_sibling()

    def _bind_row(self, _factory, item) -> None:
        item.get_child().set_list_row(item.get_item())
        self._bound[item.get_child()] = item
        self._show_row(item)

    def _unbind_row(self, _factory, item) -> None:
        self._name_cell(item).stop()
        self._bound.pop(item.get_child(), None)

    def _show_row(self, item) -> None:
        node = item.get_item().get_item().data
        expander = item.get_child()
        label = expander.get_child().get_first_child()
        name = self._name_cell(item)
        mark = name.get_next_sibling()

        label.set_text(f"{node.labels[0]}:" if node.labels else "")
        label.set_visible(bool(node.labels))
        name.label.set_markup(name_markup(node.name, node.status))
        mark.set_text(STATUS[node.status][1])
        for widget in (name.label, mark):
            set_status_class(widget, node.status)
        tooltip = self._paths.get(node, node.name)
        if node.status not in ("original", "unchanged"):
            tooltip += f"\n{STATUS[node.status][2]}"
        expander.set_tooltip_text(tooltip)
