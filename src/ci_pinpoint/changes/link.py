"""Link a failed log to the change that was built: which changed files does it point at?

A log names source files in a handful of shapes: Python tracebacks, JVM stack
frames, ``path:line:col`` compiler and linter output, pytest node ids, fully
qualified class names, formatter reports. Each reference that resolves to a
file in the diff is evidence; a reference to a line inside a changed hunk is the
strongest evidence there is. References near the failure (inside the selected
excerpt) count more than ones elsewhere in the log.

This is deterministic and needs no model. The model, when there is one, sees the
top suspects and their hunks and may name one of them as the culprit (see
:mod:`ci_pinpoint.diagnose.prompt`); that answer is checked against this list.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from ci_pinpoint.changes.diff import ChangedFile, Changes
from ci_pinpoint.models import (
    ChangeReport,
    Excerpt,
    LineKind,
    NormalizedLog,
    Suspect,
    SuspectEvidence,
)
from ci_pinpoint.tokens import clip_line

MAX_SUSPECTS = 5
# Below this a file is only mentioned in passing (a commit message in an event dump,
# a log line far from the failure), not implicated.
MIN_SCORE = 1.0
MAX_EVIDENCE = 3
MAX_REFS_PER_LINE = 8

# How much a reference counts, by how strong it is...
IN_HUNK = 6.0  # names a line inside a changed hunk
PATH = 3.0  # names the file (no line, or a line outside the hunks)
CLASS = 2.5  # a fully qualified class name that maps to the file
BASENAME = 1.0  # only the file name, and it is unique in the diff
SUBJECT = 1.0  # a failing test whose name matches the file (test_parser.py -> parser.py)
# ...and by where it is in the log.
IN_EXCERPT = 1.0
IN_FAILED_SECTION = 0.4
ELSEWHERE = 0.15
COMMAND_ECHO = 0.1

_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
_PY_FRAME = re.compile(r'File "(?P<path>[^"]+)", line (?P<line>\d+)')
_JVM_FRAME = re.compile(
    r"\bat (?:[\w.$/@]+/)?(?P<cls>[\w$.]+)\.[\w$<>-]+\("
    r"(?P<file>[\w$-]+\.(?:java|kt|scala|groovy)):(?P<line>\d+)\)"
)
_FQCN = re.compile(r"(?<![\w/.])(?P<cls>(?:[a-z_][\w]*\.){2,}[A-Z][\w$]*)\b")
_PATH = re.compile(
    r"(?<![\w.@/\\-])(?P<path>(?:[A-Za-z]:)?[/\\]?(?:[\w.@+-]+[/\\])*[\w@+-][\w.@+-]*\.[A-Za-z][\w]{0,9})"
    r"(?:(?::|\", line |, line |\()(?P<line>\d+))?"
)
_WORKSPACE = re.compile(
    r"^(?:/home/runner/work/[^/]+/[^/]+/|/__w/[^/]+/[^/]+/|/github/workspace/|/builds/[^/]+/[^/]+/"
    r"|/workspace/|/app/|/src/|/code/|[A-Za-z]:/a/[^/]+/[^/]+/)"
)
_TEST_AFFIX = re.compile(r"^(?:test_|tests_)|(?:_test|_tests|_spec|Tests?|IT|Spec)$")
_SOURCE_EXT = frozenset(
    {
        "py",
        "pyi",
        "java",
        "kt",
        "kts",
        "scala",
        "groovy",
        "go",
        "rs",
        "rb",
        "php",
        "cs",
        "fs",
        "c",
        "h",
        "cc",
        "cpp",
        "hpp",
        "m",
        "mm",
        "swift",
        "js",
        "jsx",
        "mjs",
        "cjs",
        "ts",
        "tsx",
        "vue",
        "svelte",
        "sql",
        "sh",
        "bash",
        "ps1",
        "yml",
        "yaml",
        "toml",
        "json",
        "xml",
        "gradle",
        "properties",
        "cfg",
        "ini",
        "proto",
        "graphql",
        "tf",
        "hcl",
        "dockerfile",
        "md",
        "rst",
        "txt",
        "lock",
    }
)
_THIRD_PARTY = re.compile(
    r"/(?:site-packages|dist-packages|node_modules|\.venv|venv|\.tox|\.cargo|\.m2|\.gradle|"
    r"go/pkg/mod|vendor)/|^/(?:usr|opt|nix)/"
)
_JVM_EXT = frozenset({"java", "kt", "scala", "groovy"})
_BUILD_FILES = re.compile(
    r"(^|/)(\.github/workflows/[^/]+|\.gitlab-ci\.yml|pom\.xml|build\.gradle(\.kts)?|"
    r"settings\.gradle(\.kts)?|package\.json|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|"
    r"pyproject\.toml|setup\.cfg|setup\.py|requirements[^/]*\.txt|uv\.lock|poetry\.lock|"
    r"go\.mod|go\.sum|Cargo\.toml|Cargo\.lock|Dockerfile[^/]*|docker-compose[^/]*\.ya?ml|"
    r"compose\.ya?ml|Makefile|tox\.ini|noxfile\.py|\.pre-commit-config\.yaml)$"
)


@dataclass(frozen=True, slots=True)
class LogRef:
    """One file reference found on a log line."""

    line_no: int
    text: str
    kind: str  # "path" | "frame" | "class"
    target: str  # a normalised path, or a class path like io/github/x/Foo
    lineno: int | None


def _norm_path(path: str) -> str:
    path = path.replace("\\", "/").strip()
    path = _WORKSPACE.sub("", path)
    while path.startswith("./"):
        path = path[2:]
    if re.match(r"^[A-Za-z]:/", path):
        path = path[2:]
    # An absolute path outside a known CI workspace keeps one leading "/": it can
    # still end in a repository path (a local run, a custom container workdir).
    return "/" + path.lstrip("/") if path.startswith("/") else path


def references(line_no: int, text: str) -> list[LogRef]:
    """File references on one log line, most specific shapes first."""
    clean = _URL.sub(" ", text)
    refs: list[LogRef] = []
    taken: list[tuple[int, int]] = []

    def free(span: tuple[int, int]) -> bool:
        return all(span[1] <= a or span[0] >= b for a, b in taken)

    for m in _PY_FRAME.finditer(clean):
        refs.append(LogRef(line_no, text, "path", _norm_path(m["path"]), int(m["line"])))
        taken.append(m.span())
    for m in _JVM_FRAME.finditer(clean):
        package = m["cls"].rsplit(".", 1)[0] if "." in m["cls"] else ""
        target = (package.replace(".", "/") + "/" if package else "") + m["file"]
        refs.append(LogRef(line_no, text, "frame", target, int(m["line"])))
        taken.append(m.span())
    for m in _PATH.finditer(clean):
        if not free(m.span()):
            continue
        path = m["path"]
        ext = path.rsplit(".", 1)[-1].lower()
        if ext not in _SOURCE_EXT:
            continue
        lineno = int(m["line"]) if m["line"] else None
        refs.append(LogRef(line_no, text, "path", _norm_path(path), lineno))
        taken.append(m.span())
    for m in _FQCN.finditer(clean):
        if not free(m.span()):
            continue
        cls = m["cls"].split("$", 1)[0]
        refs.append(LogRef(line_no, text, "class", cls.replace(".", "/"), None))
    return refs[:MAX_REFS_PER_LINE]


def _suffix_match(ref: str, path: str) -> bool:
    """Same file: equal, or one is a path suffix of the other with at least two parts.

    An absolute reference may end in any repository path, even a top-level file,
    unless it points into installed third-party code.
    """
    if ref == path:
        return True
    if ref.startswith("/"):
        return not _THIRD_PARTY.search(ref) and ref.endswith("/" + path)
    shorter, longer = (ref, path) if len(ref) < len(path) else (path, ref)
    return shorter.count("/") >= 1 and longer.endswith("/" + shorter)


def _stem(path: str) -> str:
    name = PurePosixPath(path).name
    for suffix in (".test", ".spec"):
        name = name.replace(suffix + ".", ".")
    return name.split(".", 1)[0]


def _subject(stem: str) -> str:
    return _TEST_AFFIX.sub("", stem).lower()


def _is_test_path(path: str) -> bool:
    stem = _stem(path)
    return _subject(stem) != stem.lower() or "/test" in "/" + path.lower()


@dataclass
class _Hit:
    score: float
    line_no: int
    text: str
    reason: str
    in_hunk: bool = False


class _Index:
    def __init__(self, files: Sequence[ChangedFile]) -> None:
        self.files = list(files)
        self.by_basename: dict[str, list[ChangedFile]] = defaultdict(list)
        self.by_subject: dict[str, list[ChangedFile]] = defaultdict(list)
        for f in self.files:
            for p in f.paths:
                self.by_basename[PurePosixPath(p).name].append(f)
            if f.status != "deleted":
                self.by_subject[_subject(_stem(f.path))].append(f)

    def resolve(self, ref: LogRef) -> list[tuple[ChangedFile, float, str]]:
        """Changed files a reference points at, with the base weight and why."""
        if ref.kind == "class":
            return self._by_class(ref)
        return self._by_path(ref) or self._by_name(ref)

    def _by_class(self, ref: LogRef) -> list[tuple[ChangedFile, float, str]]:
        out: list[tuple[ChangedFile, float, str]] = []
        for f in self.files:
            for p in f.paths:
                stem, _, ext = p.rpartition(".")
                if ext in _JVM_EXT and (stem == ref.target or stem.endswith("/" + ref.target)):
                    out.append((f, CLASS, f"names class {ref.target.replace('/', '.')}"))
                    break
        return out

    def _by_path(self, ref: LogRef) -> list[tuple[ChangedFile, float, str]]:
        out: list[tuple[ChangedFile, float, str]] = []
        shape = "stack frame" if ref.kind == "frame" else "reference"
        matches = [(f, p) for f in self.files for p in f.paths[:2] if _suffix_match(ref.target, p)]
        # src/app/calc.py and calc.py both end an absolute path: the longer match wins.
        longest = max((len(p) for _, p in matches), default=0)
        seen: set[str] = set()
        for f, matched in matches:
            if len(matched) < longest or f.path in seen:
                continue
            seen.add(f.path)
            name = PurePosixPath(matched).name
            if ref.lineno is None or f.status == "deleted":
                out.append((f, PATH, f"names {matched}"))
                continue
            hunk = f.hunk_at(ref.lineno)
            if hunk is None:
                out.append((f, PATH, f"{shape} {name}:{ref.lineno}, outside the hunks"))
            else:
                reason = f"{shape} {name}:{ref.lineno} is inside the changed hunk {hunk.label()}"
                out.append((f, IN_HUNK, reason))
        return out

    def _by_name(self, ref: LogRef) -> list[tuple[ChangedFile, float, str]]:
        out: list[tuple[ChangedFile, float, str]] = []
        if "/" not in ref.target:
            same = self.by_basename.get(ref.target, [])
            if len(same) == 1:
                out.append((same[0], BASENAME, f"names {ref.target} (file name only)"))
        if _is_test_path(ref.target):
            test = PurePosixPath(ref.target).name
            for f in self.by_subject.get(_subject(_stem(ref.target)), []):
                if not _is_test_path(f.path):
                    out.append((f, SUBJECT, f"failing test {test} covers it by name"))
        return out


def _weight(
    line_kind: LineKind, line_no: int, excerpt_ranges: Sequence[tuple[int, int]], failed: bool
) -> float:
    if line_kind is LineKind.COMMAND:
        return COMMAND_ECHO
    if any(start <= line_no <= end for start, end in excerpt_ranges):
        return IN_EXCERPT
    return IN_FAILED_SECTION if failed else ELSEWHERE


def is_build_file(path: str) -> bool:
    return bool(_BUILD_FILES.search(path))


def rank_suspects(
    changes: Changes,
    log: NormalizedLog,
    excerpt: Excerpt,
    *,
    limit: int = MAX_SUSPECTS,
) -> ChangeReport:
    """Score every changed file by the log's references to it."""
    index = _Index(changes.files)
    ranges = [(b.start, b.end) for b in excerpt.blocks]
    failed_sections = {s.index for s in log.sections if s.has_error}
    hits: dict[str, list[_Hit]] = defaultdict(list)
    if index.files:
        for line in log.lines:
            refs = references(line.no, line.text)
            if not refs:
                continue
            weight = _weight(line.kind, line.no, ranges, line.section in failed_sections)
            for ref in refs:
                for f, base, reason in index.resolve(ref):
                    hits[f.path].append(
                        _Hit(base * weight, line.no, line.text, reason, base == IN_HUNK)
                    )
    by_path = {f.path: f for f in index.files}
    scored = [_suspect(by_path[path], file_hits) for path, file_hits in hits.items()]
    # Ties (common when two files sit in one stack trace) go to the file with more log
    # lines pointing inside its changed hunks, then to the one referenced more often.
    scored.sort(key=lambda item: (-item[0].score, -item[1], -item[0].log_lines, item[0].path))
    suspects = [suspect for suspect, _ in scored if suspect.score >= MIN_SCORE]
    build = [f.path for f in index.files if is_build_file(f.path)]
    return ChangeReport(
        source=changes.source,
        files_changed=len(changes.files),
        added_lines=sum(f.added_lines for f in changes.files),
        removed_lines=sum(f.removed_lines for f in changes.files),
        suspects=suspects[:limit],
        also_referenced=[s.path for s in suspects[limit:]][:20],
        unreferenced=len(changes.files) - len(scored),
        build_files=build[:20],
    )


def _suspect(file: ChangedFile, hits: Iterable[_Hit]) -> tuple[Suspect, int]:
    """The suspect, and how many log lines point inside its changed hunks."""
    # Best hit per log line, then best lines first. Many frames of one stack trace
    # pointing at the same file should not outweigh one line inside a changed hunk.
    best_per_line: dict[int, _Hit] = {}
    for hit in hits:
        kept = best_per_line.get(hit.line_no)
        if kept is None or hit.score > kept.score:
            best_per_line[hit.line_no] = hit
    ordered = sorted(best_per_line.values(), key=lambda h: (-h.score, h.line_no))
    top = ordered[0].score
    rest = sum(h.score for h in ordered[1:])
    score = round(top + min(top, 0.25 * rest), 3)
    in_hunk = sum(1 for h in ordered if h.in_hunk)
    suspect = Suspect(
        path=file.path,
        status=file.status,
        score=score,
        added_lines=file.added_lines,
        removed_lines=file.removed_lines,
        hunks=[h.label() for h in file.hunks][:10],
        evidence=[
            SuspectEvidence(line=h.line_no, text=clip_line(h.text, 240), reason=h.reason)
            for h in ordered[:MAX_EVIDENCE]
        ],
        log_lines=len(ordered),
    )
    return suspect, in_hunk
