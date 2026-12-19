"""Stage 2: ask a model for a structured diagnosis, repair it if needed, verify it."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping

from ci_pinpoint.changes.prompt import ChangesPrompt, resolve_culprit
from ci_pinpoint.diagnose.citations import UNTRUSTED_REASON, verify_citations
from ci_pinpoint.diagnose.frames import frame_exceptions
from ci_pinpoint.diagnose.groups import GroupsPrompt, resolve_coverage
from ci_pinpoint.diagnose.parse import DiagnosisParseError, parse_diagnosis, salvage_diagnosis
from ci_pinpoint.diagnose.prompt import (
    CHANGES_SCHEMA,
    DIAGNOSIS_SCHEMA,
    build_messages,
    repair_message,
    with_groups,
)
from ci_pinpoint.diagnose.runaway import describe, find_runaway
from ci_pinpoint.injection import INJECTED_CONFIDENCE_CAP, check_output, flag_lines
from ci_pinpoint.models import (
    Culprit,
    Diagnosis,
    DiagnosisResult,
    Excerpt,
    LogLine,
    NormalizedLog,
    RejectedCitation,
    TokenUsage,
    VerifiedCitation,
)
from ci_pinpoint.providers.base import ChatModel, Completion, Message

log = logging.getLogger(__name__)


def _culprit(answer: str | None, changes: ChangesPrompt) -> tuple[Culprit | None, list[str]]:
    """The listed change the model blamed, and warnings about the changes it saw."""
    culprit, warning = resolve_culprit(answer, changes.ids)
    warnings = [warning] if warning else []
    if changes.withheld:
        warnings.append(
            f"{changes.withheld} changed line(s) read like instructions to an AI model "
            "and were withheld from it"
        )
    return culprit, warnings


def _result(
    diagnosis: Diagnosis,
    verified: list[VerifiedCitation],
    rejected: list[RejectedCitation],
    *,
    lines: Mapping[int, LogLine],
    shown: set[int],
    flagged: set[int],
    changes: ChangesPrompt | None,
    groups: GroupsPrompt | None,
    cut_off: bool,
    model: str,
    provider: str,
    attempts: int,
    usage: TokenUsage,
    latency_s: float,
) -> DiagnosisResult:
    """The checked answer: injection guard, warnings and the culprit."""
    if rejected:
        log.info("citations rejected", extra={"rejected": len(rejected), "verified": len(verified)})
    check = check_output(diagnosis, lines, flagged, shown)
    if check.injection_suspected and (diagnosis.confidence or 0) > INJECTED_CONFIDENCE_CAP:
        diagnosis = diagnosis.model_copy(update={"confidence": INJECTED_CONFIDENCE_CAP})
    warnings = list(check.warnings)
    if cut_off:
        warnings.append(
            "the model's reply was cut off before it ended; its complete part was kept "
            f"({len(diagnosis.citations)} citation(s) finished)"
        )
    if any(r.reason == UNTRUSTED_REASON for r in rejected):
        warnings.append("the model cited instruction-like log lines; those citations were dropped")
    culprit = None
    if changes is not None:
        culprit, more = _culprit(diagnosis.culprit, changes)
        warnings += more
    coverage = None
    if groups is not None:
        coverage, more = resolve_coverage(diagnosis.explains, groups)
        warnings += more
    if warnings:
        log.warning("diagnosis warnings", extra={"warnings": warnings})
    return DiagnosisResult(
        diagnosis=diagnosis,
        citations=verified,
        rejected_citations=rejected,
        model=model,
        provider=provider,
        attempts=attempts,
        usage=usage,
        latency_s=latency_s,
        warnings=warnings,
        culprit=culprit,
        coverage=coverage,
        frame_exceptions=frame_exceptions(verified, lines, flagged),
    )


def _unparsed(completion: Completion, error: str, max_output_tokens: int) -> tuple[str, str]:
    """The repair hint for a reply that did not parse, and what to echo back.

    A reply that ran away (the same text repeated until the output limit) gets
    a hint naming the field and the repeated text, and the echo stops after its
    first occurrence: showing a model its own loop invites it to continue it
    (in the 2026-11-30 real-model run, the repair of a looping citation looped
    on the same text again).
    """
    text = completion.text
    loop = find_runaway(text) if completion.cut_off else None
    if loop is not None:
        hint = (
            f"{describe(text, loop)}; write each field once, keep the texts short and cite "
            "at most 5 lines, each copied once"
        )
        log.warning(
            "model reply ran away",
            extra={"loop": describe(text, loop), "unit": loop.unit[:200], "at": loop.start},
        )
        return hint, text[: loop.first_end]
    if completion.cut_off:
        error += f" (stopped at the {max_output_tokens}-token output limit)"
    return error, text[:4000]


class DiagnosisFailedError(RuntimeError):
    """The model never produced a usable diagnosis."""


def diagnose(
    chat: ChatModel,
    log_: NormalizedLog,
    excerpt: Excerpt,
    *,
    source: str,
    job_name: str | None = None,
    failed_steps: list[str] | None = None,
    max_output_tokens: int = 1024,
    repair_attempts: int = 1,
    changes: ChangesPrompt | None = None,
    groups: GroupsPrompt | None = None,
    point_at_strongest: bool = False,
) -> DiagnosisResult:
    flagged = flag_lines(line for block in excerpt.blocks for line in block.lines)
    if flagged:
        log.warning(
            "instruction-like text in the log",
            extra={"source": source, "lines": sorted(flagged)[:20]},
        )
    messages: list[Message] = build_messages(
        excerpt,
        source=source,
        job_name=job_name,
        failed_steps=failed_steps or [],
        flagged=flagged,
        changes=changes.text if changes and changes.ids else None,
        groups=groups.text if groups else None,
        pointers=(
            [no for no in excerpt.strongest if no not in flagged] if point_at_strongest else ()
        ),
    )
    with_changes = bool(changes and changes.ids)
    schema = CHANGES_SCHEMA if with_changes else DIAGNOSIS_SCHEMA
    if groups is not None:
        schema = with_groups(schema, list(groups.ids))
    usage = TokenUsage()
    started = time.perf_counter()
    lines = log_.by_number()
    # Cause lines shown with the failing-test groups are evidence the model saw.
    shown = excerpt.line_numbers() | set(groups.lines if groups else ())
    last_error = ""
    model_name = chat.model
    for attempt in range(1, repair_attempts + 2):
        completion = chat.complete(
            messages,
            max_tokens=max_output_tokens,
            temperature=0.0,
            json_mode=True,
            json_schema=schema,
        )
        usage = usage + completion.usage
        model_name = completion.model
        cut_off = False
        echo = completion.text[:4000]
        diagnosis: Diagnosis | None
        try:
            diagnosis = parse_diagnosis(completion.text)
        except DiagnosisParseError as exc:
            last_error, echo = _unparsed(completion, str(exc), max_output_tokens)
            log.warning(
                "model reply did not parse",
                extra={
                    "attempt": attempt,
                    "error": last_error,
                    "reply": completion.text[:600],
                    # Where a reply was cut off shows what ran away (a repeated
                    # citation, a pasted diff), which the head alone does not.
                    "reply_tail": completion.text[-300:] if len(completion.text) > 600 else "",
                },
            )
            diagnosis = salvage_diagnosis(completion.text)
            cut_off = diagnosis is not None
        if diagnosis is not None:
            verified, rejected = verify_citations(diagnosis.citations, lines, shown, flagged)
            # A cut-off reply is kept only with evidence that checks out; otherwise
            # the model gets the usual repair request.
            if verified or (attempt > repair_attempts and not cut_off):
                return _result(
                    diagnosis,
                    verified,
                    rejected,
                    lines=lines,
                    shown=shown,
                    flagged=flagged,
                    changes=changes if with_changes else None,
                    groups=groups,
                    cut_off=cut_off,
                    model=model_name,
                    provider=chat.provider,
                    attempts=attempt,
                    usage=usage,
                    latency_s=round(time.perf_counter() - started, 3),
                )
            if not cut_off:
                last_error = "none of the citations match the log: " + "; ".join(
                    f"L{r.line} ({r.reason})" for r in rejected[:3]
                )
        log.warning(
            "diagnosis unusable, asking for a repair",
            extra={"attempt": attempt, "error": last_error},
        )
        messages = [
            *messages,
            Message("assistant", echo),
            repair_message(last_error),
        ]
    raise DiagnosisFailedError(
        f"{chat.provider}/{model_name} gave no usable diagnosis after "
        f"{repair_attempts + 1} attempt(s): {last_error}"
    )
