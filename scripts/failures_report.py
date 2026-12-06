"""How often does a real CI log yield failing tests, and do they share causes?

Runs the failing-test grouping (no model) over LogChunks (CC BY 4.0) and the
GitHub Actions fixtures, and reports:

* how many logs report failing tests in a format ci-pinpoint reads, by framework;
* how many tests and distinct causes those logs have, and how often several
  tests share one cause;
* whether the labelled failure lines contain a group's cause line, and whether the
  2,000-token excerpt already shows the largest group's cause (if not, the groups
  add a line a reader would otherwise miss);
* a fixed sample of extractions printed in full, for checking by hand.

    uv run python scripts/failures_report.py --data .data/logchunks --out reports/failures

LogChunks labels the lines that explain the failure, not individual tests, so the
label overlap says whether the cause line is relevant, not whether every failing
test was found.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

from ci_pinpoint.config import Settings
from ci_pinpoint.evaluation.dataset import Case, load_logchunks, load_manifest
from ci_pinpoint.models import RawLog
from ci_pinpoint.pipeline import explain

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = 15
SEED = 20261206
LOGCHUNKS = "LogChunks (all aligned logs)"


def _clip(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _measure(cases: tuple[Case, ...], settings: Settings) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    for case in cases:
        text = case.text()
        started = time.perf_counter()
        brief = explain(RawLog(text=text, source=case.id), settings, None)
        elapsed = time.perf_counter() - started
        report = brief.failures
        shown = {no for block in brief.excerpt for no, _ in block.lines}
        row: dict[str, object] = {"id": case.id, "seconds": elapsed, "tests": 0}
        if report is not None:
            top = report.groups[0]
            row |= {
                "tests": report.total,
                "causes": report.distinct_causes,
                "frameworks": report.frameworks,
                "largest": top.count,
                "any_cause_labelled": any(g.cause_line in case.label_lines for g in report.groups),
                "top_cause_labelled": top.cause_line in case.label_lines,
                "any_test_labelled": any(
                    no in case.label_lines for g in report.groups for no in g.lines
                ),
                "top_cause_in_excerpt": top.cause_line in shown,
                "top_cause_labelled_not_in_excerpt": (
                    top.cause_line in case.label_lines and top.cause_line not in shown
                ),
                "groups": [
                    {
                        "count": g.count,
                        "cause_line": g.cause_line,
                        "cause": g.cause,
                        "tests": g.tests[:3],
                    }
                    for g in report.groups[:3]
                ],
                "label_first": min(case.label_lines),
            }
        rows.append(row)
    return {"rows": rows}


def _summary(name: str, rows: list[dict[str, object]]) -> list[str]:
    hit = [r for r in rows if r["tests"]]
    n = len(rows)
    out = [f"### {name}: {n} logs", ""]
    if not n:
        return [*out, "no logs"]
    out.append(f"- logs with failing tests found: {len(hit)} ({len(hit) / n:.1%})")
    if not hit:
        return out
    frameworks = Counter(fw for r in hit for fw in r["frameworks"])  # type: ignore[attr-defined]
    out.append("- by framework: " + ", ".join(f"{k} {v}" for k, v in frameworks.most_common()))
    tests = [int(r["tests"]) for r in hit]  # type: ignore[call-overload]
    causes = [int(r["causes"]) for r in hit]  # type: ignore[call-overload]
    shared = [r for r in hit if int(r["largest"]) > 1]  # type: ignore[call-overload]
    multi = [r for r in hit if int(r["tests"]) > 1]  # type: ignore[call-overload]
    out += [
        f"- failing tests per log: median {statistics.median(tests):g}, max {max(tests)}, "
        f"total {sum(tests)}",
        f"- distinct causes per log: median {statistics.median(causes):g}, max {max(causes)}",
        f"- logs with 2+ failing tests: {len(multi)}; of those, logs where 2+ tests share a "
        f"cause: {len(shared)}; logs whose tests all share one cause: "
        f"{sum(1 for r in multi if r['causes'] == 1)}",
        f"- tests in the largest group, summed: {sum(int(r['largest']) for r in hit)} of "  # type: ignore[call-overload]
        f"{sum(tests)}",
        f"- a group's cause line is inside the labelled lines: "
        f"{sum(bool(r['any_cause_labelled']) for r in hit)}/{len(hit)}; the largest group's: "
        f"{sum(bool(r['top_cause_labelled']) for r in hit)}/{len(hit)}; a failing test's "
        f"report line: {sum(bool(r['any_test_labelled']) for r in hit)}/{len(hit)}",
        f"- the largest group's cause line is already in the 2,000-token excerpt: "
        f"{sum(bool(r['top_cause_in_excerpt']) for r in hit)}/{len(hit)}; labelled but not "
        f"in the excerpt (a labelled line the groups add): "
        f"{sum(bool(r['top_cause_labelled_not_in_excerpt']) for r in hit)}/{len(hit)}",
    ]
    seconds = [float(r["seconds"]) for r in rows]  # type: ignore[arg-type]
    out.append(
        f"- whole no-model pipeline per log (normalise, select, group): mean "
        f"{statistics.mean(seconds) * 1000:.0f} ms, max {max(seconds) * 1000:.0f} ms"
    )
    return out


def _sample(rows: list[dict[str, object]]) -> list[str]:
    hit = [r for r in rows if r["tests"]]
    picked = random.Random(SEED).sample(hit, min(SAMPLE, len(hit)))  # noqa: S311 (a sample)
    out = ["", f"### Sample of {len(picked)} extractions (seed {SEED}), for checking by hand", ""]
    for r in sorted(picked, key=lambda r: str(r["id"])):
        out.append(
            f"- `{r['id']}`: {r['tests']} test(s), {r['causes']} cause(s), "
            f"labelled from L{r['label_first']}"
        )
        for g in r["groups"]:  # type: ignore[attr-defined]
            names = ", ".join(_clip(t, 60) for t in g["tests"])
            out.append(f"  - {g['count']} x L{g['cause_line']} `{_clip(g['cause'])}` ({names})")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, help="LogChunks directory (omit: fixtures only)")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "failures")
    args = parser.parse_args()
    settings = Settings(budget_tokens=2000)
    fixtures = load_manifest(ROOT / "tests" / "fixtures" / "logs")
    results = {"GitHub Actions fixtures": _measure(fixtures.cases, settings)}
    if args.data is not None:
        results[LOGCHUNKS] = _measure(load_logchunks(args.data).cases, settings)
    lines = ["## Failing tests grouped by cause (no model)", ""]
    for name, result in results.items():
        lines += [*_summary(name, result["rows"]), ""]  # type: ignore[arg-type]
    if LOGCHUNKS in results:
        lines += _sample(results[LOGCHUNKS]["rows"])  # type: ignore[arg-type]
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "failures.md").write_text("\n".join(lines) + "\n")
    (args.out / "failures.json").write_text(json.dumps(results, indent=2))
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
