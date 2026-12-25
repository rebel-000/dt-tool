"""A tab that compares two files. It never changes them."""

from __future__ import annotations

import os

from .common import popup_menu
from .details import DetailsPane
from .diff import NodeDiff, compare
from .history import History
from .node_panel import NodePanel
from .page import Page, choose_folder, short_path
from .parser import parse_file
from .tree_panel import TreePanel

from gi.repository import Gio, Gtk


class ComparePage(Page):
    __gtype_name__ = "DtToolComparePage"

    def __init__(self, left: str, right: str, include_dirs: list[str]):
        """Raises OSError if a file cannot be read."""
        super().__init__()
        self._include_dirs = include_dirs
        self._history = History()
        self._node: NodeDiff | None = None

        self._tree = TreePanel()
        self._tree.connect("node-selected", lambda _tree, node: self._show_node(node))
        self._tree.connect("menu", self._on_menu)
        self._panel = NodePanel(comparing=True)
        self._panel.connect("link", lambda _panel, path: self._tree.reveal(path))
        self._panel.connect("property-selected", self._on_property_selected)
        self._panel.connect("menu", self._on_menu)
        self._details = DetailsPane()
        self.append(split(self._tree, self._panel, self._details))

        self.commands = {
            "reload": self._reload, "swap": self._swap, "include-dir": self._add_include_dir,
            "search": self._tree.search.grab_focus,
            "back": lambda: self._step(-1), "forward": lambda: self._step(1),
        }
        group = Gio.SimpleActionGroup()
        for name, handler in (("copy-name", lambda: self._panel.selected_name() or self._node.name),
                              ("copy-path", lambda: self._node.path),
                              ("copy-left", lambda: self._value("left")),
                              ("copy-right", lambda: self._value("right"))):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, get=handler: self.get_clipboard().set(get()))
            group.add_action(action)
        self.insert_action_group("compare", group)
        self._load(left, right)

    def _load(self, left: str, right: str) -> None:
        left_tree = parse_file(left, self._include_dirs)
        right_tree = parse_file(right, self._include_dirs)
        self._left, self._right = left_tree, right_tree
        path = self._node.path if self._node else "/"
        self._node = None
        self._panel.reset(left_tree, right_tree, self._resolve)
        self._details.reset(True, self._resolve)
        self._tree.load(compare(left_tree, right_tree), comparing=True, keep_expanded=True)
        node = self._tree.find(path) or self._tree.root
        self._show_node(node)
        if node.has_changes:
            self._tree.reveal(node.path)
        names = [os.path.basename(p) for p in (left, right)]
        folders = dict.fromkeys(short_path(os.path.dirname(p)) for p in (left, right))
        self.title = "  ↔  ".join(names)
        self.subtitle = "  ↔  ".join(folders)
        self.emit("changed")

    def _reload(self) -> None:
        self._try_load(self._left.path, self._right.path)

    def _swap(self) -> None:
        self._try_load(self._right.path, self._left.path)

    def _try_load(self, left: str, right: str) -> None:
        try:
            self._load(left, right)
        except OSError as error:
            self.toast(f"Cannot read {os.path.basename(error.filename or left)}: {error.strerror}")

    def _add_include_dir(self) -> None:
        def add(path: str) -> None:
            self._include_dirs.append(path)
            self._reload()
        choose_folder(self.get_root(), "Add Include Folder", self._right.path, add)

    def _resolve(self, label: str | None, path: str | None) -> str | None:
        for tree in (self._right, self._left):
            node = tree.labels.get(label) if label else tree.root.find(path)
            if node and self._tree.find(node.path):
                return node.path
        return None

    # ── Page ─────────────────────────────────────────────────────────────────

    def can(self, command: str) -> bool:
        return self._history.can(command)

    def set_option(self, name: str, value: bool) -> None:
        if name == "macros":
            self._panel.set_show_macros(value)
        elif name == "details":
            self._details.set_visible(value)

    @property
    def missing(self) -> list[str]:
        return list(dict.fromkeys((*self._left.missing, *self._right.missing)))

    def problems(self) -> list:
        return [(tree, problem) for tree in (self._left, self._right) for problem in tree.problems]

    def show_problem(self, tree, problem) -> None:
        pane = self._details.left if tree is self._left else self._details.right
        pane.show_location(problem.location)

    # ── Selection ────────────────────────────────────────────────────────────

    def _show_node(self, node: NodeDiff) -> None:
        self._node = node
        self._history.visit(node.path)
        self._panel.show_node(node)
        self.emit("changed")

    def _step(self, direction: int) -> None:
        path = self._history.step(direction, lambda p: self._tree.find(p) is not None)
        if path:
            self._tree.reveal(path)
            self.emit("changed")

    def _on_property_selected(self, _panel, prop) -> None:
        if prop is None:
            sides = (node.touches[0].location if node and node.touches else None
                     for node in (self._node.left, self._node.right))
        else:
            sides = (change.location if change else None for change in (prop.left, prop.right))
        self._details.show_sides(*sides)

    def _value(self, side: str) -> str:
        prop = next(p for p in self._node.properties if p.name == self._panel.selected_name())
        change = getattr(prop, side)
        return (change.value or "") if change else ""

    def _on_menu(self, widget, x: float, y: float) -> None:
        sections = [[("Copy Name", "compare.copy-name", None), ("Copy Node Path", "compare.copy-path", None)]]
        if widget is self._panel and self._panel.selected_name():
            sections.insert(0, [("Copy Left Value", "compare.copy-left", None),
                                ("Copy Right Value", "compare.copy-right", None)])
        popup_menu(widget, x, y, sections)


def split(side: Gtk.Widget, main: Gtk.Widget, details: Gtk.Widget) -> Gtk.Paned:
    """Sidebar on the left, main area above the details pane."""
    side.set_size_request(230, -1)
    main.set_size_request(420, -1)
    details.set_size_request(-1, 160)
    right = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=main, end_child=details,
                      position=440, resize_end_child=False, shrink_start_child=False,
                      shrink_end_child=False)
    return Gtk.Paned(start_child=side, end_child=right, position=340, resize_start_child=False,
                     shrink_start_child=False, shrink_end_child=False, vexpand=True)
