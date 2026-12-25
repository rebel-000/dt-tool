"""Edit a device tree by changing the text of its source files.

Every function takes the parsed tree and the file that should receive the
change, and returns text replacements. Nothing here touches files on disk. A
change goes to the statement that already exists in that file when there is
one; otherwise an override is added, so shared includes stay as they are.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from .model import Change, Node, Touch, Tree
from .parser import parse_text, tidy
from .preprocessor import DIRECTIVE, Span, strip_comments

Replacement = tuple[int, int, str]                  # start, end, new text
Edits = dict[str, list[Replacement]]                # by file

NODE_NAME = re.compile(r"[A-Za-z0-9][\w,.+-]*(@[\w,.+-]+)?")
PROPERTY_NAME = re.compile(r"[\w,.+*#?@-]+")
LABEL_NAME = re.compile(r"[A-Za-z_]\w*")
_STRING_OR_REFERENCE = re.compile(r'"(?:\\.|[^"\\])*+"|&(?:([A-Za-z_]\w*)|\{\s*([^}\s]+)\s*\})')
_VALUE_ITEM = re.compile(
    r"""\s*(?:[A-Za-z_]\w*\s*:\s*)*(?:
        "(?:\\.|[^"\\])*+"
      | (?:/bits/\s*(?:8|16|32|64)\s*)?<(?:<<|>>|[<>]=|[^<>"])*>
      | \[[0-9a-fA-F\s]*\]
      | &(?:[A-Za-z_]\w*|\{[^}]+\})
      | /incbin/\s*\([^)]*\)
      | (?P<word>[A-Za-z_]\w*)(?:\s*\([^;]*\))?
    )\s*(?:,|$)""", re.VERBOSE)


class EditError(Exception):
    """The change cannot be made; the message is meant for the user."""


# ── Checks on what the user typed ────────────────────────────────────────────

def check_value(value: str, tree: Tree) -> str:
    """Return the cleaned-up value, or explain what is wrong with it."""
    value = tidy(value).strip().removesuffix(";").rstrip()
    if not value:
        return ""
    bare = strip_comments(value)
    pos = 0
    while pos < len(bare):
        match = _VALUE_ITEM.match(bare, pos)
        word = match and match.group("word")
        if word and word not in tree.macros:
            raise EditError(f'Text needs quotes: "{word}"')
        if not match:
            rest = bare[pos:].strip()
            if re.fullmatch(r"[\w\s]+", rest):
                raise EditError(f"Numbers go in angle brackets: <{rest}>")
            raise EditError(f"This is not a valid value near: {rest[:30]}")
        pos = match.end()
    if bare.rstrip().endswith(","):
        raise EditError("The value ends with a comma")
    return value


def unknown_references(value: str, tree: Tree) -> list[str]:
    return [m.group() for m in _STRING_OR_REFERENCE.finditer(value)
            if (m[1] and m[1] not in tree.labels) or (m[2] and tree.root.find(m[2]) is None)]


def _check_name(pattern: re.Pattern, name: str, what: str) -> None:
    if not pattern.fullmatch(name):
        raise EditError(f"'{name}' is not a valid {what}" if name else f"The {what} is empty")


# ── Turning nodes into text ──────────────────────────────────────────────────

def statement(name: str, value: str) -> str:
    return f"{name} = {value};" if value else f"{name};"


def serialize(node: Node, name: str | None = None, labels: bool = True) -> str:
    """The node's current state as source text, without indentation."""
    prefix = "".join(f"{label}: " for label in node.labels) if labels else ""
    lines = [f"{prefix}{name or node.name} {{"]
    for prop in node.properties.values():
        if not prop.current.deleted:
            lines.append(_indent(statement(prop.name, prop.current.value), "\t", "\t\t"))
    for child in node.children.values():
        if not child.deleted:
            if lines[-1] != lines[0]:
                lines.append("")
            lines.append(_indent(serialize(child, labels=labels), "\t"))
    return "\n".join([*lines, "};"])


def _indent(text: str, first: str, rest: str | None = None) -> str:
    rest = first if rest is None else rest
    return "\n".join((first if i == 0 else rest) + line if line else ""
                     for i, line in enumerate(text.split("\n")))


def unique_name(taken, name: str) -> str:
    """'uart@1' -> 'uart-copy@1', 'uart-copy2@1', ... whatever is still free."""
    base, at, unit = name.partition("@")
    candidate, count = name, 1
    while candidate in taken:
        candidate = f"{base}-copy{count if count > 1 else ''}{at}{unit}"
        count += 1
    return candidate


def reference_to(node: Node) -> str:
    return f"&{node.labels[0]}" if node.labels else f"&{{{node.path}}}"


def apply_replacements(text: str, replacements: list[Replacement]) -> str:
    out, pos = [], 0
    for start, end, new in sorted(replacements, key=lambda r: r[:2]):
        if start < pos:
            raise EditError("This change affects overlapping parts of the file")
        out += (text[pos:start], new)
        pos = end
    return "".join((*out, text[pos:]))


class Editor:
    """Builds the edits for one user action on ``file``."""

    def __init__(self, tree: Tree, file: str, read: Callable[[str], str],
                 overlays: Sequence[str] = ()):
        self.tree, self.file, self.read, self.overlays = tree, file, read, overlays
        self.plugin = file in tree.plugins and file != tree.path
        self.edits: Edits = {}

    # ── Properties ───────────────────────────────────────────────────────────

    def set_property(self, node: Node, name: str, value: str) -> None:
        """Set a property to a value the user typed."""
        self.amend(node, {name: check_value(value, self.tree)})

    def amend(self, node: Node, properties: dict[str, str] | None = None,
              children: list[str] | None = None) -> None:
        """Set properties of a node and add child nodes given as text."""
        self._check_alive(node)
        new = []
        for name, value in (properties or {}).items():
            _check_name(PROPERTY_NAME, name, "property name")
            current = node.properties[name].current if name in node.properties else None
            if current and self._mine(current.span):
                self._rewrite(current, name, value)
            else:
                new.append((name, value))
        if new or children:
            self._insert(node, new, children or [])

    def change_value(self, change: Change, name: str, value: str) -> None:
        """Rewrite one existing definition, in whichever file it is."""
        self._rewrite(change, name, check_value(value, self.tree))

    def _rewrite(self, change: Change, name: str, value: str) -> None:
        self._check_editable(change.span)
        if value and change.value_span:
            start, end = change.value_span[1:]
            text = _indent(value, "", self._indent_at(change.span) + "\t")
            self._replace(change.span.file, start, end, text)
        else:
            text = _indent(statement(name, value), "", self._indent_at(change.span) + "\t")
            self._replace(*change.span, text)

    def remove_change(self, change: Change) -> None:
        """Take out one definition, uncovering whatever it replaced."""
        self._check_editable(change.span)
        self._cut(change.span)

    def remove_property(self, node: Node, name: str) -> None:
        self._check_alive(node)
        history = node.properties[name].history
        inherited = [c for c in history if not self._mine(c.span)]
        if not inherited or inherited[-1].deleted:
            for change in history:
                if self._mine(change.span):
                    self.remove_change(change)
            return
        if self.plugin:
            raise EditError("An overlay cannot delete a property of the base. "
                            "Select the base layer to delete it there.")
        mine = [c for c in history if self._mine(c.span)]
        for change in mine[:-1]:
            self.remove_change(change)
        if mine:
            self._check_editable(mine[-1].span)
            self._replace(*mine[-1].span, f"/delete-property/ {name};")
        else:
            self._insert(node, [(f"/delete-property/ {name}", "")], [])

    def revert_property(self, node: Node, name: str) -> None:
        """Remove this file's say on a property."""
        mine = [c for c in node.properties[name].history if self._mine(c.span)]
        if not mine:
            raise EditError(f"'{name}' is not changed in this layer")
        for change in mine:
            self.remove_change(change)

    def rename_property(self, node: Node, old: str, new: str) -> None:
        _check_name(PROPERTY_NAME, new, "property name")
        existing = node.properties.get(new)
        if existing and not existing.current.deleted:
            raise EditError(f"'{new}' already exists here")
        history = node.properties[old].history
        if all(self._mine(c.span) and not c.deleted for c in history):
            for change in history:
                self._replace(*change.name_span, new)
        elif self.plugin:
            raise EditError("An overlay cannot rename a property of the base")
        else:
            value = history[-1].value
            self.remove_property(node, old)
            self.amend(node, {new: value})

    # ── Nodes ────────────────────────────────────────────────────────────────

    def remove_node(self, node: Node) -> None:
        self._check_alive(node)
        if node.parent is None:
            raise EditError("The root node cannot be deleted")
        if self._inherited(node):
            if self.plugin:
                raise EditError("An overlay cannot delete a node of the base. Disable it "
                                "instead, or select the base layer to delete it there.")
            target = reference_to(node)
            self._remove_blocks(node)
            self._append(f"/delete-node/ {target};")
        else:
            self._remove_blocks(node)

    def restore_node(self, node: Node) -> None:
        """Undo a /delete-node/ written in this file."""
        if not node.deletion or not self._mine(node.deletion.span):
            raise EditError("This node was deleted in another file")
        self._cut(node.deletion.span)

    def rename_node(self, node: Node, new: str) -> None:
        _check_name(NODE_NAME, new, "node name")
        self._check_alive(node)
        if node.parent is None:
            raise EditError("The root node cannot be renamed")
        sibling = node.parent.children.get(new)
        if sibling and not sibling.deleted:
            raise EditError(f"'{new}' already exists here")
        if not self._inherited(node):
            for touch in node.touches:
                if touch.named:
                    self._replace(*touch.head, new)
            self._follow_path(node, new)
            return
        if self.plugin:
            raise EditError("An overlay cannot rename a node of the base")
        # Defined elsewhere: delete it there and define it anew, in this order.
        target, text = reference_to(node), serialize(node, new)
        parent = "/" if node.parent.parent is None else reference_to(node.parent)
        self._remove_blocks(node)
        self._append(f"/delete-node/ {target};\n\n{parent} {{\n{_indent(text, chr(9))}\n}};")

    def _follow_path(self, node: Node, new: str) -> None:
        """Update &{/path} references that go through a renamed node."""
        old_path = re.escape(node.path) + r"(?=[/}\s])"
        new_path = node.path.rsplit("/", 1)[0] + "/" + new
        for file in self._layer_files():
            for match in re.finditer(r"&\{\s*(" + old_path + ")", strip_comments(self.read(file))):
                self._replace(file, *match.span(1), new_path)

    def set_labels(self, node: Node, labels: list[str]) -> None:
        self._check_alive(node)
        for label in labels:
            _check_name(LABEL_NAME, label, "label")
            owner = self.tree.labels.get(label)
            if owner and owner is not node and not owner.deleted:
                raise EditError(f"Label '{label}' already belongs to {owner.path}")
        removed = [label for label in node.labels if label not in labels]
        added = [label for label in dict.fromkeys(labels) if label not in node.labels]

        spans: dict[str, list[Span]] = {label: [] for label in removed}
        for touch in node.touches:
            for label, span in touch.labels:
                if label in spans:
                    if not self._mine(span):
                        raise EditError(f"Label '{label}' is defined in {touch.location}, "
                                        "outside the selected layer")
                    spans[label].append(span)
        for label in removed:
            replacement = added.pop(0) if added else None
            self._check_label_unused_elsewhere(label)
            if replacement is None and (users := self._label_uses(label)):
                raise EditError(f"&{label} is still used {len(users)} time(s)")
            for span in spans[label]:
                if replacement:
                    self._replace(span.file, span.start, span.start + len(label), replacement)
                else:
                    text = self.read(span.file)
                    end = span.end
                    while text[end:end + 1] in (" ", "\t"):
                        end += 1
                    self._replace(span.file, span.start, end, "")
            if replacement:
                for file, start, end in self._label_uses(label):
                    self._replace(file, start, end, f"&{replacement}")
        if added:
            prefix = "".join(f"{label}: " for label in added)
            touch = next((t for t in node.touches if self._mine(t.head) and self._mine(t.span)
                          and (t.named or not self.plugin)), None)
            if touch and node.parent is not None:
                self._replace(self.file, touch.head.start, touch.head.start, prefix)
            elif self.plugin:
                raise EditError("An overlay cannot add labels to a node of the base")
            elif node.parent is None:
                self._append(f"{prefix}/ {{\n}};")
            else:
                self._append(f"{prefix}{reference_to(node)} {{\n}};")

    def _label_uses(self, label: str) -> list[Span]:
        return [Span(file, *match.span())
                for file in self._layer_files()
                for match in _STRING_OR_REFERENCE.finditer(strip_comments(self.read(file)))
                if match[1] == label]

    def _check_label_unused_elsewhere(self, label: str) -> None:
        ours = set(self._layer_files())
        for file in self.tree.files:
            if file not in ours and not file.endswith(".h") and re.search(
                    rf"&{label}\b", strip_comments(self.read(file))):
                raise EditError(f"&{label} is used in {file.rsplit('/', 1)[-1]}, "
                                "outside the selected layer")

    def _layer_files(self) -> list[str]:
        return [self.tree.path, *(f for f in self.overlays if f != self.tree.path)]

    # ── Pasting ──────────────────────────────────────────────────────────────

    def paste(self, node: Node, text: str) -> list[str]:
        """Add statements from text; returns the names of the new children."""
        source_tree = parse_text("/ {\n" + text.strip() + "\n};")
        source = source_tree.root
        if source_tree.problems or len(source.touches) != 1 or not (source.properties or source.children):
            raise EditError("The clipboard does not contain device tree properties or nodes")
        for prop in source.properties.values():
            if not prop.current.deleted:
                check_value(prop.current.value, self.tree)
        names, children = [], []
        taken = {name for name, child in node.children.items() if not child.deleted}
        for child in source.children.values():
            if child.deleted or child.unresolved:
                continue
            name = unique_name(taken, child.name)
            taken.add(name)
            names.append(name)
            # Keep labels only if none of them would collide with an existing one.
            free = all(self.tree.labels.get(label) is None or self.tree.labels[label].deleted
                       for n in child.walk() for label in n.labels)
            children.append(serialize(child, name, labels=free))
        self.amend(node, {p.name: p.current.value for p in source.properties.values()
                          if not p.current.deleted}, children)
        return names

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _mine(self, span: Span | None) -> bool:
        return span is not None and span.file == self.file

    def _inherited(self, node: Node) -> bool:
        return any(not self._mine(touch.span) for touch in node.touches)

    @staticmethod
    def _check_alive(node: Node) -> None:
        if node.deleted:
            raise EditError(f"'{node.name}' is deleted")

    def _check_editable(self, span: Span | None) -> None:
        if span is None:
            raise EditError("This text spans several files or is generated; edit it by hand")
        lines = strip_comments(self.read(span.file))[span.start:span.end].split("\n")
        if any(DIRECTIVE.match(line) for line in lines):
            raise EditError("This statement contains preprocessor lines; edit it by hand")

    def _replace(self, file: str, start: int, end: int, text: str) -> None:
        if "\r\n" in self.read(file):
            text = text.replace("\n", "\r\n")
        self.edits.setdefault(file, []).append((start, end, text))

    def _append(self, text: str) -> None:
        content = self.read(self.file)
        gap = "" if not content else "\n" if content.endswith("\n") else "\n\n"
        self._replace(self.file, len(content), len(content), f"{gap}{text}\n")

    def _cut(self, span: Span) -> None:
        """Remove a statement together with the line it leaves empty."""
        text = self.read(span.file)
        start, end = span.start, span.end
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end < 0 else line_end + 1
        if not text[line_start:start].strip() and not text[end:line_end].strip():
            start, end = line_start, line_end
            # Do not leave two blank lines where there was one on each side.
            before = text.rfind("\n", 0, max(start - 1, 0)) + 1
            after = text.find("\n", end)
            if start and not text[before:start].strip() and after >= 0 and not text[end:after].strip():
                end = after + 1
        self._replace(span.file, start, end, "")

    def _remove_blocks(self, node: Node) -> None:
        """Remove everything this file says about a node and its descendants."""
        spans = sorted({t.span for n in node.walk() for t in n.touches if self._mine(t.span)}
                       | {n.deletion.span for n in node.walk()
                          if n.deletion and self._mine(n.deletion.span)},
                       key=lambda s: (s.start, -s.end))
        covered = -1
        for span in spans:
            if span.start >= covered:
                self._cut(span)
                covered = span.end

    def _indent_at(self, span: Span) -> str:
        text = self.read(span.file)
        line = text[text.rfind("\n", 0, span.start) + 1:span.start]
        return line[:len(line) - len(line.lstrip())]

    def _insert(self, node: Node, properties: list[tuple[str, str]], children: list[str]) -> None:
        """Add statements to a node's last block in this file, or a new block."""
        lines = [statement(name, value) for name, value in properties]
        touch = next((t for t in reversed(node.touches)
                      if self._mine(t.body) and t.props_end is not None), None)
        overridden_later = touch and any(
            name in node.properties
            and node.properties[name].current.layer.index > touch.layer.index
            for name in (n.removeprefix("/delete-property/ ") for n, _ in properties))
        if touch is None or overridden_later:
            if node.parent is None:
                head = "&{/}" if self.plugin else "/"
            else:
                head = node.name if node.unresolved else reference_to(node)
            body = [_indent(line, "\t", "\t\t") for line in lines]
            for child in children:
                body += ([""] if body else []) + [_indent(child, "\t")]
            self._append(f"{head} {{\n" + "\n".join(body) + "\n};")
            return

        text = self.read(self.file)
        outer = self._indent_at(touch.span if touch.named or touch.span is None else
                                Span(self.file, touch.body.start, touch.body.start))
        inner = outer + "\t"
        one_line = "\n" not in text[touch.props_end:touch.body.end]
        if lines:
            at = self._after_line(touch)
            new = "".join("\n" + _indent(line, inner, inner + "\t") for line in lines)
            if one_line and not children:
                new += "\n" + outer
                self._replace(self.file, at, touch.body.end, new)
            else:
                self._replace(self.file, at, at, new)
        if children:
            new = "\n".join(_indent(child, inner) for child in children)
            line_start = text.rfind("\n", 0, touch.body.end) + 1
            if line_start > touch.body.start and not text[line_start:touch.body.end].strip():
                gap = "\n" if text[touch.body.start:line_start].strip() or lines else ""
                self._replace(self.file, line_start, line_start, f"{gap}{new}\n")
            else:
                self._replace(self.file, touch.body.end, touch.body.end, f"\n{new}\n{outer}")

    def _after_line(self, touch: Touch) -> int:
        """Where to add a property: after the last one and its comment, and
        not inside an #if block that began after the '{'."""
        text = self.read(self.file)
        bare = strip_comments(text)
        at = touch.props_end
        end = text.find("\n", at, touch.body.end)
        if end >= 0 and not bare[at:end].strip() and text.count("/*", at, end) == text.count("*/", at, end):
            at = end - (text[end - 1] == "\r")
        depth = 0
        for line in bare[touch.body.start:at].split("\n"):
            match = DIRECTIVE.match(line)
            if match:
                depth += (match[1] in ("if", "ifdef", "ifndef")) - (match[1] == "endif")
        while depth > 0:
            begin = bare.find("\n", at) + 1
            stop = bare.find("\n", begin)
            if not begin or stop < 0 or stop > touch.body.end:
                break
            match = DIRECTIVE.match(bare[begin:stop])
            if match:
                depth += (match[1] in ("if", "ifdef", "ifndef")) - (match[1] == "endif")
            at = stop
        return at
