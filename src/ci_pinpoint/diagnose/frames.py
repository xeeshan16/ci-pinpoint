"""The exception a cited stack frame belongs to. Deterministic, no model.

A small model sometimes cites only ``at ...`` frames: verified, but they say
where an exception was thrown, not what it said. When that happens the brief
adds the exception line each cited frame's trace belongs to, marked as added by
the tool so it is never mistaken for model evidence.

Two layouts are recognised:

* frames *below* their exception: JVM (``at pkg.Class.method(File.java:1)``,
  ``... 12 more``), Node/JavaScript (``at fn (file.js:1:2)``) and .NET
  (``at Ns.Type.Method() in File.cs:line 1``). The walk goes up over the frames
  to the line above them.
* frames *above* their exception: Python tracebacks (``File "x.py", line 1, in f``
  plus indented source lines), so the walk goes down.

Anything else (Go goroutine dumps, frames with no header nearby) gets nothing:
a missing addition is better than a wrong one.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Set

from ci_pinpoint.injection import instruction_like
from ci_pinpoint.models import FrameException, LogLine, VerifiedCitation

_FRAME_BELOW = re.compile(r"^\s*(?:at\s+\S|\.\.\.\s+\d+\s+more\s*$)")
_FRAME_ABOVE = re.compile(r'^\s*File "[^"]+", line \d+')
# pytest prefixes the exception with "E   "; .NET writes "Type : message".
_HEADER = re.compile(
    r"^\s*(?:E\s+)?(?:Caused by:\s*\S|Suppressed:\s*\S|"
    r"(?:Unhandled exception\.\s*)?(?:[\w$]+[./])*[A-Z][\w$]*"
    r"(?:Error|Exception|Exit|Interrupt|Failure|Failed|Panic)\b\s*(?::|$))"
)
MAX_WALK = 400  # deep JVM traces run to a few hundred frames
MAX_MESSAGE_LINES = 3  # a multi-line exception message, between header and frames
MAX_ADDED = 3


def _owner_above(no: int, lines: Mapping[int, LogLine]) -> LogLine | None:
    cur = no - 1
    while cur >= 1 and no - cur <= MAX_WALK:
        line = lines.get(cur)
        if line is None or not _FRAME_BELOW.match(line.text):
            break
        cur -= 1
    for step in range(MAX_MESSAGE_LINES + 1):
        line = lines.get(cur - step)
        if line is None or _FRAME_BELOW.match(line.text):
            return None
        if _HEADER.match(line.text):
            return line
    return None


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip(" \t"))


def _owner_below(no: int, lines: Mapping[int, LogLine]) -> LogLine | None:
    frame = lines[no]
    base = _indent(frame.text)
    cur = no + 1
    while cur - no <= MAX_WALK:
        line = lines.get(cur)
        if line is None:
            return None
        text = line.text
        # Source lines and ^ markers sit deeper than their frame; the next frame
        # has the same indent.
        if _FRAME_ABOVE.match(text) or (text.strip() and _indent(text) > base):
            cur += 1
            continue
        if not text.strip() or text.strip().startswith("^"):
            cur += 1
            continue
        return line if _HEADER.match(text) else None
    return None


def owning_exception(no: int, lines: Mapping[int, LogLine]) -> LogLine | None:
    """The exception line the stack frame on line ``no`` belongs to, if one is clear."""
    line = lines.get(no)
    if line is None:
        return None
    if _FRAME_ABOVE.match(line.text):
        return _owner_below(no, lines)
    if _FRAME_BELOW.match(line.text):
        return _owner_above(no, lines)
    return None


def frame_exceptions(
    citations: Iterable[VerifiedCitation],
    lines: Mapping[int, LogLine],
    untrusted: Set[int] = frozenset(),
) -> list[FrameException]:
    """For cited frames whose exception line the model did not cite: that line.

    Lines that read like instructions to a model are never added, whether or not
    they were in the excerpt; neither is a line the model already cited.
    """
    cited = list(citations)
    cited_lines = {c.line for c in cited}
    found: dict[int, list[int]] = {}
    texts: dict[int, str] = {}
    for c in cited:
        owner = owning_exception(c.line, lines)
        if owner is None or owner.no in cited_lines:
            continue
        if owner.no in untrusted or instruction_like(owner.text):
            continue
        if owner.no not in found and len(found) >= MAX_ADDED:
            continue
        found.setdefault(owner.no, []).append(c.line)
        texts[owner.no] = owner.text
    return [FrameException(line=no, text=texts[no], frames=frames) for no, frames in found.items()]
