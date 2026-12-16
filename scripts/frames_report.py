"""Which log lines does the stack-frame pattern match, and does that cost recall?

A line matched by ``heuristics.STACK_FRAME`` is scored at 0.15 of its signals and
compacted with the frames around it, so a failure message the pattern matches by
mistake is pushed out of the excerpt. This script runs over labelled logs (LogChunks,
CC BY 4.0, or a manifest of your own), with no model, and reports:

* per language, how many lines the pattern matches and how many of them are
  *labelled* failure lines (each one is a message scored like a frame);
* with ``--compare REGEX``: every line the two patterns classify differently, and the
  selection's line recall at one budget under both, for the logs that have such a
  line (the others cannot change).

    uv run python scripts/frames_report.py --data .data/logchunks --out reports/frames
    uv run python scripts/frames_report.py --data .data/logchunks --out reports/frames \\
        --compare '^\\s+[\\w./\\-]+\\.go:\\d+'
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

EXAMPLES = 20
PER_LANGUAGE = 3


@contextmanager
def frame_pattern(pattern: re.Pattern[str]) -> Iterator[None]:
    """Score and compact with ``pattern`` as the stack-frame pattern, then restore it."""
    saved = heuristics.STACK_FRAME
    heuristics.STACK_FRAME = pattern
    try:
        yield
    finally:
        heuristics.STACK_FRAME = saved


@dataclass(slots=True)
class CaseFrames:
    id: str
    language: str
    frames: int
    labelled_frames: list[tuple[int, str]]
    # Lines the two patterns disagree on: (line, text, labelled, matched by the current one).
    changed: list[tuple[int, str, bool, bool]] = field(default_factory=list)
    recall: float | None = None
    recall_compare: float | None = None


def _recall(case: Case, log: NormalizedLog, budget: int) -> float:
    selection = PinpointStrategy().select(log, [budget])[budget]
    return score(case, log, selection).recall


def measure(
    case: Case, budget: int, compare: re.Pattern[str] | None, text: str | None = None
) -> CaseFrames:
    """Frame matches in one log, and its recall under both patterns if they disagree."""
    log = normalize(case.text() if text is None else text)
    labels = case.label_lines
    current = heuristics.STACK_FRAME
    matched = [line for line in log.lines if current.match(line.text)]
    result = CaseFrames(
        id=case.id,
        language=case.language or "unknown",
        frames=len(matched),
        labelled_frames=[(line.no, line.text) for line in matched if line.no in labels],
    )
    if compare is None:
        return result
    for line in log.lines:
        now, then = bool(current.match(line.text)), bool(compare.match(line.text))
        if now != then:
            result.changed.append((line.no, line.text, line.no in labels, now))
    if result.changed:
        result.recall = _recall(case, log, budget)
        with frame_pattern(compare):
            result.recall_compare = _recall(case, log, budget)
    return result


def _clip(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render(rows: list[CaseFrames], dataset: Dataset, compare: str | None, budget: int) -> str:
    by_lang: dict[str, Counter[str]] = {}
    for row in rows:
        c = by_lang.setdefault(row.language, Counter())
        c["logs"] += 1
        c["frames"] += row.frames
        c["labelled"] += len(row.labelled_frames)
        c["logs_labelled"] += bool(row.labelled_frames)
    out = [
        f"### Stack-frame pattern on {dataset.name} ({len(rows)} logs, no model)",
        "",
        "Labelled frames are labelled failure lines the pattern matches: each is scored at "
        "0.15 and compacted like a frame.",
        "",
        "| language | logs | lines matched | labelled lines matched | logs with one |",
        "|---|---|---|---|---|",
    ]
    for lang in sorted(by_lang, key=lambda k: (-by_lang[k]["labelled"], k)):
        c = by_lang[lang]
        out.append(
            f"| {lang} | {c['logs']} | {c['frames']} | {c['labelled']} | {c['logs_labelled']} |"
        )
    examples: list[str] = []
    for lang in sorted(by_lang):
        found = [(r.id, no, t) for r in rows if r.language == lang for no, t in r.labelled_frames]
        examples += [f"- `{cid}` L{no}: `{_clip(text)}`" for cid, no, text in found[:PER_LANGUAGE]]
    if examples:
        out += ["", f"Labelled lines matched (up to {PER_LANGUAGE} per language):", ""]
        out += examples
    if compare is not None:
        changed = [row for row in rows if row.changed]
        lines = [(row, c) for row in changed for c in row.changed]
        now_only = sum(1 for _, c in lines if c[3])
        out += [
            "",
            f"#### Against `{compare}`",
            "",
            f"{len(lines)} lines in {len(changed)} logs are classified differently: "
            f"{now_only} are frames only now, {len(lines) - now_only} only under the other "
            f"pattern; {sum(1 for _, c in lines if c[2])} of them are labelled.",
            "",
        ]
        diffs = [row for row in changed if row.recall != row.recall_compare]
        if changed:
            before = sum(r.recall_compare or 0.0 for r in changed) / len(changed)
            after = sum(r.recall or 0.0 for r in changed) / len(changed)
            out.append(
                f"Line recall at {budget} tokens on those {len(changed)} logs: "
                f"{before:.1%} with the other pattern, {after:.1%} with this one; "
                f"{len(diffs)} logs changed."
            )
        if diffs:
            out += ["", "| log | other pattern | this one |", "|---|---|---|"]
            out += [f"| `{r.id}` | {r.recall_compare:.2f} | {r.recall:.2f} |" for r in diffs]
        out += ["", f"Lines classified differently (first {EXAMPLES}):", ""]
        for row, (no, text, is_label, now) in lines[:EXAMPLES]:
            kind = "frame now" if now else "frame before"
            tag = ", labelled" if is_label else ""
            out.append(f"- `{row.id}` L{no} ({kind}{tag}): `{_clip(text)}`")
    out += ["", f"Dataset: {dataset.citation} License: {dataset.license}."]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", type=Path, required=True, help="LogChunks directory")
    parser.add_argument("--manifest", action="store_true", help="--data is a manifest.json")
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument("--budget", type=int, default=2000)
    parser.add_argument("--compare", help="another stack-frame regex to compare with")
    parser.add_argument("--out", type=Path, default=Path("reports/frames"))
    args = parser.parse_args(argv)

    load = load_manifest if args.manifest else load_logchunks
    dataset = load(args.data, args.split)
    compare = re.compile(args.compare) if args.compare else None
    rows = [measure(case, args.budget, compare) for case in dataset.cases]
    md = render(rows, dataset, args.compare, args.budget)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "frames.md").write_text(md, encoding="utf-8")
    payload = {
        "pattern": heuristics.STACK_FRAME.pattern,
        "compare": args.compare,
        "budget": args.budget,
        "cases": [
            {
                "id": r.id,
                "language": r.language,
                "frames": r.frames,
                "labelled_frames": r.labelled_frames,
                "changed": r.changed,
                "recall": r.recall,
                "recall_compare": r.recall_compare,
            }
            for r in rows
        ],
    }
    (args.out / "frames.json").write_text(json.dumps(payload, indent=1), encoding="utf-8")
    sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
