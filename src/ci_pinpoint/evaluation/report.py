"""JSON and Markdown reports for an evaluation run."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from ci_pinpoint import __version__
from ci_pinpoint.evaluation.dataset import Dataset
from ci_pinpoint.evaluation.diagnosis import DiagnosisRun, diagnosis_report
from ci_pinpoint.evaluation.harness import CaseResult, paired_delta, summarise
from ci_pinpoint.evaluation.strategies import BASELINES

LABELS = {
    "tail": "tail (last lines)",
    "grep": "grep -iE 'error\\|fail'",
    "pinpoint": "ci-pinpoint selection",
    "pinpoint-nofill": "ci-pinpoint, no budget fill",
    "pinpoint+emb": "ci-pinpoint + embeddings",
    "pinpoint+llm": "ci-pinpoint + LLM rerank",
}
ARM_LABELS = {
    "tail": LABELS["tail"],
    "grep": LABELS["grep"],
    "pinpoint": "ci-pinpoint excerpt",
    "pinpoint+groups": "ci-pinpoint excerpt + failing-test groups",
    "pinpoint+groups+steps": "ci-pinpoint excerpt + failing-test groups + step labels",
}


@dataclass(frozen=True, slots=True)
class RunInfo:
    split: str
    budgets: tuple[int, ...]
    main_budget: int
    strategies: tuple[str, ...]
    embedder: str | None = None
    provider: str | None = None
    model: str | None = None
    diagnose_limit: int | None = None
    diagnose_shard: str | None = None
    reranker: str | None = None
    sample: int | None = None
    sample_skip: int = 0
    rerank_stats: dict[str, float] | None = None


def build_report(
    dataset: Dataset,
    results: Sequence[CaseResult],
    info: RunInfo,
    diagnoses: DiagnosisRun | None = None,
) -> dict[str, Any]:
    summary = {
        name: {str(b): asdict(summarise(results, name, b)) for b in info.budgets}
        for name in info.strategies
    }
    tools = [s for s in info.strategies if s not in BASELINES]
    deltas = [
        asdict(paired_delta(results, tool, base, info.main_budget))
        for tool in tools
        for base in info.strategies
        if base in BASELINES
    ]
    # Variants of ci-pinpoint against each other, at every budget: re-ranking
    # matters most when the budget is small.
    variants = [
        asdict(paired_delta(results, a, b, budget))
        for i, a in enumerate(tools)
        for b in tools[:i]
        for budget in info.budgets
    ]
    answers = diagnoses.scores if diagnoses else {}
    return {
        "tool": {"name": "ci-pinpoint", "version": __version__},
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": {
            "name": dataset.name,
            "license": dataset.license,
            "citation": dataset.citation,
            "split": info.split,
            "cases": len(results),
            "unlocated": len(dataset.unlocated),
        },
        "settings": {
            "budgets": list(info.budgets),
            "main_budget": info.main_budget,
            "strategies": list(info.strategies),
            "embedder": info.embedder,
            "provider": info.provider,
            "model": info.model,
            "diagnose_limit": info.diagnose_limit,
            "diagnose_shard": info.diagnose_shard,
            "reranker": info.reranker,
            "sample": info.sample,
            "sample_skip": info.sample_skip,
        },
        "rerank": info.rerank_stats,
        "logs_with_instruction_like_lines": sum(1 for r in results if r.instruction_like_lines),
        "instruction_like_examples": [
            {"case": r.id, "line": no, "text": text}
            for r in results
            for no, text in r.instruction_like_examples
        ][:20],
        "summary": summary,
        "recall_deltas": deltas,
        "variant_deltas": variants,
        "diagnosis": diagnosis_report(diagnoses) if diagnoses else None,
        "unlocated": [asdict(u) for u in dataset.unlocated],
        "cases": [
            {
                "id": r.id,
                "repo": r.repo,
                "split": r.split,
                "language": r.language,
                "raw_lines": r.raw_lines,
                "raw_tokens": r.raw_tokens,
                "label_lines": r.label_lines,
                "requirements": r.requirements,
                "instruction_like_lines": r.instruction_like_lines,
                "scores": {
                    name: {str(b): asdict(s) for b, s in by_budget.items()}
                    for name, by_budget in r.scores.items()
                },
                "diagnosis": {arm: asdict(s) for arm, s in answers.get(r.id, {}).items()} or None,
            }
            for r in results
        ],
    }


def _pct(value: float) -> str:
    return f"{100 * value:.1f}%"


def _cited_delta_markdown(d: dict[str, Any]) -> str:
    interval = (
        f"[{100 * d['low']:+.1f}, {100 * d['high']:+.1f}]"
        if d["low"] is not None
        else "(too few repositories for an interval)"
    )
    return (
        f"- {ARM_LABELS.get(d['a'], d['a'])} vs {ARM_LABELS.get(d['b'], d['b'])}: "
        f"{100 * d['mean']:+.1f} points {interval} on {d['cases']} logs, "
        f"repositories: {d['repos']}; only the first cites one in "
        f"{len(d['only_a'])}, only the second in {len(d['only_b'])}"
    )


def _diagnosis_markdown(report: dict[str, Any]) -> list[str]:
    diag, st = report["diagnosis"], report["settings"]
    shard = f", shard {st['diagnose_shard']}" if st.get("diagnose_shard") else ""
    out = [
        "",
        f"Model diagnosis of {diag['complete']} logs ({st['provider']} / {st['model']}, budget "
        f"{st['main_budget']}{shard}). Every row is the same model, prompt and checks; only the "
        f"lines shown differ. A failed step is named in {diag['steps_named']} logs, in every row"
        + (
            f"; step labels are shown in {diag['step_labelled']} logs:"
            if diag.get("step_labelled")
            else ":"
        ),
        "",
        "| the model is shown | cites a labelled line | a labelled line was shown "
        "| verified diagnosis | citation precision | no usable diagnosis "
        "| mean tokens in / out | mean latency |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for arm, s in diag["arms"].items():
        out.append(
            f"| {ARM_LABELS.get(arm, arm)} | {_pct(s['cited_label_rate'])} "
            f"| {_pct(s['shown_label_rate'])} | {_pct(s['verified_rate'])} "
            f"| {_pct(s['mean_citation_precision'])} | {s['errors']} "
            f"| {s['mean_input_tokens']:.0f} / {s['mean_output_tokens']:.0f} "
            f"| {s['mean_latency_s']:.1f} s |"
        )
    if diag["deltas"]:
        out += [
            "",
            "Paired difference in logs whose diagnosis cites a labelled line (95% bootstrap "
            "interval, resampling repositories):",
            "",
        ]
    out += [_cited_delta_markdown(d) for d in diag["deltas"]]
    for kind, deltas in (diag.get("strata") or {}).items():
        shown = [_cited_delta_markdown(d) for d in deltas if d["cases"]]
        if shown:
            out += ["", f"The same, only on logs {kind}:", "", *shown]
    cost = f", estimated cost ${diag['cost_usd']:.4f}" if diag["cost_usd"] else ""
    out += [
        "",
        f"This run made {diag['model_calls']} model calls ({diag['input_tokens']} tokens in, "
        f"{diag['output_tokens']} out{cost}) and reused {diag['answers_reused']} answers "
        "(recorded earlier, or two rows showing the same text).",
    ]
    missing = diag["planned"] - diag["complete"]
    if missing:
        out.append(
            f"{missing} of {diag['planned']} planned logs have no answer for every row and are "
            f"left out; provider errors: {len(diag['provider_errors'])}."
        )
    if diag["stopped"]:
        out.append(f"Stopped early: {diag['stopped']}.")
    return out


def render_markdown(report: dict[str, Any]) -> str:
    ds = report["dataset"]
    st = report["settings"]
    main = str(st["main_budget"])
    out = [
        f"### ci-pinpoint eval: {ds['name']} ({ds['split']} split, {ds['cases']} logs"
        + (", deterministic sample" if st.get("sample") else "")
        + (f", without the first {st['sample_skip']}" if st.get("sample_skip") else "")
        + ")",
        "",
        f"Token budget {main} per log; every strategy is held to the same budget and the "
        "same token estimate. Recall is the share of the labelled failure lines that are shown.",
        "",
        "| strategy | failure shown | line recall | whole failure shown | precision "
        "| mean tokens | reduction vs raw log |",
        "|---|---|---|---|---|---|---|",
    ]
    for name in st["strategies"]:
        s = report["summary"][name][main]
        out.append(
            f"| {LABELS.get(name, name)} | {_pct(s['hit_rate'])} | {_pct(s['mean_recall'])} "
            f"| {_pct(s['full_recall_rate'])} | {_pct(s['mean_precision'])} "
            f"| {s['mean_tokens']:.0f} | {_pct(s['mean_reduction'])} |"
        )
    if report["recall_deltas"]:
        out += ["", "Paired difference in line recall, 95% bootstrap interval:", ""]
        for d in report["recall_deltas"]:
            out.append(
                f"- {LABELS.get(d['a'], d['a'])} vs {LABELS.get(d['b'], d['b'])}: "
                f"{100 * d['mean']:+.1f} points [{100 * d['low']:+.1f}, {100 * d['high']:+.1f}]"
            )
    budgets = [str(b) for b in st["budgets"]]
    if len(budgets) > 1:
        out += [
            "",
            "Line recall by budget (tokens):",
            "",
            "| strategy | " + " | ".join(budgets) + " |",
            "|---|" + "---|" * len(budgets),
        ]
        for name in st["strategies"]:
            cells = " | ".join(_pct(report["summary"][name][b]["mean_recall"]) for b in budgets)
            out.append(f"| {LABELS.get(name, name)} | {cells} |")
    if report.get("variant_deltas"):
        out += [
            "",
            "Paired difference in line recall between ci-pinpoint variants, by budget "
            "(95% bootstrap interval):",
            "",
        ]
        for d in report["variant_deltas"]:
            out.append(
                f"- {LABELS.get(d['a'], d['a'])} vs {LABELS.get(d['b'], d['b'])} at "
                f"{d['budget']}: {100 * d['mean']:+.1f} points "
                f"[{100 * d['low']:+.1f}, {100 * d['high']:+.1f}]"
            )
    rr = report.get("rerank")
    if rr:
        out += [
            "",
            f"LLM rerank ({st['reranker']}): {rr['calls']:.0f} calls, {rr['failures']:.0f} fell "
            f"back to heuristic order, mean {rr['mean_latency_s']:.1f} s and "
            f"{rr['mean_input_tokens']:.0f} / {rr['mean_output_tokens']:.0f} tokens per call "
            "(logs with fewer than two non-tail candidates need no call).",
        ]
    if report.get("diagnosis"):
        out += _diagnosis_markdown(report)
    out += [
        "",
        f"Labels that could not be matched to their log: {ds['unlocated']} (excluded).",
        "Logs with lines flagged as instruction-like (prompt-injection detector; none of "
        "these logs are known to contain an injection): "
        f"{report.get('logs_with_instruction_like_lines', 0)} of {ds['cases']}.",
        *[
            f"  - `{e['case']}` L{e['line']}: {e['text'][:160]!r}"
            for e in report.get("instruction_like_examples", [])[:10]
        ],
        f"Dataset: {ds['citation'].rstrip('.')}. License: {ds['license']}.",
        f"ci-pinpoint {report['tool']['version']}, {report['created']}.",
    ]
    return "\n".join(out) + "\n"


def to_json(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=False) + "\n"
