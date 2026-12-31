from __future__ import annotations

import gzip
import io
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from ci_pinpoint.cli import EXIT_OK, EXIT_USAGE, run
from ci_pinpoint.config import ConfigError, Settings, load_settings
from ci_pinpoint.heuristics import (
    SEED_THRESHOLD,
    build_excerpt,
    excerpt_and_context,
    failed_step_tails,
    score_lines,
)
from ci_pinpoint.history import (
    PassingRun,
    build_baseline,
    history_report,
    line_key,
)
from ci_pinpoint.ingest import SourceError, load_passing
from ci_pinpoint.ingest.github import GitHubActionsClient, find_passing_jobs
from ci_pinpoint.models import Brief, RawLog
from ci_pinpoint.normalize import normalize
from ci_pinpoint.pipeline import _cache_key, explain, passing_baseline
from ci_pinpoint.providers.fake import FakeChat
from ci_pinpoint.render import excerpt_lines, github_annotation, render

HISTORY = Path(__file__).parent / "fixtures" / "history"

NOISE = [
    "Could not find file: /home/runner/work/app/app/uv.toml",
    "npm WARN deprecated glob@7.2.3: Glob versions prior to v9 are no longer supported",
    "Error: could not save cache entry, another job may be creating it",
]
CAUSE = "FAILED tests/test_parse.py::test_range - AssertionError: assert 41 == 42"


def _log(lines: list[str], *, failed: bool = True) -> str:
    body = [f"2026-12-01T10:00:{i % 60:02d}.0000000Z {text}" for i, text in enumerate(lines)]
    if failed:
        body.append("2026-12-01T10:01:00.0000000Z ##[error]Process completed with exit code 1.")
    return "\n".join(body) + "\n"


def _filler(n: int, prefix: str = "step") -> list[str]:
    return [f"{prefix} output line {i} with some ordinary words in it" for i in range(n)]


def _baseline(*texts: str, same_commit: bool = False) -> Any:
    return build_baseline(
        (PassingRun(source=f"passing-{i}", same_commit=same_commit), normalize(text))
        for i, text in enumerate(texts)
    )


def _gz(name: str) -> str:
    return gzip.decompress((HISTORY / name).read_bytes()).decode("utf-8", errors="replace")


# --- matching -----------------------------------------------------------------------


def test_line_key_masks_what_changes_between_runs() -> None:
    a = line_key("Downloaded 117536 bytes in 0.6s from cache 0b652cf2c0a4 at 13:01:24")
    b = line_key("Downloaded 99 bytes in 12s from cache 9a1e33f0b7d1 at 09:44:02")
    assert a is not None
    assert a == b
    assert line_key("Error") is None  # too short to mean anything
    assert line_key("   ") is None


def test_baseline_counts_runs_not_lines() -> None:
    noise = NOISE[0]
    baseline = _baseline(_log([noise, noise, noise], failed=False), _log([noise], failed=False))
    assert baseline.seen_in(noise) == 2
    assert noise in baseline
    assert CAUSE not in baseline
    assert baseline.seen_in(CAUSE) == 0
    assert not baseline.passed_on_same_commit
    assert baseline.digest == _baseline(_log([noise], failed=False)).digest
    assert baseline.digest != _baseline(_log([CAUSE], failed=False)).digest


# --- scoring and selection ----------------------------------------------------------


def test_lines_a_passing_run_printed_are_set_aside() -> None:
    failed = normalize(_log([*NOISE, *_filler(5), CAUSE]))
    baseline = _baseline(_log([*NOISE, *_filler(5)], failed=False))
    plain = {s.line.text: s for s in score_lines(failed)}
    scored = {s.line.text: s for s in score_lines(failed, seen=baseline)}
    assert plain[NOISE[0]].score >= SEED_THRESHOLD
    noise = scored[NOISE[0]]
    assert "seen_in_passing" in noise.signals
    assert "set_aside" in noise.signals
    assert noise.score == pytest.approx(plain[NOISE[0]].score * 0.1, abs=0.01)
    assert scored[CAUSE].score == plain[CAUSE].score
    assert "seen_in_passing" not in scored[CAUSE].signals


def test_the_budget_goes_to_lines_only_the_failed_run_printed() -> None:
    # The cause sits far from the end of the log, so the failed step's tail misses it,
    # and three noise lines outscore nothing but compete for a small budget.
    lines = [*_filler(30, "a"), *NOISE, *_filler(30, "b"), CAUSE, *_filler(60, "c")]
    failed = normalize(_log(lines))
    baseline = _baseline(_log([*_filler(30, "a"), *NOISE, *_filler(90, "c")], failed=False))
    noise_no = {line.text: line.no for line in failed.lines}
    before = build_excerpt(failed, 260, fill=False)
    after = build_excerpt(failed, 260, fill=False, seen=baseline)
    shown_before = {line.no for b in before.blocks for line in b.lines}
    shown_after = {line.no for b in after.blocks for line in b.lines}
    assert noise_no[NOISE[0]] in shown_before
    assert noise_no[NOISE[0]] not in shown_after
    assert noise_no[CAUSE] in shown_after


def test_report_counts_new_and_set_aside_lines_and_ignores_the_exit_status() -> None:
    failed = normalize(_log([*NOISE, *_filler(3), CAUSE]))
    baseline = _baseline(_log(NOISE, failed=False))
    excerpt, ctx = excerpt_and_context(failed, 2000, seen=baseline)
    report = history_report(
        ctx.ordered,
        baseline,
        (line.no for b in excerpt.blocks for line in b.lines),
        seed_threshold=SEED_THRESHOLD,
    )
    by_text = {line.text: line.no for line in failed.lines}
    assert report.new_error_lines == [by_text[CAUSE]]  # not "Process completed ..."
    assert report.new_errors == 1
    assert report.set_aside == len(report.set_aside_lines) >= 2
    assert by_text[NOISE[0]] in report.set_aside_lines
    assert set(report.excerpt_seen) <= set(report.set_aside_lines) | {
        s.line.no for s in ctx.ordered if "seen_in_passing" in s.signals
    }
    assert not report.nothing_new


def test_nothing_new_when_every_error_line_was_printed_by_a_passing_run() -> None:
    failed = normalize(_log([*NOISE, *_filler(3)]))
    baseline = _baseline(_log([*NOISE, *_filler(3)], failed=False), same_commit=True)
    excerpt, ctx = excerpt_and_context(failed, 2000, seen=baseline)
    report = history_report(
        ctx.ordered,
        baseline,
        [],
        seed_threshold=SEED_THRESHOLD,
        tail=(line for tail in failed_step_tails(failed) for line in tail),
    )
    assert report.new_errors == 0
    assert report.set_aside > 0
    assert report.new_tail_lines == []
    assert report.tail_seen == 6  # the exit status is not counted
    assert report.nothing_new
    assert report.passed_on_same_commit
    assert excerpt.blocks  # the failed step's tail is still shown


def test_a_new_line_ending_the_failed_step_is_news_whatever_its_score() -> None:
    quiet = "the response contains terminal escape sequences; pass --allow-escape to print it"
    failed = normalize(_log([*NOISE, *_filler(3), quiet]))
    baseline = _baseline(_log([*NOISE, *_filler(3)], failed=False))
    _, ctx = excerpt_and_context(failed, 2000, seen=baseline)
    report = history_report(
        ctx.ordered,
        baseline,
        [],
        seed_threshold=SEED_THRESHOLD,
        tail=(line for tail in failed_step_tails(failed) for line in tail),
    )
    assert report.new_errors == 0  # no error word: it never seeds a block
    assert [failed.by_number()[no].text for no in report.new_tail_lines] == [quiet]
    assert not report.nothing_new


def test_real_job_whose_cause_has_no_error_word_is_not_called_flaky() -> None:
    """A real failed run of this project's replay job: the cause, 'the response contains
    terminal escape sequences', scores below a seed. Against a real passing run of the
    same job it is still the one new line, so the brief must not say nothing is new."""
    failed = RawLog(text=_gz("replay-escape-sequences-failed.log.gz"), source="failed")
    baseline = passing_baseline([(PassingRun("passing"), _gz("replay-passing.log.gz"))], Settings())
    brief = explain(failed, Settings(), None, baseline=baseline)
    assert brief.history is not None
    assert not brief.history.nothing_new
    lines = {no: text for block in brief.excerpt for no, text in block.lines}
    assert any(
        "terminal escape sequences" in lines.get(no, "") for no in brief.history.new_tail_lines
    )
    text = render([brief], "text")
    assert "New at the end of the failed step" in text
    assert text.count("Compared with") == 1


# --- the pipeline ---------------------------------------------------------------------


def test_explain_reports_history_and_keys_the_cache_on_the_baseline() -> None:
    raw = RawLog(text=_log([*NOISE, CAUSE]), source="failed.log")
    settings = Settings()
    baseline = passing_baseline([(PassingRun("p1"), _log(NOISE, failed=False))], settings)
    brief = explain(raw, settings, None, baseline=baseline)
    assert brief.history is not None
    assert brief.history.new_errors == 1
    assert brief.history.passing_runs[0].source == "p1"
    assert explain(raw, settings, None).history is None
    chat = FakeChat()
    plain = _cache_key(raw, settings, chat, None, None)
    keyed = _cache_key(raw, settings, chat, None, None, baseline=baseline)
    assert plain != keyed
    assert keyed == _cache_key(raw, settings, chat, None, None, baseline=baseline)


def test_passing_logs_are_redacted_so_secrets_match_their_placeholder() -> None:
    secret = "curl: (22) The requested URL returned error: 403 token=ghp_" + "a" * 36
    settings = Settings()
    baseline = passing_baseline([(PassingRun("p"), _log([secret], failed=False))], settings)
    brief = explain(
        RawLog(text=_log([secret, CAUSE]), source="f"), settings, None, baseline=baseline
    )
    assert brief.redactions
    assert brief.history is not None
    assert brief.history.new_errors == 1  # the redacted curl line matched the passing run


def test_real_ci_pinpoint_job_against_a_real_passing_run() -> None:
    """A real failed run of this project's eval job (Zenodo refused the download) and a
    real passing run of the same job: the setup-uv noise is set aside, the 403 is new."""
    failed = RawLog(text=_gz("eval-zenodo-403-failed.log.gz"), source="failed")
    baseline = passing_baseline([(PassingRun("passing"), _gz("eval-passing.log.gz"))], Settings())
    brief = explain(failed, Settings(), None, baseline=baseline)
    assert brief.history is not None
    texts = {no: text for block in brief.excerpt for no, text in block.lines}
    new = [texts.get(no, "") for no in brief.history.new_error_lines]
    assert any("could not read Zenodo record" in text for text in new)
    plain = explain(failed, Settings(), None)
    plain_texts = [text for block in plain.excerpt for _, text in block.lines]
    after_texts = list(texts.values())
    assert any("Could not find file" in t and "uv.toml" in t for t in plain_texts)
    assert not any("Could not find file" in t and "uv.toml" in t for t in after_texts)
    assert brief.history.set_aside >= 1
    assert not brief.history.nothing_new


# --- rendering ------------------------------------------------------------------------


def _brief(nothing_new: bool, same_commit: bool) -> Brief:
    lines = [*NOISE] if nothing_new else [*NOISE, CAUSE]
    baseline = _baseline(_log(NOISE, failed=False), same_commit=same_commit)
    return explain(RawLog(text=_log(lines), source="f.log"), Settings(), None, baseline=baseline)


def test_text_and_markdown_say_what_is_new() -> None:
    brief = _brief(nothing_new=False, same_commit=False)
    text = render([brief], "text")
    assert "Compared with 1 passing run(s) of this job" in text
    assert "1 new (L" in text
    assert text.count("Compared with") == 1
    assert "no error lines" not in text
    assert "likely flaky" not in text
    md = render([brief], "markdown")
    assert "_Compared with 1 passing run(s)" in md
    data = json.loads(render([brief], "json"))
    assert data["history"]["new_errors"] == 1


def test_nothing_new_on_the_same_commit_reads_as_flaky() -> None:
    brief = _brief(nothing_new=True, same_commit=True)
    text = render([brief], "text")
    assert "Nothing in this log is new, and the job passed on the same commit" in text
    assert "(1 on the same commit)" in text
    md = render([brief], "markdown")
    assert "> ⚠ **Nothing in this log is new" in md
    assert "likely flaky" in github_annotation(brief)


def test_nothing_new_without_a_pass_on_the_same_commit() -> None:
    text = render([_brief(nothing_new=True, same_commit=False)], "text")
    assert "No error line in this log is new" in text
    assert "the cause is not in the log" in text


def test_excerpt_marks_error_lines_a_passing_run_printed() -> None:
    lines = [*NOISE, CAUSE]
    raw = RawLog(text=_log(lines), source="f.log")
    # Keep the noise in the excerpt as context: same section, right before the cause.
    baseline = _baseline(_log(NOISE, failed=False))
    brief = explain(raw, Settings(), None, baseline=baseline)
    out = excerpt_lines(brief)
    assert out[0].startswith("≈ looks like an error")
    marked = [line for line in out if line[7:8] == "≈"]
    assert marked
    assert all(any(n in line for n in NOISE) for line in marked)
    assert any(CAUSE in line and line[7:8] == " " for line in out)


def test_annotation_without_diagnosis_prefers_a_new_line() -> None:
    brief = _brief(nothing_new=False, same_commit=False)
    assert "AssertionError: assert 41 == 42" in github_annotation(brief)


# --- finding passing runs on GitHub ---------------------------------------------------


def _github(
    *,
    run_attempt: int = 1,
    runs: dict[str, list[dict[str, Any]]] | None = None,
    jobs: dict[int, list[dict[str, Any]]] | None = None,
    seen: list[str] | None = None,
    run_extra: dict[str, Any] | None = None,
) -> httpx.MockTransport:
    runs = runs or {}
    jobs = jobs or {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if seen is not None:
            seen.append(f"{path}?{request.url.query.decode()}")
        if path == "/repos/acme/app/actions/runs/100":
            return httpx.Response(
                200,
                json={
                    "id": 100,
                    "head_sha": "abc",
                    "head_branch": "feature",
                    "workflow_id": 7,
                    "run_attempt": run_attempt,
                    "repository": {"default_branch": "main"},
                    **(run_extra or {}),
                },
            )
        if path == "/repos/acme/app/actions/workflows/7/runs":
            branch = request.url.params["branch"]
            assert request.url.params["status"] == "completed"
            return httpx.Response(200, json={"workflow_runs": runs.get(branch, [])})
        if path.endswith("/jobs"):
            run_id = int(path.split("/")[-2])
            listed = jobs.get(run_id, [])
            if request.url.params.get("filter") == "latest":
                listed = [j for j in listed if not j.get("old_attempt")]
            return httpx.Response(200, json={"total_count": len(listed), "jobs": listed})
        if path.endswith("/logs"):
            job_id = path.split("/")[-2]
            return httpx.Response(200, text=f"log of job {job_id}\n")
        return httpx.Response(404)

    return httpx.MockTransport(handler)


FAILED = RawLog(
    text="", source="https://github.com/acme/app/actions/runs/100/job/1", job_name="tests (3.12)"
)


def _job(job_id: int, conclusion: str = "success", name: str = "tests (3.12)", **kw: Any) -> Any:
    return {"id": job_id, "name": name, "conclusion": conclusion, **kw}


def test_a_passing_re_run_of_the_same_commit_comes_first() -> None:
    transport = _github(
        run_attempt=2,
        jobs={
            100: [_job(1, "failure", old_attempt=True), _job(2)],
            200: [_job(20)],
        },
        runs={"feature": [{"id": 100, "head_sha": "abc"}, {"id": 200, "head_sha": "old"}]},
    )
    client = GitHubActionsClient(token="t", transport=transport)
    found = find_passing_jobs(client, FAILED, 5)
    assert [(p.source.rsplit("/", 1)[-1], p.same_commit) for p, _, _ in found] == [
        ("2", True),
        ("20", False),
    ]


def test_only_the_same_job_name_counts_and_the_default_branch_fills_up() -> None:
    seen: list[str] = []
    transport = _github(
        runs={
            "feature": [{"id": 201, "head_sha": "x"}],
            "main": [{"id": 300, "head_sha": "abc"}, {"id": 301, "head_sha": "y"}],
        },
        jobs={
            201: [_job(21, name="tests (3.11)"), _job(22, "failure")],
            300: [_job(30), _job(31, name="lint")],
            301: [_job(32)],
        },
        seen=seen,
    )
    client = GitHubActionsClient(token="t", transport=transport)
    found = find_passing_jobs(client, FAILED, 2)
    assert [(p.source.rsplit("/", 1)[-1], p.same_commit) for p, _, _ in found] == [
        ("30", True),
        ("32", False),
    ]
    assert not any("filter=all" in s for s in seen)  # first attempt: no other attempts


def test_runs_from_another_repository_never_count() -> None:
    """A fork's pull request runs under the fork's branch name, which may be ours."""
    fork = {"full_name": "stranger/app"}
    ours = {"full_name": "acme/app"}
    transport = _github(
        runs={
            "feature": [
                {"id": 201, "head_sha": "x", "head_repository": fork},
                {"id": 202, "head_sha": "y", "head_repository": ours},
            ],
            "main": [{"id": 300, "head_sha": "z", "head_repository": fork}],
        },
        jobs={201: [_job(21)], 202: [_job(22)], 300: [_job(30)]},
        run_extra={"head_repository": ours, "repository": {"default_branch": "main", **ours}},
    )
    client = GitHubActionsClient(token="t", transport=transport)
    found = find_passing_jobs(client, FAILED, 5)
    assert [p.source.rsplit("/", 1)[-1] for p, _, _ in found] == ["22"]


def test_limit_zero_and_non_job_sources() -> None:
    client = GitHubActionsClient(token="t", transport=_github())
    assert find_passing_jobs(client, FAILED, 0) == []
    with pytest.raises(SourceError, match="--passing-log"):
        load_passing([RawLog(text="x", source="build.log")], 3, env={})


def test_a_github_error_costs_the_comparison_not_the_diagnosis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection reset by peer", request=request)

    found = load_passing(
        [FAILED], 3, env={"GITHUB_TOKEN": "t"}, transport=httpx.MockTransport(down)
    )
    assert found == {FAILED.source: []}


def test_load_passing_downloads_the_logs() -> None:
    transport = _github(runs={"feature": [{"id": 200, "head_sha": "z"}]}, jobs={200: [_job(20)]})
    found = load_passing([FAILED], 3, env={"GITHUB_TOKEN": "t"}, transport=transport)
    assert found == {
        FAILED.source: [
            (
                PassingRun(source="https://github.com/acme/app/actions/runs/200/job/20"),
                "log of job 20\n",
            )
        ]
    }


# --- command line and settings --------------------------------------------------------


def _run(argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = run(argv, env=env or {}, stdin=io.BytesIO(b""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_cli_passing_log(tmp_path: Path) -> None:
    failed = tmp_path / "failed.log"
    failed.write_text(_log([*NOISE, CAUSE]))
    passing = tmp_path / "passing.log.gz"
    passing.write_bytes(gzip.compress(_log(NOISE, failed=False).encode()))
    code, out, _ = _run(
        ["explain", str(failed), "--no-llm", "--passing-log", str(passing), "-f", "json"]
    )
    assert code == EXIT_OK
    history = json.loads(out)["history"]
    assert history["passing_runs"] == [{"source": str(passing), "same_commit": False}]
    assert history["new_errors"] == 1


def test_cli_usage_errors(tmp_path: Path) -> None:
    failed = tmp_path / "failed.log"
    failed.write_text(_log([CAUSE]))
    code, _, err = _run(["explain", str(failed), "--no-llm", "--compare-passing", "3"])
    assert code == EXIT_USAGE
    assert "--passing-log" in err
    code, _, err = _run(["explain", str(failed), "--no-llm", "--passing-log", "nope.log"])
    assert code == EXIT_USAGE
    assert "no such file" in err
    code, _, err = _run(["explain", str(failed), "--no-llm", "--compare-passing", "11"])
    assert code == EXIT_USAGE
    assert "between 0 and 10" in err


def test_compare_passing_setting() -> None:
    assert load_settings(env={}).compare_passing == 0
    assert load_settings(env={"CI_PINPOINT_COMPARE_PASSING": "3"}).compare_passing == 3
    with pytest.raises(ConfigError):
        load_settings(env={"CI_PINPOINT_COMPARE_PASSING": "-1"})


@pytest.mark.live
@pytest.mark.skipif(
    not os.environ.get("CI_PINPOINT_LIVE_GITHUB"), reason="set CI_PINPOINT_LIVE_GITHUB=1"
)
def test_live_passing_runs_of_a_real_job() -> None:
    """Real API: this project's eval job that failed when Zenodo refused the download
    (attempt 2 failed too), compared with passing runs of the same job on main."""
    url = "https://github.com/xeeshan16/ci-pinpoint/actions/runs/51338474144/job/158607005193"
    code, out, err = _run(
        ["explain", url, "--no-llm", "--compare-passing", "2", "-f", "json"],
        env={k: v for k, v in os.environ.items() if k in ("GITHUB_TOKEN", "GH_TOKEN")},
    )
    assert code == EXIT_OK, err
    brief = json.loads(out)
    history = brief["history"]
    assert len(history["passing_runs"]) == 2
    assert not any(run["same_commit"] for run in history["passing_runs"])
    lines = {no: text for block in brief["excerpt"] for no, text in block["lines"]}
    assert any(
        "could not read Zenodo record" in lines.get(no, "") for no in history["new_error_lines"]
    )
    assert history["set_aside"] >= 1
