"""The model-level comparison: same model and budget, different lines shown."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ci_pinpoint.cli import run as cli_run
from ci_pinpoint.config import load_settings
from ci_pinpoint.evaluation.dataset import Case, load_manifest
from ci_pinpoint.evaluation.diagnosis import (
    ARM_NAMES,
    DiagnoseOptions,
    DiagnosisRun,
    DiagnosisScore,
    Journal,
    arm_pairs,
    ask_key,
    build_asks,
    cited_delta,
    diagnosis_report,
    diagnosis_sample,
    run_diagnoses,
    summarise_diagnoses,
)
from ci_pinpoint.evaluation.strategies import GrepStrategy, TailStrategy
from ci_pinpoint.heuristics import build_excerpt
from ci_pinpoint.models import RawLog
from ci_pinpoint.normalize import normalize
from ci_pinpoint.pipeline import explain
from ci_pinpoint.pricing import Price
from ci_pinpoint.providers.base import Completion, Message, ProviderError
from ci_pinpoint.providers.fake import FakeChat, ScriptedChat
from ci_pinpoint.redact import redact_log

from .conftest import FIXTURES

ALL_ARMS = tuple(ARM_NAMES)
FAKE = ("--provider", "fake")


@pytest.fixture(scope="module")
def cases() -> tuple[Case, ...]:
    return load_manifest(FIXTURES).cases


class Flaky(FakeChat):
    """Fails the calls whose number (from 1) is listed."""

    def __init__(self, fail: set[int]) -> None:
        super().__init__()
        self.fail = fail
        self.calls = 0

    def complete(
        self,
        messages: Sequence[Message],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        json_mode: bool = False,
        json_schema: Mapping[str, Any] | None = None,
    ) -> Completion:
        self.calls += 1
        if self.calls in self.fail:
            raise ProviderError("503 from the provider")
        return super().complete(messages, json_schema=json_schema)


def _answer(cited: bool, **changes: Any) -> DiagnosisScore:
    return replace(DiagnosisScore(True, cited, True, 1.0, 1, 100, 10, 1.0, cited=(1,)), **changes)


def _run(rows: dict[str, tuple[str, bool, bool]]) -> DiagnosisRun:
    """Rows: case id -> (repository, pinpoint cites a label, tail cites a label)."""
    return DiagnosisRun(
        arms=("pinpoint", "tail"),
        planned=len(rows),
        scores={
            cid: {"pinpoint": _answer(p), "tail": _answer(t)} for cid, (_, p, t) in rows.items()
        },
        repos={cid: repo for cid, (repo, _, _) in rows.items()},
    )


def _untimed(run: DiagnosisRun) -> dict[str, dict[str, DiagnosisScore]]:
    """The answers without their wall-clock time, which differs between two runs."""
    return {
        cid: {arm: replace(s, latency_s=0.0) for arm, s in by_arm.items()}
        for cid, by_arm in run.scores.items()
    }


def test_arms_show_exactly_the_lines_the_selection_eval_scores(cases: tuple[Case, ...]) -> None:
    for case in cases:
        log_, _ = redact_log(normalize(case.text()))
        asks = build_asks(log_, ALL_ARMS, 2000)
        for arm, strategy in (("tail", TailStrategy()), ("grep", GrepStrategy())):
            selection = strategy.select(log_, [2000])[2000]
            assert asks[arm].excerpt.line_numbers() == selection.lines
            assert asks[arm].excerpt.tokens == selection.tokens <= 2000
        assert asks["pinpoint"].excerpt == build_excerpt(log_, 2000)
        assert asks["pinpoint"].groups is None


def test_groups_arm_adds_the_failing_test_groups(cases: tuple[Case, ...]) -> None:
    with_groups = 0
    options = DiagnoseOptions(FakeChat())
    for case in cases:
        log_, _ = redact_log(normalize(case.text()))
        asks = build_asks(log_, ("pinpoint", "pinpoint+groups"), 2000)
        same = ask_key(case, asks["pinpoint"], options) == ask_key(
            case, asks["pinpoint+groups"], options
        )
        assert same == (asks["pinpoint+groups"].groups is None)
        with_groups += not same
    assert 0 < with_groups < len(cases)


def test_unknown_arm() -> None:
    with pytest.raises(ValueError, match="unknown arm 'head'"):
        build_asks(normalize("x\n"), ("head",), 100)


def test_arms_showing_the_same_text_share_one_call(cases: tuple[Case, ...]) -> None:
    run = run_diagnoses(cases, DiagnoseOptions(FakeChat(), limit=6, arms=ALL_ARMS))
    assert len(run.complete()) == 6
    assert run.calls + run.reused == 6 * len(ALL_ARMS)
    assert run.reused > 0  # the fixtures without failing-test groups
    report = diagnosis_report(run)
    assert set(report["arms"]) == set(ALL_ARMS)
    assert report["arms"]["tail"]["shown_label_rate"] == pytest.approx(1 / 6, abs=1e-3)
    assert report["arms"]["pinpoint"]["shown_label_rate"] == 1.0


def test_resume_reuses_answers_and_other_settings_do_not(
    cases: tuple[Case, ...], tmp_path: Path
) -> None:
    journal = Journal(tmp_path / "out" / "diagnoses.jsonl")
    options = DiagnoseOptions(FakeChat(), limit=3, arms=("pinpoint", "tail"))
    first = run_diagnoses(cases, options, journal)
    assert (first.calls, first.reused) == (6, 0)
    again = run_diagnoses(cases, options, journal, resume=True)
    assert (again.calls, again.reused) == (0, 6)
    assert again.scores == first.scores
    # Without --resume the model is asked again, but paid-for answers are never deleted.
    run_diagnoses(cases, options, journal)
    assert len(journal.path.read_text().splitlines()) == 12
    for changed in (
        replace(options, chat=FakeChat("another-model")),
        replace(options, budget=500),
        replace(options, max_output_tokens=512),
        replace(options, repair_attempts=0),
    ):
        assert run_diagnoses(cases, changed, journal, resume=True).reused == 0


def test_shards_merge_to_the_whole_run(cases: tuple[Case, ...], tmp_path: Path) -> None:
    options = DiagnoseOptions(FakeChat(), limit=6, arms=("pinpoint", "tail", "grep"))
    whole = run_diagnoses(cases, options)
    merged = Journal(tmp_path / "merged.jsonl")
    seen: list[str] = []
    for index in range(1, 5):
        part = Journal(tmp_path / f"{index}.jsonl")
        seen += run_diagnoses(cases, replace(options, shard=(index, 4)), part).scores
        merged.path.write_text(
            (merged.path.read_text() if merged.path.exists() else "") + part.path.read_text()
        )
    assert sorted(seen) == sorted(whole.scores)
    no_model = Flaky(fail=set(range(1, 100)))
    result = run_diagnoses(cases, replace(options, chat=no_model, from_journal=True), merged)
    assert no_model.calls == 0
    assert _untimed(result) == _untimed(whole)
    assert [cited_delta(result, *p) for p in arm_pairs(result.arms)] == [
        cited_delta(whole, *p) for p in arm_pairs(whole.arms)
    ]


def test_from_journal_reports_what_is_missing(cases: tuple[Case, ...], tmp_path: Path) -> None:
    journal = Journal(tmp_path / "d.jsonl")
    options = DiagnoseOptions(FakeChat(), limit=6, arms=("pinpoint", "tail"))
    run_diagnoses(cases, replace(options, shard=(1, 2)), journal)
    run = run_diagnoses(cases, replace(options, from_journal=True), journal)
    assert (run.planned, len(run.complete()), run.calls) == (6, 3, 0)


def test_a_torn_journal_line_is_skipped_and_not_extended(
    cases: tuple[Case, ...], tmp_path: Path
) -> None:
    journal = Journal(tmp_path / "d.jsonl")
    options = DiagnoseOptions(FakeChat(), limit=2)
    run_diagnoses(cases, options, journal)
    text = journal.path.read_text()
    journal.path.write_text(text[:-40])  # killed while writing the second answer
    again = run_diagnoses(cases, options, journal, resume=True)
    assert (again.calls, again.reused) == (1, 1)
    assert run_diagnoses(cases, options, journal, resume=True).calls == 0


def test_a_provider_error_leaves_the_log_out_and_is_retried(
    cases: tuple[Case, ...], tmp_path: Path
) -> None:
    journal = Journal(tmp_path / "d.jsonl")
    options = DiagnoseOptions(Flaky({2}), limit=3, arms=("pinpoint", "tail"))
    run = run_diagnoses(cases, options, journal)
    assert len(run.provider_errors) == 1
    assert "503 from the provider" in run.provider_errors[0]
    assert (len(run.scores), len(run.complete())) == (3, 2)
    assert summarise_diagnoses(run, "pinpoint").cases == 2  # paired: both arms or neither
    resumed = run_diagnoses(cases, replace(options, chat=FakeChat()), journal, resume=True)
    assert (resumed.calls, resumed.reused, len(resumed.complete())) == (1, 5, 3)


def test_an_unusable_answer_counts_against_its_arm(cases: tuple[Case, ...]) -> None:
    chat = ScriptedChat(["not json", "still not json"])
    run = run_diagnoses(cases, DiagnoseOptions(chat, limit=1))
    summary = summarise_diagnoses(run, "pinpoint")
    assert (summary.cases, summary.errors, summary.cited_label_rate) == (1, 1, 0.0)
    assert summary.mean_input_tokens == 20  # both attempts were paid for


def test_an_arm_with_nothing_to_show_asks_nothing(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text("make: *** [all] Stop.\n")
    manifest = {"cases": [{"file": "a.log", "anchors": ["Stop."]}]}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    chat = ScriptedChat([])  # any call would raise
    run = run_diagnoses(load_manifest(tmp_path).cases, DiagnoseOptions(chat, arms=("grep",)))
    (by_arm,) = run.scores.values()
    assert by_arm["grep"].error == "no lines to show the model"


def test_cost_cap_stops_between_logs(cases: tuple[Case, ...]) -> None:
    price = Price(1.0, 1.0)
    options = DiagnoseOptions(FakeChat(), limit=6, arms=("pinpoint", "tail"), price=price)
    full = run_diagnoses(cases, options)
    assert full.cost_usd is not None
    assert full.stopped is None
    cap = full.cost_usd * 0.6
    run = run_diagnoses(cases, replace(options, max_cost_usd=cap))
    assert run.stopped is not None
    assert run.cost_usd is not None
    assert 0 < run.cost_usd <= cap
    assert 0 < len(run.scores) < 6
    assert len(run.complete()) == len(run.scores)  # never half a pair
    with pytest.raises(ValueError, match="needs the model's price"):
        run_diagnoses(cases, replace(options, price=None, max_cost_usd=cap))


def test_cited_delta_counts_pairs_and_resamples_repositories() -> None:
    # 40 logs of one repository agree with each other; nine repositories show no difference.
    rows = {f"big/{i}": ("big", True, False) for i in range(40)}
    rows |= {f"r{i}/0": (f"r{i}", True, True) for i in range(9)}
    rows["r9/0"] = ("r9", False, True)
    delta = cited_delta(_run(rows), "pinpoint", "tail")
    assert (delta.cases, delta.repos) == (50, 11)
    assert (len(delta.only_a), delta.only_b) == (40, ["r9/0"])
    assert delta.mean == pytest.approx(39 / 50)
    # Resampling logs would exclude zero; one repository must not carry the result.
    assert delta.low is not None
    assert delta.low <= 0


def test_cited_delta_gives_no_interval_for_few_repositories() -> None:
    delta = cited_delta(
        _run({"a/1": ("a", True, False), "b/1": ("b", True, False)}), "pinpoint", "tail"
    )
    assert (delta.mean, delta.low, delta.high) == (1.0, None, None)
    empty = cited_delta(_run({}), "pinpoint", "tail")
    assert (empty.cases, empty.mean) == (0, 0.0)


def test_arm_pairs_do_not_depend_on_the_order_given() -> None:
    expected = [
        ("pinpoint", "tail"),
        ("pinpoint+groups", "tail"),
        ("pinpoint+groups", "pinpoint"),
    ]
    assert arm_pairs(("pinpoint", "tail", "pinpoint+groups")) == expected
    assert arm_pairs(("pinpoint+groups", "pinpoint", "tail")) == expected


def _cli(tmp_path: Path, *args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    base = ["eval", "--dataset", "manifest", "--data", str(FIXTURES), "--out", str(tmp_path)]
    code = cli_run(
        [*base, "--budgets", "2000", "--jobs", "1", *args], env=env or {}, stdout=out, stderr=err
    )
    return code, out.getvalue(), err.getvalue()


def test_cli_shards_and_merge(tmp_path: Path) -> None:
    ask = ("--diagnose", "6", "--diagnose-arms", "pinpoint,tail", "--provider", "fake")
    journals = []
    for index in (1, 2):
        out = tmp_path / str(index)
        code, text, err = _cli(out, *ask, "--shard", f"{index}/2")
        assert code == 0, err
        assert f"shard {index}/2" in text
        assert "[1/3]" in err
        journals.append((out / "diagnoses.jsonl").read_text())
    merged = tmp_path / "merged"
    merged.mkdir()
    (merged / "diagnoses.jsonl").write_text("".join(journals))
    code, text, err = _cli(merged, *ask, "--from-journal")
    assert code == 0, err
    assert "made 0 model calls" in text
    assert "ci-pinpoint excerpt vs tail (last lines): +66.7 points (too few repo" in text
    report = json.loads((merged / "eval.json").read_text())
    assert report["diagnosis"]["complete"] == report["diagnosis"]["planned"] == 6
    assert all(set(c["diagnosis"]) == {"pinpoint", "tail"} for c in report["cases"])


def test_cli_reports_an_incomplete_merge(tmp_path: Path) -> None:
    code, text, _ = _cli(tmp_path, "--diagnose", "2", "--provider", "fake", "--from-journal")
    assert code == 0
    assert "2 of 2 planned logs have no answer for every row" in text


def test_cli_cost_cap(tmp_path: Path) -> None:
    env = {"CI_PINPOINT_PRICE_IN": "1", "CI_PINPOINT_PRICE_OUT": "1"}
    ask = ("--diagnose", "6", "--provider", "fake", "--max-cost", "0.008")
    code, text, _ = _cli(tmp_path, *ask, env=env)
    assert code == 0
    assert "Stopped early: cost cap" in text
    assert "estimated cost $0.00" in text


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--shard", "1/2"], "--shard needs --diagnose N"),
        (["--resume", "--max-cost", "1"], "--resume, --max-cost needs --diagnose N"),
        (
            [
                "--diagnose",
                "1",
                "--provider",
                "openai",
                "--model",
                "nobody-knows",
                "--max-cost",
                "1",
            ],
            "--max-cost needs a price for nobody-knows",
        ),
    ],
)
def test_cli_usage_errors(args: list[str], message: str, tmp_path: Path) -> None:
    code, _, err = _cli(tmp_path, *args, env={"OPENAI_API_KEY": "placeholder"})
    assert code == 2
    assert message in err


@pytest.mark.parametrize(
    "args",
    [
        ["--shard", "0/2"],
        ["--shard", "3/2"],
        ["--shard", "2"],
        ["--diagnose-arms", "head"],
        ["--diagnose-arms", ","],
        ["--max-cost", "0"],
        ["--max-cost", "nan"],
        ["--max-cost", "lots"],
    ],
)
def test_cli_rejects_bad_values(args: list[str], tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _cli(tmp_path, *args)


class Recorder(FakeChat):
    """Keeps the prompts, with the random fence name replaced."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    def complete(self, messages: Sequence[Message], **kwargs: Any) -> Completion:
        text = "\n".join(m.content for m in messages)
        self.sent.append(re.sub(r"log-[0-9a-f]{8}", "log-X", text))
        return super().complete(messages, **kwargs)


def test_the_shipped_arm_asks_exactly_what_explain_asks(cases: tuple[Case, ...]) -> None:
    ours, theirs = Recorder(), Recorder()
    run = run_diagnoses(cases, DiagnoseOptions(ours, limit=6, arms=("pinpoint+groups",)))
    for cid in run.scores:
        case = next(c for c in cases if c.id == cid)
        explain(RawLog(text=case.text(), source=cid), load_settings(env={}), theirs)
    assert len(ours.sent) == 6
    assert ours.sent == theirs.sent
    assert all("\nSteps that reported an error: " in prompt for prompt in ours.sent)


def test_every_arm_names_the_failed_steps(cases: tuple[Case, ...]) -> None:
    for case in cases:
        asks = build_asks(redact_log(normalize(case.text()))[0], ALL_ARMS, 2000)
        assert len({ask.steps for ask in asks.values()}) == 1
        assert asks["tail"].steps


def test_the_steps_are_part_of_the_question(cases: tuple[Case, ...]) -> None:
    options = DiagnoseOptions(FakeChat())
    ask = build_asks(normalize(cases[0].text()), ("tail",), 500)["tail"]
    keys = {ask_key(cases[0], replace(ask, steps=s), options) for s in ((), ("a",), ("b",))}
    assert len(keys) == 3


def test_a_second_sample_shares_no_log_with_the_first(cases: tuple[Case, ...]) -> None:
    whole = [c.id for c in diagnosis_sample(cases, None)]
    assert len(whole) == len(cases) == 6
    assert [c.id for c in diagnosis_sample(cases, 2)] == whole[:2]
    assert [c.id for c in diagnosis_sample(cases, 3, skip=2)] == whole[2:5]
    assert diagnosis_sample(cases, 3, skip=6) == []


def test_cli_confirms_on_the_logs_outside_the_first_sample(tmp_path: Path) -> None:
    ask = ("--diagnose", "6", "--diagnose-arms", "pinpoint+groups,tail", "--provider", "fake")
    seen = []
    for name, sample in (("first", ("--sample", "2")), ("second", ("--sample-skip", "2"))):
        code, text, err = _cli(tmp_path / name, *ask, *sample)
        assert code == 0, err
        report = json.loads((tmp_path / name / "eval.json").read_text())
        assert report["diagnosis"]["complete"] == len(report["cases"])
        seen.append({c["id"] for c in report["cases"]})
    assert "4 logs, without the first 2)" in text
    assert (len(seen[0]), len(seen[1]), seen[0] & seen[1]) == (2, 4, set())
    code, _, err = _cli(tmp_path, "--sample-skip", "6")
    assert code == 2
    assert "no labelled logs" in err


def test_logs_with_several_failing_tests_are_also_reported_apart(
    cases: tuple[Case, ...], tmp_path: Path
) -> None:
    arms = ("pinpoint+groups", "tail")
    run = run_diagnoses(cases, DiagnoseOptions(FakeChat(), limit=6, arms=arms))
    strata = diagnosis_report(run)["strata"]
    sizes = {kind: deltas[0]["cases"] for kind, deltas in strata.items()}
    assert sizes == {
        "without failing-test groups": 6 - len(run.grouped),
        "with failing-test groups": len(run.grouped),
    }
    assert 0 < len(run.grouped) < 6
    _, text, _ = _cli(tmp_path, "--diagnose", "6", "--diagnose-arms", ",".join(arms), *FAKE)
    assert "The same, only on logs without failing-test groups:" in text
    # Without that arm nobody looked for groups, so there is nothing to tell apart.
    plain = run_diagnoses(cases, DiagnoseOptions(FakeChat(), limit=6, arms=("pinpoint", "tail")))
    assert diagnosis_report(plain)["strata"] is None


def test_the_interval_does_not_depend_on_the_seed() -> None:
    rows = {
        f"r{repo}/{i}": (f"r{repo}", (repo * 7 + i) % 3 > 0, (repo * 5 + i) % 2 > 0)
        for repo in range(40)
        for i in range(1 + repo % 8)
    }
    run = _run(rows)
    lows = [cited_delta(run, "pinpoint", "tail", seed=seed).low for seed in range(4)]
    assert all(low is not None for low in lows)
    assert max(low or 0 for low in lows) - min(low or 0 for low in lows) < 0.005
