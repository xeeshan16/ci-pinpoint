"""Compare a failed log with passing runs of the same job.

A failed job's log is full of lines that look like errors and are not the
failure: deprecation warnings from actions, a cache that could not be saved, a
``permission denied`` during clean-up, retried downloads. They are printed on
every run, passing or not. Given the logs of a few passing runs of the same
job, a line whose masked text (numbers, hashes, timestamps and durations
replaced by ``<*>``, see :func:`ci_pinpoint.templates.tokenize`) also appears in
one of them is *set aside*: it is scored as context, not evidence, so it seeds
no excerpt block and the budget goes to lines that only the failed run printed.

What is left decides the verdict. When every error line of the failed log also
appears in a passing run, and so does every line at the end of the failed step
(where a cause that uses no error word, such as "the response contains terminal
escape sequences", usually is), nothing in the log is new: either the job is
flaky (more so when it passed on the same commit), or the cause is something the
log does not print. The brief says so rather than presenting old noise as the
cause.

No model is involved and nothing is learned across runs: the comparison is an
exact match of masked lines, so a passing run of a different job, or a log from
months ago, sets aside little.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ci_pinpoint.models import (
    HistoryReport,
    LineKind,
    LogLine,
    NormalizedLog,
    PassingRunOut,
    ScoredLine,
)
from ci_pinpoint.templates import tokenize

# Part of the cache key when passing runs are compared. Raised when matching changes.
HISTORY_VERSION = 1
# A set-aside line keeps a tenth of its score: it can still be context inside a
# block that something new seeded, but it seeds nothing itself.
SEEN_FACTOR = 0.1
MAX_LISTED = 20
# Lines shorter than this (after masking) say too little to match on: "Error",
# "}" or "<*>" appear in every log, failed or not.
MIN_KEY_CHARS = 8
SKIPPED_KINDS = frozenset({LineKind.GROUP, LineKind.ENDGROUP})


def line_key(text: str) -> str | None:
    """The masked form two lines must share to count as the same line."""
    key = " ".join(tokenize(text))
    return key if len(key) >= MIN_KEY_CHARS else None


@dataclass(frozen=True, slots=True)
class PassingRun:
    """A passing run of the job that failed, by where its log came from."""

    source: str
    same_commit: bool = False


@dataclass(frozen=True, slots=True)
class Baseline:
    """The masked lines of some passing runs, each with how many runs printed it."""

    runs: tuple[PassingRun, ...]
    counts: Counter[str]

    def seen_in(self, text: str) -> int:
        key = line_key(text)
        return self.counts.get(key, 0) if key else 0

    def __contains__(self, text: object) -> bool:
        return isinstance(text, str) and self.seen_in(text) > 0

    @property
    def digest(self) -> str:
        """Identifies the baseline in the cache key: same lines, same answer."""
        h = hashlib.sha256(f"history:{HISTORY_VERSION}\n".encode())
        for key in sorted(self.counts):
            h.update(key.encode("utf-8", errors="replace"))
            h.update(b"\n")
        return h.hexdigest()

    @property
    def passed_on_same_commit(self) -> bool:
        return any(run.same_commit for run in self.runs)


def build_baseline(logs: Iterable[tuple[PassingRun, NormalizedLog]]) -> Baseline:
    """Count, for every masked line, the passing runs that printed it."""
    runs: list[PassingRun] = []
    counts: Counter[str] = Counter()
    for run, log in logs:
        runs.append(run)
        keys = {
            key
            for line in log.lines
            if line.kind not in SKIPPED_KINDS and (key := line_key(line.text)) is not None
        }
        counts.update(keys)
    return Baseline(runs=tuple(runs), counts=counts)


def is_error_line(scored: ScoredLine, seed_threshold: float) -> bool:
    """A line that counts as evidence: it seeds a block, and it is not the exit status.

    "Process completed with exit code 1" is in every failed log and in no passing
    one, so it would make every failure look new.
    """
    if "exit_annotation" in scored.signals:
        return False
    return scored.score >= seed_threshold or "set_aside" in scored.signals


def history_report(
    scored: Sequence[ScoredLine],
    baseline: Baseline,
    excerpt_lines: Iterable[int],
    *,
    seed_threshold: float,
    tail: Iterable[LogLine] = (),
) -> HistoryReport:
    """What the passing runs changed: the lines set aside, the ones that are new.

    ``tail`` is the end of each failed step (see
    :func:`ci_pinpoint.heuristics.failed_step_tails`); its lines count as new when no
    passing run printed them, whatever their score.
    """
    set_aside: list[int] = []
    new: list[int] = []
    for s in scored:
        if not is_error_line(s, seed_threshold):
            continue
        (set_aside if "set_aside" in s.signals else new).append(s.line.no)
    exits = {s.line.no for s in scored if "exit_annotation" in s.signals}
    tail_new: list[int] = []
    tail_seen = 0
    for line in tail:
        if line.no in exits or line_key(line.text) is None:
            continue
        if line.text in baseline:
            tail_seen += 1
        else:
            tail_new.append(line.no)
    marked = {s.line.no for s in scored if "seen_in_passing" in s.signals}
    excerpt_seen = sorted(marked.intersection(excerpt_lines))
    return HistoryReport(
        passing_runs=[
            PassingRunOut(source=run.source, same_commit=run.same_commit) for run in baseline.runs
        ],
        set_aside=len(set_aside),
        set_aside_lines=set_aside[:MAX_LISTED],
        new_errors=len(new),
        new_error_lines=new[:MAX_LISTED],
        new_tail_lines=sorted(set(tail_new) - set(new))[:MAX_LISTED],
        tail_seen=tail_seen,
        excerpt_seen=excerpt_seen,
        passed_on_same_commit=baseline.passed_on_same_commit,
    )
