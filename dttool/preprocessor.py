"""C preprocessor for device tree sources.

Turns a .dts file and everything it includes into one flat text, in the same
order the C preprocessor would, and remembers which file and line every output
line came from.

Macros are recorded but deliberately *not* substituted: a viewer is more useful
when it shows ``GPIO_ACTIVE_LOW`` together with its definition than a bare ``1``.
They are only expanded to evaluate ``#if`` conditions.
"""

from __future__ import annotations

import os
import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NamedTuple

MAX_INCLUDE_DEPTH = 100
MAX_EXPANSION_DEPTH = 50


class Location(NamedTuple):
    file: str
    line: int

    def __str__(self) -> str:
        return f"{os.path.basename(self.file)}:{self.line}"


class Span(NamedTuple):
    """A range of character offsets in the text of one file."""

    file: str
    start: int
    end: int


class Problem(NamedTuple):
    location: Location
    message: str

    def __str__(self) -> str:
        return f"{self.location}: {self.message}"


@dataclass(frozen=True)
class Macro:
    name: str
    value: str
    params: tuple[str, ...] | None  # None for object-like macros
    location: Location

    @property
    def signature(self) -> str:
        if self.params is None:
            return self.name
        return f"{self.name}({', '.join(self.params)})"


@dataclass
class Source:
    """The flattened result of preprocessing one top-level file."""

    text: str
    macros: dict[str, Macro]
    missing: list[str]                 # includes that could not be found
    problems: list[Problem]
    files: list[str]                   # every file read, in order
    _origins: list[Location] = field(repr=False, default_factory=list)
    _line_starts: list[int] = field(repr=False, default_factory=list)
    _raw: list[tuple[str, int] | None] = field(repr=False, default_factory=list)

    def locate(self, offset: int) -> Location:
        """Map an offset in ``text`` back to the original file and line."""
        index = bisect_right(self._line_starts, offset) - 1
        return self._origins[min(index, len(self._origins) - 1)]

    def raw(self, offset: int) -> tuple[str, int] | None:
        """Map an offset in ``text`` to a file and the offset in *its* text."""
        index = bisect_right(self._line_starts, offset) - 1
        origin = self._raw[index] if index < len(self._raw) else None
        return origin and (origin[0], origin[1] + offset - self._line_starts[index])

    def span(self, start: int, end: int) -> Span | None:
        """The file range behind text[start:end], if it lies in one file."""
        first, last = self.raw(start), self.raw(max(end - 1, start))
        if not first or not last or first[0] != last[0]:
            return None
        return Span(first[0], first[1], last[1] + (end > start))


# ── Lexical helpers ──────────────────────────────────────────────────────────

_COMMENT = re.compile(
    r'"(?:\\.|[^"\\])*+"'      # strings are matched first so they are kept
    r"|/\*.*?\*/"
    r"|//[^\n]*",
    re.DOTALL,
)

_NOT_NEWLINE = re.compile(r"[^\n]")

# Only real directives: "#address-cells = <1>;" is a property, not a directive.
DIRECTIVE = re.compile(
    r"\s*#\s*(include|define|undef|ifdef|ifndef|if|elif|else|endif"
    r"|error|warning|pragma|line)(?![\w,.+-])\s*(.*)",
    re.DOTALL,
)
_LINE_MARKER = re.compile(r'\s*#\s*(?:line\s+)?(\d+)\s+"([^"]*)"')
_INCLUDE = re.compile(r'[<"]([^>"]+)[>"]')
_DTS_INCLUDE = re.compile(r'\s*/include/\s*"([^"]+)"\s*;?')
_DEFINE = re.compile(r"([A-Za-z_]\w*)(\([^)]*\))?\s*(.*)", re.DOTALL)
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")


def strip_comments(text: str) -> str:
    """Blank out comments. Every other character keeps its exact position."""

    def replace(match: re.Match) -> str:
        chunk = match.group()
        return chunk if chunk[0] == '"' else _NOT_NEWLINE.sub(" ", chunk)

    return _COMMENT.sub(replace, text)


# ── #if expressions ──────────────────────────────────────────────────────────

class ExpressionError(ValueError):
    pass


_EXPR_TOKEN = re.compile(
    r"\s*(?:(0[xX][0-9a-fA-F]+|0[bB][01]+|\d+)[uUlL]*"
    r"|([A-Za-z_]\w*)"
    r"|(<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%<>&|^!~?:()]))"
)

_BINARY_LEVELS = (
    ("||",), ("&&",), ("|",), ("^",), ("&",), ("==", "!="),
    ("<", ">", "<=", ">="), ("<<", ">>"), ("+", "-"), ("*", "/", "%"),
)


def _apply(op: str, a: int, b: int) -> int:
    match op:
        case "||": return int(bool(a or b))
        case "&&": return int(bool(a and b))
        case "|": return a | b
        case "^": return a ^ b
        case "&": return a & b
        case "==": return int(a == b)
        case "!=": return int(a != b)
        case "<": return int(a < b)
        case ">": return int(a > b)
        case "<=": return int(a <= b)
        case ">=": return int(a >= b)
        case "<<" | ">>":
            if not 0 <= b < 64:
                raise ExpressionError("shift count out of range")
            return a << b if op == "<<" else a >> b
        case "+": return a + b
        case "-": return a - b
        case "*": return a * b
    if b == 0:
        raise ExpressionError("division by zero")
    quotient = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
    return quotient if op == "/" else a - quotient * b


def evaluate(expression: str) -> int:
    """Evaluate a C integer expression. Unknown identifiers count as 0."""
    tokens: list[int | str] = []
    expression = expression.strip()
    pos = 0
    while pos < len(expression):
        match = _EXPR_TOKEN.match(expression, pos)
        if not match:
            raise ExpressionError(f"unexpected '{expression[pos:pos + 10]}'")
        number, name, op = match.groups()
        if number:
            octal = len(number) > 1 and number.isdigit() and number[0] == "0"
            try:
                tokens.append(int(number, 8 if octal else 0))
            except ValueError:
                raise ExpressionError(f"bad number '{number}'") from None
        else:
            tokens.append(0 if name else op)
        pos = match.end()

    index = 0

    def peek():
        return tokens[index] if index < len(tokens) else None

    def take():
        nonlocal index
        token = peek()
        if token is None:
            raise ExpressionError("unexpected end of expression")
        index += 1
        return token

    def expect(symbol):
        if take() != symbol:
            raise ExpressionError(f"expected '{symbol}'")

    def unary() -> int:
        token = take()
        if isinstance(token, int):
            return token
        if token == "(":
            value = ternary()
            expect(")")
            return value
        if token == "!":
            return int(not unary())
        if token == "~":
            return ~unary()
        if token == "-":
            return -unary()
        if token == "+":
            return unary()
        raise ExpressionError(f"unexpected '{token}'")

    def binary(level: int) -> int:
        if level == len(_BINARY_LEVELS):
            return unary()
        value = binary(level + 1)
        while isinstance(peek(), str) and peek() in _BINARY_LEVELS[level]:
            op = take()
            value = _apply(op, value, binary(level + 1))
        return value

    def ternary() -> int:
        condition = binary(0)
        if peek() != "?":
            return condition
        take()
        yes = ternary()
        expect(":")
        no = ternary()
        return yes if condition else no

    result = ternary()
    if index != len(tokens):
        raise ExpressionError(f"unexpected '{peek()}'")
    return result


# ── Preprocessor ─────────────────────────────────────────────────────────────

@dataclass
class _Conditional:
    parent_active: bool
    active: bool
    taken: bool          # some branch of this #if chain was already used
    location: Location


def detect_include_dirs(path: str) -> list[str]:
    """Find the directories holding ``dt-bindings`` above a source file.

    Covers both a flat copy (``dts/dt-bindings``) and a kernel or U-Boot tree
    (``include/dt-bindings``), so files usually open without any setup.
    """
    found = []
    directory = os.path.dirname(os.path.abspath(path))
    while True:
        for candidate in (directory, os.path.join(directory, "include")):
            if os.path.isdir(os.path.join(candidate, "dt-bindings")):
                found.append(candidate)
        parent = os.path.dirname(directory)
        if parent == directory:
            return found
        directory = parent


def read_file(path: str) -> str:
    """Read a source so that writing it back reproduces it byte for byte."""
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as handle:
        return handle.read()


class Preprocessor:
    # Comment-free lines of recently used files: path -> (text, lines). Editing
    # re-parses everything on each change, and most files stay the same.
    _stripped: dict[str, tuple[str, list[str]]] = {}

    def __init__(self, include_dirs: list[str] | None = None,
                 read: Callable[[str], str] = read_file):
        self._read_text = read
        self.include_dirs = [os.path.abspath(d) for d in include_dirs or []]
        self.macros: dict[str, Macro] = {}
        self.missing: list[str] = []
        self.problems: list[Problem] = []
        self.files: list[str] = []
        self._lines: list[str] = []
        self._origins: list[Location] = []
        self._raw: list[tuple[str, int] | None] = []
        self._open: dict[str, list[str]] = {}
        for name in ("__DTS__", "__ASSEMBLER__"):   # as the kernel build does
            self.macros[name] = Macro(name, "1", None, Location("<built-in>", 0))

    def run(self, path: str) -> Source:
        path = os.path.abspath(path)
        for directory in detect_include_dirs(path):
            if directory not in self.include_dirs:
                self.include_dirs.append(directory)
        self._file(path, 0)
        return self._result()

    def run_text(self, text: str, name: str = "<text>") -> Source:
        """Preprocess a string instead of a file."""
        self._open[name] = strip_comments(text).split("\n")
        self._file(name, 0)
        return self._result()

    def _result(self) -> Source:
        starts, offset = [], 0
        for line in self._lines:
            starts.append(offset)
            offset += len(line) + 1
        return Source(
            "\n".join(self._lines), self.macros, self.missing, self.problems,
            self.files, self._origins or [Location("<empty>", 0)], starts or [0], self._raw,
        )

    def _read(self, path: str) -> list[str]:
        if path not in self._open:
            text = self._read_text(path)
            known = self._stripped.get(path)
            if known is None or known[0] != text:
                known = self._stripped[path] = (text, strip_comments(text).split("\n"))
            self._open[path] = known[1]
        return self._open[path]

    def _file(self, path: str, depth: int) -> None:
        lines = self._read(path)
        if path not in self.files:
            self.files.append(path)

        stack: list[_Conditional] = []
        shown_file, line_delta = path, 0     # changed by '# 12 "file"' markers
        index = next_offset = 0
        while index < len(lines):
            line = lines[index]
            offset = next_offset
            next_offset += len(line) + 1
            location = Location(shown_file, index + 1 + line_delta)
            index += 1
            active = stack[-1].active if stack else True

            if "#" in line:
                marker = _LINE_MARKER.match(line)
                if marker:
                    if active:
                        shown_file = marker.group(2)
                        line_delta = int(marker.group(1)) - index - 1
                    continue
                if DIRECTIVE.match(line):
                    while line.rstrip().endswith("\\") and index < len(lines):
                        line = line.rstrip()[:-1].rstrip() + " " + lines[index].strip()
                        next_offset += len(lines[index]) + 1
                        index += 1
                    name, rest = DIRECTIVE.match(line).groups()
                    self._directive(name, rest.strip(), location, path, stack, depth)
                    continue

            if not active or not line.strip():
                continue

            include = _DTS_INCLUDE.match(line)
            if include:
                self._include(include.group(1), location, path, depth)
                line = " " * include.end() + line[include.end():]
                if not line.strip():
                    continue
            self._lines.append(line)
            self._origins.append(location)
            # Behind a line marker the text on disk is generated, not a source.
            self._raw.append((path, offset) if shown_file == path else None)

        for conditional in stack:
            self._problem(conditional.location, "#if without a matching #endif")

    def _directive(self, name, rest, location, path, stack, depth) -> None:
        active = stack[-1].active if stack else True

        if name in ("if", "ifdef", "ifndef"):
            value = active and self._condition(name, rest, location)
            stack.append(_Conditional(active, value, value, location))
        elif name in ("elif", "else", "endif"):
            if not stack:
                self._problem(location, f"#{name} without #if")
            elif name == "endif":
                stack.pop()
            else:
                top = stack[-1]
                top.active = (
                    top.parent_active and not top.taken
                    and (name == "else" or self._condition("if", rest, location))
                )
                top.taken = top.taken or top.active
        elif not active:
            return
        elif name == "include":
            match = _INCLUDE.match(rest)
            if match:
                self._include(match.group(1), location, path, depth)
            else:
                self._problem(location, f"unsupported #include {rest}")
        elif name == "define":
            match = _DEFINE.match(rest)
            if match:
                macro, params, value = match.groups()
                if params is not None:
                    params = tuple(p.strip() for p in params[1:-1].split(",") if p.strip())
                self.macros[macro] = Macro(macro, " ".join(value.split()), params, location)
        elif name == "undef":
            self.macros.pop(rest, None)
        elif name == "error":
            self._problem(location, f"#error {rest}")

    def _include(self, name: str, location: Location, path: str, depth: int) -> None:
        for directory in (os.path.dirname(path), *self.include_dirs):
            candidate = os.path.normpath(os.path.join(directory, name))
            if os.path.isfile(candidate):
                break
        else:
            if name not in self.missing:
                self.missing.append(name)
            return
        if depth >= MAX_INCLUDE_DEPTH:
            self._problem(location, f"includes nested too deeply: {name}")
            return
        try:
            self._file(candidate, depth + 1)
        except OSError as error:
            self._problem(location, f"cannot read {name}: {error.strerror}")

    # Conditions

    def _condition(self, kind: str, rest: str, location: Location) -> bool:
        if kind in ("ifdef", "ifndef"):
            match = _IDENTIFIER.match(rest)
            return bool(match and match.group() in self.macros) == (kind == "ifdef")
        rest = re.sub(
            r"\bdefined\s*(?:\(\s*(\w+)\s*\)|(\w+))",
            lambda m: "1" if (m[1] or m[2]) in self.macros else "0",
            rest,
        )
        try:
            return bool(evaluate(self._expand(rest)))
        except ExpressionError as error:
            self._problem(location, f"cannot evaluate '#if {rest}': {error}")
            return False

    def _expand(self, text: str, hidden: frozenset[str] = frozenset()) -> str:
        """Substitute macros in an #if expression."""
        out, pos = [], 0
        while match := _IDENTIFIER.search(text, pos):
            name = match.group()
            out.append(text[pos:match.start()])
            pos = match.end()
            macro = self.macros.get(name)
            if macro is None or name in hidden or len(hidden) > MAX_EXPANSION_DEPTH:
                out.append(name)
                continue
            body = macro.value
            if macro.params is not None:
                arguments, end = _split_arguments(text, pos)
                if arguments is None:
                    out.append(name)
                    continue
                pos = end
                values = dict(zip(macro.params, (self._expand(a, hidden) for a in arguments)))
                body = _IDENTIFIER.sub(lambda m: values.get(m[0], m[0]), body)
            out.append(self._expand(body, hidden | {name}))
        out.append(text[pos:])
        return "".join(out)

    def _problem(self, location: Location, message: str) -> None:
        self.problems.append(Problem(location, message))


def _split_arguments(text: str, pos: int) -> tuple[list[str] | None, int]:
    """Read ``(a, b(c, d))`` starting at pos; returns the arguments and end."""
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text) or text[pos] != "(":
        return None, pos
    depth, start, arguments = 0, pos + 1, []
    for index in range(pos, len(text)):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                arguments.append(text[start:index].strip())
                return arguments, index + 1
        elif char == "," and depth == 1:
            arguments.append(text[start:index].strip())
            start = index + 1
    return None, pos
