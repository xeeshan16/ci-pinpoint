"""Show the model the changes the log points at, and check the change it blames.

The diff is untrusted input like the log (a pull request from a fork writes
both), so it gets the same treatment: secrets redacted, lines that read like
instructions to a model withheld, look-alike fence tags defused, and every line
clipped. Only the suspects (and changed build files, which logs rarely name)
get ids the model may answer with; anything else it names is dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from ci_pinpoint.changes.diff import ChangedFile, Changes, Hunk
from ci_pinpoint.injection import defuse, instruction_like
from ci_pinpoint.models import ChangeReport, Culprit
from ci_pinpoint.redact import redact_text
from ci_pinpoint.tokens import clip_line, estimate_tokens

CHANGES_BUDGET_TOKENS = 1000
MAX_IDS = 8
SUSPECT_HUNK_LINES = 10
BUILD_HUNK_LINES = 6
OTHER_FILES_LISTED = 15
DIFF_LINE_CHARS = 140
WITHHELD = "[line withheld: it reads like an instruction to an AI model]"
_ID = re.compile(r"\bC(\d{1,2})\b", re.IGNORECASE)
_NONE = re.compile(r"^\s*(none|null|n/?a|no|unknown|-)?\s*\.?\s*$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ChangesPrompt:
    """The text to put in the prompt and the ids it offers."""

    text: str
    ids: dict[str, str] = field(default_factory=dict)  # "C1" -> path
    withheld: int = 0
    redacted: int = 0


def _safe(text: str) -> tuple[str, bool, int]:
    """One diff line made safe to show: (text, withheld?, redactions)."""
    redacted, kinds = redact_text(text)
    if instruction_like(redacted):
        return WITHHELD, True, len(kinds)
    return defuse(clip_line(redacted, DIFF_LINE_CHARS)), False, len(kinds)


def _focus_hunk(file: ChangedFile, report_lines: list[int]) -> tuple[Hunk | None, int | None]:
    """The hunk a log line pointed into (and that line), else the largest hunk."""
    for line in report_lines:
        hunk = file.hunk_at(line)
        if hunk is not None:
            return hunk, line
    if not file.hunks:
        return None, None
    return max(file.hunks, key=lambda h: len(h.added) + len(h.removed)), None


def _window(hunk: Hunk, pointed: int | None, size: int) -> tuple[list[tuple[int, str, str]], int]:
    """Up to ``size`` changed lines of a hunk in diff order, centred on ``pointed``.

    Removed lines carry old-side numbers; they are placed on the new side with the
    hunk's offset, which is close enough to pick a window.
    """
    offset = hunk.new_start - hunk.old_start
    body = [(no, "+", t) for no, t in hunk.added] + [(no, "-", t) for no, t in hunk.removed]
    body.sort(key=lambda item: (item[0] + (offset if item[1] == "-" else 0), item[1] == "+"))
    if len(body) <= size:
        return body, 0
    if pointed is None:
        return body[:size], len(body) - size
    position = {id(item): i for i, item in enumerate(body)}
    nearest = sorted(
        body,
        key=lambda item: abs(item[0] + (offset if item[1] == "-" else 0) - pointed),
    )[:size]
    return sorted(nearest, key=lambda item: position[id(item)]), len(body) - size


_POINTED = re.compile(r":(\d+) is inside the changed hunk")


def render_changes(
    report: ChangeReport, changes: Changes, budget_tokens: int = CHANGES_BUDGET_TOKENS
) -> ChangesPrompt:
    """``C1: path`` entries with the log evidence and the focused hunk, within a budget."""
    by_path = {f.path: f for f in changes.files}
    candidates: list[tuple[ChangedFile, list[str], list[int], int]] = []
    for suspect in report.suspects:
        file = by_path.get(suspect.path)
        if file is None:
            continue
        reasons = [f"L{e.line} {e.reason}" for e in suspect.evidence[:2]]
        pointed = [int(m.group(1)) for e in suspect.evidence if (m := _POINTED.search(e.reason))]
        candidates.append((file, reasons, pointed, SUSPECT_HUNK_LINES))
    listed = {f.path for f, *_ in candidates}
    for path in report.build_files:
        if path not in listed and path in by_path:
            reasons = ["build, dependency or CI file (logs rarely name these)"]
            candidates.append((by_path[path], reasons, [], BUILD_HUNK_LINES))
    out: list[str] = []
    ids: dict[str, str] = {}
    withheld = redacted = 0
    used = 0
    for file, reasons, pointed, max_lines in candidates[:MAX_IDS]:
        cid = f"C{len(ids) + 1}"
        entry = [
            f"{cid}: {defuse(file.path)} ({file.status}, +{file.added_lines} -{file.removed_lines})"
        ]
        entry += [f"  log: {defuse(clip_line(r, 200))}" for r in reasons]
        hunk, line = _focus_hunk(file, pointed)
        if hunk is not None:
            entry.append(f"  {hunk.label()} {defuse(clip_line(hunk.header, 80))}".rstrip())
            body, hidden = _window(hunk, line, max_lines)
            for no, sign, text in body:
                safe, was_withheld, kinds = _safe(text)
                withheld += was_withheld
                redacted += kinds
                where = f"{no:>5}" if sign == "+" else "     "
                entry.append(f"  {where} {sign} {safe}")
            if hidden:
                entry.append(f"        ... {hidden} more changed line(s) in this hunk")
        cost = estimate_tokens("\n".join(entry))
        if ids and used + cost > budget_tokens:
            break
        used += cost
        ids[cid] = file.path
        out += entry
    shown = set(ids.values())
    referenced = {suspect.path for suspect in report.suspects} | set(report.also_referenced)
    for label, paths in (
        ("Also referenced by the log (not shown)", [p for p in by_path if p in referenced]),
        ("Also changed, not referenced by the log", [p for p in by_path if p not in referenced]),
    ):
        rest = [p for p in paths if p not in shown]
        if rest:
            names = ", ".join(defuse(PurePosixPath(p).name) for p in rest[:OTHER_FILES_LISTED])
            more = len(rest) - OTHER_FILES_LISTED
            out.append(f"{label}: {names}" + (f" and {more} more" if more > 0 else ""))
    return ChangesPrompt(text="\n".join(out), ids=ids, withheld=withheld, redacted=redacted)


def resolve_culprit(answer: str | None, ids: dict[str, str]) -> tuple[Culprit | None, str | None]:
    """Map the model's ``culprit`` answer to a listed change.

    Returns the culprit (or None for "none"/no answer) and a warning when the model
    named something that was not offered.
    """
    if answer is None or _NONE.match(answer):
        return None, None
    found = {f"C{int(m.group(1))}" for m in _ID.finditer(answer)}
    if len(found) == 1:
        cid = next(iter(found))
        if cid in ids:
            return Culprit(id=cid, path=ids[cid]), None
    for cid, path in ids.items():  # some models answer with the path itself
        if answer.strip().strip("`'\"") in (path, PurePosixPath(path).name):
            return Culprit(id=cid, path=path), None
    if not found:
        # ...or with a sentence about it ("The changes in src/app/x.py ..."). Only a
        # full listed path counts, and only when it is the one listed path named.
        named = [path for path in ids.values() if path in answer]
        named = [p for p in named if not any(p != q and p in q for q in named)]
        if len(named) == 1:
            cid = next(c for c, path in ids.items() if path == named[0])
            return Culprit(id=cid, path=named[0]), None
    shown = clip_line(answer.strip(), 60)
    return None, f"the model blamed a change that was not listed ({shown!r}); ignored"
