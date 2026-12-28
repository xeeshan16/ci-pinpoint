"""Score model diagnoses: does a better excerpt give a better answer?

Line recall says the right lines reach the model. This module asks whether that
matters: the same model gets the same prompt and the same token budget, and only
the lines it is shown differ (an *arm*):

* ``tail``: the last lines of the log that fit, what you would paste by hand;
* ``grep``: the last ``error|fail`` lines that fit;
* ``pinpoint``: ci-pinpoint's excerpt;
* ``pinpoint+groups``: the same plus the failing-test groups, the prompt
  ``explain`` sends by default. It differs from ``pinpoint`` only on logs that
  report two or more failing tests.
* ``pinpoint+groups+steps``: the same plus a label before each block naming its
  step and whether that step reported an error (``explain --step-labels``). It
  differs from ``pinpoint+groups`` only on logs with two or more titled steps, one
  of which reported an error.

Every arm names the steps that reported an error, as ``explain`` does, and goes
through the same redaction, fencing, schema, repair and citation checks, so a
difference between arms comes from the lines alone. The score is whether a
verified citation is a line the dataset labels as the failure.

When the failing-test groups are one of the arms, the differences are also given
apart for logs that report several failing tests and for the others: the groups
change the prompt of the first kind only.

Arms are compared on the logs where every arm got an answer from the provider.
A model that answers but never gives a usable diagnosis counts against its arm; a
provider that fails (network, rate limit, timeout) says nothing about the lines,
so that log is left out of every arm and counted as incomplete.

Model calls are slow locally and cost money elsewhere, so each one is journaled
(``diagnoses.jsonl``) under a key made of everything the answer depends on: model,
settings, prompt versions and the exact text shown. A resumed or sharded run
reuses an answer only when that key matches, and arms that show the model the
same text share one call.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from ci_pinpoint.diagnose import DiagnosisFailedError, diagnose
from ci_pinpoint.diagnose.groups import GROUPS_PROMPT_VERSION, GroupsPrompt, groups_prompt
from ci_pinpoint.diagnose.prompt import PROMPT_VERSION, render_excerpt
from ci_pinpoint.evaluation.dataset import Case
from ci_pinpoint.evaluation.strategies import GrepStrategy, Strategy, TailStrategy
from ci_pinpoint.failures import failure_report
from ci_pinpoint.heuristics import BlockRanker, build_excerpt
from ci_pinpoint.models import Block, Excerpt, NormalizedLog, TokenUsage
from ci_pinpoint.normalize import normalize
from ci_pinpoint.pricing import Price
from ci_pinpoint.providers.base import ChatModel, ProviderError
from ci_pinpoint.providers.counting import CountingChat
from ci_pinpoint.redact import redact_log
from ci_pinpoint.steps import STEP_LABELS_VERSION, failed_steps, prompt_names, step_labels

log = logging.getLogger(__name__)

BASELINE_ARMS = ("tail", "grep")
ARM_NAMES = (*BASELINE_ARMS, "pinpoint", "pinpoint+groups", "pinpoint+groups+steps")
DEFAULT_ARMS = ("pinpoint",)
JOURNAL_NAME = "diagnoses.jsonl"
# With 2,000 resamples the lower bound moved by over a point between seeds, more than the
# distance from zero a result can rest on. 50,000 keep it within about 0.1 points.
BOOTSTRAP_SAMPLES = 50_000
BOOTSTRAP_SEED = 7
MIN_REPOS_FOR_INTERVAL = 5  # resampling fewer says nothing about other repositories


@dataclass(frozen=True, slots=True)
class DiagnosisScore:
    verified: bool
    cited_label: bool  # a verified citation is a labelled line
    shown_label: bool  # a labelled line was in the text the model saw
    citation_precision: float
    citations: int
    input_tokens: int
    output_tokens: int
    latency_s: float
    error: str | None = None
    cited: tuple[int, ...] = ()
    summary: str | None = None


@dataclass(frozen=True, slots=True)
class DiagnoseOptions:
    chat: ChatModel
    budget: int = 2000
    limit: int = 20
    arms: tuple[str, ...] = DEFAULT_ARMS
    max_output_tokens: int = 1024
    repair_attempts: int = 1
    ranker: BlockRanker | None = None
    shard: tuple[int, int] = (1, 1)  # this shard (from 1), of how many
    price: Price | None = None
    max_cost_usd: float | None = None  # needs a price
    from_journal: bool = False  # never call the model, use only recorded answers


@dataclass(slots=True)
class DiagnosisRun:
    """The answers of one run, by case id and arm, and how it went."""

    arms: tuple[str, ...]
    planned: int  # logs this run was asked to diagnose (its shard of the sample)
    scores: dict[str, dict[str, DiagnosisScore]] = field(default_factory=dict)
    repos: dict[str, str] = field(default_factory=dict)
    grouped: set[str] = field(default_factory=set)  # cases that showed failing-test groups
    named: set[str] = field(default_factory=set)  # cases whose prompt named a failed step
    labelled: set[str] = field(default_factory=set)  # cases whose excerpt had step labels
    provider_errors: list[str] = field(default_factory=list)
    calls: int = 0
    reused: int = 0  # answers from the journal, or shared by arms showing the same text
    usage: TokenUsage = field(default_factory=TokenUsage)
    cost_usd: float | None = None
    stopped: str | None = None

    def complete(self) -> list[str]:
        """Cases with an answer in every arm: the ones the arms are compared on."""
        return [cid for cid, by_arm in self.scores.items() if all(a in by_arm for a in self.arms)]


def diagnosis_sample(cases: Sequence[Case], limit: int | None, skip: int = 0) -> list[Case]:
    """A deterministic, repository-spread sample: cases ordered by a hash of their id.

    ``skip`` leaves out the first cases of that order, so a second sample can be
    drawn that shares no log with the first.
    """
    ordered = sorted(cases, key=lambda c: hashlib.sha256(c.id.encode()).hexdigest())[skip:]
    return ordered if limit is None else ordered[: max(0, limit)]


def excerpt_of(log_: NormalizedLog, strategy: Strategy, budget: int) -> Excerpt:
    """A baseline's lines as an excerpt, so it is rendered and checked like ci-pinpoint's."""
    selection = strategy.select(log_, [budget])[budget]
    lines = tuple(line for line in log_.lines if line.no in selection.lines)
    if not lines:
        return Excerpt(blocks=(), tokens=0, budget=budget, candidates=0)
    block = Block(
        start=lines[0].no, end=lines[-1].no, score=0.0, signals=(strategy.name,), lines=lines
    )
    return Excerpt(blocks=(block,), tokens=selection.tokens, budget=budget, candidates=1)


@dataclass(frozen=True, slots=True)
class Ask:
    """What one arm shows the model for one log."""

    excerpt: Excerpt
    groups: GroupsPrompt | None = None
    steps: tuple[str, ...] = ()  # the failed steps named in the prompt, the same for every arm
    labels: Mapping[int, str] | None = None  # step labels per section, for the +steps arm

    def shown(self) -> set[int]:
        return self.excerpt.line_numbers() | set(self.groups.lines if self.groups else ())


def build_asks(
    log_: NormalizedLog, arms: Sequence[str], budget: int, ranker: BlockRanker | None = None
) -> dict[str, Ask]:
    """The excerpt (and failing-test groups) each arm shows for one redacted log."""
    asks: dict[str, Ask] = {}
    steps = tuple(failed_steps(log_))
    own: Excerpt | None = None
    groups_of: GroupsPrompt | None = None
    for arm in arms:
        if arm == "tail":
            asks[arm] = Ask(excerpt_of(log_, TailStrategy(), budget), steps=steps)
        elif arm == "grep":
            asks[arm] = Ask(excerpt_of(log_, GrepStrategy(), budget), steps=steps)
        elif arm in ("pinpoint", "pinpoint+groups", "pinpoint+groups+steps"):
            own = own or build_excerpt(log_, budget, ranker)
            groups = None
            if arm != "pinpoint":
                groups_of = groups_of or groups_prompt(failure_report(log_), log_.by_number())
                groups = groups_of
            labels = step_labels(log_) if arm == "pinpoint+groups+steps" else None
            asks[arm] = Ask(own, groups, steps, labels)
        else:
            raise ValueError(f"unknown arm {arm!r}; use {', '.join(ARM_NAMES)}")
    return asks


def ask_key(case: Case, ask: Ask, options: DiagnoseOptions) -> str:
    """Identifies an answer: the same key means the model was asked the same question."""
    parts: dict[str, object] = {
        "case": case.id,
        "provider": options.chat.provider,
        "model": options.chat.model,
        "prompt": PROMPT_VERSION,
        "groups_prompt": GROUPS_PROMPT_VERSION if ask.groups else None,
        "max_output_tokens": options.max_output_tokens,
        "repair_attempts": options.repair_attempts,
        "excerpt": render_excerpt(ask.excerpt, ask.labels),
        "groups": ask.groups.text if ask.groups else None,
    }
    if ask.labels is not None:  # left out without labels, so earlier answers keep their key
        parts["step_labels"] = STEP_LABELS_VERSION
    if ask.steps:  # left out when empty, so answers to prompts without steps keep their key
        parts["failed_steps"] = prompt_names(ask.steps)
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:24]


class Journal:
    """Append-only JSON lines of finished answers. Never truncated: they may have cost money."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, DiagnosisScore]:
        """Answers by key. A line cut off by a killed run is skipped."""
        out: dict[str, DiagnosisScore] = {}
        if not self.path.is_file():
            return out
        for number, line in enumerate(self.path.read_text("utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                score = row["score"]
                out[row["key"]] = DiagnosisScore(**{**score, "cited": tuple(score["cited"])})
            except (ValueError, KeyError, TypeError):
                log.warning("skipping unreadable journal line", extra={"line": number})
        return out

    def append(self, key: str, case: Case, arm: str, score: DiagnosisScore) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = json.dumps({"key": key, "case": case.id, "arm": arm, "score": asdict(score)})
        torn = False
        if self.path.is_file() and self.path.stat().st_size:
            with self.path.open("rb") as fh:
                fh.seek(-1, 2)
                torn = fh.read(1) != b"\n"
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(("\n" if torn else "") + row + "\n")


def _score(
    case: Case, log_: NormalizedLog, ask: Ask, options: DiagnoseOptions, chat: CountingChat
) -> DiagnosisScore:
    """One answer, scored. Raises ProviderError when the provider gave none."""
    shown_label = bool(ask.shown() & case.label_lines)
    before = chat.usage
    started = time.perf_counter()
    if not ask.excerpt.blocks:  # nothing to show (grep on a log without a match)
        return DiagnosisScore(
            False, False, shown_label, 0.0, 0, 0, 0, 0.0, error="no lines to show the model"
        )
    try:
        result = diagnose(
            chat,
            log_,
            ask.excerpt,
            source=case.id,
            failed_steps=list(ask.steps),
            max_output_tokens=options.max_output_tokens,
            repair_attempts=options.repair_attempts,
            groups=ask.groups,
            step_labels=ask.labels,
        )
    except DiagnosisFailedError as exc:
        used = chat.usage - before
        return DiagnosisScore(
            False,
            False,
            shown_label,
            0.0,
            0,
            used.input_tokens,
            used.output_tokens,
            round(time.perf_counter() - started, 3),
            error=str(exc)[:300],
        )
    cited = tuple(c.line for c in result.citations)
    in_label = [no for no in cited if no in case.label_lines]
    return DiagnosisScore(
        verified=result.verified,
        cited_label=bool(in_label),
        shown_label=shown_label,
        citation_precision=round(len(in_label) / len(cited), 4) if cited else 0.0,
        citations=len(cited),
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
        latency_s=round(result.latency_s, 3),
        cited=cited,
        summary=result.diagnosis.summary[:300],
    )


def run_diagnoses(
    cases: Sequence[Case],
    options: DiagnoseOptions,
    journal: Journal | None = None,
    *,
    resume: bool = False,
    progress: Callable[[str], None] | None = None,
) -> DiagnosisRun:
    """Diagnose the sample in every arm, one log at a time.

    All arms of a log are answered before the next log starts, so a run stopped
    by its time limit or its cost cap still holds complete pairs.
    """
    if options.max_cost_usd is not None and options.price is None:
        raise ValueError("a cost cap needs the model's price")
    index, count = options.shard
    sample = diagnosis_sample(cases, options.limit)[index - 1 :: count]
    chat = CountingChat(options.chat)
    known = journal.load() if journal and (resume or options.from_journal) else {}
    out = DiagnosisRun(arms=options.arms, planned=len(sample))
    dearest = 0.0  # the most one log has cost so far

    def spent() -> float:
        return options.price.cost(chat.usage) if options.price else 0.0

    for number, case in enumerate(sample, start=1):
        cap = options.max_cost_usd
        if cap is not None and spent() + dearest > cap:
            out.stopped = (
                f"cost cap: ${spent():.4f} spent of ${cap:.4f} after {number - 1} of "
                f"{len(sample)} logs, and the dearest log cost ${dearest:.4f}"
            )
            log.warning("stopped at the cost cap", extra={"spent_usd": round(spent(), 6)})
            break
        before = spent()
        out.repos[case.id] = case.repo
        by_arm = out.scores.setdefault(case.id, {})
        # The same redaction as ``explain``: line numbers are unchanged, so labels still apply.
        log_, _ = redact_log(normalize(case.text()))
        asks = build_asks(log_, options.arms, options.budget, options.ranker)
        if any(ask.groups for ask in asks.values()):
            out.grouped.add(case.id)
        if any(ask.steps for ask in asks.values()):
            out.named.add(case.id)
        if any(ask.labels is not None for ask in asks.values()):
            out.labelled.add(case.id)
        for arm, ask in asks.items():
            key = ask_key(case, ask, options)
            if key in known:
                # The text and so the answer are the same; whether it holds a label is
                # recomputed, so a corrected label does not need a new answer.
                by_arm[arm] = _relabel(known[key], case, ask)
                out.reused += 1
                continue
            if options.from_journal:
                continue
            try:
                score = _score(case, log_, ask, options, chat)
            except ProviderError as exc:
                out.provider_errors.append(f"{case.id} ({arm}): {str(exc)[:200]}")
                log.warning("provider error", extra={"case": case.id, "arm": arm})
                continue
            known[key] = by_arm[arm] = score
            if journal is not None:
                journal.append(key, case, arm, score)
        dearest = max(dearest, spent() - before)
        if progress is not None:
            progress(_progress(case, number, len(sample), by_arm))
    out.calls = chat.calls
    out.usage = chat.usage
    out.cost_usd = round(spent(), 6) if options.price else None
    return out


def _relabel(score: DiagnosisScore, case: Case, ask: Ask) -> DiagnosisScore:
    in_label = [no for no in score.cited if no in case.label_lines]
    return replace(
        score,
        cited_label=bool(in_label),
        shown_label=bool(ask.shown() & case.label_lines),
        citation_precision=round(len(in_label) / len(score.cited), 4) if score.cited else 0.0,
    )


def _progress(case: Case, number: int, of: int, by_arm: Mapping[str, DiagnosisScore]) -> str:
    def word(s: DiagnosisScore) -> str:
        if s.error:
            return "no usable diagnosis"
        return "cites a labelled line" if s.cited_label else "no labelled line cited"

    answers = "; ".join(f"{arm}: {word(s)}" for arm, s in by_arm.items())
    return f"[{number}/{of}] {case.id}: {answers or 'no answer'}"


@dataclass(frozen=True, slots=True)
class DiagnosisSummary:
    cases: int
    verified_rate: float
    cited_label_rate: float
    shown_label_rate: float
    mean_citation_precision: float
    errors: int
    mean_latency_s: float
    mean_input_tokens: float
    mean_output_tokens: float


def summarise_diagnoses(run: DiagnosisRun, arm: str) -> DiagnosisSummary:
    """One arm's rates, over the logs every arm answered."""
    scored = [run.scores[cid][arm] for cid in run.complete()]
    n = len(scored)
    if not n:
        return DiagnosisSummary(0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0.0)
    return DiagnosisSummary(
        cases=n,
        verified_rate=round(sum(d.verified for d in scored) / n, 4),
        cited_label_rate=round(sum(d.cited_label for d in scored) / n, 4),
        shown_label_rate=round(sum(d.shown_label for d in scored) / n, 4),
        mean_citation_precision=round(sum(d.citation_precision for d in scored) / n, 4),
        errors=sum(1 for d in scored if d.error),
        mean_latency_s=round(sum(d.latency_s for d in scored) / n, 2),
        mean_input_tokens=round(sum(d.input_tokens for d in scored) / n, 1),
        mean_output_tokens=round(sum(d.output_tokens for d in scored) / n, 1),
    )


@dataclass(frozen=True, slots=True)
class CitedDelta:
    """Paired difference (a - b) in the share of logs whose diagnosis cites a labelled line.

    The 95% interval resamples *repositories*, not logs: one project's failures
    look alike, so treating its logs as independent would make the interval too
    narrow. With fewer than ``MIN_REPOS_FOR_INTERVAL`` repositories there is none.
    """

    a: str
    b: str
    cases: int
    repos: int
    only_a: list[str]
    only_b: list[str]
    mean: float
    low: float | None
    high: float | None


def cited_delta(
    run: DiagnosisRun,
    a: str,
    b: str,
    *,
    only: Callable[[str], bool] = lambda _: True,  # which cases to compare on, by id
    samples: int = BOOTSTRAP_SAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> CitedDelta:
    by_repo: dict[str, list[int]] = defaultdict(list)
    only_a: list[str] = []
    only_b: list[str] = []
    for cid in filter(only, run.complete()):
        got_a, got_b = run.scores[cid][a].cited_label, run.scores[cid][b].cited_label
        by_repo[run.repos[cid]].append(int(got_a) - int(got_b))
        if got_a and not got_b:
            only_a.append(cid)
        elif got_b and not got_a:
            only_b.append(cid)
    groups = [(sum(diffs), len(diffs)) for _, diffs in sorted(by_repo.items())]
    n = sum(size for _, size in groups)
    if not n:
        return CitedDelta(a, b, 0, 0, [], [], 0.0, None, None)
    low = high = None
    if len(groups) >= MIN_REPOS_FOR_INTERVAL:
        rng = random.Random(seed)  # noqa: S311 - resampling for a confidence interval
        means: list[float] = []
        for _ in range(samples):
            totals, sizes = zip(*rng.choices(groups, k=len(groups)), strict=True)
            means.append(sum(totals) / sum(sizes))
        means.sort()
        low = round(means[int(0.025 * samples)], 4)
        high = round(means[int(0.975 * samples) - 1], 4)
    return CitedDelta(
        a,
        b,
        cases=n,
        repos=len(groups),
        only_a=only_a,
        only_b=only_b,
        mean=round(sum(total for total, _ in groups) / n, 4),
        low=low,
        high=high,
    )


def arm_pairs(arms: Sequence[str]) -> list[tuple[str, str]]:
    """Each ci-pinpoint arm against each baseline, then ci-pinpoint's arms against each other."""
    ordered = sorted(arms, key=ARM_NAMES.index)
    tools = [a for a in ordered if a not in BASELINE_ARMS]
    pairs = [(t, b) for t in tools for b in ordered if b in BASELINE_ARMS]
    return pairs + [(a, b) for i, a in enumerate(tools) for b in tools[:i]]


def _strata(run: DiagnosisRun) -> dict[str, list[dict[str, Any]]] | None:
    """The differences apart for logs with and without failing-test groups (or step labels)
    to show: only those logs can differ between the arms that add them."""
    kinds: dict[str, Callable[[str], bool]] = {}
    if "pinpoint+groups" in run.arms:
        kinds["without failing-test groups"] = lambda cid: cid not in run.grouped
        kinds["with failing-test groups"] = lambda cid: cid in run.grouped
    if "pinpoint+groups+steps" in run.arms:
        kinds["without step labels"] = lambda cid: cid not in run.labelled
        kinds["with step labels"] = lambda cid: cid in run.labelled
    if not kinds:
        return None
    return {
        kind: [asdict(cited_delta(run, a, b, only=only)) for a, b in arm_pairs(run.arms)]
        for kind, only in kinds.items()
    }


def diagnosis_report(run: DiagnosisRun) -> dict[str, Any]:
    """The JSON form of a run (per-case answers are added to the cases by the caller)."""
    return {
        "arms": {arm: asdict(summarise_diagnoses(run, arm)) for arm in run.arms},
        "deltas": [asdict(cited_delta(run, a, b)) for a, b in arm_pairs(run.arms)],
        "strata": _strata(run),
        "planned": run.planned,
        "complete": len(run.complete()),
        "grouped": sorted(run.grouped),
        "steps_named": len(run.named & set(run.complete())),
        "step_labelled": len(run.labelled & set(run.complete())),
        "provider_errors": run.provider_errors,
        "model_calls": run.calls,
        "answers_reused": run.reused,
        "input_tokens": run.usage.input_tokens,
        "output_tokens": run.usage.output_tokens,
        "cost_usd": run.cost_usd,
        "stopped": run.stopped,
    }
