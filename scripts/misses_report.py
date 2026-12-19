"""Why does a diagnosis not cite the failure it was shown?

Reads a finished ``eval --diagnose`` report (``eval.json``), rebuilds what each log's
model was shown, and sorts the logs where a labelled line was shown and none was cited.
No model is called. For every such log it prints the labelled lines, the cited lines
and the model's summary, so a person can check the sorting.

The kinds, first match wins:

* ``no usable diagnosis``: the reply never parsed, or no citation could be verified;
* ``same text``: a cited line repeats a labelled line's text (numbers aside) elsewhere
  in the log, so the answer is arguably right and the label names another copy;
* ``next to it``: a cited line is within three lines of a labelled one;
* ``same block``: a cited line is in an excerpt block that also shows a labelled line;
* ``symptom``: every cited line is a generic exit line, a stack frame or tool advice;
* ``another error``: a cited line scores as a failure signal, elsewhere in the excerpt;
* ``not a failure line``: no cited line carries a failure signal.

It also scores a citation without a model: the ``k`` shown lines with the highest line
scores. If that finds labelled lines the model leaves out, the excerpt knows more than
it tells the model.

Last, it lists text shown for many repositories. A line that half of all projects print
is about the CI machine, not about the failure, and every token it takes is taken from
something else; a small model may even cite it.

    uv run python scripts/misses_report.py --report reports/eval/eval.json \\
        --data .data/logchunks --out reports/misses
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ci_pinpoint.evaluation.dataset import Case, DatasetError, load_logchunks, load_manifest
from ci_pinpoint.evaluation.diagnosis import Ask, build_asks
from ci_pinpoint.heuristics import (
    BOILERPLATE,
    FILL_SIGNAL,
    GENERIC_EXIT,
    SEED_THRESHOLD,
    STACK_FRAME,
    LogContext,
    analyse,
)
from ci_pinpoint.normalize import normalize
from ci_pinpoint.redact import redact_log
from ci_pinpoint.tokens import estimate_line_tokens

NEAR = 3
TOP_K = (1, 3, 5)
KINDS = (
    "no usable diagnosis",
    "same text",
    "next to it",
    "same block",
    "symptom",
    "another error",
    "not a failure line",
)


def _same(text: str) -> str:
    """Text that is equal for two copies of a message: numbers and spacing ignored."""
    return re.sub(r"\d+", "0", " ".join(text.split()))


@dataclass(frozen=True, slots=True)
class Miss:
    id: str
    kind: str
    labelled: list[tuple[int, str]]  # labelled lines that were shown
    cited: list[tuple[int, str]]
    summary: str | None
    top_lines: list[tuple[int, str]]  # the shown lines with the highest scores, best first


@dataclass(slots=True)
class ShownText:
    line: int
    text: str
    section: str
    score: float
    tokens: int = 0
    labelled: bool = False
    cited: bool = False


@dataclass(frozen=True, slots=True)
class Row:
    """One diagnosed log: what was cited, and what the line scores would have cited."""

    id: str
    shown: bool
    cited_label: bool
    top_hit: dict[int, bool]
    miss: Miss | None
    repo: str = ""
    # The shown lines by their text without numbers.
    texts: dict[str, ShownText] = field(default_factory=dict)


def strongest(ctx: LogContext, shown: set[int], k: int) -> list[int]:
    """The ``k`` shown lines with the highest scores; of equals, the earliest."""
    scored = [ctx.scored[no] for no in shown if no in ctx.scored and ctx.scored[no].score > 0]
    scored.sort(key=lambda s: (-s.score, s.line.no))
    return [s.line.no for s in scored[:k]]


def _symptom(text: str) -> bool:
    return bool(GENERIC_EXIT.match(text) or STACK_FRAME.match(text) or BOILERPLATE.search(text))


def classify(ctx: LogContext, ask: Ask, labels: frozenset[int], cited: Sequence[int]) -> str:
    """The kind of a miss whose reply did have verified citations."""
    text = {no: ctx.scored[no].line.text for no in {*labels, *cited} if no in ctx.scored}
    shown_labels = labels & ask.shown()
    copies = {_same(text[no]) for no in labels if no in text} - {""}
    shared = any(
        numbers & shown_labels and numbers & set(cited)
        for block in ask.excerpt.blocks
        # Leftover budget is filled with one block that can span the whole step.
        if FILL_SIGNAL not in block.signals
        for numbers in ({line.no for line in block.lines},)
    )
    checks = {
        "same text": any(_same(text[no]) in copies for no in cited),
        "next to it": any(abs(no - label) <= NEAR for no in cited for label in shown_labels),
        "same block": shared,
        "symptom": all(_symptom(text[no]) for no in cited),
        "another error": any(ctx.scored[no].score >= SEED_THRESHOLD for no in cited),
    }
    return next((kind for kind, holds in checks.items() if holds), "not a failure line")


def shown_texts(
    ctx: LogContext, shown: set[int], labels: frozenset[int], cited: Sequence[int]
) -> dict[str, ShownText]:
    titles = {section.index: section.title for section in ctx.log.sections}
    out: dict[str, ShownText] = {}
    for no in sorted(shown):
        line = ctx.scored[no].line
        entry = out.setdefault(
            _same(line.text),
            ShownText(no, line.text, titles[line.section], ctx.scored[no].score),
        )
        entry.tokens += estimate_line_tokens(line.text)
        entry.labelled |= no in labels
        entry.cited |= no in cited
    return out


def measure(case: Case, answer: dict[str, Any], arm: str, budget: int) -> Row:
    log, _ = redact_log(normalize(case.text()))
    ctx = analyse(log)
    ask = build_asks(log, (arm,), budget)[arm]
    lines = log.by_number()
    labels = case.label_lines
    shown = ask.shown()
    cited = [int(no) for no in answer["cited"]]
    hit = bool(labels & set(cited))
    top = strongest(ctx, shown, max(TOP_K))
    miss = None
    if labels & shown and not hit:
        miss = Miss(
            id=case.id,
            kind=classify(ctx, ask, labels, cited) if cited else "no usable diagnosis",
            labelled=[(no, lines[no].text) for no in sorted(labels & shown)],
            cited=[(no, lines[no].text) for no in cited],
            summary=answer["summary"] or answer["error"],
            top_lines=[(no, lines[no].text) for no in top],
        )
    return Row(
        id=case.id,
        shown=bool(labels & shown),
        cited_label=hit,
        top_hit={k: bool(labels & set(top[:k])) for k in TOP_K},
        miss=miss,
        repo=case.repo,
        texts=shown_texts(ctx, shown, labels, cited),
    )


def _clip(text: str, limit: int = 150) -> str:
    text = " ".join(text.split()).replace("`", "'")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def common_texts(rows: Sequence[Row], min_repos: int) -> dict[str, list[ShownText]]:
    """Text shown for at least ``min_repos`` repositories, the most tokens first."""
    found: dict[str, list[ShownText]] = defaultdict(list)
    repos: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        for key, entry in row.texts.items():
            found[key].append(entry)
            repos[key].add(row.repo)
    common = {key: found[key] for key in found if key and len(repos[key]) >= min_repos}
    return dict(sorted(common.items(), key=lambda kv: -sum(e.tokens for e in kv[1])))


def render_common(rows: Sequence[Row], min_repos: int, limit: int) -> str:
    common = common_texts(rows, min_repos)
    total = sum(e.tokens for row in rows for e in row.texts.values())
    spent = sum(e.tokens for entries in common.values() for e in entries)
    cited = sum(any(k in common and e.cited for k, e in row.texts.items()) for row in rows)
    labelled = sum(any(e.labelled for e in entries) for entries in common.values())
    out = [
        f"### Text shown for {min_repos} or more of {len({r.repo for r in rows})} repositories",
        "",
        f"{len(common)} lines, {100 * spent / max(1, total):.1f}% of all excerpt tokens; "
        f"{labelled} of them are ever labelled; the model cited one in {cited} of "
        f"{len(rows)} logs.",
        "",
        "| logs | labelled in | cited in | score | section | line |",
        "|---|---|---|---|---|---|",
    ]
    for entries in list(common.values())[:limit]:
        first = entries[0]
        out.append(
            f"| {len(entries)} | {sum(e.labelled for e in entries)} "
            f"| {sum(e.cited for e in entries)} | {first.score:g} | {_clip(first.section, 40)} "
            f"| L{first.line}: `{_clip(first.text, 100).replace('|', '/')}` |"
        )
    return "\n".join(out) + "\n"


def render(rows: Sequence[Row], arm: str, *, details: int, lines_each: int = 4) -> str:
    n = len(rows)
    misses = [r.miss for r in rows if r.miss is not None]
    cited = sum(r.cited_label for r in rows)
    out = [
        f"### Shown but not cited ({arm}, {n} diagnosed logs, no model call)",
        "",
        f"A labelled line was shown in {sum(r.shown for r in rows)} logs and cited in {cited}; "
        f"{len(misses)} logs showed one and cited none.",
        "",
        "| what was cited instead | logs |",
        "|---|---|",
    ]
    kinds = Counter(m.kind for m in misses)
    out += [f"| {kind} | {kinds[kind]} |" for kind in KINDS if kinds[kind]]
    out += ["", "| cites a labelled line | logs | logs the model missed |", "|---|---|---|"]
    out.append(f"| the model | {cited}/{n} | |")
    for k in TOP_K:
        hits = sum(r.top_hit[k] for r in rows)
        gained = sum(r.top_hit[k] and not r.cited_label for r in rows)
        out.append(f"| the {k} highest-scored shown line(s) | {hits}/{n} | {gained} |")
    for miss in misses[:details]:
        out += ["", f"#### {miss.id}: {miss.kind}", ""]
        out.append(f"summary: {_clip(miss.summary or '', 300)}")
        parts = (
            ("labelled", miss.labelled),
            ("cited", miss.cited),
            ("highest-scored", miss.top_lines),
        )
        for title, found in parts:
            out += [f"- {title} L{no}: `{_clip(text)}`" for no, text in found[:lines_each]]
            if len(found) > lines_each:
                out.append(f"- {title}: {len(found) - lines_each} more")
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--report", type=Path, required=True, help="eval.json of eval --diagnose")
    parser.add_argument("--dataset", choices=("logchunks", "manifest"), default="logchunks")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--arm", default="pinpoint+groups", help="the arm to read")
    parser.add_argument("--details", type=int, default=100, help="misses to print in full")
    parser.add_argument("--min-repos", type=int, default=5, help="for the common-text table")
    parser.add_argument("--common", type=int, default=60, help="common lines to print")
    parser.add_argument("--out", type=Path, default=Path("reports/misses"))
    args = parser.parse_args(argv)
    try:
        report = json.loads(args.report.read_text("utf-8"))
        load = load_logchunks if args.dataset == "logchunks" else load_manifest
        cases = {case.id: case for case in load(args.data).cases}
    except (OSError, ValueError, DatasetError) as exc:
        print(f"misses_report: {exc}", file=sys.stderr)
        return 2
    budget = report["settings"]["main_budget"]
    answers = {
        row["id"]: row["diagnosis"][args.arm]
        for row in report["cases"]
        if args.arm in (row.get("diagnosis") or {}) and row["id"] in cases
    }
    if not answers:
        print(f"misses_report: no {args.arm} diagnoses in {args.report}", file=sys.stderr)
        return 2
    rows = [measure(cases[cid], answer, args.arm, budget) for cid, answer in answers.items()]
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "misses.json").write_text(
        json.dumps([asdict(row) for row in rows], indent=1), encoding="utf-8"
    )
    print(render(rows, args.arm, details=args.details))
    print(render_common(rows, args.min_repos, args.common), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
