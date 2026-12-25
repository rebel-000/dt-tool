"""Compare two parsed device trees by their final state."""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import Change, Node, Property, Tree


@dataclass(eq=False)
class PropertyDiff:
    name: str
    status: str                     # added | removed | changed | unchanged
    left: Change | None             # may be a deletion, which is worth showing
    right: Change | None


@dataclass(eq=False)
class NodeDiff:
    name: str
    path: str
    status: str
    left: Node | None
    right: Node | None
    has_changes: bool = False       # here or anywhere below
    properties: list[PropertyDiff] = field(default_factory=list)
    children: dict[str, NodeDiff] = field(default_factory=dict)

    @property
    def labels(self) -> list[str]:
        both = (self.left.labels if self.left else []) + (self.right.labels if self.right else [])
        return list(dict.fromkeys(both))

    def walk(self):
        yield self
        for child in self.children.values():
            yield from child.walk()


def compare(left: Tree, right: Tree) -> NodeDiff:
    return _compare_nodes("/", "/", left.root, right.root)


def _merged_keys(left: dict, right: dict) -> list[str]:
    return list(dict.fromkeys((*left, *right)))


def _alive(node: Node | None) -> Node | None:
    return None if node is None or node.deleted else node


def _status(left, right) -> str:
    if left is None:
        return "added"
    return "removed" if right is None else "unchanged"


def _compare_nodes(name: str, path: str, left: Node | None, right: Node | None) -> NodeDiff:
    result = NodeDiff(name, path, _status(left, right), left, right)

    left_props = left.properties if left else {}
    right_props = right.properties if right else {}
    for key in _merged_keys(left_props, right_props):
        diff = _compare_properties(key, left_props.get(key), right_props.get(key))
        if diff:
            result.properties.append(diff)

    left_children = left.children if left else {}
    right_children = right.children if right else {}
    prefix = path.rstrip("/")
    for key in _merged_keys(left_children, right_children):
        a, b = _alive(left_children.get(key)), _alive(right_children.get(key))
        if a or b:
            result.children[key] = _compare_nodes(key, f"{prefix}/{key}", a, b)

    if result.status == "unchanged" and any(p.status != "unchanged" for p in result.properties):
        result.status = "changed"
    result.has_changes = result.status != "unchanged" or any(
        child.has_changes for child in result.children.values())
    return result


def _compare_properties(name: str, left: Property | None,
                        right: Property | None) -> PropertyDiff | None:
    a = left.current if left else None
    b = right.current if right else None
    old = a.normalized if a else None
    new = b.normalized if b else None
    if old is None and new is None:
        return None                 # absent or deleted on both sides
    status = _status(old, new)
    if status == "unchanged" and old != new:
        status = "changed"
    return PropertyDiff(name, status, a, b)
