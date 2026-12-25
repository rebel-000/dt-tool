"""An open device tree: a base file, overlays on top, and unsaved changes.

The state is a list of files plus the text of every file that was changed.
States are never modified, so undo and redo just switch between them.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from .edit import EditError, Editor, apply_replacements
from .model import Tree
from .parser import parse_file
from .preprocessor import read_file

NEW_OVERLAY = "/dts-v1/;\n/plugin/;\n"


@dataclass(frozen=True)
class State:
    layers: tuple[str, ...]                 # the base file, then overlays
    texts: dict[str, str] = field(default_factory=dict)
    action: str = ""                        # what led here, e.g. "Rename node"


class Document:
    def __init__(self, path: str, overlays: list[str] | None = None,
                 include_dirs: list[str] | None = None):
        """Raises OSError if a file cannot be read."""
        self.include_dirs = include_dirs if include_dirs is not None else []
        self._disk: dict[str, str] = {}
        self._new_files: set[str] = set()   # overlays that were never saved
        self._states = [State(tuple(map(os.path.abspath, (path, *(overlays or ())))))]
        self._index = 0
        self.active = len(self.layers) - 1  # the layer that receives edits
        self.tree: Tree = self._parse(self.state)

    # ── State ────────────────────────────────────────────────────────────────

    @property
    def state(self) -> State:
        return self._states[self._index]

    @property
    def layers(self) -> tuple[str, ...]:
        return self.state.layers

    @property
    def active_file(self) -> str:
        return self.layers[self.active]

    def read(self, path: str, state: State | None = None) -> str:
        """Text of a file including unsaved changes."""
        texts = (state or self.state).texts
        if path in texts:
            return texts[path]
        if path not in self._disk:
            self._disk[path] = read_file(path)
        return self._disk[path]

    def _parse(self, state: State, active: int | None = None) -> Tree:
        active = self.active if active is None else active
        return parse_file(state.layers[0], self.include_dirs, state.layers[1:active + 1],
                          read=lambda path: self.read(path, state))

    def select_layer(self, index: int) -> None:
        self.active = index
        self.tree = self._parse(self.state)

    def _push(self, state: State, tree: Tree | None = None, active: int | None = None) -> None:
        if active is not None:
            self.active = active
        self.tree = tree or self._parse(state)
        del self._states[self._index + 1:]
        self._states.append(state)
        self._index += 1

    @property
    def undo_action(self) -> str | None:
        return self.state.action if self._index else None

    @property
    def redo_action(self) -> str | None:
        return self._states[self._index + 1].action if self._index + 1 < len(self._states) else None

    def undo(self) -> None:
        self._go(self._index - 1)

    def redo(self) -> None:
        self._go(self._index + 1)

    def _go(self, index: int) -> None:
        if 0 <= index < len(self._states):
            self._index = index
            self.active = min(self.active, len(self.layers) - 1)
            self.tree = self._parse(self.state)

    def forget_last(self) -> None:
        """Undo a step for good, e.g. when naming a new node is cancelled."""
        if self._index:
            self.undo()
            del self._states[self._index + 1:]

    # ── Editing ──────────────────────────────────────────────────────────────

    def edit(self, action: str, change: Callable[[Editor], object]) -> object:
        """Run one user action. Raises EditError and changes nothing on failure."""
        editor = Editor(self.tree, self.active_file, self.read, self.layers)
        result = change(editor)
        texts = dict(self.state.texts)
        for file, replacements in editor.edits.items():
            texts[file] = apply_replacements(self.read(file), replacements)
        if texts == self.state.texts:
            return result
        state = State(self.layers, texts, action)
        tree = self._parse(state)
        # Whatever the edit was, it must leave a source that still parses.
        before = {p.message for p in self.tree.problems}
        broken = [p for p in tree.problems if p.message not in before]
        if broken:
            raise EditError(f"This would break the source: {broken[0].message}")
        self._push(state, tree)
        return result

    # ── Layers ───────────────────────────────────────────────────────────────

    def add_overlay(self, path: str) -> None:
        """Raises OSError if the file cannot be read."""
        path = os.path.abspath(path)
        if path in self.layers:
            raise EditError(f"{os.path.basename(path)} is already open here")
        self.read(path)
        self._push(replace(self.state, layers=(*self.layers, path), action="Add overlay"),
                   active=len(self.layers))

    def new_overlay(self) -> None:
        folder = os.path.dirname(self.layers[0])
        number = 1
        while True:
            path = os.path.join(folder, f"overlay-{number}.dts")
            if path not in self._new_files and path not in self.layers and not os.path.exists(path):
                break
            number += 1
        self._new_files.add(path)
        self._push(State((*self.layers, path), {**self.state.texts, path: NEW_OVERLAY}, "New overlay"),
                   active=len(self.layers))

    def remove_overlay(self, index: int) -> None:
        if index == 0:
            raise EditError("The base file cannot be removed")
        layers = self.layers[:index] + self.layers[index + 1:]
        self._push(replace(self.state, layers=layers, action="Remove overlay"),
                   active=self.active - (self.active >= index))

    def move_overlay(self, index: int, to: int) -> None:
        if index == to or not (0 < index < len(self.layers) and 0 < to < len(self.layers)):
            return
        selected = self.active_file
        layers = list(self.layers)
        layers.insert(to, layers.pop(index))
        self._push(replace(self.state, layers=tuple(layers), action="Reorder overlays"),
                   active=layers.index(selected))

    # ── Files ────────────────────────────────────────────────────────────────

    def is_new(self, path: str) -> bool:
        return path in self._new_files

    def modified_files(self) -> list[str]:
        """Files with unsaved changes, new overlays included."""
        used = set(self.layers) | set(self.tree.files)
        return [path for path, text in self.state.texts.items()
                if (path in used and path in self._new_files)
                or (path not in self._new_files and text != self._disk.get(path))]

    def changed_on_disk(self, path: str) -> bool:
        try:
            return path in self._disk and read_file(path) != self._disk[path]
        except OSError:
            return False

    def save(self, path: str, destination: str | None = None) -> None:
        """Write a file, optionally under a new name. Raises OSError."""
        text = self.read(path)
        target = os.path.abspath(destination or path)
        with open(target, "w", encoding="utf-8", errors="surrogateescape", newline="") as handle:
            handle.write(text)
        # Earlier states that relied on the file as it was must keep that text.
        previous = self._disk.get(path)
        if previous is not None and target == path:
            self._states = [state if path in state.texts else
                            replace(state, texts={**state.texts, path: previous})
                            for state in self._states]
        self._disk[target] = text
        self._new_files.discard(target)
        if target != path:
            self._rename(path, target)
        self.tree = self._parse(self.state)

    def _rename(self, old: str, new: str) -> None:
        """Follow a file to its new name throughout the undo history."""
        self._states = [
            replace(state, layers=tuple(new if p == old else p for p in state.layers),
                    texts={new if p == old else p: t for p, t in state.texts.items()})
            for state in self._states]

    def reload(self) -> None:
        """Read everything from disk again, dropping changes and history.

        Raises OSError, in which case nothing is changed.
        """
        disk = self._disk
        layers = tuple(p for p in self.layers if p not in self._new_files)
        state = State(layers)
        self._disk = {}
        try:
            tree = self._parse(state, min(self.active, len(layers) - 1))
        except OSError:
            self._disk = disk
            raise
        self.active = min(self.active, len(layers) - 1)
        self._states, self._index, self.tree = [state], 0, tree
        self._new_files.clear()
