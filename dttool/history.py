"""Back and forward through visited nodes."""

from __future__ import annotations

from collections.abc import Callable


class History:
    def __init__(self):
        self._paths: list[str] = []
        self._index = -1

    def visit(self, path: str) -> None:
        if self._index < 0 or self._paths[self._index] != path:
            del self._paths[self._index + 1:]
            self._paths.append(path)
            self._index += 1

    def can(self, command: str) -> bool:
        """Whether "back" or "forward" leads anywhere; True for anything else."""
        if command == "back":
            return self._index > 0
        return command != "forward" or self._index < len(self._paths) - 1

    def step(self, direction: int, exists: Callable[[str], bool]) -> str | None:
        """Move past nodes that are gone; returns the path arrived at."""
        index = self._index + direction
        while 0 <= index < len(self._paths):
            if exists(self._paths[index]) and self._paths[index] != self._paths[self._index]:
                self._index = index
                return self._paths[index]
            index += direction
        return None
