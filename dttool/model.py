"""Device tree data model that remembers how each value came to be.

Every top-level block of a source (``/ { ... };`` or ``&label { ... };``) is a
*layer*. Nodes and properties record each layer that touched them, so the final
value and everything it replaced stay available.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator

from .preprocessor import Location, Macro, Problem, Span

_STRING = re.compile(r'"(?:\\.|[^"\\])*+"')
_MACRO_NAME = re.compile(r"(?<![\w&])[A-Za-z_]\w*")
_NORMALIZE = re.compile(r'("(?:\\.|[^"\\])*+")|\s*([<>,()\[\]])\s*|\s+')


@dataclass(frozen=True)
class Layer:
    index: int
    target: str             # "/", "&uart0", "&{/soc}"
    location: Location

    def __str__(self) -> str:
        return f"{self.target}  ·  {self.location}"


@dataclass(frozen=True)
class Change:
    """One layer's effect on a property; ``value`` is None for a deletion."""

    value: str | None
    layer: Layer
    location: Location
    span: Span | None = None        # the whole statement, with its ';'
    name_span: Span | None = None
    value_span: Span | None = None  # absent for booleans and deletions

    @property
    def deleted(self) -> bool:
        return self.value is None

    @property
    def normalized(self) -> str | None:
        """The value with insignificant whitespace removed, for comparing."""
        if self.value is None:
            return None
        return _NORMALIZE.sub(lambda m: m[1] or m[2] or " ", self.value)


@dataclass
class Touch:
    """One ``{ ... }`` block that defines or extends a node."""

    layer: Layer
    location: Location
    span: Span | None = None        # the whole statement: labels to ';'
    head: Span | None = None        # the name or &reference before the '{'
    named: bool = False             # head is a name, not a reference
    body: Span | None = None        # between the braces
    props_end: int | None = None    # after the last property, in body's file
    labels: list[tuple[str, Span | None]] = field(default_factory=list)


@dataclass(frozen=True)
class Deletion:
    layer: Layer
    location: Location
    span: Span | None = None


@dataclass
class Property:
    name: str
    history: list[Change] = field(default_factory=list)

    @property
    def current(self) -> Change:
        return self.history[-1]

    @property
    def status(self) -> str:
        if self.current.deleted:
            return "deleted"
        return "overridden" if len(self.history) > 1 else "original"

    def as_of(self, layer: int | None) -> Change | None:
        """The change in effect once ``layer`` was applied (None = all layers)."""
        if layer is None:
            return self.current
        for change in reversed(self.history):
            if change.layer.index <= layer:
                return change
        return None


@dataclass(eq=False)
class Node:
    name: str                               # including the unit address
    parent: Node | None = None
    labels: list[str] = field(default_factory=list)
    children: dict[str, Node] = field(default_factory=dict)
    properties: dict[str, Property] = field(default_factory=dict)
    touches: list[Touch] = field(default_factory=list)
    deletion: Deletion | None = None
    unresolved: bool = False                # stands in for an unknown &reference

    @property
    def path(self) -> str:
        parts, node = [], self
        while node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return "/" + "/".join(reversed(parts))

    @property
    def deleted(self) -> bool:
        return self.deletion is not None

    @property
    def status(self) -> str:
        if self.deleted:
            return "deleted"
        if self.unresolved:
            return "unresolved"
        return "overridden" if len(self.touches) > 1 else "original"

    def set(self, name: str, change: Change) -> None:
        self.properties.setdefault(name, Property(name)).history.append(change)

    def value(self, name: str) -> str | None:
        """Current value of a property, or None if absent or deleted."""
        prop = self.properties.get(name)
        return prop.current.value if prop else None

    def delete(self, deletion: Deletion) -> None:
        for node in self.walk():
            if not node.deleted:
                node.deletion = deletion

    def revive(self) -> None:
        """Start afresh after a deletion: nothing from before carries over."""
        deletion, self.deletion = self.deletion, None
        for prop in self.properties.values():
            if not prop.current.deleted:
                prop.history.append(Change(None, deletion.layer, deletion.location))

    def find(self, path: str) -> Node | None:
        """Look up a descendant by its ``/``-separated path."""
        node = self
        for part in path.split("/"):
            if part:
                node = node.children.get(part)
                if node is None:
                    return None
        return node

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children.values():
            yield from child.walk()


@dataclass
class Tree:
    path: str
    root: Node
    labels: dict[str, Node]
    macros: dict[str, Macro]
    layers: list[Layer]
    missing: list[str]
    problems: list[Problem]
    files: list[str]
    plugins: set[str] = field(default_factory=set)  # overlay files (/plugin/)

    def macros_in(self, value: str | None) -> list[Macro]:
        """Known macros used in a property value, in order of appearance."""
        if not value:
            return []
        names = _MACRO_NAME.findall(_STRING.sub('""', value))
        return [self.macros[n] for n in dict.fromkeys(names) if n in self.macros]
