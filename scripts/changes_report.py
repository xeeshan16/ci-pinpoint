"""Which changed file does each real failure point at? A per-case report.

For the six real kafka-llm-enricher failures in tests/fixtures/logs, with the diff
of the commit CI built (tests/fixtures/diffs), it compares three answers to "which
change broke it?" against the files the fixing commit changed again:

* ci-pinpoint's top-ranked suspect (no model);
* a grep baseline: the changed file whose name appears on the most log lines;
* with a model, the culprit the model picks from the suspects ("none" is an answer).

    uv run python scripts/changes_report.py --provider fake --out reports/changes
    uv run python scripts/changes_report.py --provider ollama --model qwen2.5:3b \
        --out reports/changes

Six cases that were looked at while building the linking: a worked example and a
regression check, not an evaluation.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from pathlib import Path, PurePosixPath

from ci_pinpoint.changes import read_diff_file
from ci_pinpoint.config import load_settings
from ci_pinpoint.logging_setup import configure
from ci_pinpoint.models import RawLog
from ci_pinpoint.pipeline import explain
from ci_pinpoint.providers import build_chat
from ci_pinpoint.providers.counting import CountingChat

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "tests" / "fixtures" / "logs"
DIFFS = ROOT / "tests" / "fixtures" / "diffs"


def grep_baseline(log_text: str, paths: list[str]) -> str | None:
    """The changed file whose name (without extension) is on the most log lines."""
    lines = log_text.splitlines()
    counts = []
    for path in paths:
        stem = PurePosixPath(path).name.rsplit(".", 1)[0]
        counts.append((sum(1 for line in lines if stem and stem in line), path))
    best = max(counts, default=(0, None))
    return best[1] if best[0] > 0 else None


def _hit(answer: str | None, culprits: list[str]) -> bool:
    return answer is None if not culprits else answer in culprits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", help="model provider; omit with --no-llm")
    parser.add_argument("--model")
    parser.add_argument("--no-llm", action="store_true", help="linking and baseline only")
    parser.add_argument("--out", type=Path, default=Path("reports/changes"))
    parser.add_argument(
        "--require", action="store_true", help="exit 1 unless the linking is right on every case"
    )
    args = parser.parse_args()
    configure(1, os.environ)
    settings = load_settings(overrides={"provider": args.provider, "model": args.model})
    chat = None if args.no_llm else CountingChat(build_chat(settings, os.environ))
    manifest = json.loads((DIFFS / "manifest.json").read_text())
    args.out.mkdir(parents=True, exist_ok=True)

    rows = []
    for case in manifest["cases"]:
        text = gzip.decompress((LOGS / case["log"]).read_bytes()).decode("utf-8", "replace")
        diff = gzip.decompress((DIFFS / case["diff"]).read_bytes()).decode("utf-8")
        changes = read_diff_file("-", diff)
        brief = explain(RawLog(text=text, source=case["log"]), settings, chat, changes=changes)
        report = brief.changes
        assert report is not None
        top = report.suspects[0].path if report.suspects else None
        grep = grep_baseline(text, [f.path for f in changes.files])
        d = brief.diagnosis
        picked = d.culprit.path if d is not None and d.culprit is not None else None
        rows.append(
            {
                "case": case["log"].removesuffix(".log.gz"),
                "commit": case["commit"][:7],
                "files_changed": report.files_changed,
                "culprits": case["culprits"],
                "linking_top": top,
                "linking_right": _hit(top, case["culprits"]),
                "grep_top": grep,
                "grep_right": _hit(grep, case["culprits"]),
                "model_culprit": picked if d is not None else "(no diagnosis)",
                "model_right": d is not None and _hit(picked, case["culprits"]),
                "model_warnings": d.warnings if d else [],
                "error": brief.error,
            }
        )
        (args.out / f"{rows[-1]['case']}.json").write_text(brief.model_dump_json(indent=2))

    model = f"{chat.provider}/{chat.model}" if chat else None
    summary = {
        "model": model,
        "cases": len(rows),
        "linking_right": sum(r["linking_right"] for r in rows),
        "grep_right": sum(r["grep_right"] for r in rows),
        "model_right": sum(r["model_right"] for r in rows) if chat else None,
        **(chat.summary() if chat else {}),
        "rows": rows,
    }
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    def name(path: str | None) -> str:
        return "none" if path is None else f"`{PurePosixPath(path).name}`"

    def mark(right: bool) -> str:
        return "✓" if right else "✗"

    lines = [
        "#### Changed files the failure points at (6 real kafka-llm-enricher failures)",
        "",
        "Right = one of the files the fixing commit changed again, or none when it changed "
        "nothing from this commit. Worked examples used while building, not an evaluation.",
        "",
        "| case | files changed | fixed files | ci-pinpoint top | grep top | model pick |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        fixed = ", ".join(name(p) for p in r["culprits"]) or "none of them"
        pick: str = (
            "-"
            if chat is None
            else f"{name(r['model_culprit'])} {mark(r['model_right'])}"
            if r["model_culprit"] != "(no diagnosis)"
            else "no diagnosis ✗"
        )
        if any("cut off" in w for w in r["model_warnings"]):
            pick += " (reply cut off, finished part kept)"
        if any("not listed" in w for w in r["model_warnings"]):
            pick += " (named an unlisted change)"
        lines.append(
            f"| {r['case']} | {r['files_changed']} | {fixed} "
            f"| {name(r['linking_top'])} {mark(r['linking_right'])} "
            f"| {name(r['grep_top'])} {mark(r['grep_right'])} | {pick} |"
        )
    total = len(rows)
    lines += [
        "",
        f"ci-pinpoint linking: {summary['linking_right']}/{total} · grep baseline: "
        f"{summary['grep_right']}/{total}"
        + (f" · {model}: {summary['model_right']}/{total}. {chat.line()}" if chat else ""),
    ]
    (args.out / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    if args.require and summary["linking_right"] != total:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
