"""A tab that shows and edits one device tree with its overlays."""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Callable

from .common import add_shortcuts, popup_menu
from .compare_page import split
from .details import DetailsPane, open_externally
from .document import Document
from .edit import EditError, Editor, serialize, statement, unique_name, unknown_references
from .graph import References
from .graph_view import GraphPanel
from .history import History
from .inline_edit import name_completer, value_completer
from .layer_panel import LayerPanel
from .model import Node, Property
from .node_panel import NodePanel
from .page import Page, choose_destination, choose_folder, choose_source, short_path
from .parser import tidy
from .tree_panel import TreePanel

from gi.repository import Adw, Gio, GLib, GObject, Gtk


class ViewPage(Page):
    __gtype_name__ = "DtToolViewPage"
    __gsignals__ = {
        "open-file": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "show-graph": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, document: Document):
        super().__init__()
        self.document = document
        self._history = History()
        self._node: Node = document.tree.root
        self._references: References | None = None

        self._layers = LayerPanel()
        self._layers.connect("layer-selected", self._on_layer_selected)
        self._layers.connect("layer-moved", lambda _panel, a, b: self._change_layers(
            lambda: document.move_overlay(a, b)))
        self._layers.connect("menu", self._on_layer_menu)
        self._tree = TreePanel()
        self._tree.connect("node-selected", lambda _tree, node: self._show_node(node))
        self._tree.connect("menu", self._on_node_menu)
        self._tree.set_vexpand(True)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side.append(self._layers)
        side.append(self._tree)

        self._panel = NodePanel(comparing=False)
        self._panel.connect("link", lambda _panel, path: self._tree.reveal(path))
        self._panel.connect("property-selected", self._on_property_selected)
        self._panel.connect("edit-requested", self._on_edit_requested)
        self._panel.connect("layer-chosen", lambda _panel: self._update_actions())
        self._panel.connect("menu", self._on_property_menu)
        self._graph = GraphPanel()
        self._graph.set_visible(False)
        self._graph.set_size_request(260, -1)
        self._graph.connect("node-selected", lambda _graph, node: self._tree.reveal(node.path))
        self._graph.connect("menu", self._on_graph_menu)
        main = Gtk.Paned(start_child=self._graph, end_child=self._panel, position=620,
                         shrink_start_child=False, shrink_end_child=False)

        self._details = DetailsPane()
        self._details.connect("link", lambda _pane, path: self._tree.reveal(path))
        self._details.connect("menu", self._on_history_menu)
        self._details.connect("edit-definition", lambda _pane: self._edit_definition())
        self.append(split(side, main, self._details))

        self.commands = {
            "undo": self._undo, "redo": self._redo, "save": self.save, "save-as": self._save_as,
            "reload": self._reload, "include-dir": self._add_include_dir,
            "search": self._tree.search.grab_focus,
            "back": lambda: self._step(-1), "forward": lambda: self._step(1),
        }
        self._add_edit_actions()
        self._details.reset(False, self._resolve, document.read)
        self._panel.reset(None, document.tree, self._resolve)
        self._tree.load(document.tree.root, comparing=False)
        self._layers.show(document.layers, document.active, document.modified_files())
        self._tree.reveal("/")

    # ── Page ─────────────────────────────────────────────────────────────────

    @property
    def title(self) -> str:
        return os.path.basename(self.document.layers[0])

    @property
    def subtitle(self) -> str:
        if self.document.active:
            return f"with {os.path.basename(self.document.active_file)}"
        return short_path(os.path.dirname(self.document.layers[0]))

    @property
    def missing(self) -> list[str]:
        return self.document.tree.missing

    def problems(self) -> list:
        return [(self.document.tree, problem) for problem in self.document.tree.problems]

    def show_problem(self, _tree, problem) -> None:
        self._details.right.show_location(problem.location)

    def modified_files(self) -> list[str]:
        return self.document.modified_files()

    def can(self, command: str) -> bool:
        if command == "undo":
            return self.document.undo_action is not None
        if command == "redo":
            return self.document.redo_action is not None
        if command == "save":
            return bool(self.modified_files())
        return self._history.can(command)

    def set_option(self, name: str, value: bool) -> None:
        if name == "macros":
            self._panel.set_show_macros(value)
        elif name == "details":
            self._details.set_visible(value)
        elif name == "graph":
            self._graph.set_visible(value)
            self._panel.set_show_source(not value)      # the details show it anyway
            if value:
                self._graph.show_tree(self.references, self._node)

    @property
    def references(self) -> References:
        if self._references is None:
            self._references = References(self.document.tree)
        return self._references

    def _resolve(self, label: str | None, path: str | None) -> str | None:
        tree = self.document.tree
        node = tree.labels.get(label) if label else tree.root.find(path)
        return node.path if node else None

    # ── Selection ────────────────────────────────────────────────────────────

    def _show_node(self, node: Node) -> None:
        self._node = node
        self._history.visit(node.path)
        self._panel.show_node(node)
        if self._graph.get_visible():
            self._graph.select(node)
        self._update_actions()
        self.emit("changed")

    def _step(self, direction: int) -> None:
        path = self._history.step(direction, lambda p: self._tree.find(p) is not None)
        if path:
            self._tree.reveal(path)
            self.emit("changed")

    def _on_property_selected(self, _panel, prop: Property | None) -> None:
        if prop is not None:
            self._details.show_property(prop)
        else:
            self._details.show_node(self._node)
        self._update_actions()

    def _refresh(self, select: str | None = None, renamed: tuple[str, str] | None = None) -> None:
        """Show the document's current tree after any kind of change."""
        tree = self.document.tree
        self._references = None
        if self.get_root():
            self.get_root().dismiss_undo()
        path = select or self._node.path
        self._panel.reset(None, tree, self._resolve)
        self._details.update_files()
        self._tree.refresh(tree.root, renamed)
        while self._tree.find(path) is None:            # it is gone: go to its parent
            path = path.rpartition("/")[0] or "/"
        self._node = self._tree.find(path)
        self._tree.reveal(path)
        self._history.visit(path)
        self._panel.show_node(self._node)
        if self._graph.get_visible():
            self._graph.show_tree(self.references, self._node)
        self._layers.show(self.document.layers, self.document.active, self.modified_files())
        self._update_actions()
        self.emit("changed")

    # ── Editing ──────────────────────────────────────────────────────────────

    def _apply(self, action: str, change: Callable[[Editor], object],
               select: str | None = None, renamed: tuple[str, str] | None = None) -> str | None:
        """Make a change; returns what went wrong, or None."""
        try:
            self.document.edit(action, change)
        except EditError as error:
            return str(error)
        self._refresh(select, renamed)
        return None

    def _run(self, action: str, change: Callable[[Editor], object], **options) -> bool:
        error = self._apply(action, change, **options)
        if error:
            self.toast(error)
        return error is None

    def _undo(self) -> None:
        self.document.undo()
        self._refresh()

    def _redo(self) -> None:
        self.document.redo()
        self._refresh()

    def _add_edit_actions(self) -> None:
        handlers = {
            "node-add": self._add_node, "node-rename": self._rename_node,
            "node-labels": self._edit_labels, "node-duplicate": self._duplicate_node,
            "node-copy": self._copy_node, "node-cut": self._cut_node, "paste": self._paste,
            "node-delete": self._delete_node, "node-restore": self._restore_node,
            "node-toggle": self._toggle_node, "node-graph": self._show_in_graph,
            "node-copy-path": lambda: self._copy(self._node.path),
            "node-copy-reference": lambda: self._copy(f"&{self._node.labels[0]}"),
            "property-add": self._add_property, "property-rename": self._rename_property,
            "property-value": self._edit_value, "property-duplicate": self._duplicate_property,
            "property-copy": self._copy_property, "property-cut": self._cut_property,
            "property-delete": self._delete_property, "property-revert": self._revert_property,
            "definition-edit": self._edit_definition, "definition-remove": self._remove_definition,
            "definition-copy": lambda: self._copy(self._details.selected_change().value or ""),
            "layer-new": lambda: self._change_layers(self.document.new_overlay),
            "layer-add": self._add_overlay, "layer-remove": self._remove_overlay,
            "layer-up": lambda: self._move_layer(-1), "layer-down": lambda: self._move_layer(1),
            "layer-save": lambda: self.save(only=self.document.active_file),
            "layer-save-as": self._save_as,
            "layer-open": lambda: self.emit("open-file", self.document.active_file),
            "layer-external": lambda: open_externally(self, self.document.active_file),
        }
        self._actions = Gio.SimpleActionGroup()
        for name, handler in handlers.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _param, run=handler: run())
            self._actions.add_action(action)
        self.insert_action_group("edit", self._actions)
        add_shortcuts(self._tree.list, {
            "F2": "edit.node-rename", "Delete": "edit.node-delete", "Insert": "edit.node-add",
            "<Control>c": "edit.node-copy", "<Control>x": "edit.node-cut",
            "<Control>v": "edit.paste", "<Control>d": "edit.node-duplicate"})
        add_shortcuts(self._panel.table, {
            "F2": "edit.property-rename", "Delete": "edit.property-delete",
            "Insert": "edit.property-add", "<Control>c": "edit.property-copy",
            "<Control>x": "edit.property-cut", "<Control>v": "edit.paste",
            "<Control>d": "edit.property-duplicate"})

    def _update_actions(self) -> None:
        node, prop = self._node, self._property()
        active = self.document.active_file
        alive = not node.deleted and self._panel.shows_all_layers
        inner = alive and node.parent is not None and not node.unresolved
        live = alive and prop is not None and not prop.current.deleted
        ours = prop and [c for c in prop.history if c.span and c.span.file == active]
        change = self._details.selected_change()
        layer, layers = self.document.active, len(self.document.layers)
        enabled = {
            "node-add": alive, "node-rename": inner, "node-labels": alive and not node.unresolved,
            "node-duplicate": inner, "node-copy": not node.deleted, "node-cut": inner,
            "paste": alive, "node-delete": inner or alive and node.unresolved,
            "node-restore": node.deleted and node.deletion.span is not None
                            and node.deletion.span.file == active,
            "node-toggle": inner, "node-copy-reference": bool(node.labels),
            "property-add": alive, "property-rename": live, "property-value": alive and prop is not None,
            "property-duplicate": live, "property-copy": prop is not None and not prop.current.deleted,
            "property-cut": live, "property-delete": live,
            "property-revert": alive and bool(ours) and len(ours) < len(prop.history),
            "definition-edit": alive and change is not None,
            "definition-remove": alive and change is not None,
            "definition-copy": change is not None and not change.deleted,
            "layer-remove": layer > 0, "layer-up": layer > 1, "layer-down": 0 < layer < layers - 1,
            "layer-save": active in self.modified_files(),
        }
        for name, on in enabled.items():
            self._actions.lookup_action(name).set_enabled(bool(on))

    def _property(self) -> Property | None:
        return self._node.properties.get(self._panel.selected_name() or "")

    def _on_edit_requested(self, _panel, what: str) -> None:
        if what == "name":
            self._rename_node(in_heading=True)
            return
        self._actions.activate_action({"labels": "node-labels", "property": "property-rename",
                                       "value": "property-value"}[what], None)

    def _copy(self, text: str) -> None:
        self.get_clipboard().set(text)

    # Nodes

    def _add_node(self) -> None:
        name = unique_name(self._node.children, "new-node")
        path = f"{self._node.path.rstrip('/')}/{name}"
        node = self._node
        if self._run("Add node", lambda e: e.amend(node, {}, [f"{name} {{\n}};"]), select=path):
            self._rename_node(fresh=True)

    def _rename_node(self, in_heading: bool = False, fresh: bool = False) -> None:
        if not self._actions.lookup_action("node-rename").get_enabled():
            return

        def commit(text: str) -> str | None:
            node, new = self._node, text.strip()
            if new == node.name:
                return None
            path = f"{node.path.rpartition('/')[0]}/{new}"
            return self._apply("Rename node", lambda e: e.rename_node(node, new),
                               select=path, renamed=(node.path, path))

        def closed(committed: bool) -> None:
            if fresh and not committed:
                self.document.forget_last()
                self._refresh()
            self._tree.list.grab_focus()

        if in_heading:
            self._panel.edit_heading("name", self._node.name, commit)
        else:
            self._tree.edit_name(self._node.name, commit, closed)

    def _edit_labels(self) -> None:
        def commit(text: str) -> str | None:
            labels = [part.strip("&:") for part in re.split(r"[,\s]+", text) if part.strip("&:")]
            node = self._node
            if labels == node.labels:
                return None
            return self._apply("Change labels", lambda e: e.set_labels(node, labels))

        self._panel.edit_heading("labels", ", ".join(self._node.labels), commit)

    def _duplicate_node(self) -> None:
        node, parent = self._node, self._node.parent
        name = unique_name(parent.children, node.name)
        text = serialize(node, name, labels=False)
        if self._run("Duplicate node", lambda e: e.amend(parent, {}, [text]),
                     select=f"{parent.path.rstrip('/')}/{name}"):
            self._rename_node()

    def _copy_node(self) -> None:
        self._copy(serialize(self._node) + "\n")

    def _cut_node(self) -> None:
        self._copy_node()
        self._delete_node()

    def _paste(self) -> None:
        def received(clipboard, result) -> None:
            try:
                text = clipboard.read_text_finish(result)
            except GLib.Error:
                text = None
            node = self._node
            if not text:
                self.toast("The clipboard is empty")
            elif self._run("Paste", lambda e: names.extend(e.paste(node, text))) and names:
                self._tree.reveal(f"{node.path.rstrip('/')}/{names[0]}")

        names: list[str] = []
        self.get_clipboard().read_text_async(None, received)

    def _delete_node(self) -> None:
        node = self._node
        users = self.references.users(node)
        if self._run("Delete node", lambda e: e.remove_node(node)):
            message = f"Deleted {node.name}"
            if users:
                message += f", still referenced by {users[0].name}"
                if len(users) > 1:
                    message += f" and {len(users) - 1} more"
            self.toast(message, undo=True)

    def _restore_node(self) -> None:
        node = self._node
        self._run("Restore node", lambda e: e.restore_node(node))

    def _toggle_node(self) -> None:
        node = self._node
        value = '"okay"' if self._is_disabled(node) else '"disabled"'
        self._run("Enable node" if value == '"okay"' else "Disable node",
                  lambda e: e.set_property(node, "status", value))

    @staticmethod
    def _is_disabled(node: Node) -> bool:
        return node.value("status") not in (None, '"okay"', '"ok"')

    def _show_in_graph(self) -> None:
        self.emit("show-graph")
        self._graph.center_on(self._node)

    # Properties

    def _add_property(self) -> None:
        name, number = "new-property", 2
        while name in self._node.properties:
            name, number = f"new-property{number}", number + 1
        node = self._node
        if self._run("Add property", lambda e: e.set_property(node, name, "")):
            self._panel.select(name)
            self._rename_property(name, fresh=True)

    def _rename_property(self, name: str | None = None, fresh: bool = False) -> None:
        old = name or self._panel.selected_name()
        final = old

        def commit(text: str) -> str | None:
            nonlocal final
            node, new = self._node, text.strip()
            if new == old:
                return None
            error = self._apply("Rename property", lambda e: e.rename_property(node, old, new))
            if error is None:
                final = new
                self._panel.select(new)
            return error

        def closed(committed: bool) -> None:
            if fresh and committed:
                self._edit_value(final)
                return
            if fresh:
                self.document.forget_last()
                self._refresh()
            self._panel.table.grab_focus()

        names = Counter(p for n in self.document.tree.root.walk() for p in n.properties)
        known = [n for n, _count in names.most_common() if n not in self._node.properties]
        self._panel.edit_property("property", old, "" if fresh else old, commit,
                                  name_completer(known), closed)

    def _value_text(self, change) -> str:
        """The value as written, so comments inside it survive editing."""
        if change.value_span is None:
            return change.value or ""
        file, start, end = change.value_span
        return tidy(self.document.read(file)[start:end]).encode("utf-8", "replace").decode()

    def _completer(self, name: str) -> Callable:
        tree = self.document.tree
        known = Counter(value for n in tree.root.walk() if (value := n.value(name)))
        if name == "status":
            known.update(('"okay"', '"disabled"'))
        labels = sorted(label for label, node in tree.labels.items() if not node.deleted)
        macros = [n for n, m in tree.macros.items() if m.value or m.params is not None]
        return value_completer(labels, sorted(macros), [v for v, _count in known.most_common(100)])

    def _warn_unknown(self, value: str) -> None:
        unknown = unknown_references(value, self.document.tree)
        if unknown:
            self.toast(f"{', '.join(unknown)} is not defined in the loaded files")

    def _edit_value(self, name: str | None = None) -> None:
        name = name or self._panel.selected_name()
        prop = self._node.properties.get(name or "")
        if prop is None or not self._panel.shows_all_layers:
            return
        original = self._value_text(prop.current)

        def commit(text: str) -> str | None:
            node = self._node
            if text == original and not prop.current.deleted:
                return None
            error = self._apply("Change value", lambda e: e.set_property(node, name, text))
            if error is None:
                self._warn_unknown(text)
            return error

        self._panel.edit_property("value", name, original, commit, self._completer(name),
                                  lambda _committed: self._panel.table.grab_focus())

    def _duplicate_property(self) -> None:
        node, prop = self._node, self._property()
        name = unique_name(node.properties, prop.name)
        if self._run("Duplicate property", lambda e: e.amend(node, {name: prop.current.value})):
            self._panel.select(name)
            self._rename_property(name)

    def _copy_property(self) -> None:
        prop = self._property()
        self._copy(statement(prop.name, prop.current.value) + "\n")

    def _cut_property(self) -> None:
        self._copy_property()
        self._delete_property()

    def _delete_property(self) -> None:
        node, prop = self._node, self._property()
        self._run("Delete property", lambda e: e.remove_property(node, prop.name))

    def _revert_property(self) -> None:
        node, prop = self._node, self._property()
        self._run("Revert property", lambda e: e.revert_property(node, prop.name))

    def _edit_definition(self) -> None:
        """Edit one entry of the history in the file it comes from."""
        change, name = self._details.selected_change(), self._panel.selected_name()
        if change is None or not self._panel.shows_all_layers:
            return
        original = self._value_text(change)

        def commit(text: str) -> str | None:
            if text == original and not change.deleted:
                return None
            error = self._apply("Change value", lambda e: e.change_value(change, name, text))
            if error is None:
                self._warn_unknown(text)
                if change.span.file != self.document.active_file:
                    self.toast(f"Changed {os.path.basename(change.span.file)}, "
                               "which other boards may include", undo=True)
            return error

        self._details.edit_selected(original, commit, self._completer(name))

    def _remove_definition(self) -> None:
        change = self._details.selected_change()
        if self._run("Remove definition", lambda e: e.remove_change(change)):
            self.toast(f"Removed from {os.path.basename(change.location.file)}", undo=True)

    # Layers

    def _on_layer_selected(self, _panel, index: int) -> None:
        self.document.select_layer(index)
        self._refresh()

    def _change_layers(self, change: Callable[[], object]) -> None:
        try:
            change()
        except EditError as error:
            self.toast(str(error))
        except OSError as error:
            self.toast(f"Cannot read the file: {error.strerror}")
        self._refresh()

    def _add_overlay(self) -> None:
        choose_source(self.get_root(), "Add Overlay", self.document.active_file, lambda path:
                      self._change_layers(lambda: self.document.add_overlay(path)))

    def _remove_overlay(self) -> None:
        index = self.document.active
        name = os.path.basename(self.document.active_file)
        self._change_layers(lambda: self.document.remove_overlay(index))
        self.toast(f"Removed {name} from this tab. The file itself is untouched.", undo=True)

    def _move_layer(self, step: int) -> None:
        index = self.document.active
        self._change_layers(lambda: self.document.move_overlay(index, index + step))

    # ── Files ────────────────────────────────────────────────────────────────

    def save(self, done: Callable[[], object] | None = None, only: str | None = None) -> None:
        """Save changed files one by one; ``done`` runs only if all were saved."""
        remaining = [only] if only else self.modified_files()

        def following() -> None:
            if remaining:
                self._save_file(remaining.pop(0), following)
            else:
                self._refresh()
                if done:
                    done()

        following()

    def _save_file(self, path: str, done: Callable[[], object]) -> None:
        if self.document.is_new(path):
            choose_destination(self.get_root(), "Save Overlay", path,
                               lambda target: self._write(path, target, done))
        elif self.document.changed_on_disk(path):
            dialog = Adw.AlertDialog(
                heading="File Changed on Disk",
                body=f"{os.path.basename(path)} was changed by another program since it was "
                     "opened. Saving replaces those changes.")
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("save", "Replace")
            dialog.set_response_appearance("save", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.connect("response::save", lambda *_: self._write(path, path, done))
            dialog.present(self.get_root())
        else:
            self._write(path, path, done)

    def _write(self, path: str, target: str, done: Callable[[], object]) -> None:
        if target != path and target in self.document.layers:
            self.toast("That file is already one of the layers")
            return
        try:
            self.document.save(path, target)
        except OSError as error:
            self.toast(f"Could not save {os.path.basename(target)}: {error.strerror}")
            return
        done()

    def _save_as(self) -> None:
        path = self.document.active_file
        choose_destination(self.get_root(), "Save As", path,
                           lambda target: self._write(path, target, self._refresh))

    def _reload(self) -> None:
        def reload(*_args) -> None:
            try:
                self.document.reload()
            except OSError as error:
                self.toast(f"Cannot read {os.path.basename(error.filename or '')}: {error.strerror}")
            self._refresh()

        if not self.modified_files():
            reload()
            return
        dialog = Adw.AlertDialog(
            heading="Discard Changes?",
            body="Reloading reads all files again and drops your unsaved changes.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("discard", "Discard and Reload")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response::discard", reload)
        dialog.present(self.get_root())

    def _add_include_dir(self) -> None:
        def add(path: str) -> None:
            self.document.include_dirs.append(path)
            self.document.select_layer(self.document.active)    # parse again
            self._refresh()
        choose_folder(self.get_root(), "Add Include Folder", self.document.active_file, add)

    # ── Context menus ────────────────────────────────────────────────────────

    def _node_sections(self) -> list:
        if self._node.deleted:
            return [[("Restore", "edit.node-restore", None), ("Copy Path", "edit.node-copy-path", None)]]
        toggle = "Enable" if self._is_disabled(self._node) else "Disable"
        copies = [("Copy Path", "edit.node-copy-path", None)]
        if self._node.labels:
            copies.append((f"Copy Reference &{self._node.labels[0]}",
                           "edit.node-copy-reference", None))
        return [
            [("Add Child Node", "edit.node-add", "Insert"), ("Add Property", "edit.property-add", None)],
            [("Rename", "edit.node-rename", "F2"), ("Edit Labels", "edit.node-labels", None),
             (toggle, "edit.node-toggle", None), ("Duplicate", "edit.node-duplicate", "<Control>d")],
            [("Cut", "edit.node-cut", "<Control>x"), ("Copy", "edit.node-copy", "<Control>c"),
             ("Paste Into", "edit.paste", "<Control>v"), ("Delete", "edit.node-delete", "Delete")],
            [*copies, ("Show in Graph", "edit.node-graph", None)],
        ]

    def _on_node_menu(self, widget, x: float, y: float) -> None:
        popup_menu(widget, x, y, self._node_sections())

    def _on_graph_menu(self, widget, node: Node, x: float, y: float) -> None:
        self._tree.reveal(node.path)
        popup_menu(widget, x, y, self._node_sections())

    def _on_property_menu(self, widget, x: float, y: float) -> None:
        add = ("Add Property", "edit.property-add", "Insert")
        paste = ("Paste", "edit.paste", "<Control>v")
        if self._panel.selected_name() is None:
            popup_menu(widget, x, y, [[add, paste]])
            return
        popup_menu(widget, x, y, [
            [("Edit Value", "edit.property-value", "Return"), ("Rename", "edit.property-rename", "F2"),
             ("Duplicate", "edit.property-duplicate", "<Control>d"), add],
            [("Cut", "edit.property-cut", "<Control>x"), ("Copy", "edit.property-copy", "<Control>c"),
             paste, ("Delete", "edit.property-delete", "Delete")],
            [("Revert to Inherited Value", "edit.property-revert", None)],
        ])

    def _on_history_menu(self, widget, x: float, y: float) -> None:
        if self._details.selected_change() is None:
            return
        self._update_actions()
        popup_menu(widget, x, y, [
            [("Edit This Definition", "edit.definition-edit", None),
             ("Copy Value", "edit.definition-copy", None)],
            [("Remove This Definition", "edit.definition-remove", None)]])

    def _on_layer_menu(self, widget, x: float, y: float) -> None:
        popup_menu(widget, x, y, [
            [("New Overlay", "edit.layer-new", None), ("Add Overlay File…", "edit.layer-add", None)],
            [("Move Up", "edit.layer-up", None), ("Move Down", "edit.layer-down", None)],
            [("Save", "edit.layer-save", None), ("Save As…", "edit.layer-save-as", None)],
            [("Open in New Tab", "edit.layer-open", None),
             ("Open in Text Editor", "edit.layer-external", None)],
            [("Remove from This Tab", "edit.layer-remove", None)]])
