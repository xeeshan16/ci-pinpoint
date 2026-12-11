"""Show the model the failing tests grouped by cause, and check which it claims.

A job with 19 failing tests gets one diagnosis. Whether that diagnosis covers all
19 or only the largest group is what a developer needs to know before fixing it.
The failing-test groups (:mod:`ci_pinpoint.failures`, no model) are listed in
the prompt with ids (G1 is the largest), each with the log line that states its
cause; the model answers which ids its root cause accounts for.

The cause lines are log text and get the log's treatment: fenced as data,
look-alike fence tags defused, long lines clipped, and a cause that reads like an
instruction to a model withheld (its group is still listed, so the counts stay
honest, but its text is not shown and its line cannot be cited). The cause lines
that are shown may be cited like excerpt lines: in 15 of 72 LogChunks logs with
failing tests the largest group's labelled cause line is not in the
2,000-token excerpt (docs/PROGRESS.md, 2026-12-06).

Ids the model invents are dropped, as with the culprit of :mod:`ci_pinpoint.changes`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from ci_pinpoint.failures import short_test_name
from ci_pinpoint.injection import defuse, instruction_like
from ci_pinpoint.models import FailureReport, GroupCoverage, LogLine
from ci_pinpoint.tokens import clip_line

# v2: JVM test names shortened to Class.method (v1 clipped the package path to
# 80 characters, which cut off the method name of every Surefire test).
GROUPS_PROMPT_VERSION = "groups-v2"
MIN_TESTS = 2  # one failing test has nothing to group
MAX_GROUPS_SHOWN = 4
CAUSE_CHARS = 200
NAMES_SHOWN = 2
WITHHELD = "[cause withheld: it reads like an instruction to an AI model]"
_ID = re.compile(r"\bG(\d{1,2})\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class GroupsPrompt:
    """The text to put in the prompt, the ids it offers and the lines it shows."""

    text: str
    ids: dict[str, int] = field(default_factory=dict)  # "G1" -> tests in the group
    lines: frozenset[int] = frozenset()  # cause lines shown verbatim (citable)
    total_tests: int = 0
    withheld: int = 0


def _short(name: str) -> str:
    """``tests/test_x.py::TestA::test_b`` -> ``TestA::test_b``,
    ``com.example.CalcTest.divides`` -> ``CalcTest.divides``; long names clipped."""
    name = short_test_name(name)
    for sep in ("::", " > ", "/"):
        if sep in name:
            parts = name.split(sep)
            name = sep.join(parts[-2:])
            break
    return name if len(name) <= 80 else name[:79] + "…"


def groups_prompt(
    report: FailureReport | None, lines: Mapping[int, LogLine]
) -> GroupsPrompt | None:
    """The groups block for the prompt, or None when there is nothing to group."""
    if report is None or report.total < MIN_TESTS or not report.groups:
        return None
    out: list[str] = []
    ids: dict[str, int] = {}
    shown: set[int] = set()
    withheld = 0
    for index, group in enumerate(report.groups[:MAX_GROUPS_SHOWN], start=1):
        gid = f"G{index}"
        ids[gid] = group.count
        noun = "test" if group.count == 1 else "tests"
        names = ", ".join(_short(n) for n in group.tests[:NAMES_SHOWN])
        more = group.count - min(len(group.tests), NAMES_SHOWN)
        if more > 0:
            names += f", +{more} more"
        out.append(f"{gid}: {group.count} failing {noun} ({defuse(names)})")
        line = lines.get(group.cause_line)
        if group.untrusted or line is None or instruction_like(line.text):
            withheld += 1
            out.append(f"  cause: {WITHHELD}")
            continue
        out.append(f"  cause: L{line.no}: {defuse(clip_line(line.text, CAUSE_CHARS))}")
        shown.add(line.no)
    hidden_causes = report.distinct_causes - len(ids)
    if hidden_causes > 0:
        hidden_tests = report.total - sum(ids.values())
        out.append(f"(+{hidden_causes} smaller group(s), {hidden_tests} test(s), not listed)")
    header = (
        f"{report.total} failing tests ({', '.join(report.frameworks)}), "
        f"{report.distinct_causes} distinct cause(s); largest group first:"
    )
    return GroupsPrompt(
        text="\n".join([header, *out]),
        ids=ids,
        lines=frozenset(shown),
        total_tests=report.total,
        withheld=withheld,
    )


def _answer_ids(answer: Iterable[str] | str | None) -> list[str]:
    """Group ids in the model's answer, in order, upper-cased, without repeats."""
    if answer is None:
        return []
    items = [answer] if isinstance(answer, str) else list(answer)
    found: list[str] = []
    for item in items:
        for match in _ID.finditer(str(item)):
            gid = f"G{int(match.group(1))}"
            if gid not in found:
                found.append(gid)
    return found


def resolve_coverage(
    answer: Iterable[str] | str | None, groups: GroupsPrompt
) -> tuple[GroupCoverage | None, list[str]]:
    """The groups the diagnosis claims, checked against the listed ids, and warnings.

    No coverage when the reply has no ``explains`` field at all (a provider that
    does not decode against the schema can leave it out): an unanswered question
    is not a claim that nothing is explained.
    """
    claimed = _answer_ids(answer)
    known = [gid for gid in claimed if gid in groups.ids]
    unknown = [gid for gid in claimed if gid not in groups.ids]
    warnings: list[str] = []
    if unknown:
        warnings.append(
            f"the model named failing-test group(s) that were not listed ({', '.join(unknown)}); "
            "they were dropped"
        )
    if groups.withheld:
        warnings.append(
            f"{groups.withheld} failing-test cause line(s) read like instructions to an AI "
            "model and were withheld from it"
        )
    if answer is None:
        return None, warnings
    known.sort(key=lambda gid: int(gid[1:]))
    coverage = GroupCoverage(
        explained=known,
        not_explained=[gid for gid in groups.ids if gid not in known],
        explained_tests=sum(groups.ids[gid] for gid in known),
        total_tests=groups.total_tests,
    )
    return coverage, warnings
