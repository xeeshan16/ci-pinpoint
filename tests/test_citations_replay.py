"""scripts/citations_replay.py on a real groups job log (eval run 48977681123)."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType

from ci_pinpoint.config import load_settings
from ci_pinpoint.evaluation.dataset import load_manifest

from .conftest import FIXTURES

ROOT = Path(__file__).resolve().parent.parent
LOG = Path(__file__).parent / "fixtures" / "replay" / "eval-run-48977681123-spring.log"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "citations_replay", ROOT / "scripts" / "citations_replay.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_job_log_is_parsed_into_arms_with_their_citations() -> None:
    logged = _script().parse_job_log(LOG.read_text())
    arms = logged["spring-config-unknown-pii-type"]
    assert set(arms) == {"without", "with"}
    assert [no for no, _ in arms["without"].cited] == [2581, 2582, 2583, 2584]
    assert arms["without"].rejected[0][:2] == (
        2597,
        "text does not match the cited line and is ambiguous elsewhere",
    )
    assert arms["with"].category == "compile"
    assert [no for no, _ in arms["with"].cited] == [430]
    assert arms["with"].rejected[0][0] == 2582
    assert arms["with"].explains == ["G1"]
    # Tabs in frame lines survive the timestamp prefix being stripped.
    assert arms["without"].cited[1][1].startswith("\tat io.github")


def test_replay_shows_the_with_arm_gaining_the_labelled_message() -> None:
    script = _script()
    arms = script.parse_job_log(LOG.read_text())["spring-config-unknown-pii-type"]
    case = next(
        c for c in load_manifest(FIXTURES).cases if c.id == "spring-config-unknown-pii-type"
    )
    settings = load_settings(env={}, overrides={"budget_tokens": 2000})
    text = case.text()
    with_ = script.replay_arm(case, text, arms["with"], replace(settings, test_groups=True))
    without = script.replay_arm(case, text, arms["without"], replace(settings, test_groups=False))
    assert with_["lost"] == []
    assert without["lost"] == []
    assert (with_["label_before"], with_["label_after"]) == (False, True)
    assert with_["accepted"] == [2588]
    assert with_["labelled_accepted"] == 1
    assert with_["after"][2588] == "nearest"
    assert without["label_before"]
    assert without["label_after"]
    table = "\n".join(script.summarise([{"id": case.id, "with": with_, "without": without}]))
    assert "now cites a labelled line via [2588]" in table


def test_citations_that_matched_no_line_are_not_replayed() -> None:
    """The log clips texts to 160 characters, which can turn a quote that ran on past
    the real line into a prefix that matches it (seen on nginx-proxy in the first
    LogChunks replay): those stay rejected."""
    script = _script()
    arm = script.LoggedArm(
        category="test",
        cited=[(5, "BUILD FAILURE")],
        rejected=[
            (9, script.NO_MATCH, "ConnectionError: HTTPConnectionPool(host='x', port=80)"),
            (7, "text does not match the cited line and is ambiguous elsewhere", "boom"),
        ],
    )
    reply = json.loads(script._reply(arm))
    assert [c["line"] for c in reply["citations"]] == [5, 7]


def test_a_quote_with_newlines_continues_its_citation() -> None:
    """qwen2.5:3b quoted two and three lines as one citation on retrofit 482509524
    (eval run 48791347497); the continuation lines are not indented in the job log."""
    log = Path(__file__).parent / "fixtures" / "replay" / "eval-run-48791347497-retrofit.log"
    arms = _script().parse_job_log(log.read_text())["Java/square@retrofit/failed/482509524"]
    without = arms["without"]
    assert [no for no, _ in without.cited] == [4090, 4136, 4712]
    assert [no for no, _, _ in without.rejected] == [4091, 4627]
    assert without.rejected[0][2].endswith(
        "\nL4092: java.lang.IllegalArgumentException: @Url parameter is null. (par"
    )
    assert without.rejected[1][2].count("\n") == 2
    # The next arm still starts, and its first citation is read.
    assert arms["with"].cited[0][0] == 4130
