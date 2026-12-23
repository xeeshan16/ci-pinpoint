"""Which log lines does the pass-verdict rule silence, and what does that do to recall?

A line that ends in a test runner's pass verdict (``test_match[npm ERR! Error: EACCES,
unlink] PASSED``, ``--- PASS: TestTimeout``, ``✓ throws on invalid input``) scores 0, see
``heuristics.PASS_VERDICT``. This script runs over labelled logs (LogChunks, CC BY 4.0, or
a manifest of your own), with no model, and reports:

* the lines the rule silences (they match it and would score above 0 without it), per
  language, and how many of them are *labelled* failure lines (each one would be a loss);
* the selection's line recall at one budget with and without the rule, on the logs that
  have such a line (the others cannot change).

    uv run python scripts/verdicts_report.py --data .data/logchunks --out reports/verdicts
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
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


@contextmanager
def without_rule() -> Iterator[None]:
    """Score as if the pass-verdict rule did not exist, then restore it."""
    saved = heuristics.PASS_VERDICT
    heuristics.PASS_VERDICT = NEVER
    try:
        yield
    finally:
        heuristics.PASS_VERDICT = saved


@dataclass(slots=True)
class CaseVerdicts:
    id: str
    language: str
    # Lines the rule silences: (line, text, labelled, score without the rule).
    silenced: list[tuple[int, str, bool, float]] = field(default_factory=list)
    recall: float | None = None
    recall_without: float | None = None


def _recall(case: Case, log: NormalizedLog, budget: int) -> float:
    selection = PinpointStrategy().select(log, [budget])[budget]
    return score(case, log, selection).recall


def measure(case: Case, budget: int, text: str | None = None) -> CaseVerdicts:
    """The lines the rule silences in one log, and its recall with and without the rule."""
    log = normalize(case.text() if text is None else text)
    labels = case.label_lines
    result = CaseVerdicts(id=case.id, language=case.language or "unknown")
    for line in log.lines:
        if not heuristics.PASS_VERDICT.search(line.text):
            continue
        with without_rule():
            before = heuristics.score_text(line.text)[0]
        if before > 0:
            result.silenced.append((line.no, line.text, line.no in labels, before))
    if result.silenced:
        result.recall = _recall(case, log, budget)
        with without_rule():
            result.recall_without = _recall(case, log, budget)
    return result


def _clip(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render(rows: list[CaseVerdicts], dataset: Dataset, budget: int) -> str:
    by_lang: dict[str, Counter[str]] = {}
    for row in rows:
        c = by_lang.setdefault(row.language, Counter())
        c["logs"] += 1
        c["silenced"] += len(row.silenced)
        c["labelled"] += sum(1 for s in row.silenced if s[2])
        c["logs_silenced"] += bool(row.silenced)
    out = [
        f"### Pass-verdict lines on {dataset.name} ({len(rows)} logs, no model)",
        "",
        "Silenced lines end in a test runner's pass verdict and would score above 0 "
        "without the rule. A labelled one is a failure line the rule hides.",
        "",
        "| language | logs | logs with one | lines silenced | labelled |",
        "|---|---|---|---|---|",
    ]
    for lang in sorted(by_lang, key=lambda k: (-by_lang[k]["silenced"], k)):
        c = by_lang[lang]
        out.append(
            f"| {lang} | {c['logs']} | {c['logs_silenced']} | {c['silenced']} | {c['labelled']} |"
        )
    changed = [row for row in rows if row.silenced]
    if changed:
        before = sum(r.recall_without or 0.0 for r in changed) / len(changed)
        after = sum(r.recall or 0.0 for r in changed) / len(changed)
        diffs = [row for row in changed if row.recall != row.recall_without]
        gained = sum(1 for r in diffs if (r.recall or 0.0) > (r.recall_without or 0.0))
        out += [
            "",
            f"Line recall at {budget} tokens on the {len(changed)} logs with a silenced line: "
            f"{before:.1%} without the rule, {after:.1%} with it; {len(diffs)} logs changed "
            f"({gained} gained, {len(diffs) - gained} lost).",
        ]
        if diffs:
            out += ["", "| log | without the rule | with it |", "|---|---|---|"]
            out += [f"| `{r.id}` | {r.recall_without:.2f} | {r.recall:.2f} |" for r in diffs]
        lines = [(row, s) for row in changed for s in row.silenced]
        lines.sort(key=lambda item: (not item[1][2], -item[1][3]))  # labelled first
        out += ["", f"Silenced lines (labelled first, then by score; first {EXAMPLES}):", ""]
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
    parser.add_argument("--out", type=Path, default=Path("reports/verdicts"))
    args = parser.parse_args(argv)

    load = load_manifest if args.manifest else load_logchunks
    dataset = load(args.data, args.split)
    rows = [measure(case, args.budget) for case in dataset.cases]
    md = render(rows, dataset, args.budget)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "verdicts.md").write_text(md, encoding="utf-8")
    payload = {
        "pattern": heuristics.PASS_VERDICT.pattern,
        "budget": args.budget,
        "cases": [
            {
                "id": r.id,
                "language": r.language,
                "silenced": r.silenced,
                "recall": r.recall,
                "recall_without": r.recall_without,
            }
            for r in rows
            if r.silenced
        ],
    }
    (args.out / "verdicts.json").write_text(json.dumps(payload, indent=1), encoding="utf-8")
    sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
