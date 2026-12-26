import re
from dataclasses import dataclass, replace
from typing import Literal

Side = Literal["LEFT", "RIGHT"]
HUNK = re.compile(
    r"@@ -([0-9]{1,10})(?:,([0-9]{1,10}))? \+([0-9]{1,10})(?:,([0-9]{1,10}))? @@(?: .*)?"
)
NO_NEWLINE = r"\ No newline at end of file"


class PatchError(ValueError):
    pass


@dataclass(frozen=True)
class DiffLine:
    kind: Literal["context", "removed", "added"]
    old: int | None
    new: int | None
    text: str
    no_newline: bool = False


@dataclass(frozen=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[DiffLine, ...]


@dataclass(frozen=True)
class Patch:
    hunks: tuple[Hunk, ...]

    def anchor(self, side: Side, end: int, start: int | None = None) -> bool:
        """Check a changed anchor or a contiguous range in the same hunk."""
        first = end if start is None else start
        if not 1 <= first <= end:
            return False
        for hunk in self.hunks:
            positions = {line.old if side == "LEFT" else line.new: line.kind for line in hunk.lines}
            if positions.get(end) != ("removed" if side == "LEFT" else "added"):
                continue
            if first in positions and end - first < len(hunk.lines):
                return all(number in positions for number in range(first, end + 1))
        return False

    def verify(
        self,
        old: tuple[str, ...],
        new: tuple[str, ...],
        *,
        old_final_newline: bool = True,
        new_final_newline: bool = True,
    ) -> None:
        """Check mapped lines and every omitted region against immutable blobs."""
        old_end = new_end = 0
        for hunk in self.hunks:
            old_start = hunk.old_start - bool(hunk.old_count)
            new_start = hunk.new_start - bool(hunk.new_count)
            if not old_end <= old_start <= len(old) or not new_end <= new_start <= len(new):
                raise PatchError("Invalid hunk position")
            if old[old_end:old_start] != new[new_end:new_start]:
                raise PatchError("Patch omits changed lines")
            old_end = old_start + hunk.old_count
            new_end = new_start + hunk.new_count
            if old[old_start:old_end] != tuple(
                x.text for x in hunk.lines if x.old is not None
            ) or new[new_start:new_end] != tuple(x.text for x in hunk.lines if x.new is not None):
                raise PatchError("Patch does not match the blobs")
            for line in hunk.lines:
                for number, source, final_newline in (
                    (line.old, old, old_final_newline),
                    (line.new, new, new_final_newline),
                ):
                    if number is not None and line.no_newline != (
                        number == len(source) and not final_newline
                    ):
                        raise PatchError("Patch has incorrect end-of-file newline information")
        if old[old_end:] != new[new_end:]:
            raise PatchError("Patch omits changed lines")
        if old[old_end:] and old_final_newline != new_final_newline:
            raise PatchError("Patch omits end-of-file newline change")


def parse_patch(text: str, *, additions: int | None = None, deletions: int | None = None) -> Patch:
    rows = text.split("\n")
    if rows[-1] == "":
        rows.pop()
    rows = [row.removesuffix("\r") for row in rows]
    if rows and rows[0].startswith("--- "):
        if len(rows) < 2 or not rows[1].startswith("+++ "):
            raise PatchError("Missing new file header")
        rows = rows[2:]

    hunks = []
    index = added = removed = 0
    while index < len(rows):
        header = HUNK.fullmatch(rows[index])
        if not header:
            raise PatchError("Expected a unified diff hunk")
        old_start, old_count, new_start, new_count = (
            int(value) if value is not None else 1 for value in header.groups()
        )
        if (old_count and not old_start) or (new_count and not new_start):
            raise PatchError("Invalid line number")
        if old_count + new_count == 0:
            raise PatchError("Empty hunk")
        old, new = old_start, new_start
        index += 1
        lines = []
        while index < len(rows) and not rows[index].startswith("@@ "):
            row = rows[index]
            index += 1
            if row == NO_NEWLINE and lines and not lines[-1].no_newline:
                lines[-1] = replace(lines[-1], no_newline=True)
                continue
            match row[:1]:
                case " ":
                    lines.append(DiffLine("context", old, new, row[1:]))
                    old += 1
                    new += 1
                case "-":
                    lines.append(DiffLine("removed", old, None, row[1:]))
                    old += 1
                    removed += 1
                case "+":
                    lines.append(DiffLine("added", None, new, row[1:]))
                    new += 1
                    added += 1
                case _:
                    raise PatchError("Invalid hunk line")
        if (old - old_start, new - new_start) != (old_count, new_count):
            raise PatchError("Hunk does not match its declared counts")
        hunks.append(Hunk(old_start, old_count, new_start, new_count, tuple(lines)))
    if (additions is not None and additions != added) or (
        deletions is not None and deletions != removed
    ):
        raise PatchError("Patch does not match the declared change totals")
    return Patch(tuple(hunks))
