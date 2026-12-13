"""Replay the citations a model gave in a groups run through today's verification.

``scripts/groups_report.py`` prints every citation each arm gave (verified, with
its status, and rejected, with the reason) to the job log. This script reads such
a log, rebuilds each case's excerpt and groups without a model (both are
deterministic), hands the logged citations back to the pipeline as the model's
reply, and reports what the current verification makes of them:

* how many rejected citations it now accepts, and how many of those are labelled;
* the share of verified citations on labelled lines, before and after;
* the cases where an arm now cites a labelled line and did not before (or the
  reverse, which would mean the change lost evidence);
* every newly accepted citation, with the number it was cited as, how many lines
  matched and whether it (or another line with its text) is labelled;
* a sanity check: every citation the log shows as verified must still verify.

It measures a change to verification on the exact replies a model gave, so the
comparison has no run-to-run model variance and needs no model at all. What it
cannot see: a reply that was only kept after a repair (the log shows the final
reply), and a model that would answer differently. Logged texts are clipped to
160 characters, which the substring match accepts. That clipping can turn a quote
that matched no line (the model's text ran on past the real line) into a prefix
that does, so citations rejected for matching no line are not replayed: no change
to choosing among matching lines can accept them, and the clipped text would.

    gh api repos/OWNER/ci-pinpoint/actions/jobs/JOB_ID/logs > groups.log
    uv run python scripts/citations_replay.py groups.log --data .data/logchunks
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ci_pinpoint.config import Settings, load_settings
from ci_pinpoint.diagnose import text_matches
from ci_pinpoint.diagnose.groups import MAX_GROUPS_SHOWN
from ci_pinpoint.evaluation.dataset import Case, load_logchunks, load_manifest
from ci_pinpoint.models import FailureCategory, RawLog
from ci_pinpoint.normalize import normalize
from ci_pinpoint.pipeline import explain
from ci_pinpoint.providers.fake import ScriptedChat

ROOT = Path(__file__).resolve().parent.parent
ARMS = ("without", "with")

_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
_CASE = re.compile(r"^(?P<id>\S.*?): without cited_label=(True|False), with cited_label=")
_ARM = re.compile(r"^  (?P<arm>without|with): (?P<category>\S+) \| ")
_CITED = re.compile(
    r"^    cited L(?P<line>\d+) \((?P<status>\w+), (?:not )?labelled\): (?P<text>.*)$"
)
_REJECTED = re.compile(r"^    rejected L(?P<line>\d+) \((?P<reason>[^()]*)\): (?P<text>.*)$")
_EXPLAINS = re.compile(r"^    explains: (?P<ids>.*)$")
# Log records and report headings: they end an arm's citations.
_END = re.compile(r"^(?:(?:info|warning|error|debug)\s{2,}|##|Provider )")
# Rejected because the text is on no shown line: kept rejected, not replayed (above).
NO_MATCH = "text does not match the log"


@dataclass
class LoggedArm:
    category: str
    cited: list[tuple[int, str]] = field(default_factory=list)
    rejected: list[tuple[int, str, str]] = field(default_factory=list)
    explains: list[str] = field(default_factory=list)


def parse_job_log(text: str) -> dict[str, dict[str, LoggedArm]]:
    """Case id -> arm -> what the model cited, from a groups_report job log.

    A cited text can hold newlines (models quote two lines as one), so a line that is
    none of the known shapes continues the previous citation; a log record or a
    report heading ends the arm."""
    cases: dict[str, dict[str, LoggedArm]] = {}
    arms: dict[str, LoggedArm] | None = None
    arm: LoggedArm | None = None
    last: list[tuple[Any, ...]] | None = None  # the list the previous citation went to
    for raw in text.splitlines():
        line = _STAMP.sub("", raw.rstrip("\r"))
        if m := _CASE.match(line):
            arms = cases.setdefault(m["id"], {})
            arm = last = None
        elif arms is not None and (m := _ARM.match(line)):
            arm = arms[m["arm"]] = LoggedArm(category=m["category"])
            last = None
        elif arm is None:
            continue
        elif m := _CITED.match(line):
            arm.cited.append((int(m["line"]), m["text"]))
            last = arm.cited
        elif m := _REJECTED.match(line):
            arm.rejected.append((int(m["line"]), m["reason"], m["text"]))
            last = arm.rejected
        elif m := _EXPLAINS.match(line):
            ids = m["ids"].strip()
            if ids != "None":
                arm.explains = [str(i) for i in json.loads(ids.replace("'", '"'))]
            last = None
        elif _END.match(line):
            arm = last = None
        elif last:
            *head, tail = last[-1]
            last[-1] = (*head, f"{tail}\n{line}")
    return cases


def _reply(arm: LoggedArm) -> str:
    """The logged citations as a model reply. Only the citations are being replayed."""
    category = arm.category if arm.category in set(FailureCategory) else "other"
    reply: dict[str, Any] = {
        "summary": "replayed",
        "root_cause": "replayed",
        "citations": [{"line": no, "text": text} for no, text in arm.cited]
        + [{"line": no, "text": text} for no, reason, text in arm.rejected if reason != NO_MATCH],
        "category": category,
        "suggested_fix": "replayed",
        "confidence": 0.5,
    }
    if arm.explains:
        reply["explains"] = arm.explains
    return json.dumps(reply)


def replay_arm(case: Case, text: str, arm: LoggedArm, settings: Settings) -> dict[str, Any]:
    """One arm through today's pipeline with the logged citations as the reply."""
    chat = ScriptedChat([_reply(arm)] * 3)
    brief = explain(RawLog(text=text, source=case.id), settings, chat)
    d = brief.diagnosis
    after = {c.line: str(c.status) for c in d.citations} if d else {}
    before = {no for no, _ in arm.cited}
    labels = case.label_lines
    shown = {no: line for block in brief.excerpt for no, line in block.lines}
    if settings.test_groups and brief.failures is not None:
        # The groups block shows the largest groups' cause lines (citable).
        lines = {line.no: line.text for line in normalize(text).lines}
        for group in brief.failures.groups[:MAX_GROUPS_SHOWN]:
            shown.setdefault(group.cause_line, lines.get(group.cause_line, ""))
    details = []
    for c in d.citations if d else []:
        if c.line in before:
            continue
        cited_from = [no for no, _, t in arm.rejected if text_matches(t, c.text)]
        same_text = [no for no, t in shown.items() if text_matches(c.text, t)]
        details.append(
            {
                "line": c.line,
                "cited_as": cited_from[:3],
                # Shown lines (excerpt and groups block) with the accepted text.
                "candidates": len(same_text),
                "labelled": c.line in labels,
                # Would a different line with this text have been a labelled one?
                "label_among_candidates": any(no in labels for no in same_text),
                "text": c.text[:100],
            }
        )
    return {
        "before": sorted(before),
        "after": after,
        "accepted": sorted(set(after) - before),
        "lost": sorted(before - set(after)),
        "rejected_before": len(arm.rejected),
        "rejected_after": (len(d.rejected_citations) if d else 0)
        + sum(reason == NO_MATCH for _, reason, _ in arm.rejected),
        "label_before": any(no in labels for no in before),
        "label_after": any(no in labels for no in after),
        "labelled_before": sum(no in labels for no in before),
        "labelled_after": sum(no in labels for no in after),
        "labelled_accepted": sum(no in labels for no in set(after) - before),
        "details": details,
    }


def _share(num: int, den: int) -> str:
    return f"{num}/{den} ({100 * num / den:.1f}%)" if den else "0/0"


def summarise(rows: list[dict[str, Any]]) -> list[str]:
    out = [
        "| arm | rejected before → after | accepted now (labelled) | labelled share of "
        "verified citations, before → after | cases citing a labelled line, before → after |",
        "|---|---|---|---|---|",
    ]
    for arm in ARMS:
        arm_rows = [r[arm] for r in rows if arm in r]
        if not arm_rows:
            continue
        rb = sum(r["rejected_before"] for r in arm_rows)
        ra = sum(r["rejected_after"] for r in arm_rows)
        acc = sum(len(r["accepted"]) for r in arm_rows)
        acc_l = sum(r["labelled_accepted"] for r in arm_rows)
        vb = sum(len(r["before"]) for r in arm_rows)
        va = sum(len(r["after"]) for r in arm_rows)
        lb = sum(r["labelled_before"] for r in arm_rows)
        la = sum(r["labelled_after"] for r in arm_rows)
        cb = sum(r["label_before"] for r in arm_rows)
        ca = sum(r["label_after"] for r in arm_rows)
        out.append(
            f"| {arm} | {rb} → {ra} | {acc} ({acc_l}) | {_share(lb, vb)} → {_share(la, va)} "
            f"| {cb} → {ca} of {len(arm_rows)} |"
        )
    out.append("")
    for r in rows:
        for arm in ARMS:
            a = r.get(arm)
            if a is None:
                continue
            if a["label_after"] != a["label_before"]:
                verb = "now cites" if a["label_after"] else "LOST"
                out.append(f"- `{r['id']}` ({arm}): {verb} a labelled line via {a['accepted']}")
            for x in a.get("details", []):
                mark = "labelled" if x["labelled"] else "not labelled"
                if not x["labelled"] and x["label_among_candidates"]:
                    mark += ", a labelled line has this text"
                out.append(
                    f"  - `{r['id']}` ({arm}): L{x['line']} from {x['cited_as']} "
                    f"of {x['candidates']} ({mark}): `{x['text'].strip()}`"
                )
            if a["lost"]:
                out.append(
                    f"- `{r['id']}` ({arm}): logged citations no longer verified: {a['lost']}"
                )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("job_log", type=Path, help="job log of a groups_report run")
    parser.add_argument("--data", type=Path, help="LogChunks directory (omit: fixtures only)")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "replay")
    args = parser.parse_args()
    logged = parse_job_log(args.job_log.read_text(errors="replace"))
    settings = load_settings(overrides={"budget_tokens": 2000})
    datasets = {"fixtures": load_manifest(ROOT / "tests" / "fixtures" / "logs").cases}
    if args.data is not None:
        datasets["logchunks"] = load_logchunks(args.data).cases
    args.out.mkdir(parents=True, exist_ok=True)
    lines = [
        "## Logged citations replayed through today's verification",
        "",
        f"{sum(len(v) for v in logged.values())} arms in {len(logged)} logged cases.",
        "",
    ]
    for name, cases in datasets.items():
        rows: list[dict[str, Any]] = []
        for case in cases:
            arms = logged.get(case.id)
            if not arms:
                continue
            text = case.text()
            row: dict[str, Any] = {"id": case.id}
            for arm_name, arm in arms.items():
                arm_settings = replace(settings, test_groups=arm_name == "with")
                row[arm_name] = replay_arm(case, text, arm, arm_settings)
            rows.append(row)
        (args.out / f"{name}.json").write_text(json.dumps(rows, indent=2))
        title = "GitHub Actions fixtures" if name == "fixtures" else "LogChunks"
        lines += [f"### {title} ({len(rows)} cases)", "", *summarise(rows), ""]
    (args.out / "replay.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
