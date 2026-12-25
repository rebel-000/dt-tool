"""Device tree source parser.

Works on the flattened text from the preprocessor and builds one tree from a
base file plus any number of overlays on top of it. Syntax errors never abort
the parse: they are recorded as problems and parsing resumes after the
offending statement, so a half-finished file can still be inspected.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from .model import Change, Deletion, Layer, Node, Touch, Tree
from .preprocessor import Location, Preprocessor, Problem, Source, Span, read_file

_SPACE = re.compile(r"\s*")
_BLANKS = re.compile(r'("(?:\\.|[^"\\])*+")|\s+')
_LABEL = re.compile(r"([A-Za-z_]\w*)\s*:")
_REFERENCE = re.compile(r"&(?:([A-Za-z_]\w*)|\{\s*([^}\s]+)\s*\})")
_NAME = re.compile(r"\\?[\w,.+*#?@-]+")
_KEYWORD = re.compile(
    r"/(dts-v1|plugin|memreserve|delete-node|delete-property|omit-if-no-ref)/"
)
# Everything up to the ';' or a brace that can only mean the ';' was forgotten.
_VALUE = re.compile(
    r"""(?:"(?:\\.|[^"\\])*+"|'(?:\\.|[^'\\])'|&\{[^}]*\}|[^"';{}])*+""", re.DOTALL
)
# "name =" at the start of a line inside a value: the ';' before it is missing.
_NEXT_PROPERTY = re.compile(
    r"""(?:"(?:\\.|[^"\\])*+"|[^"\n])*+(\n\s*)[\w,.+*#?@-]+\s*=(?!=)""")


class _SyntaxError(Exception):
    def __init__(self, position: int, message: str):
        super().__init__(message)
        self.position = position


def parse_file(path: str, include_dirs: list[str] | None = None,
               overlays: Sequence[str] = (),
               read: Callable[[str], str] = read_file) -> Tree:
    """Parse a source file and apply overlays in order.

    Raises OSError if one of these files (not an include) cannot be read.
    """
    parser = _Parser()
    parser.run(Preprocessor(include_dirs, read).run(path), path)
    for overlay in overlays:
        parser.run(Preprocessor(include_dirs, read).run(overlay), overlay, overlay=True)
    parser.tree.path = path
    return parser.tree


def parse_text(text: str, name: str = "<text>",
               include_dirs: list[str] | None = None) -> Tree:
    parser = _Parser()
    parser.run(Preprocessor(include_dirs).run_text(text, name), name)
    parser.tree.path = name
    return parser.tree


class _Parser:
    def __init__(self):
        self.root = Node("/")
        self.labels: dict[str, Node] = {}
        self.layers: list[Layer] = []
        self.problems: list[Problem] = []
        self.tree = Tree("", self.root, self.labels, {}, self.layers, [], self.problems, [])

    def run(self, source: Source, path: str, overlay: bool = False) -> None:
        """Parse one preprocessed source on top of what is already there."""
        self.source, self.text, self.pos = source, source.text, 0
        self.path, self.overlay = path, overlay
        # A real overlay (/plugin/) is merged at run time and follows its own
        # rules; any other file on top simply continues the source.
        self.plugin = False
        self.fragment_target: tuple[Node, str] | None = None
        self.problems.extend(source.problems)
        tree = self.tree
        tree.macros.update(source.macros)
        tree.missing.extend(m for m in source.missing if m not in tree.missing)
        tree.files.extend(f for f in source.files if f not in tree.files)

        self._skip_space()
        while self.pos < len(self.text):
            start = self.pos
            try:
                self._top_level()
            except _SyntaxError as error:
                self._recover(error, start)
            self._skip_space()

    # ── Scanning ─────────────────────────────────────────────────────────────

    def _skip_space(self) -> None:
        self.pos = _SPACE.match(self.text, self.pos).end()

    def _accept(self, pattern: re.Pattern) -> re.Match | None:
        match = pattern.match(self.text, self.pos)
        if match:
            self.pos = match.end()
            self._skip_space()
        return match

    def _at(self, symbol: str) -> bool:
        return self.text.startswith(symbol, self.pos)

    def _expect(self, symbol: str) -> int:
        """Consume a symbol and return the offset right after it."""
        if not self._at(symbol):
            raise self._unexpected(f"'{symbol}'")
        self.pos += len(symbol)
        end = self.pos
        self._skip_space()
        return end

    def _unexpected(self, wanted: str) -> _SyntaxError:
        found = self.text[self.pos:self.pos + 20].split("\n")[0].strip()
        # Point at the end of the previous statement when something is missing:
        # that is where the user has to look.
        position = max(len(self.text[:self.pos].rstrip()) - 1, 0)
        return _SyntaxError(
            position, f"expected {wanted}, found " + (f"'{found}'" if found else "end of file"))

    def _here(self) -> Location:
        return self.source.locate(self.pos)

    def _problem(self, location: Location, message: str) -> None:
        self.problems.append(Problem(location, message))

    def _recover(self, error: _SyntaxError, start: int) -> None:
        """Skip the rest of a broken statement, including any block it opens."""
        self._problem(self.source.locate(error.position), str(error))
        depth = 0
        while self.pos < len(self.text):
            match = _VALUE.match(self.text, self.pos)
            self.pos = match.end()
            if self.pos >= len(self.text):
                break
            char = self.text[self.pos]
            if char == "}" and depth == 0:
                break                       # belongs to the enclosing node
            self.pos += 1
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
            elif char == ";" and depth == 0:
                break
        if self.pos == start:
            self.pos += 1                   # always make progress
        self._skip_space()

    # ── Grammar ──────────────────────────────────────────────────────────────

    def _top_level(self) -> None:
        start, location = self.pos, self._here()
        keyword = self._accept(_KEYWORD)
        if keyword:
            name = keyword.group(1)
            if name == "delete-node":
                self._delete_node(self.root, self._new_layer("/delete-node/", location), location, start)
            elif name == "memreserve":
                self._accept(_VALUE)
                self._expect(";")
            elif name == "delete-property":
                raise _SyntaxError(self.pos, "/delete-property/ outside of a node")
            elif name != "omit-if-no-ref":
                self._expect(";")
                if name == "plugin":
                    self.tree.plugins.add(self.path)
                    self.plugin = self.overlay
            return

        labels = self._labels()
        head = self.pos
        if self._at("/"):
            end = self._expect("/")
            if self.plugin:
                self._fragments()
                return
            touch = Touch(self._new_layer("/", location), location, head=self.source.span(head, end))
            self._block(self.root, touch, start, labels)
            return
        reference = self._accept(_REFERENCE)
        if reference:
            layer = self._new_layer(reference.group(), location)
            node = self._resolve(reference, self.root, location)
            touch = Touch(layer, location, head=self.source.span(head, reference.end()))
            self._block(node, touch, start, labels)
            return
        raise self._unexpected("a node")

    def _new_layer(self, target: str, location: Location) -> Layer:
        layer = Layer(len(self.layers), target, location)
        self.layers.append(layer)
        return layer

    def _labels(self) -> list[tuple[str, Span | None]]:
        labels = []
        while match := self._accept(_LABEL):
            labels.append((match.group(1), self.source.span(match.start(), match.end())))
        return labels

    def _block(self, node: Node, touch: Touch, start: int, labels: list) -> None:
        """Parse ``{ ... };`` into an existing node; the statement began at start."""
        body = self._expect("{")
        node.touches.append(touch)
        touch.labels = labels
        for label, _span in labels:
            if label not in node.labels:
                node.labels.append(label)
            self.labels[label] = node

        props_end = body
        while not self._at("}"):
            if self.pos >= len(self.text):
                self._problem(touch.location, f"'{node.name}' is never closed")
                return
            begin = self.pos
            try:
                props_end = self._statement(node, touch.layer) or props_end
            except _SyntaxError as error:
                self._recover(error, begin)
        close = self.pos
        end = self._expect("}")
        if self._at(";"):
            end = self._expect(";")
        else:
            error = self._unexpected("';'")
            self._problem(self.source.locate(error.position), str(error))

        touch.span = self.source.span(start, end)
        # One past the '{' may be on a line of its own; '{' itself always maps.
        outer = self.source.span(body - 1, close + 1)
        if outer:
            touch.body = Span(outer.file, outer.start + 1, outer.end - 1)
            last = self.source.raw(props_end - 1)
            if last and last[0] == outer.file:
                touch.props_end = last[1] + 1

    def _statement(self, node: Node, layer: Layer) -> int | None:
        """Parse one statement; returns where it ended if it was a property."""
        if self._at(";"):                   # stray but harmless
            self._expect(";")
            return None
        start, location = self.pos, self._here()
        keyword = self._accept(_KEYWORD)
        if keyword:
            match keyword.group(1):
                case "delete-node":
                    self._delete_node(node, layer, location, start)
                case "delete-property":
                    name = self._accept(_NAME)
                    if not name:
                        raise self._unexpected("a property name")
                    end = self._expect(";")
                    if self.plugin:
                        self._problem(location, "an overlay cannot delete properties; ignored")
                    else:
                        node.set(name.group(), Change(
                            None, layer, location, self.source.span(start, end),
                            self.source.span(name.start(), name.end())))
                    return end
                case "omit-if-no-ref":
                    pass
                case other:
                    raise _SyntaxError(self.pos, f"/{other}/ inside a node")
            return None

        labels = self._labels()
        head = self.pos
        reference = self._accept(_REFERENCE)
        if reference:
            touch = Touch(layer, location, head=self.source.span(head, reference.end()))
            self._block(self._resolve(reference, node, location), touch, start, labels)
            return None

        match = self._accept(_NAME)
        if not match:
            raise self._unexpected("a property or node")
        name = match.group().lstrip("\\")
        name_span = self.source.span(match.start(), match.end())

        if self._at("{"):
            if name == "__overlay__" and self.fragment_target:
                target, title = self.fragment_target
                self.fragment_target = None
                touch = Touch(self._new_layer(title, location), location, head=name_span)
                self._block(target, touch, start, labels)
                return None
            child = node.children.get(name)
            if child is None:
                child = node.children[name] = Node(name, node)
            elif child.deleted:
                child.revive()
            self._block(child, Touch(layer, location, head=name_span, named=True), start, labels)
        elif self._at("="):
            self._expect("=")
            begin = self.pos
            value, value_end, end = self._value()
            node.set(name, Change(value, layer, location, self.source.span(start, end),
                                  name_span, self.source.span(begin, value_end)))
            return end
        elif self._at(";"):
            end = self._expect(";")
            node.set(name, Change("", layer, location, self.source.span(start, end), name_span))
            return end
        elif self._at("("):
            self._skip_macro_call()
            self._problem(location, f"macro '{name}(...)' is not expanded; skipped")
        else:
            raise self._unexpected(f"'=', '{{' or ';' after '{name}'")
        return None

    # Overlays written out as fragment@0 { target = <&x>; __overlay__ { ... }; }

    def _fragments(self) -> None:
        """Parse the root of a /plugin/ file; only its fragments take effect."""
        self._expect("{")
        nowhere = Node("/")
        layer = Layer(-1, "/", self._here())
        while not self._at("}") and self.pos < len(self.text):
            start = self.pos
            # Look ahead for the target, which may follow the __overlay__ block.
            known, counted = dict(self.labels), len(self.problems)
            probe = Node("/")
            self._attempt(probe, layer)
            self.labels.clear()
            self.labels.update(known)
            del self.problems[counted:]
            fragment = next(iter(probe.children.values()), None)
            applies = fragment is not None and "__overlay__" in fragment.children
            if applies:
                self.fragment_target = self._target_of(fragment)
            self.pos = start
            self._attempt(nowhere, layer)
            if applies:
                self._widen_fragment(start)
                self.fragment_target = None
            else:                               # metadata: not part of the tree
                self.labels.clear()
                self.labels.update(known)
        self._expect("}")
        self._expect(";")

    def _attempt(self, node: Node, layer: Layer) -> None:
        start = self.pos
        try:
            self._statement(node, layer)
        except _SyntaxError as error:
            self._recover(error, start)

    def _target_of(self, fragment: Node) -> tuple[Node, str]:
        location = fragment.touches[0].location
        target = fragment.value("target")
        path = fragment.value("target-path")
        match = _REFERENCE.search(target or "")
        if match:
            return self._resolve(match, self.root, location), f"{match.group()} ({fragment.name})"
        path = (path or "").strip('"')
        node = self.root.find(path) if path.startswith("/") else None
        if node is None:
            self._problem(location, f"{fragment.name} has no usable target")
            node = Node(fragment.name, self.root, unresolved=True)
            self.root.children[fragment.name] = node
        return node, f"{path or '?'} ({fragment.name})"

    def _widen_fragment(self, start: int) -> None:
        """Let the block's statement cover the fragment that wraps it."""
        end = len(self.text[:self.pos].rstrip())
        layer = self.layers[-1] if self.layers else None
        for node in (n for n in self.root.walk() if layer and n.touches):
            if node.touches[-1].layer is layer:
                node.touches[-1].span = self.source.span(start, end)
                return

    def _value(self) -> tuple[str, int, int]:
        """Parse a value and its ';': returns the text, its end, the ';' end."""
        start = self.pos
        end = _VALUE.match(self.text, start).end()
        line = start
        while line < end:
            following = _NEXT_PROPERTY.match(self.text, line, end)
            if following:
                self._problem(self.source.locate(following.start(1)), "missing ';'")
                self.pos = following.start(1)
                self._skip_space()
                value = self.text[start:following.start(1)]
                close = start + len(value.rstrip())
                return tidy(value), close, close
            line = self.text.find("\n", line, end) + 1 or end
        self.pos = end
        value = self.text[start:end]
        return tidy(value), start + len(value.rstrip()), self._expect(";")

    def _skip_macro_call(self) -> None:
        depth = 0
        while self.pos < len(self.text):
            char = self.text[self.pos]
            self.pos += 1
            depth += (char == "(") - (char == ")")
            if depth == 0:
                break
        self._skip_space()
        if self._at(";"):
            self._expect(";")

    def _delete_node(self, parent: Node, layer: Layer, location: Location, start: int) -> None:
        reference = self._accept(_REFERENCE)
        if reference:
            name = reference.group()
            label, path = reference.groups()
            target = self.labels.get(label) if label else self.root.find(path)
        else:
            match = self._accept(_NAME)
            if not match:
                raise self._unexpected("a node name")
            name = match.group()
            target = parent.children.get(name)
        end = self._expect(";")
        if self.plugin:
            self._problem(location, "an overlay cannot delete nodes; ignored")
        elif target is None or target.deleted:
            self._problem(location, f"cannot delete '{name}': no such node")
        else:
            target.delete(Deletion(layer, location, self.source.span(start, end)))

    def _resolve(self, reference: re.Match, parent: Node, location: Location) -> Node:
        """Find the node a reference names, or create a placeholder for it.

        Placeholders are normal in overlays, whose targets live in another file.
        """
        label, path = reference.groups()
        node = self.labels.get(label) if label else self.root.find(path)
        if node is None:
            key = reference.group()
            node = parent.children.get(key)
            if node is None:
                node = parent.children[key] = Node(key, parent, unresolved=True)
                if self.overlay:
                    self._problem(location, f"overlay target '{key}' does not exist")
        elif node.deleted:
            self._problem(location, f"'{reference.group()}' refers to a deleted node")
        return node


def tidy(value: str) -> str:
    """Drop indentation and extra blanks but keep the author's line breaks."""
    lines = (_BLANKS.sub(lambda m: m[1] or " ", line).strip() for line in value.split("\n"))
    return "\n".join(line for line in lines if line)
