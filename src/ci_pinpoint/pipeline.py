"""Wire the stages together for one raw log."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from ci_pinpoint.cache import BriefCache, brief_key
from ci_pinpoint.changes import Changes, rank_suspects
from ci_pinpoint.changes.prompt import render_changes
from ci_pinpoint.config import Settings
from ci_pinpoint.diagnose import DiagnosisFailedError, diagnose
from ci_pinpoint.diagnose.groups import GROUPS_PROMPT_VERSION, groups_prompt
from ci_pinpoint.diagnose.prompt import CHANGES_PROMPT_VERSION, PROMPT_VERSION
from ci_pinpoint.failures import failure_report
from ci_pinpoint.heuristics import SEED_THRESHOLD, excerpt_and_context, failed_step_tails
from ci_pinpoint.history import Baseline, PassingRun, build_baseline, history_report
from ci_pinpoint.injection import flag_lines
from ci_pinpoint.models import (
    Accounting,
    Brief,
    ElisionOut,
    Excerpt,
    ExcerptBlockOut,
    LogStats,
    NormalizedLog,
    RawLog,
    TokenUsage,
)
from ci_pinpoint.normalize import normalize
from ci_pinpoint.pricing import price_for
from ci_pinpoint.providers.base import ChatModel, ProviderError
from ci_pinpoint.redact import redact_log, redact_name
from ci_pinpoint.rerank import PROMPT_VERSION as RERANK_PROMPT_VERSION
from ci_pinpoint.rerank import NamedRanker, ranker_usage
from ci_pinpoint.steps import STEP_LABELS_VERSION, failed_steps, step_labels
from ci_pinpoint.telemetry import get_telemetry
from ci_pinpoint.tokens import estimate_lines_tokens

log = logging.getLogger(__name__)

# Part of the cache key. Raised when job or step names are handled differently: briefs
# cached before version 2 can hold a secret in a step name and must not be served, and
# version 3 names Travis steps after their command and bounds names in the prompt.
NAMES_VERSION = 3


def _stats(normalized: NormalizedLog, excerpt: Excerpt) -> LogStats:
    return LogStats(
        raw_lines=len(normalized.lines),
        raw_tokens=estimate_lines_tokens(line.text for line in normalized.lines),
        excerpt_tokens=excerpt.tokens,
        sections=len(normalized.sections),
        failed_sections=[s.title for s in normalized.sections if s.has_error],
    )


def _blocks_out(excerpt: Excerpt) -> list[ExcerptBlockOut]:
    return [
        ExcerptBlockOut(
            start=b.start,
            end=b.end,
            score=b.score,
            signals=list(b.signals),
            lines=[(line.no, line.text) for line in b.lines],
            elided=[
                ElisionOut(after=e.after, count=e.count, template=e.template) for e in b.elided
            ],
        )
        for b in excerpt.blocks
    ]


def _cache_key(
    raw: RawLog,
    settings: Settings,
    chat: ChatModel,
    ranker: NamedRanker | None,
    changes: Changes | None,
    *,
    baseline: Baseline | None = None,
) -> str:
    parts: dict[str, object] = {}
    if baseline is not None:  # left out without one, so entries stored before stay valid
        parts["history"] = baseline.digest
    if changes is not None:
        # Same log, different diff: a different question. Kept out of the key
        # without a diff so existing cache entries stay valid.
        parts = {"diff": changes.digest, "changes_prompt": CHANGES_PROMPT_VERSION}
    if settings.test_groups:
        # Groups are shown only for logs with two or more failing tests, but the
        # key cannot know that before the log is read. With the setting off the
        # key is the one entries were stored under before groups existed.
        parts["groups_prompt"] = GROUPS_PROMPT_VERSION
    if settings.step_labels:  # left out when off, so entries stored before stay valid
        parts["step_labels"] = STEP_LABELS_VERSION
    return brief_key(
        raw.text,
        {
            **parts,
            "budget": settings.budget_tokens,
            "provider": chat.provider,
            "model": chat.model,
            "prompt": PROMPT_VERSION,
            "rerank_prompt": RERANK_PROMPT_VERSION,
            "embedder": ranker.model if ranker else None,
            "max_output_tokens": settings.max_output_tokens,
            "repair_attempts": settings.repair_attempts,
            "failed_steps": list(raw.failed_steps),
            "redact": settings.redact,
            "names": NAMES_VERSION,
        },
    )


def _accounting(
    chat: ChatModel | None, usage: TokenUsage, env: Mapping[str, str]
) -> Accounting | None:
    """Tokens and estimated cost for the model work, or None without a model."""
    if chat is None:
        return None
    price = price_for(chat.provider, chat.model, env)
    return Accounting(
        provider=chat.provider,
        model=chat.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cost_usd=price.cost(usage) if price is not None else None,
    )


def explain(
    raw: RawLog,
    settings: Settings,
    chat: ChatModel | None,
    *,
    ranker: NamedRanker | None = None,
    cache: BriefCache | None = None,
    env: Mapping[str, str] | None = None,
    changes: Changes | None = None,
    baseline: Baseline | None = None,
) -> Brief:
    """Normalise, select an excerpt and (if a model is given) diagnose one log.

    With ``baseline`` (passing runs of the same job, see :func:`passing_baseline`),
    lines those runs also printed are set aside before selection, and the brief
    reports how many error lines are new.

    With ``changes`` (the diff that was built), the changed files the log points
    at are ranked, and the model sees the top ones and may blame one. With a
    cache, a verified diagnosis of the same log under the same settings is
    returned without calling any model.
    """
    env = os.environ if env is None else env
    telemetry = get_telemetry()
    key = (
        _cache_key(raw, settings, chat, ranker, changes, baseline=baseline)
        if cache and chat
        else None
    )
    if cache and key:
        hit = cache.get(key)
        if hit is not None:
            log.info("brief served from cache", extra={"source": raw.source})
            return hit.model_copy(
                update={"cached": True, "source": raw.source, "job_url": raw.job_url}
            )

    with telemetry.stage("normalize", source=raw.source):
        normalized = normalize(raw.text)
        redactions: dict[str, int] = {}
        if settings.redact:
            # CI systems name a step after its command, so names can hold secrets too.
            raw = replace(
                raw,
                job_name=redact_name(raw.job_name) if raw.job_name else raw.job_name,
                failed_steps=tuple(redact_name(step) for step in raw.failed_steps),
            )
            normalized, redactions = redact_log(normalized)
            if redactions:
                log.warning(
                    "secrets redacted from the log",
                    extra={"source": raw.source, "redactions": redactions},
                )
    with telemetry.stage("select", source=raw.source, budget_tokens=settings.budget_tokens):
        rerank_before = ranker_usage(ranker)
        excerpt, ctx = excerpt_and_context(
            normalized, settings.budget_tokens, ranker, seen=baseline
        )
        rerank_usage = ranker_usage(ranker) - rerank_before
    history = (
        history_report(
            ctx.ordered,
            baseline,
            (line.no for block in excerpt.blocks for line in block.lines),
            seed_threshold=SEED_THRESHOLD,
            tail=(line for tail in failed_step_tails(normalized) for line in tail),
        )
        if baseline is not None
        else None
    )
    stats = _stats(normalized, excerpt)
    with telemetry.stage("failures", source=raw.source):
        failures = failure_report(normalized)
    report = None
    if changes is not None:
        with telemetry.stage("link", source=raw.source, files=len(changes.files)):
            report = rank_suspects(changes, normalized, excerpt)
    brief = Brief(
        source=raw.source,
        job_name=raw.job_name,
        job_url=raw.job_url,
        failed_steps=list(raw.failed_steps) or failed_steps(normalized),
        stats=stats,
        excerpt=_blocks_out(excerpt),
        diagnosis=None,
        ranked_with=ranker.model if ranker and ranker.error is None else None,
        redactions=redactions,
        untrusted_lines=sorted(
            flag_lines(line for block in excerpt.blocks for line in block.lines)
        ),
        accounting=_accounting(chat, rerank_usage, env),
        changes=report,
        failures=failures,
        history=history,
    )
    log.info(
        "excerpt selected",
        extra={
            "source": raw.source,
            "raw_tokens": brief.stats.raw_tokens,
            "excerpt_tokens": excerpt.tokens,
            "blocks": len(excerpt.blocks),
            "candidates": excerpt.candidates,
            "ranked_with": brief.ranked_with,
            "failing_tests": failures.total if failures else 0,
            "set_aside": history.set_aside if history else None,
            "new_errors": history.new_errors if history else None,
        },
    )
    if chat is None or not excerpt.blocks:
        telemetry.record_brief(brief)
        return brief
    with telemetry.stage("diagnose", source=raw.source, provider=chat.provider, model=chat.model):
        try:
            result = diagnose(
                chat,
                normalized,
                excerpt,
                source=raw.source,
                job_name=raw.job_name,
                failed_steps=brief.failed_steps,
                max_output_tokens=settings.max_output_tokens,
                repair_attempts=settings.repair_attempts,
                changes=render_changes(report, changes) if report and changes else None,
                groups=(
                    groups_prompt(failures, normalized.by_number())
                    if settings.test_groups
                    else None
                ),
                step_labels=step_labels(normalized) if settings.step_labels else None,
            )
        except (ProviderError, DiagnosisFailedError) as exc:
            brief = brief.model_copy(update={"error": str(exc)})
            telemetry.record_brief(brief)
            return brief
    accounting = _accounting(chat, result.usage + rerank_usage, env)
    brief = brief.model_copy(update={"diagnosis": result, "accounting": accounting})
    telemetry.record_brief(brief)
    if cache and key and result.verified:
        cache.put(key, brief)
    return brief


def explain_all(
    raws: Sequence[RawLog],
    settings: Settings,
    chat: ChatModel | None,
    *,
    ranker: NamedRanker | None = None,
    cache: BriefCache | None = None,
    env: Mapping[str, str] | None = None,
    changes: Changes | None = None,
    baselines: Mapping[str, Baseline] | None = None,
) -> list[Brief]:
    """Diagnose several jobs, concurrently when ``settings.concurrency`` allows.

    The jobs are independent, so each runs on its own thread; the returned
    briefs keep the order of ``raws``. One job, or a concurrency of 1, runs
    inline. A failing job still returns a brief (with ``error`` set), so one bad
    job never sinks the batch. ``baselines`` maps a log's source to the passing
    runs it is compared with.
    """
    baselines = baselines or {}
    workers = min(settings.concurrency, len(raws))
    if workers <= 1:
        return [
            explain(
                raw,
                settings,
                chat,
                ranker=ranker,
                cache=cache,
                env=env,
                changes=changes,
                baseline=baselines.get(raw.source),
            )
            for raw in raws
        ]
    results: list[Brief | None] = [None] * len(raws)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ci-pinpoint") as pool:
        futures = {
            pool.submit(
                explain,
                raw,
                settings,
                chat,
                ranker=ranker,
                cache=cache,
                env=env,
                changes=changes,
                baseline=baselines.get(raw.source),
            ): i
            for i, raw in enumerate(raws)
        }
        for future, index in futures.items():
            results[index] = future.result()
    return [brief for brief in results if brief is not None]


def passing_baseline(passing: Sequence[tuple[PassingRun, str]], settings: Settings) -> Baseline:
    """Normalise (and redact, like the failed log) passing runs' logs into a baseline.

    Redaction comes first so a redacted secret matches its placeholder in the failed log.
    """
    logs = []
    for run, text in passing:
        normalized = normalize(text)
        if settings.redact:
            normalized, _ = redact_log(normalized)
        logs.append((run, normalized))
    return build_baseline(logs)
