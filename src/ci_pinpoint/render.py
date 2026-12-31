"""Render briefs for terminals, Markdown (job summaries, agents) and JSON."""

from __future__ import annotations

import json
from collections.abc import Sequence

from ci_pinpoint.failures import short_test_name
from ci_pinpoint.heuristics import score_text
from ci_pinpoint.models import (
    Accounting,
    Brief,
    ChangeReport,
    CitationStatus,
    DiagnosisResult,
    FailureReport,
    HistoryReport,
)

FORMATS = ("text", "markdown", "json")
MAX_LINE_CHARS = 240
MAX_GROUPS_SHOWN = 5
MAX_NAMES_SHOWN = 3


def _clip(text: str, limit: int = MAX_LINE_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _confidence(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _md_code(text: str) -> str:
    """Inline code that survives backticks in the log line."""
    fence = "``" if "`" in text else "`"
    return f"{fence} {text} {fence}" if fence == "``" else f"`{text}`"


def excerpt_lines(brief: Brief) -> list[str]:
    """The selected lines as ``L<no> text``, with gaps and folded runs marked.

    When passing runs were compared, an error-like line they also printed is marked ``≈``.
    """
    out: list[str] = []
    previous: int | None = None
    seen = set(brief.history.excerpt_seen) if brief.history else None
    if seen:
        out.append("≈ looks like an error, but a passing run of this job printed it too")
    for block in brief.excerpt:
        folded = {e.after: e for e in block.elided}
        for no, text in block.lines:
            if previous is not None and no != previous + 1:
                out.append("    …")
            mark = ("≈" if no in seen else " ") if seen else ""
            out.append(f"L{no:<6}{mark} {_clip(text)}")
            previous = no
            if no in folded:
                e = folded[no]
                out.append(f"{'':7} … {e.count} more line(s) like: {_clip(e.template, 160)}")
                previous = no + e.count
    return out


def _title(brief: Brief) -> str:
    return brief.job_name or brief.source


def _redactions(brief: Brief) -> str | None:
    if not brief.redactions:
        return None
    total = sum(brief.redactions.values())
    kinds = ", ".join(f"{k} x{v}" if v > 1 else k for k, v in brief.redactions.items())
    return f"{total} secret(s) redacted before analysis: {kinds}"


def _untrusted(brief: Brief) -> str:
    listed = ", ".join(f"L{no}" for no in brief.untrusted_lines[:10])
    return f"instruction-like text in the log ({listed}) was treated as data, not evidence"


def _notes(brief: Brief, shape: str) -> list[str]:
    notes = [_redactions(brief), _untrusted(brief) if brief.untrusted_lines else None]
    return [shape.format(note) for note in notes if note]


def _line_list(lines: Sequence[int], total: int) -> str:
    listed = ", ".join(f"L{no}" for no in lines[:5])
    return listed + (f" and {total - 5} more" if total > 5 else "")


def history_lines(report: HistoryReport) -> list[str]:
    """What comparing with passing runs found, in sentences, most important first."""
    runs = len(report.passing_runs)
    same = sum(run.same_commit for run in report.passing_runs)
    head = f"Compared with {runs} passing run(s) of this job" + (
        f" ({same} on the same commit)" if same else ""
    )
    out: list[str] = []
    if report.nothing_new:
        if report.passed_on_same_commit:
            out.append(
                "Nothing in this log is new, and the job passed on the same commit: "
                "likely flaky. Re-run it, and look for a dependence on timing, order or "
                "the network rather than a code change."
            )
        else:
            out.append(
                "No error line in this log is new: every one was also printed by a passing "
                "run. The job may be flaky, or the cause is not in the log (a timeout, a "
                "killed runner, a step that failed without output)."
            )
    elif report.passed_on_same_commit:
        out.append(
            "The job passed on the same commit: unless the new lines are about this change, "
            "the failure may be flaky."
        )
    if report.set_aside or report.new_errors:
        detail = f"{head}: {report.set_aside} error line(s) they also printed were set aside"
        if report.set_aside:
            detail += f" ({_line_list(report.set_aside_lines, report.set_aside)})"
        detail += f"; {report.new_errors} new"
        if report.new_errors:
            detail += f" ({_line_list(report.new_error_lines, report.new_errors)})"
        out.append(detail + ".")
    else:
        out.append(f"{head}: no error lines in the failed log.")
    if report.new_tail_lines and not report.new_errors:
        out.append(
            "New at the end of the failed step: "
            f"{_line_list(report.new_tail_lines, len(report.new_tail_lines))}."
        )
    return out


def history_text(brief: Brief) -> list[str]:
    if brief.history is None:
        return []
    return ["", *[f"  {line}" for line in history_lines(brief.history)]]


def history_markdown(brief: Brief) -> list[str]:
    if brief.history is None:
        return []
    lines = history_lines(brief.history)
    if brief.history.nothing_new:
        return ["", f"> ⚠ **{lines[0]}**", *[f"> {line}" for line in lines[1:]]]
    return ["", *[f"_{line}_" for line in lines]]


def _culprit_path(brief: Brief) -> str | None:
    d = brief.diagnosis
    return d.culprit.path if d is not None and d.culprit is not None else None


def _changes_header(report: ChangeReport) -> str:
    return (
        f"{report.source}: {report.files_changed} file(s), "
        f"+{report.added_lines} -{report.removed_lines}"
    )


def _changes_footer(report: ChangeReport) -> list[str]:
    out: list[str] = []
    if report.files_changed == 0:
        out.append("the diff is empty: nothing changed between the base and HEAD")
    elif not report.suspects:
        out.append(
            f"none of the {report.files_changed} changed file(s) is referenced near the "
            "failure: the cause may be outside this change (a flaky test, the runner or a "
            "service, an earlier commit)"
        )
    else:
        if report.also_referenced:
            more = ", ".join(report.also_referenced[:5])
            out.append(f"{len(report.also_referenced)} more referenced file(s): {more}")
        if report.unreferenced:
            out.append(f"{report.unreferenced} changed file(s) are not referenced by the log")
    if report.build_files:
        out.append("build, dependency or CI files changed: " + ", ".join(report.build_files[:8]))
    return out


def changes_text(brief: Brief) -> list[str]:
    """The suspects section for the terminal (empty without a diff)."""
    report = brief.changes
    if report is None:
        return []
    blamed = _culprit_path(brief)
    out = ["", f"  Changes the log points at ({_changes_header(report)})"]
    for s in report.suspects:
        mark = "  <- the model's pick" if s.path == blamed else ""
        out.append(
            f"    {s.score:5.1f}  {s.path}  {s.status} +{s.added_lines} -{s.removed_lines}{mark}"
        )
        out += [f"           L{e.line} {_clip(e.reason, 160)}" for e in s.evidence[:2]]
    out += [f"    {line}" for line in _changes_footer(report)]
    return out


def changes_markdown(brief: Brief) -> list[str]:
    report = brief.changes
    if report is None:
        return []
    blamed = _culprit_path(brief)
    out = ["", f"**Changes the log points at** ({_changes_header(report)}):", ""]
    for s in report.suspects:
        mark = " ← **the model's pick**" if s.path == blamed else ""
        stats = f"{s.status}, +{s.added_lines} -{s.removed_lines}, score {s.score:.1f}"
        out.append(f"- `{s.path}` ({stats}){mark}")
        out += [f"  - `L{e.line}` {_clip(e.reason, 160)}" for e in s.evidence[:2]]
    out += [f"- _{line}_" for line in _changes_footer(report)]
    return out


def _failures_header(report: FailureReport) -> str:
    causes = (
        "1 cause" if report.distinct_causes == 1 else f"{report.distinct_causes} distinct causes"
    )
    return f"{report.total}, {causes} ({', '.join(report.frameworks)})"


def _names(names: list[str], count: int) -> str:
    shown = [short_test_name(n) for n in names[:MAX_NAMES_SHOWN]]
    more = count - len(shown)
    return ", ".join(shown) + (f", +{more} more" if more > 0 else "")


def failures_text(brief: Brief) -> list[str]:
    """The failing tests grouped by cause, for the terminal (empty when none)."""
    report = brief.failures
    if report is None:
        return []
    out = ["", f"  Failing tests: {_failures_header(report)}"]
    for i, g in enumerate(report.groups[:MAX_GROUPS_SHOWN], 1):
        flag = "  [instruction-like text, data only]" if g.untrusted else ""
        out.append(f"    G{i:<2} {g.count:>3} x L{g.cause_line:<6} {_clip(g.cause, 180)}{flag}")
        out.append(f"              {_names(g.tests, g.count)}")
    hidden = report.distinct_causes - min(len(report.groups), MAX_GROUPS_SHOWN)
    if hidden > 0:
        out.append(f"    … {hidden} more cause(s) in the JSON output")
    return out


def failures_markdown(brief: Brief) -> list[str]:
    report = brief.failures
    if report is None:
        return []
    out = ["", f"**Failing tests:** {_failures_header(report)}", ""]
    for i, g in enumerate(report.groups[:MAX_GROUPS_SHOWN], 1):
        noun = "test" if g.count == 1 else "tests"
        flag = " _(instruction-like text, data only)_" if g.untrusted else ""
        out.append(
            f"- G{i} **{g.count} {noun}** · `L{g.cause_line}` {_md_code(_clip(g.cause, 200))}{flag}"
            f" — {_names(g.tests, g.count)}"
        )
    hidden = report.distinct_causes - min(len(report.groups), MAX_GROUPS_SHOWN)
    if hidden > 0:
        out.append(f"- _{hidden} more cause(s) in the JSON output_")
    return out


def coverage_line(brief: Brief) -> str | None:
    """Which failing-test groups the diagnosis explains, e.g. ``G1: 18 of 19 failing
    tests; not explained: G2 (1)``. None without groups or a diagnosis."""
    d = brief.diagnosis
    if d is None or d.coverage is None:
        return None
    c = d.coverage
    counts = (
        {f"G{i}": g.count for i, g in enumerate(brief.failures.groups, 1)}
        if (brief.failures)
        else {}
    )
    if c.explained:
        text = f"{', '.join(c.explained)}: {c.explained_tests} of {c.total_tests} failing tests"
    else:
        text = f"none of the listed groups ({c.total_tests} failing tests)"
    if c.not_explained:
        missed = ", ".join(f"{gid} ({counts.get(gid, '?')})" for gid in c.not_explained)
        text += f"; not explained: {missed}"
    return text


def _failures_annotation(report: FailureReport | None) -> str:
    if report is None or not report.groups:
        return ""
    top = report.groups[0]
    return (
        f"\nFailing tests: {_failures_header(report)}; largest: {top.count} x "
        f"L{top.cause_line}: {_clip(top.cause, 200)}"
    )


def _format_cost(cost: float | None) -> str:
    if cost is None:
        return "cost n/a"
    if cost == 0:
        return "free"
    if cost < 0.01:
        return f"~${cost:.4f}"
    return f"~${cost:.2f}"


def _accounting_line(acc: Accounting | None) -> str | None:
    """A one-line token and cost summary, or None when no model ran or it used nothing."""
    if acc is None or (acc.input_tokens == 0 and acc.output_tokens == 0):
        return None
    cost = _format_cost(acc.cost_usd)
    suffix = f" ({acc.model})" if acc.cost_usd is None else ""
    return f"model: {acc.input_tokens:,} in / {acc.output_tokens:,} out tokens · {cost}{suffix}"


def _reduction(brief: Brief) -> str:
    s = brief.stats
    text = (
        f"{s.excerpt_tokens:,} of ~{s.raw_tokens:,} tokens "
        f"({s.reduction:.1%} smaller), {len(brief.excerpt)} block(s)"
    )
    if brief.ranked_with:
        text += f", ranked with {brief.ranked_with}"
    if brief.cached:
        text += ", from cache"
    return text


def _frames(frames: Sequence[int]) -> str:
    """``cited frame L12 belongs to`` or ``cited frames L12, L13 belong to``."""
    listed = ", ".join(f"L{no}" for no in frames)
    return (
        f"cited frame {listed} belongs to"
        if len(frames) == 1
        else f"cited frames {listed} belong to"
    )


def _evidence_text(d: DiagnosisResult) -> list[str]:
    """Verified citations, then the exception lines the tool added for cited frames."""
    out: list[str] = []
    if d.citations:
        for c in d.citations:
            mark = "" if c.status is CitationStatus.VERIFIED else "  [line number corrected]"
            out.append(f"    L{c.line:<6} {_clip(c.text, 200)}{mark}")
    else:
        out.append("    none of the model's citations could be verified; treat with care")
    for fx in d.frame_exceptions:
        out.append(f"  + L{fx.line:<6} {_clip(fx.text, 200)}")
        out.append(f"             [added, not cited: the exception {_frames(fx.frames)}]")
    if d.rejected_citations:
        out.append(f"    ({len(d.rejected_citations)} unverifiable citation(s) dropped)")
    return out


def render_text(brief: Brief, *, show_excerpt: bool = False) -> str:
    out = [f"✖ {_title(brief)}"]
    if brief.job_url:
        out.append(f"  {brief.job_url}")
    if brief.failed_steps:
        out.append(f"  failed step: {', '.join(brief.failed_steps)}")
    out += history_text(brief)
    d = brief.diagnosis
    if d is not None:
        diag = d.diagnosis
        out += [
            "",
            f"  {diag.summary}",
            "",
            f"  category    {diag.category.value}",
            f"  confidence  {_confidence(diag.confidence)}",
            f"  model       {d.provider}/{d.model}"
            + ("  (FAKE PROVIDER: not a real diagnosis)" if d.provider == "fake" else ""),
            *([f"  culprit     {d.culprit.path}"] if d.culprit else []),
            *([f"  explains    {line}"] if (line := coverage_line(brief)) else []),
            "",
            "  Root cause",
            *[f"    {line}" for line in diag.root_cause.splitlines()],
            "",
            "  Evidence (checked against the log)",
        ]
        out += _evidence_text(d)
        out += ["", "  Suggested fix", *[f"    {line}" for line in diag.suggested_fix.splitlines()]]
        if d.warnings:
            out += ["", "  ⚠ Warnings", *[f"    - {w}" for w in d.warnings]]
    elif brief.error:
        out += [
            "",
            f"  diagnosis failed: {brief.error}",
            "  showing the selected log lines instead",
        ]
        show_excerpt = True
    else:
        show_excerpt = True
    out += changes_text(brief)
    out += failures_text(brief)
    out += ["", f"  excerpt: {_reduction(brief)}"]
    cost_line = _accounting_line(brief.accounting)
    if cost_line:
        out.append(f"  {cost_line}")
    out += _notes(brief, "  {}")
    if show_excerpt:
        out += ["", *[f"  {line}" for line in excerpt_lines(brief)]]
    return "\n".join(out)


def render_markdown(brief: Brief, *, show_excerpt: bool = True, category_hint: bool = False) -> str:
    """Markdown for job summaries and agents. ``category_hint`` labels the category
    as the model's guess: small models get it wrong far more often than the cause."""
    title = _title(brief)
    out = [f"### ✖ {title}"]
    if brief.job_url:
        out.append(f"[{brief.job_url}]({brief.job_url})")
    out += history_markdown(brief)
    d = brief.diagnosis
    if d is not None:
        diag = d.diagnosis
        fake = " — **fake provider, not a real diagnosis**" if d.provider == "fake" else ""
        out += [
            "",
            f"**{diag.summary}**",
            "",
            f"`{diag.category.value}`{' (category hint)' if category_hint else ''} · "
            f"confidence {_confidence(diag.confidence)} · "
            f"`{d.provider}/{d.model}`{fake}",
            *(["", f"**Likely culprit:** `{d.culprit.path}`"] if d.culprit else []),
            *(["", f"**Explains:** {line}"] if (line := coverage_line(brief)) else []),
            "",
            "**Root cause.** " + diag.root_cause,
            "",
            "**Evidence** (each line checked against the log):",
            "",
        ]
        if d.citations:
            out += [f"- `L{c.line}` {_md_code(_clip(c.text, 200))}" for c in d.citations]
        else:
            out.append("- none of the model's citations could be verified")
        out += [
            f"- `L{fx.line}` {_md_code(_clip(fx.text, 200))} _(added by ci-pinpoint, not "
            f"cited: the exception {_frames(fx.frames)})_"
            for fx in d.frame_exceptions
        ]
        out += ["", "**Suggested fix.** " + diag.suggested_fix]
        if d.warnings:
            out += ["", *[f"> ⚠ {w}" for w in d.warnings]]
    elif brief.error:
        out += ["", f"> diagnosis failed: {brief.error}"]
    out += changes_markdown(brief)
    out += failures_markdown(brief)
    out += ["", f"_Excerpt: {_reduction(brief)}._"]
    cost_line = _accounting_line(brief.accounting)
    if cost_line:
        out.append(f"_{cost_line}._")
    out += _notes(brief, "_{}._")
    if show_excerpt and brief.excerpt:
        out += [
            "",
            "<details><summary>Selected log lines</summary>",
            "",
            "```text",
            *excerpt_lines(brief),
            "```",
            "",
            "</details>",
        ]
    return "\n".join(out)


def _escape_command(text: str, *, prop: bool = False) -> str:
    """Escape a value for a GitHub workflow command (``%``, CR, LF; ``:`` and ``,`` in
    properties), so log text cannot end the command or start another one."""
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if prop:
        text = text.replace(":", "%3A").replace(",", "%2C")
    return text


def github_annotation(brief: Brief) -> str:
    """A ``::notice`` workflow command with the diagnosis (or the excerpt's best line)."""
    title = f"ci-pinpoint: {_title(brief)}"
    d = brief.diagnosis
    if d is not None and d.verified:
        diag = d.diagnosis
        cited = ", ".join(f"L{c.line}" for c in d.citations)
        message = f"{diag.summary}\nEvidence: {cited}"
        if d.frame_exceptions:
            message += "\nException of the cited frames: " + ", ".join(
                f"L{fx.line}: {_clip(fx.text, 160)}" for fx in d.frame_exceptions
            )
        message += f"\nFix: {diag.suggested_fix}"
        if d.culprit is not None:
            message += f"\nLikely culprit: {d.culprit.path}"
        explained = coverage_line(brief)
        if explained:
            message += f"\nExplains {explained}"
        if d.provider == "fake":
            message = "[fake provider, not a real diagnosis] " + message
    elif brief.excerpt:
        # The strongest line of the highest-scoring block (blocks are scored in context,
        # single lines only on their own text).
        # Lines a passing run also printed are the last choice.
        seen = set(brief.history.excerpt_seen) if brief.history else set()
        best = max(brief.excerpt, key=lambda block: block.score)
        no, text = max(
            best.lines,
            key=lambda line: (line[0] not in seen, score_text(line[1])[0], -line[0]),
        )
        message = f"No diagnosis. Strongest error line in the excerpt: L{no}: {_clip(text, 300)}"
        if brief.changes is not None and brief.changes.suspects:
            message += f"\nChanged file the log points at most: {brief.changes.suspects[0].path}"
    else:
        message = "No failure lines found in the log."
    message += _failures_annotation(brief.failures)
    if brief.history is not None:
        message += "\n" + " ".join(history_lines(brief.history))
    return (
        f"::notice title={_escape_command(_clip(title, 120), prop=True)}::"
        f"{_escape_command(_clip(message, 1500))}"
    )


def render(briefs: Sequence[Brief], fmt: str, *, show_excerpt: bool = False) -> str:
    if fmt == "json":
        payload = [b.model_dump(mode="json") for b in briefs]
        return json.dumps(payload[0] if len(payload) == 1 else payload, indent=2)
    if fmt == "markdown":
        return "\n\n".join(render_markdown(b) for b in briefs)
    return "\n\n".join(render_text(b, show_excerpt=show_excerpt) for b in briefs)
