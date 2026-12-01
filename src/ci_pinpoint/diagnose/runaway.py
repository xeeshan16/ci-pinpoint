"""Runaway replies: a model repeating itself until it hits the output limit.

Small local models sometimes fall into a loop. Real runs with ``qwen2.5:3b``
showed two shapes (docs/PROGRESS.md, maintenance 2026-11-30 and 2026-12-01):
one sentence of ``suggested_fix`` written again and again, and a citation's
text degenerating into ``resources.resources.resources...``. Either one uses
up the output budget, so the JSON object never closes.

:func:`find_loop` recognises an exact loop at the end of a text: a stretch
that repeats with a fixed period up to the last character, at least
:data:`MIN_REPEATS` times. It is used to collapse a looping field to its first
occurrence (nothing is added, only the repeats are dropped).
:func:`find_runaway` also recognises approximate loops in a reply that was cut
off, so the model can be told precisely what went wrong when it is asked for a
repair, without its loop being echoed back to it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MIN_REPEATS = 3
# A loop has to cover at least this many characters, so separators such as
# "=====" or "...." at the end of a text are not mistaken for one.
MIN_SPAN = 48
MAX_UNIT = 400

_KEY = re.compile(r'"([A-Za-z_]+)"\s*:')
_CITATION_KEYS = {"line", "text"}


_BOUNDARY = ".!?;\n"


@dataclass(frozen=True)
class Loop:
    """A stretch of text that repeats with period ``len(unit)`` to the end.

    ``first_end`` is where the first occurrence ends: one period after
    ``start``, moved forward (by less than a period) to the end of a sentence
    when there is one, because the repeating stretch can begin a few
    characters before the sentence that repeats.
    """

    unit: str
    start: int
    repeats: float
    first_end: int


def find_loop(text: str) -> Loop | None:
    """The shortest-period loop that runs to the end of ``text``, if any.

    For each period ``p`` the check walks back from the end while
    ``text[j] == text[j + p]``; a mismatch ends it at once, so periods that do
    not loop cost a character or two each. The text may stop in the middle of a
    repetition (a reply cut off at the limit usually does).
    """
    n = len(text)
    for period in range(1, min(MAX_UNIT, n // MIN_REPEATS) + 1):
        j = n - period - 1
        while j >= 0 and text[j] == text[j + period]:
            j -= 1
        start = j + 1
        span = n - start
        if span < MIN_SPAN or span < MIN_REPEATS * period:
            continue
        unit = text[start : start + period]
        if not unit.strip():
            continue  # trailing whitespace is not a loop worth reporting
        end = start + period
        for shift in range(period):
            kept = text[start : end + shift].rstrip()
            if kept and kept[-1] in _BOUNDARY:
                end += shift
                break
        return Loop(unit=unit, start=start, repeats=round(span / period, 1), first_end=end)
    return None


def collapse_repeats(text: str) -> str:
    """``text`` with a loop at its end cut back to its first occurrence."""
    loop = find_loop(text)
    if loop is None:
        return text
    return text[: loop.first_end].rstrip()


# A cut-off reply counts as runaway when one run of three words occurs this
# many times in its last TAIL_CHARS characters. Real loops are rarely exact:
# "trust-manager.resources.resources = false\n\tenable.ssl.trust-manager.
# resources..." varies the count between repeats. On the 13 cut-off reply
# tails logged by the real-model runs of 2026-11-30, :func:`find_loop` found
# no loop; this finds the 4 that loop (a citation's text, twice, and a
# suggested fix, twice). The other 9 were long lists of citations, which the
# item limit in the schema addresses.
RUNAWAY_COUNT = 4
TAIL_CHARS = 1500
_WORD = re.compile(r"\w+")


def find_runaway(text: str) -> Loop | None:
    """The repetition a cut-off reply ran into, exact or approximate.

    An exact loop (:func:`find_loop`) is preferred, because its unit is the
    whole repeated sentence. Otherwise the most frequent run of three words in
    the tail counts when it occurs at least :data:`RUNAWAY_COUNT` times; the
    loop then starts at its first occurrence in the reply, and ``first_end`` is
    where its second occurrence starts, so cutting there keeps it once. Only
    meant for replies that already stopped at the output limit: ordinary text
    can repeat a phrase four times.
    """
    loop = find_loop(text)
    if loop is not None:
        return loop
    offset = max(0, len(text) - TAIL_CHARS)
    tail = text[offset:]
    keys = {m.start(1) for m in _KEY.finditer(tail)}  # JSON keys are structure, not content
    words = [m.group(0) for m in _WORD.finditer(tail) if m.start() not in keys]
    counts: dict[tuple[str, ...], int] = {}
    for i in range(len(words) - 2):
        key = tuple(words[i : i + 3])
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return None
    best, count = max(counts.items(), key=lambda item: item[1])
    if count < RUNAWAY_COUNT:
        return None
    # Overlapping matches, so "a a a a" yields every start, not every third.
    pattern = re.compile("(?=" + r"\W+".join(re.escape(w) for w in best) + ")")
    found = [m.start() for m in pattern.finditer(text)]
    start = found[0] if found else offset
    second = found[1] if len(found) > 1 else len(text)
    return Loop(unit=" ".join(best), start=start, repeats=float(count), first_end=second)


def looping_field(text: str, loop: Loop) -> str:
    """The JSON key whose value was being written when the loop started."""
    keys = _KEY.findall(text[: loop.start])
    if not keys:
        return "the reply"
    key = keys[-1]
    return "citations" if key in _CITATION_KEYS else key


def describe(text: str, loop: Loop, *, preview: int = 80) -> str:
    """One line for the repair request and the log."""
    unit = " ".join(loop.unit.split())
    if len(unit) > preview:
        unit = unit[: preview - 3] + "..."
    return (
        f'"{looping_field(text, loop)}" repeated "{unit}" {int(loop.repeats)} or more times '
        "until the reply was cut off"
    )
