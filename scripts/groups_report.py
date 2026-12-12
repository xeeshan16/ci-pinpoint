"""Does showing the model the failing-test groups change its diagnosis?

For every log that reports two or more failing tests (LogChunks, CC BY 4.0, and
the GitHub Actions fixtures), diagnoses the log twice with the same model and
settings: once without the groups in the prompt and once with them. Reports,
per arm:

* how many diagnoses were usable (at least one citation verified against the log);
* how many cite a labelled line (the dataset's own labels);
* how many cite the largest group's cause line (or a line with the same text);
* tokens in and out, and seconds per call;

and, with the groups, which groups the model said its diagnosis explains. The
pairs where only one arm cites a labelled line are listed, so a difference can be
read case by case rather than as a rate on a few dozen logs.

Each arm's citations (verified and rejected, with the reason) and its summary and
category are kept in the JSON and printed to stderr as the run goes, so a CI job
log is enough to read why one arm lost a labelled line (the runner's artifacts
are not always reachable, and a run cut off by its time limit never uploads them).
``--only`` limits the run to logs whose id contains a given text, to rerun one case.

    uv run python scripts/groups_report.py --data .data/logchunks \\
        --provider ollama --model qwen2.5:3b --out reports/groups

Results are written after every log, and a rerun with the same ``--out`` skips
logs already measured, so a run cut off by a time limit can be resumed.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from ci_pinpoint.config import Settings, load_settings
from ci_pinpoint.evaluation.dataset import Case, load_logchunks, load_manifest
from ci_pinpoint.heuristics import STACK_FRAME
from ci_pinpoint.logging_setup import configure
from ci_pinpoint.models import Brief, RawLog
from ci_pinpoint.pipeline import explain
from ci_pinpoint.providers import build_chat
from ci_pinpoint.providers.base import ChatModel

ROOT = Path(__file__).resolve().parent.parent
ARMS = ("without", "with")
TEXT_CHARS = 160  # of each cited line kept in the report


def _arm_lines(arm: str, row: dict[str, Any], labels: frozenset[int]) -> list[str]:
    """What one arm answered, for the job log: one line per citation."""
    head = f"  {arm}: {row.get('category')} | {row.get('summary') or row.get('error')}"
    out = [head]
    for c in row.get("citations", []):
        mark = "labelled" if c["line"] in labels else "not labelled"
        out.append(f"    cited L{c['line']} ({c['status']}, {mark}): {c['text']}")
    for c in row.get("added", []):
        mark = "labelled" if c["line"] in labels else "not labelled"
        out.append(f"    added L{c['line']} (exception of cited frames, {mark}): {c['text']}")
    for c in row.get("rejected", []):
        out.append(f"    rejected L{c['line']} ({c['reason']}): {c['text']}")
    if "explains" in row:
        out.append(f"    explains: {row['explains']}")
    return out


def _arm(case: Case, text: str, settings: Settings, chat: ChatModel) -> dict[str, Any]:
    started = time.perf_counter()
    brief: Brief = explain(RawLog(text=text, source=case.id), settings, chat)
    seconds = time.perf_counter() - started
    report = brief.failures
    assert report is not None
    top = report.groups[0]
    by_no = {no: line for block in brief.excerpt for no, line in block.lines}
    d = brief.diagnosis
    cited = [c.line for c in d.citations] if d else []
    cited_text = {c.text.strip() for c in d.citations} if d else set()
    row: dict[str, Any] = {
        "seconds": round(seconds, 1),
        "error": brief.error,
        "verified": bool(d and d.verified),
        "cited": cited,
        "cited_label": any(no in case.label_lines for no in cited),
        # Every verified citation a stack frame: the model pointed at where, not what.
        "frames_only": bool(d and d.citations)
        and all(STACK_FRAME.match(c.text) for c in (d.citations if d else [])),
        "cited_top_cause": top.cause_line in cited or top.cause.strip() in cited_text,
        # The exception lines the tool adds for cited frames (not model citations).
        "label_with_added": any(
            no in case.label_lines
            for no in cited + [fx.line for fx in (d.frame_exceptions if d else [])]
        ),
        "top_cause_in_excerpt": top.cause_line in by_no,
        "input_tokens": brief.accounting.input_tokens if brief.accounting else 0,
        "output_tokens": brief.accounting.output_tokens if brief.accounting else 0,
        "attempts": d.attempts if d else None,
        "summary": d.diagnosis.summary if d else None,
        "category": str(d.diagnosis.category) if d else None,
        "citations": [
            {"line": c.line, "status": str(c.status), "text": c.text[:TEXT_CHARS]}
            for c in (d.citations if d else [])
        ],
        "added": [
            {"line": fx.line, "frames": fx.frames, "text": fx.text[:TEXT_CHARS]}
            for fx in (d.frame_exceptions if d else [])
        ],
        "rejected": [
            {"line": c.line, "reason": c.reason, "text": c.text[:TEXT_CHARS]}
            for c in (d.rejected_citations if d else [])
        ],
        "warnings": d.warnings if d else [],
    }
    if d is not None and d.coverage is not None:
        row["explains"] = d.coverage.explained
        row["explained_tests"] = d.coverage.explained_tests
    elif d is not None and settings.test_groups:
        row["explains"] = None  # the reply had no explains field
    return row


def _measure(
    name: str,
    cases: tuple[Case, ...],
    settings: Settings,
    chat: ChatModel,
    out: Path,
    *,
    only: str | None = None,
) -> list[dict[str, Any]]:
    path = out / f"{name}.json"
    done: dict[str, dict[str, Any]] = {}
    if path.is_file():
        done = {str(r["id"]): r for r in json.loads(path.read_text())}
    rows: list[dict[str, Any]] = []
    for case in cases:
        if only and only not in case.id:
            continue
        text = case.text()
        brief = explain(RawLog(text=text, source=case.id), settings, None)
        report = brief.failures
        if report is None or report.total < 2:
            continue
        if case.id in done:
            rows.append(done[case.id])
            continue
        row: dict[str, Any] = {
            "id": case.id,
            "tests": report.total,
            "causes": report.distinct_causes,
            "largest": report.groups[0].count,
            "top_cause_line": report.groups[0].cause_line,
            "top_cause_labelled": report.groups[0].cause_line in case.label_lines,
        }
        for arm in ARMS:
            row[arm] = _arm(case, text, replace(settings, test_groups=arm == "with"), chat)
        rows.append(row)
        path.write_text(json.dumps(rows, indent=2))
        print(
            f"{case.id}: without cited_label={row['without']['cited_label']}, "
            f"with cited_label={row['with']['cited_label']} "
            f"explains={row['with'].get('explains')}",
            file=sys.stderr,
            flush=True,
        )
        for arm in ARMS:
            print("\n".join(_arm_lines(arm, row[arm], case.label_lines)), file=sys.stderr)
    path.write_text(json.dumps(rows, indent=2))
    return rows


def _count(rows: list[dict[str, Any]], arm: str, key: str) -> int:
    return sum(bool(r[arm].get(key)) for r in rows)


def _summary(name: str, rows: list[dict[str, Any]]) -> list[str]:
    n = len(rows)
    out = [f"### {name}: {n} logs with 2+ failing tests", ""]
    if not n:
        return [*out, "none"]
    out += [
        "| | without groups | with groups |",
        "|---|---|---|",
    ]
    for key, label in (
        ("verified", "usable diagnosis (a citation verified)"),
        ("cited_label", "cites a labelled line"),
        ("cited_top_cause", "cites the largest group's cause line"),
        ("frames_only", "cites only stack frames"),
        ("label_with_added", "a labelled line is cited or added for a cited frame"),
    ):
        out.append(
            f"| {label} | {_count(rows, 'without', key)}/{n} | {_count(rows, 'with', key)}/{n} |"
        )
    for key, label in (
        ("input_tokens", "input tokens, mean"),
        ("output_tokens", "output tokens, mean"),
    ):
        values = [[int(r[arm][key]) for r in rows] for arm in ARMS]
        out.append(
            f"| {label} | {statistics.mean(values[0]):.0f} | {statistics.mean(values[1]):.0f} |"
        )
    secs = [[float(r[arm]["seconds"]) for r in rows] for arm in ARMS]
    out.append(
        f"| seconds per log, mean | {statistics.mean(secs[0]):.0f} "
        f"| {statistics.mean(secs[1]):.0f} |"
    )
    only_with = [
        r["id"] for r in rows if r["with"]["cited_label"] and not r["without"]["cited_label"]
    ]
    only_without = [
        r["id"] for r in rows if r["without"]["cited_label"] and not r["with"]["cited_label"]
    ]
    labelled_outside = [
        r for r in rows if r["top_cause_labelled"] and not r["with"]["top_cause_in_excerpt"]
    ]
    out += [
        "",
        f"- cites a labelled line only with groups: {len(only_with)} "
        f"({', '.join(map(str, only_with)) or '-'}); only without: {len(only_without)} "
        f"({', '.join(map(str, only_without)) or '-'})",
        f"- logs whose largest group's labelled cause line is not in the excerpt: "
        f"{len(labelled_outside)}; of those, cited with groups: "
        f"{sum(bool(r['with']['cited_top_cause']) for r in labelled_outside)}, without: "
        f"{sum(bool(r['without']['cited_top_cause']) for r in labelled_outside)}",
    ]
    usable = [r for r in rows if r["with"]["verified"]]
    answered = [r for r in usable if r["with"].get("explains") is not None]
    claims_top = sum("G1" in r["with"]["explains"] for r in answered)
    claims_all = sum(int(r["with"]["explained_tests"]) == int(r["tests"]) for r in answered)
    claims_none = sum(not r["with"]["explains"] for r in answered)
    multi_cause = [r for r in answered if int(r["causes"]) > 1]
    out += [
        f"- with groups, usable diagnoses that answered which groups they explain: "
        f"{len(answered)}/{len(usable)}; claim G1: {claims_top}; claim every failing test: "
        f"{claims_all}; claim none: {claims_none}",
        f"- of those with 2+ distinct causes ({len(multi_cause)}), claim every group: "
        f"{sum(int(r['with']['explained_tests']) == int(r['tests']) for r in multi_cause)}",
    ]
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, help="LogChunks directory (omit: fixtures only)")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "groups")
    parser.add_argument("--only", help="measure only logs whose id contains this text")
    args = parser.parse_args()
    configure(1, os.environ)
    settings = load_settings(
        overrides={"provider": args.provider, "model": args.model, "budget_tokens": 2000}
    )
    chat = build_chat(settings, os.environ)
    args.out.mkdir(parents=True, exist_ok=True)
    datasets = {"fixtures": load_manifest(ROOT / "tests" / "fixtures" / "logs").cases}
    if args.data is not None:
        datasets["logchunks"] = load_logchunks(args.data).cases
    lines = [
        "## Failing-test groups in the prompt: with vs without",
        "",
        f"Provider `{chat.provider}`, model `{chat.model}`, budget 2,000 tokens, "
        "temperature 0, one repair attempt, no cache.",
        "",
    ]
    for name, cases in datasets.items():
        rows = _measure(name, cases, settings, chat, args.out, only=args.only)
        title = "GitHub Actions fixtures" if name == "fixtures" else "LogChunks (all aligned logs)"
        lines += [*_summary(title, rows), ""]
        (args.out / "groups.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
