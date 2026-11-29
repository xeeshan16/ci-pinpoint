"""Read the change a CI run built: a unified diff from a file, stdin or ``git diff``.

Only what linking needs is kept: each file's new and old path, whether it was
added, deleted or renamed, and its hunks with the added and removed lines and
their new-side line numbers. Binary files are listed without hunks.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

MAX_DIFF_BYTES = 20_000_000
GIT_TIMEOUT_S = 60.0

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_DIFF_GIT = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?$')


class DiffError(ValueError):
    """The diff could not be read or produced."""


@dataclass(frozen=True, slots=True)
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    header: str = ""
    added: tuple[tuple[int, str], ...] = ()  # (new-side line number, text)
    removed: tuple[tuple[int, str], ...] = ()  # (old-side line number, text)

    @property
    def new_end(self) -> int:
        return self.new_start + max(self.new_len, 1) - 1

    def label(self) -> str:
        return f"@@ -{self.old_start},{self.old_len} +{self.new_start},{self.new_len} @@"


@dataclass(frozen=True, slots=True)
class ChangedFile:
    path: str  # new path; for a deleted file, the old path
    old_path: str | None = None  # set when renamed or deleted
    status: str = "modified"  # added | deleted | renamed | modified | binary
    hunks: tuple[Hunk, ...] = ()

    @property
    def paths(self) -> tuple[str, ...]:
        if self.old_path and self.old_path != self.path:
            return (self.path, self.old_path)
        return (self.path,)

    @property
    def added_lines(self) -> int:
        return sum(len(h.added) for h in self.hunks)

    @property
    def removed_lines(self) -> int:
        return sum(len(h.removed) for h in self.hunks)

    def hunk_at(self, line: int, slack: int = 2) -> Hunk | None:
        """The hunk whose new-side range contains ``line`` (with some slack)."""
        for hunk in self.hunks:
            if hunk.new_start - slack <= line <= hunk.new_end + slack:
                return hunk
        return None


@dataclass(frozen=True, slots=True)
class Changes:
    """A parsed diff and a human-readable description of where it came from."""

    files: tuple[ChangedFile, ...]
    source: str
    digest: str = field(default="", compare=False)


def _strip_prefix(path: str) -> str | None:
    if path == "/dev/null":
        return None
    path = path.split("\t", 1)[0].strip().strip('"')
    for prefix in ("a/", "b/"):
        if path.startswith(prefix):
            return path[len(prefix) :]
    return path


@dataclass
class _FileBuilder:
    old: str | None = None
    new: str | None = None
    status: str = "modified"
    hunks: list[Hunk] = field(default_factory=list)

    def build(self) -> ChangedFile | None:
        path = self.new or self.old
        if not path:
            return None
        status = self.status
        old = None
        if self.new is None and self.old:
            status = "deleted"
            old = self.old
        elif self.old is None and self.new and status == "modified":
            status = "added"
        elif self.old and self.new and self.old != self.new:
            status = "renamed" if status == "modified" else status
            old = self.old
        return ChangedFile(path=path, old_path=old, status=status, hunks=tuple(self.hunks))


def parse_diff(text: str) -> tuple[ChangedFile, ...]:  # noqa: PLR0912, PLR0915 - a line-driven state machine
    """Parse a unified diff (``git diff``, ``diff -u``, a GitHub ``.diff`` URL's body)."""
    files: list[ChangedFile] = []
    current: _FileBuilder | None = None
    hunk: dict[str, object] | None = None
    added: list[tuple[int, str]] = []
    removed: list[tuple[int, str]] = []
    new_no = old_no = 0
    old_left = new_left = 0

    def close_hunk() -> None:
        nonlocal hunk, added, removed
        if hunk is not None and current is not None:
            current.hunks.append(
                Hunk(
                    old_start=int(str(hunk["old_start"])),
                    old_len=int(str(hunk["old_len"])),
                    new_start=int(str(hunk["new_start"])),
                    new_len=int(str(hunk["new_len"])),
                    header=str(hunk["header"]),
                    added=tuple(added),
                    removed=tuple(removed),
                )
            )
        hunk, added, removed = None, [], []

    def close_file() -> None:
        nonlocal current
        close_hunk()
        if current is not None:
            built = current.build()
            if built is not None:
                files.append(built)
        current = None

    for raw in text.splitlines():
        if hunk is not None and (old_left > 0 or new_left > 0):
            if raw.startswith("+"):
                added.append((new_no, raw[1:]))
                new_no += 1
                new_left -= 1
                continue
            if raw.startswith("-"):
                removed.append((old_no, raw[1:]))
                old_no += 1
                old_left -= 1
                continue
            if raw.startswith(" ") or raw == "":
                new_no += 1
                old_no += 1
                new_left -= 1
                old_left -= 1
                continue
            if raw.startswith("\\"):  # "\ No newline at end of file"
                continue
        if raw.startswith("\\"):
            continue
        match = _HUNK.match(raw)
        if match and current is not None:
            close_hunk()
            old_start, old_len, new_start, new_len, header = match.groups()
            hunk = {
                "old_start": old_start,
                "old_len": old_len if old_len is not None else "1",
                "new_start": new_start,
                "new_len": new_len if new_len is not None else "1",
                "header": header.strip(),
            }
            old_no, new_no = int(old_start), int(new_start)
            old_left = int(old_len) if old_len is not None else 1
            new_left = int(new_len) if new_len is not None else 1
            continue
        git = _DIFF_GIT.match(raw)
        if git:
            close_file()
            current = _FileBuilder(old=git.group(1), new=git.group(2))
            continue
        if raw.startswith("--- ") and (current is None or hunk is not None or current.hunks):
            # A plain ``diff -u`` file header (no ``diff --git`` line before it).
            close_file()
            current = _FileBuilder(old=_strip_prefix(raw[4:]), new=None)
            continue
        if current is None:
            continue
        if raw.startswith("--- "):
            current.old = _strip_prefix(raw[4:])
        elif raw.startswith("+++ "):
            current.new = _strip_prefix(raw[4:])
        elif raw.startswith("new file mode"):
            current.old, current.status = None, "added"
        elif raw.startswith("deleted file mode"):
            current.new = None
        elif raw.startswith("rename from "):
            current.old, current.status = raw[len("rename from ") :], "renamed"
        elif raw.startswith("rename to "):
            current.new = raw[len("rename to ") :]
        elif raw.startswith("Binary files ") or raw.startswith("GIT binary patch"):
            current.status = "binary"
    close_file()
    return tuple(files)


def read_diff_file(path: str, stdin_text: str | None = None) -> Changes:
    """A diff from a file, or from ``stdin_text`` when ``path`` is ``-``."""
    if path == "-":
        if stdin_text is None:
            raise DiffError("--diff - needs the diff on stdin")
        text, source = stdin_text, "diff from stdin"
    else:
        file = Path(path)
        try:
            if file.stat().st_size > MAX_DIFF_BYTES:
                raise DiffError(f"{path} is larger than {MAX_DIFF_BYTES // 1_000_000} MB")
            text = file.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise DiffError(f"cannot read diff {path}: {exc.strerror or exc}") from exc
        source = f"diff {file.name}"
    return _changes(text, source)


def git_diff(base: str, repo: str | Path = ".", head: str = "HEAD") -> Changes:
    """``git diff <base>...<head>``: the change since the merge base, like a PR shows it."""
    for ref in (base, head):
        # A ref is never an option: stops "--output=..." style arguments.
        if not ref or ref.startswith("-") or any(c.isspace() for c in ref):
            raise DiffError(f"not a git revision: {ref!r}")
    cmd = [
        "git",
        "-C",
        str(repo),
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "-M",
        "-U3",
        f"{base}...{head}",
        "--",
    ]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, refs checked above
            cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False
        )
    except FileNotFoundError as exc:
        raise DiffError("git is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise DiffError(f"git diff took longer than {GIT_TIMEOUT_S:.0f} s") from exc
    if proc.returncode != 0:
        detail = (proc.stderr.strip().splitlines() or ["unknown error"])[-1]
        hint = ""
        if "unknown revision" in detail or "bad revision" in detail or "no merge base" in detail:
            hint = " (in CI, fetch the base: actions/checkout with fetch-depth: 0)"
        raise DiffError(f"git diff {base}...{head} failed: {detail}{hint}")
    if len(proc.stdout) > MAX_DIFF_BYTES:
        raise DiffError(f"git diff {base}...{head} is larger than {MAX_DIFF_BYTES // 1_000_000} MB")
    return _changes(proc.stdout, f"git diff {base}...{head}")


def _changes(text: str, source: str) -> Changes:
    files = parse_diff(text)
    if text.strip() and not files:
        raise DiffError(f"{source}: no file changes found; is this a unified diff?")
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
    return Changes(files=files, source=source, digest=digest)
