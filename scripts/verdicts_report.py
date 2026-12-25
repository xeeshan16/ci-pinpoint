"""Which log lines do the test-verdict rules change, and what does that do to recall?

Two rules in ``ci_pinpoint.heuristics`` read a test runner's verdict instead of the words
in a test's name:

* ``pass``: a line that ends in a pass verdict (``test_match[npm ERR! Error: EACCES,
  unlink] PASSED``, ``--- PASS: TestTimeout``, ``✓ throws on invalid input``) scores 0,
  see ``PASS_VERDICT``. A labelled line it changes is a failure line it hides.
* ``fail``: a failure verdict with no error word of its own (TAP's ``not ok 134
  net-connect``, Test::More's ``#   Failed test``, ``... unexpected success``) scores as a
  test failure, see ``FAIL_VERDICT``; so do Rust's ``thread '…' panicked at`` and Lua's
  ``stack traceback:`` (the ``rust_panic`` and ``lua_traceback`` signals). A labelled line
  it changes is a failure line it now finds.

This script runs one rule over labelled logs (LogChunks, CC BY 4.0, or a manifest of your
own), with no model, and reports:

* the lines whose score the rule changes, per language, and how many of them are labelled;
* the selection's line recall at one budget with and without the rule, on the logs that
  have such a line (the others cannot change).

    uv run python scripts/verdicts_report.py --data .data/logchunks --out reports/verdicts
    uv run python scripts/verdicts_report.py --rule fail --data .data/logchunks \\
        --out reports/verdicts
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ci_pinpoint import heuristics
from ci_pinpoint.evaluation.dataset import Case, Dataset, load_logchunks, load_manifest
from ci_pinpoint.evaluation.harness import score
from ci_pinpoint.evaluation.strategies import PinpointStrategy
from ci_pinpoint.models import NormalizedLog
from ci_pinpoint.normalize import normalize

EXAMPLES = 25
NEVER = re.compile(r"(?!)")
# Signals that are part of the ``fail`` rule: crash lines that named no signal before.
FAIL_SIGNALS = ("rust_panic", "lua_traceback")
CRASHES = re.compile(
    "|".join(s.pattern.pattern for s in heuristics.SIGNALS if s.name in FAIL_SIGNALS)
)


@contextmanager
def without_rule() -> Iterator[None]:
    """Score as if the pass-verdict rule did not exist, then restore it."""
    saved = heuristics.PASS_VERDICT
    heuristics.PASS_VERDICT = NEVER
    try:
        yield
    finally:
        heuristics.PASS_VERDICT = saved


@contextmanager
def without_fail_rule() -> Iterator[None]:
    """Score as if failure verdicts and Rust and Lua crash lines had no signal, then
    restore them."""
    saved, signals = heuristics.FAIL_VERDICT, heuristics.SIGNALS
    heuristics.FAIL_VERDICT = NEVER
    heuristics.SIGNALS = tuple(s for s in signals if s.name not in FAIL_SIGNALS)
    try:
        yield
    finally:
        heuristics.FAIL_VERDICT, heuristics.SIGNALS = saved, signals


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    disable: Callable[[], AbstractContextManager[None]]
    touches: Callable[[str], bool]  # cheap test: can the rule change this line's score?
    verb: str  # what the rule does to a line, for the report
    pattern: str


RULES: dict[str, Rule] = {
    "pass": Rule(
        "pass",
        without_rule,
        lambda text: heuristics.PASS_VERDICT.search(text) is not None,
        "silenced",
        heuristics.PASS_VERDICT.pattern,
    ),
    "fail": Rule(
        "fail",
        without_fail_rule,
        lambda text: (
            heuristics.FAIL_VERDICT.search(text) is not None or CRASHES.search(text) is not None
        ),
        "raised",
        heuristics.FAIL_VERDICT.pattern + "|" + CRASHES.pattern,
    ),
}


@dataclass(slots=True)
class CaseVerdicts:
    id: str
    language: str
    # Lines whose score the rule changes: (line, text, labelled, score without the rule).
    changed: list[tuple[int, str, bool, float]] = field(default_factory=list)
    recall: float | None = None
    recall_without: float | None = None
    # Labelled lines shown only without the rule, and only with it: (line, text).
    hidden: list[tuple[int, str]] = field(default_factory=list)
    revealed: list[tuple[int, str]] = field(default_factory=list)


def _recall(case: Case, log: NormalizedLog, budget: int) -> tuple[float, frozenset[int]]:
    """Line recall, and the labelled lines the selection shows."""
    selection = PinpointStrategy().select(log, [budget])[budget]
    return score(case, log, selection).recall, selection.lines & case.label_lines


def measure(case: Case, budget: int, text: str | None = None, rule: str = "pass") -> CaseVerdicts:
    """The lines whose score ``rule`` changes in one log, and recall with and without it."""
    spec = RULES[rule]
    disable = spec.disable
    log = normalize(case.text() if text is None else text)
    labels = case.label_lines
    result = CaseVerdicts(id=case.id, language=case.language or "unknown")
    for line in log.lines:
        if not spec.touches(line.text):
            continue
        after = heuristics.score_text(line.text)[0]
        with disable():
            before = heuristics.score_text(line.text)[0]
        if before != after:
            result.changed.append((line.no, line.text, line.no in labels, before))
    if result.changed:
        result.recall, shown = _recall(case, log, budget)
        with disable():
            result.recall_without, shown_without = _recall(case, log, budget)
        text_of = {line.no: line.text for line in log.lines}
        result.hidden = [(no, text_of[no]) for no in sorted(shown_without - shown)]
        result.revealed = [(no, text_of[no]) for no in sorted(shown - shown_without)]
    return result


def _clip(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render(rows: list[CaseVerdicts], dataset: Dataset, budget: int, rule: str = "pass") -> str:
    spec = RULES[rule]
    verb = spec.verb
    by_lang: dict[str, Counter[str]] = {}
    for row in rows:
        c = by_lang.setdefault(row.language, Counter())
        c["logs"] += 1
        c["changed"] += len(row.changed)
        c["labelled"] += sum(1 for s in row.changed if s[2])
        c["logs_changed"] += bool(row.changed)
    if rule == "pass":
        title = f"### Pass-verdict lines on {dataset.name} ({len(rows)} logs, no model)"
        what = (
            "Silenced lines end in a test runner's pass verdict and would score above 0 "
            "without the rule. A labelled one is a failure line the rule hides."
        )
    else:
        title = f"### Failure-verdict lines on {dataset.name} ({len(rows)} logs, no model)"
        what = (
            "Raised lines are a test runner's failure verdict, a Rust panic or a Lua "
            "traceback that score higher with the rule. A labelled one is a failure line "
            "the rule now finds."
        )
    out = [
        title,
        "",
        what,
        "",
        f"| language | logs | logs with one | lines {verb} | labelled |",
        "|---|---|---|---|---|",
    ]
    for lang in sorted(by_lang, key=lambda k: (-by_lang[k]["changed"], k)):
        c = by_lang[lang]
        out.append(
            f"| {lang} | {c['logs']} | {c['logs_changed']} | {c['changed']} | {c['labelled']} |"
        )
    changed = [row for row in rows if row.changed]
    if changed:
        before = sum(r.recall_without or 0.0 for r in changed) / len(changed)
        after = sum(r.recall or 0.0 for r in changed) / len(changed)
        diffs = [row for row in changed if row.recall != row.recall_without]
        gained = sum(1 for r in diffs if (r.recall or 0.0) > (r.recall_without or 0.0))
        out += [
            "",
            f"Line recall at {budget} tokens on the {len(changed)} logs with a {verb} line: "
            f"{before:.1%} without the rule, {after:.1%} with it; {len(diffs)} logs changed "
            f"({gained} gained, {len(diffs) - gained} lost).",
        ]
        if diffs:
            out += ["", "| log | without the rule | with it |", "|---|---|---|"]
            out += [f"| `{r.id}` | {r.recall_without:.2f} | {r.recall:.2f} |" for r in diffs]
        lost = [r for r in diffs if (r.recall or 0.0) < (r.recall_without or 0.0)]
        if lost:
            out += [
                "",
                "In the logs that lost, the rule's lines and the labelled lines no longer shown:",
            ]
            for r in lost:
                out += ["", f"- `{r.id}`"]
                out += [f"  - {verb} L{no}: `{_clip(text)}`" for no, text, _, _ in r.changed[:5]]
                out += [f"  - hidden L{no}: `{_clip(text)}`" for no, text in r.hidden[:5]]
        lines = [(row, s) for row in changed for s in row.changed]
        lines.sort(key=lambda item: (not item[1][2], -item[1][3]))  # labelled first
        out += [
            "",
            f"{verb.capitalize()} lines (labelled first, then by score; first {EXAMPLES}):",
            "",
        ]
        for row, (no, text, is_label, before_score) in lines[:EXAMPLES]:
            tag = ", labelled" if is_label else ""
            out.append(f"- `{row.id}` L{no} (was {before_score:.2f}{tag}): `{_clip(text)}`")
    out += ["", f"Dataset: {dataset.citation} License: {dataset.license}."]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", type=Path, required=True, help="LogChunks directory")
    parser.add_argument("--manifest", action="store_true", help="--data is a manifest.json")
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument("--budget", type=int, default=2000)
    parser.add_argument("--rule", choices=sorted(RULES), default="pass")
    parser.add_argument("--out", type=Path, default=Path("reports/verdicts"))
    args = parser.parse_args(argv)

    load = load_manifest if args.manifest else load_logchunks
    dataset = load(args.data, args.split)
    rows = [measure(case, args.budget, rule=args.rule) for case in dataset.cases]
    md = render(rows, dataset, args.budget, args.rule)
    stem = "verdicts" if args.rule == "pass" else f"{args.rule}-verdicts"
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{stem}.md").write_text(md, encoding="utf-8")
    payload = {
        "rule": args.rule,
        "pattern": RULES[args.rule].pattern,
        "budget": args.budget,
        "cases": [
            {
                "id": r.id,
                "language": r.language,
                "changed": r.changed,
                "recall": r.recall,
                "recall_without": r.recall_without,
                "hidden": r.hidden,
                "revealed": r.revealed,
            }
            for r in rows
            if r.changed
        ],
    }
    (args.out / f"{stem}.json").write_text(json.dumps(payload, indent=1), encoding="utf-8")
    sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
