"""Parse unified diffs into files, hunks and changed line numbers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath


@dataclass
class DiffLine:
    tag: str  # ' ' context, '+' added, '-' removed
    text: str
    old_no: int | None
    new_no: int | None


@dataclass
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    section: str = ""
    lines: list[DiffLine] = field(default_factory=list)


@dataclass
class FileDiff:
    path: str
    old_path: str
    is_new: bool = False
    is_deleted: bool = False
    is_renamed: bool = False
    is_binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def is_python(self) -> bool:
        return self.path.endswith(".py")

    @property
    def is_test(self) -> bool:
        return is_test_path(self.path)

    @property
    def is_source(self) -> bool:
        return self.is_python and not self.is_test and not self.is_deleted


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")


def parse_unified_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    hunk: Hunk | None = None
    old_no = new_no = 0

    appended: set[int] = set()

    def _flush() -> None:
        if current is not None and id(current) not in appended and current.path:
            files.append(current)
            appended.add(id(current))

    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            _flush()
            current = None
            hunk = None
            m2 = re.match(r"^diff --git a/(.+?) b/(.+)$", raw)
            if m2:
                current = FileDiff(path=m2.group(2), old_path=m2.group(1))
            continue
        if raw.startswith("--- "):
            if current is None:
                current = FileDiff(path="", old_path="")
            old = raw[4:].split("\t")[0].strip()
            current.old_path = "" if old == "/dev/null" else _strip_prefix(old)
            if old == "/dev/null":
                current.is_new = True
            continue
        if raw.startswith("+++ "):
            if current is None:
                current = FileDiff(path="", old_path="")
            new = raw[4:].split("\t")[0].strip()
            if new == "/dev/null":
                current.is_deleted = True
                current.path = current.old_path
            else:
                current.path = _strip_prefix(new)
                if not current.old_path:
                    current.old_path = current.path
            files.append(current)
            appended.add(id(current))
            continue
        if current is None:
            continue
        if raw.startswith("new file mode"):
            current.is_new = True
            continue
        if raw.startswith("deleted file mode"):
            current.is_deleted = True
            continue
        if raw.startswith("rename from "):
            current.old_path = raw[len("rename from ") :].strip()
            current.is_renamed = True
            continue
        if raw.startswith("rename to "):
            current.path = raw[len("rename to ") :].strip()
            current.is_renamed = True
            continue
        if raw.startswith("Binary files") or raw.startswith("GIT binary patch"):
            current.is_binary = True
            continue
        m = _HUNK_RE.match(raw)
        if m:
            hunk = Hunk(
                old_start=int(m.group(1)),
                old_len=int(m.group(2)) if m.group(2) is not None else 1,
                new_start=int(m.group(3)),
                new_len=int(m.group(4)) if m.group(4) is not None else 1,
                section=(m.group(5) or "").strip(),
            )
            current.hunks.append(hunk)
            old_no = hunk.old_start
            new_no = hunk.new_start
            continue
        if hunk is None:
            continue
        if raw.startswith("+"):
            hunk.lines.append(DiffLine("+", raw[1:], None, new_no))
            new_no += 1
        elif raw.startswith("-"):
            hunk.lines.append(DiffLine("-", raw[1:], old_no, None))
            old_no += 1
        elif raw.startswith(" "):
            hunk.lines.append(DiffLine(" ", raw[1:], old_no, new_no))
            old_no += 1
            new_no += 1
        elif raw.startswith("\\"):
            continue
    _flush()
    return [f for f in files if f.path]


def _strip_prefix(p: str) -> str:
    if p.startswith("a/") or p.startswith("b/"):
        return p[2:]
    return p


def changed_lines(fd: FileDiff) -> set[int]:
    """New-side line numbers of added or modified lines."""
    out: set[int] = set()
    for h in fd.hunks:
        for line in h.lines:
            if line.tag == "+" and line.new_no is not None:
                out.add(line.new_no)
    return out


def removed_lines(fd: FileDiff) -> set[int]:
    """Old-side line numbers of removed or modified lines."""
    out: set[int] = set()
    for h in fd.hunks:
        for line in h.lines:
            if line.tag == "-" and line.old_no is not None:
                out.add(line.old_no)
    return out


def touched_old_lines(fd: FileDiff) -> set[int]:
    """Old-side line numbers that were removed or whose line changed."""
    out: set[int] = set()
    for h in fd.hunks:
        for line in h.lines:
            if line.tag == "-" and line.old_no is not None:
                out.add(line.old_no)
    return out


def is_test_path(path: str) -> bool:
    p = PurePosixPath(path.replace("\\", "/"))
    name = p.name
    parts = [part.lower() for part in p.parts[:-1]]
    if name == "conftest.py":
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py"):
        return True
    return any(part in ("tests", "test", "testing") for part in parts)


def apply_hunk_text(original: str, fd: FileDiff) -> str:
    """Rebuild the new-side text of a file from its original text and the diff.

    Used to get a file's content without checking out a tree. Falls back to
    raising ValueError when the diff does not line up with the original.
    """
    old_lines = original.splitlines(keepends=True)
    out: list[str] = []
    pos = 0  # 0-based index into old_lines
    for h in fd.hunks:
        start = h.old_start - 1 if h.old_len > 0 else h.old_start
        if start < pos:
            raise ValueError("overlapping hunks")
        out.extend(old_lines[pos:start])
        pos = start
        for line in h.lines:
            if line.tag == " ":
                if pos >= len(old_lines) or old_lines[pos].rstrip("\r\n") != line.text.rstrip("\r\n"):
                    raise ValueError(f"context mismatch at old line {pos + 1}")
                out.append(old_lines[pos])
                pos += 1
            elif line.tag == "-":
                if pos >= len(old_lines) or old_lines[pos].rstrip("\r\n") != line.text.rstrip("\r\n"):
                    raise ValueError(f"removal mismatch at old line {pos + 1}")
                pos += 1
            elif line.tag == "+":
                out.append(line.text + "\n")
    out.extend(old_lines[pos:])
    return "".join(out)
