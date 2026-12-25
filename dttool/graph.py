"""Who refers to whom: the reference index and the layout of the graph."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from .model import Node, Tree

WIDTH, HEIGHT = 200, 50
COLUMN_GAP, ROW_GAP = 90, 12
CHILD_INDENT = 28

_REFERENCE = re.compile(r'"(?:\\.|[^"\\])*+"|&(?:([A-Za-z_]\w*)|\{\s*([^}\s]+)\s*\})')
_PLUMBING = re.compile(r"(ports?|endpoint)(@.*)?")


class References:
    """All &references between live nodes of a tree."""

    def __init__(self, tree: Tree):
        self.outgoing: dict[Node, list[tuple[str, Node]]] = defaultdict(list)
        self.incoming: dict[Node, list[tuple[str, Node]]] = defaultdict(list)
        for node in tree.root.walk():
            if node.deleted:
                continue
            for prop in node.properties.values():
                value = prop.current.value
                if not value or "&" not in value:
                    continue
                for match in _REFERENCE.finditer(value):
                    label, path = match.groups()
                    target = tree.labels.get(label) if label else path and tree.root.find(path)
                    if target and not target.deleted:
                        self.outgoing[node].append((prop.name, target))
                        self.incoming[target].append((prop.name, node))

    def users(self, node: Node) -> list[Node]:
        """Nodes outside of a subtree that refer into it."""
        inside = set(node.walk())
        return list(dict.fromkeys(source for member in inside
                                  for _name, source in self.incoming.get(member, ())
                                  if source not in inside))


def device_of(node: Node) -> Node:
    """Skip port and endpoint nodes, which only spell out a connection."""
    while node.parent and _PLUMBING.fullmatch(node.name):
        node = node.parent
    return node


@dataclass(eq=False)
class Item:
    node: Node | None               # None for a "12 more" placeholder
    title: str
    subtitle: str
    kind: str                       # center | user | used | parent | child | more
    x: float = 0
    y: float = 0
    expands: tuple | None = None    # for "more": which list to lengthen


@dataclass(eq=False)
class Edge:
    source: Item
    target: Item
    names: list[str]                # properties; empty for parent and child
    mutual: bool = False            # the target refers back to the source


@dataclass
class Graph:
    items: list[Item] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)

    def bounds(self) -> tuple[float, float, float, float]:
        return (min(i.x for i in self.items), min(i.y for i in self.items),
                max(i.x for i in self.items) + WIDTH, max(i.y for i in self.items) + HEIGHT)


def _describe(node: Node) -> tuple[str, str]:
    if node.labels:
        return node.labels[0], node.name
    parent = node.parent.name if node.parent else ""
    return node.name, f"in {parent}" if parent and parent != "/" else ""


def build(references: References, center: Node, steps: int, limits: dict[tuple, int],
          default_limit: int = 12) -> Graph:
    """Lay out a node with its users to the left and what it uses to the right."""
    graph = Graph()
    placed: dict[Node, Item] = {}
    columns: dict[int, list[Item]] = defaultdict(list)
    edges: dict[tuple[Item, Item], Edge] = {}

    def add(node: Node | None, kind: str, column: int, title="", subtitle="") -> Item:
        if node is not None:
            title, subtitle = _describe(node)
        item = Item(node, title, subtitle, kind)
        graph.items.append(item)
        columns[column].append(item)
        if node is not None:
            placed[node] = item
        return item

    def neighbours(node: Node, index: dict) -> list[tuple[Node, list[str]]]:
        inside = set(node.walk())
        found: dict[Node, list[str]] = {}
        for member in node.walk():
            for name, other in index.get(member, ()):
                device = device_of(other)
                if other not in inside and device not in inside:
                    names = found.setdefault(device, [])
                    if name not in names:
                        names.append(name)
        return list(found.items())

    def spread(kind: str, index: dict, direction: int) -> None:
        frontier = [middle]
        for step in range(1, steps + 1):
            following = []
            for item in frontier:
                found = neighbours(item.node, index)
                key = (item.node.path, kind)
                limit = limits.get(key, default_limit)
                if len(found) == limit + 1:
                    limit += 1                      # "1 more" would take the same room
                for other, names in found[:limit]:
                    known = placed.get(other)
                    target = known or add(other, kind, direction * step)
                    if not known:
                        target.subtitle = ", ".join(names)
                        following.append(target)
                    source, sink = (item, target) if direction > 0 else (target, item)
                    if (source, sink) in edges:
                        continue
                    if (sink, source) in edges:
                        edge = edges[sink, source]
                        edge.mutual = True
                        edge.names = list(dict.fromkeys((*edge.names, *names)))
                        continue
                    edges[source, sink] = Edge(source, sink, names)
                    graph.edges.append(edges[source, sink])
                if len(found) > limit:
                    more = add(None, "more", direction * step, f"{len(found) - limit} more…")
                    more.expands = (key, limit)
                    graph.edges.append(Edge(*((item, more) if direction > 0 else (more, item)), []))
            frontier = following

    middle = add(center, "center", 0)
    if center.parent:                               # everything is inside the root
        spread("user", references.incoming, -1)
        spread("used", references.outgoing, 1)

    for column, items in columns.items():
        height = len(items) * (HEIGHT + ROW_GAP) - ROW_GAP
        for row, item in enumerate(items):
            item.x = column * (WIDTH + COLUMN_GAP)
            item.y = row * (HEIGHT + ROW_GAP) - (height - HEIGHT) / 2 if column else 0

    if center.parent:
        parent = placed.get(center.parent)
        if parent is None:
            parent = add(center.parent, "parent", 0)
            parent.y = -(HEIGHT + 2.5 * ROW_GAP)
        graph.edges.append(Edge(parent, middle, []))
    children = [c for c in center.children.values() if not c.deleted and c not in placed]
    key = (center.path, "child")
    limit = limits.get(key, default_limit)
    if len(children) == limit + 1:
        limit += 1
    shown = [add(child, "child", 0) for child in children[:limit]]
    if len(children) > limit:
        shown.append(add(None, "more", 0, f"{len(children) - limit} more…"))
        shown[-1].expands = (key, limit)
    for row, item in enumerate(shown):
        item.x = CHILD_INDENT
        item.y = (row + 1) * (HEIGHT + ROW_GAP) + ROW_GAP
        graph.edges.append(Edge(middle, item, []))
    return graph
