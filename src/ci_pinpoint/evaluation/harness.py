"""Run strategies over a labelled dataset and score them.

Per case, strategy and budget:

* **hit**: at least one labelled line is shown, i.e. the reader is pointed at
  the failure at all.
* **recall**: the share of label requirements met (for LogChunks, the share of
  the failure chunk's lines that are shown).
* **precision**: the share of shown, non-blank lines that are labelled. A fixed
  budget is usually larger than the chunk, so this is low for every strategy;
  it shows how much of the budget is spent on the failure itself.
* **tokens**: the size of what is shown, and the reduction from the raw log.

No model is involved here; :mod:`ci_pinpoint.evaluation.diagnosis` scores what a
model makes of the lines.
"""

from __future__ import annotations

import random
import statistics
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

from ci_pinpoint.evaluation.dataset import Case
from ci_pinpoint.evaluation.strategies import PinpointStrategy, Selection, Strategy
from ci_pinpoint.injection import flag_lines
from ci_pinpoint.models import NormalizedLog
from ci_pinpoint.normalize import normalize
from ci_pinpoint.tokens import estimate_lines_tokens

BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = 7


@dataclass(frozen=True, slots=True)
class Score:
    hit: bool
    recall: float
    precision: float
    tokens: int
    shown: int


@dataclass(slots=True)
class CaseResult:
    id: str
    repo: str
    split: str
    language: str | None
    raw_lines: int
    raw_tokens: int
    label_lines: int
    requirements: int
    instruction_like_lines: int = 0
    instruction_like_examples: list[tuple[int, str]] = field(default_factory=list)
    scores: dict[str, dict[int, Score]] = field(default_factory=dict)


def score(case: Case, log_: NormalizedLog, selection: Selection) -> Score:
    nonblank = {line.no for line in log_.lines if line.text.strip()}
    shown = selection.lines & nonblank
    met = sum(1 for requirement in case.requirements if requirement & selection.lines)
    recall = met / len(case.requirements) if case.requirements else 0.0
    precision = len(shown & case.label_lines) / len(shown) if shown else 0.0
    return Score(
        hit=met > 0,
        recall=round(recall, 4),
        precision=round(precision, 4),
        tokens=selection.tokens,
        shown=len(shown),
    )


def evaluate_case(case: Case, strategies: Sequence[Strategy], budgets: Sequence[int]) -> CaseResult:
    log_ = normalize(case.text())
    result = CaseResult(
        id=case.id,
        repo=case.repo,
        split=case.split,
        language=case.language,
        raw_lines=len(log_.lines),
        raw_tokens=estimate_lines_tokens(line.text for line in log_.lines),
        label_lines=len(case.label_lines),
        requirements=len(case.requirements),
    )
    flagged = sorted(flag_lines(log_.lines))
    result.instruction_like_lines = len(flagged)
    by_no = {line.no: line.text for line in log_.lines}
    result.instruction_like_examples = [(no, by_no[no][:200]) for no in flagged[:3]]
    for strategy in strategies:
        selections = strategy.select(log_, budgets)
        result.scores[strategy.name] = {b: score(case, log_, selections[b]) for b in budgets}
    return result


def _evaluate_one(args: tuple[Case, Sequence[Strategy], Sequence[int]]) -> CaseResult:
    return evaluate_case(*args)


def run(
    cases: Sequence[Case],
    strategies: Sequence[Strategy],
    budgets: Sequence[int],
    *,
    jobs: int = 1,
) -> list[CaseResult]:
    """Score every strategy on every case; model-free strategies may run in parallel."""
    parallel = jobs > 1 and all(
        not isinstance(s, PinpointStrategy) or s.ranker is None for s in strategies
    )
    work = [(case, strategies, budgets) for case in cases]
    if parallel:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            return list(pool.map(_evaluate_one, work, chunksize=4))
    return [_evaluate_one(item) for item in work]


@dataclass(frozen=True, slots=True)
class Summary:
    cases: int
    hit_rate: float
    mean_recall: float
    full_recall_rate: float
    mean_precision: float
    mean_tokens: float
    median_tokens: float
    mean_reduction: float


def summarise(results: Sequence[CaseResult], strategy: str, budget: int) -> Summary:
    rows = [(r, r.scores[strategy][budget]) for r in results if strategy in r.scores]
    if not rows:
        return Summary(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    n = len(rows)
    return Summary(
        cases=n,
        hit_rate=round(sum(s.hit for _, s in rows) / n, 4),
        mean_recall=round(sum(s.recall for _, s in rows) / n, 4),
        full_recall_rate=round(sum(s.recall >= 1.0 for _, s in rows) / n, 4),
        mean_precision=round(sum(s.precision for _, s in rows) / n, 4),
        mean_tokens=round(sum(s.tokens for _, s in rows) / n, 1),
        median_tokens=float(statistics.median(s.tokens for _, s in rows)),
        mean_reduction=round(
            sum(1 - s.tokens / r.raw_tokens if r.raw_tokens else 0.0 for r, s in rows) / n, 4
        ),
    )


@dataclass(frozen=True, slots=True)
class Delta:
    """Paired difference in mean recall (a - b) with a bootstrap 95% interval."""

    a: str
    b: str
    budget: int
    mean: float
    low: float
    high: float


def paired_delta(
    results: Sequence[CaseResult],
    a: str,
    b: str,
    budget: int,
    *,
    samples: int = BOOTSTRAP_SAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> Delta:
    diffs = [
        r.scores[a][budget].recall - r.scores[b][budget].recall
        for r in results
        if a in r.scores and b in r.scores
    ]
    if not diffs:
        return Delta(a, b, budget, 0.0, 0.0, 0.0)
    rng = random.Random(seed)  # noqa: S311 - resampling for a confidence interval
    n = len(diffs)
    means = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(samples))
    return Delta(
        a,
        b,
        budget,
        mean=round(sum(diffs) / n, 4),
        low=round(means[int(0.025 * samples)], 4),
        high=round(means[int(0.975 * samples) - 1], 4),
    )
