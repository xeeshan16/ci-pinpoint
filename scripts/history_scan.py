"""Measure what comparing with passing runs changes on real failed GitHub Actions jobs.

For every job in a TSV file (``job URL<TAB>cause`` where ``cause`` is a piece of
text from the line that states why the job failed, labelled by hand; lines
starting with ``#`` are comments), the excerpt is built twice at the same
budget: as shipped, and with up to N passing runs of the same job compared.
Reported per job and in total: passing runs found, error lines set aside and
new, whether the labelled cause line is still in the excerpt (and still counts
as new), and how many excerpt lines a passing run also printed.

No model is called. Needs GITHUB_TOKEN (or GH_TOKEN) with read access to the
repositories' Actions logs::

    uv run python scripts/history_scan.py data/history-jobs.tsv --passing 3 \\
        --out reports/history

``--list RUN_URL...`` prints the failed jobs of runs as TSV rows to label.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from ci_pinpoint.config import Settings
from ci_pinpoint.heuristics import SEED_THRESHOLD, excerpt_and_context, failed_step_tails
from ci_pinpoint.history import history_report
from ci_pinpoint.ingest import GitHubError, SourceError, load_passing, load_sources
from ci_pinpoint.ingest.github import (
    FAILED_CONCLUSIONS,
    GitHubActionsClient,
    RunRef,
    parse_run_url,
)
from ci_pinpoint.models import NormalizedLog
from ci_pinpoint.normalize import normalize
from ci_pinpoint.pipeline import passing_baseline
from ci_pinpoint.redact import redact_log


@dataclass
class Row:
    job: str
    passing: int
    same_commit: int
    error_lines: int
    set_aside: int
    new: int
    new_tail: int
    nothing_new: bool
    cause_line: int | None
    cause_in_before: bool
    cause_in_after: bool
    cause_new: bool
    tokens_before: int
    tokens_after: int
    seen_in_excerpt_before: int
    seen_in_excerpt_after: int


def _cause_line(log: NormalizedLog, cause: str) -> int | None:
    hits = [line.no for line in log.lines if cause in line.text]
    return hits[-1] if hits else None


def _lines(excerpt_blocks: object) -> set[int]:
    return {line.no for block in excerpt_blocks for line in block.lines}  # type: ignore[attr-defined]


def scan(rows: list[tuple[str, str]], passing: int, budget: int) -> list[Row]:
    env = os.environ
    settings = Settings()
    out: list[Row] = []
    for url, cause in rows:
        try:
            raws = load_sources(url, env=env)
        except (GitHubError, SourceError) as exc:
            print(f"{url}: skipped: {exc}", file=sys.stderr)
            continue
        found = load_passing(raws, passing, env=env)
        for raw in raws:
            normalized, _ = redact_log(normalize(raw.text))
            before, _ = excerpt_and_context(normalized, budget)
            runs = found.get(raw.source) or []
            baseline = passing_baseline(runs, settings)
            after, ctx = excerpt_and_context(normalized, budget, seen=baseline)
            report = history_report(
                ctx.ordered,
                baseline,
                _lines(after.blocks),
                seed_threshold=SEED_THRESHOLD,
                tail=(line for tail in failed_step_tails(normalized) for line in tail),
            )
            line = _cause_line(normalized, cause) if cause else None
            seen_before = sum(
                1
                for no in _lines(before.blocks)
                if no in {s.line.no for s in ctx.ordered if "seen_in_passing" in s.signals}
            )
            out.append(
                Row(
                    job=raw.source,
                    passing=len(runs),
                    same_commit=sum(r.same_commit for r, _ in runs),
                    error_lines=report.set_aside + report.new_errors,
                    set_aside=report.set_aside,
                    new=report.new_errors,
                    new_tail=len(report.new_tail_lines),
                    nothing_new=report.nothing_new,
                    cause_line=line,
                    cause_in_before=line in _lines(before.blocks) if line else False,
                    cause_in_after=line in _lines(after.blocks) if line else False,
                    cause_new=(
                        line is not None
                        and any(
                            s.line.no == line and "seen_in_passing" not in s.signals
                            for s in ctx.ordered
                        )
                    ),
                    tokens_before=before.tokens,
                    tokens_after=after.tokens,
                    seen_in_excerpt_before=seen_before,
                    seen_in_excerpt_after=len(report.excerpt_seen),
                )
            )
            print(f"{raw.source}: {out[-1]}", file=sys.stderr)
    return out


def markdown(rows: list[Row], passing: int, budget: int) -> str:
    compared = [r for r in rows if r.passing]
    labelled = [r for r in compared if r.cause_line is not None]
    lines = [
        f"# Passing-run comparison ({len(rows)} failed jobs, up to {passing} passing runs, "
        f"{budget}-token budget)",
        "",
        f"- Jobs with at least one passing run found: {len(compared)} of {len(rows)}",
        f"- Error lines in those jobs: {sum(r.error_lines for r in compared)}; set aside "
        f"{sum(r.set_aside for r in compared)}, new {sum(r.new for r in compared)}",
        f"- Error-like excerpt lines a passing run also printed, before / after: "
        f"{sum(r.seen_in_excerpt_before for r in compared)} / "
        f"{sum(r.seen_in_excerpt_after for r in compared)} (jobs with any: "
        f"{sum(r.seen_in_excerpt_before > 0 for r in compared)} / "
        f"{sum(r.seen_in_excerpt_after > 0 for r in compared)})",
        f"- Jobs where nothing was new: {sum(r.nothing_new for r in compared)}",
        f"- Labelled cause in the excerpt, before / after: "
        f"{sum(r.cause_in_before for r in labelled)} / {sum(r.cause_in_after for r in labelled)}"
        f" of {len(labelled)}; still counted as new: {sum(r.cause_new for r in labelled)}",
        "",
        "| job | passing (same commit) | error lines | set aside | new | new at the step's end "
        "| cause before → after | tokens before → after |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        cause = (
            "unlabelled"
            if r.cause_line is None
            else f"L{r.cause_line} {'✓' if r.cause_in_before else '✗'} → "
            f"{'✓' if r.cause_in_after else '✗'}{'' if r.cause_new else ' (set aside)'}"
        )
        lines.append(
            f"| {r.job} | {r.passing} ({r.same_commit}) | {r.error_lines} | {r.set_aside} | "
            f"{r.new} | {r.new_tail}{' (nothing new)' if r.nothing_new else ''} | {cause} | "
            f"{r.tokens_before} → {r.tokens_after} |"
        )
    return "\n".join(lines) + "\n"


def list_jobs(urls: list[str]) -> None:
    client = GitHubActionsClient(token=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
    try:
        for url in urls:
            ref = parse_run_url(url)
            if ref is None:
                continue
            for job in client.jobs(ref):
                if job.get("conclusion") in FAILED_CONCLUSIONS:
                    print(f"{ref.run_url}/job/{job['id']}\t")
    finally:
        client.close()


def cache_logs(directory: Path) -> None:
    """Keep downloaded job logs in DIRECTORY, so a rerun does not fetch them again."""
    directory.mkdir(parents=True, exist_ok=True)
    fetch = GitHubActionsClient.job_log

    def cached(self: GitHubActionsClient, ref: RunRef, job_id: int) -> str:
        path = directory / f"{ref.owner}-{ref.repo}-{job_id}.log.gz"
        if path.is_file():
            return gzip.decompress(path.read_bytes()).decode("utf-8", errors="replace")
        text = fetch(self, ref, job_id)
        path.write_bytes(gzip.compress(text.encode("utf-8")))
        return text

    GitHubActionsClient.job_log = cached  # type: ignore[method-assign]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("jobs", nargs="*", help="TSV of job URL and cause text")
    parser.add_argument("--passing", type=int, default=3)
    parser.add_argument("--budget", type=int, default=2000)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--list", nargs="+", metavar="RUN_URL")
    parser.add_argument("--cache", type=Path, help="keep downloaded logs here")
    args = parser.parse_args()
    if args.cache:
        cache_logs(args.cache)
    if args.list:
        list_jobs(args.list)
        return
    rows: list[tuple[str, str]] = []
    for name in args.jobs:
        for raw_line in Path(name).read_text(encoding="utf-8").splitlines():
            if not raw_line.strip() or raw_line.startswith("#"):
                continue
            url, _, cause = raw_line.partition("\t")
            rows.append((url.strip(), cause.strip()))
    result = scan(rows, args.passing, args.budget)
    report = markdown(result, args.passing, args.budget)
    print(report)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "history.md").write_text(report, encoding="utf-8")
        (args.out / "history.json").write_text(
            json.dumps([r.__dict__ for r in result], indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
