"""The diff through the whole tool: the model prompt, the culprit, the CLI and the cache."""

from __future__ import annotations

import gzip
import io
import json
from pathlib import Path

from ci_pinpoint.cache import BriefCache
from ci_pinpoint.changes import read_diff_file
from ci_pinpoint.cli import EXIT_OK, EXIT_USAGE, run
from ci_pinpoint.config import load_settings
from ci_pinpoint.diagnose.prompt import CHANGES_SCHEMA, DIAGNOSIS_SCHEMA
from ci_pinpoint.models import RawLog
from ci_pinpoint.pipeline import explain
from ci_pinpoint.providers.fake import FakeChat, ScriptedChat
from ci_pinpoint.render import github_annotation, render_markdown, render_text

from .conftest import FIXTURES

DIFFS = FIXTURES.parent / "diffs"
LOG = FIXTURES / "spring-config-unknown-pii-type.log.gz"
DIFF = DIFFS / "15a605c.diff.gz"
REGISTRY = (
    "enricher-spring-boot-starter/src/main/java/io/github/xeeshan16/enricher/spring/"
    "PipelineRegistry.java"
)
CAUSE = (
    "Caused by: java.lang.IllegalStateException: invalid pipeline 'enricher.pipelines.triage': "
    "unknown PII type 'pan,iban,email,phone'; use pan, iban, email or phone"
)


NO_GROUPS = {"CI_PINPOINT_TEST_GROUPS": "false"}


def _raw() -> RawLog:
    text = gzip.decompress(LOG.read_bytes()).decode("utf-8", "replace")
    return RawLog(text=text, source=LOG.name)


def _diff_text() -> str:
    return gzip.decompress(DIFF.read_bytes()).decode("utf-8")


def _cause_line(raw: RawLog) -> int:
    return next(i for i, line in enumerate(raw.text.splitlines(), 1) if line.endswith(CAUSE))


def _reply(raw: RawLog, culprit: str | None) -> str:
    body: dict[str, object] = {
        "summary": "The PII list is bound as one value, so the pipeline rejects it.",
        "root_cause": "mask-pii arrives as one comma-joined string.",
        "citations": [{"line": _cause_line(raw), "text": CAUSE}],
        "category": "configuration",
        "suggested_fix": "Bind mask-pii as a list.",
        "confidence": 0.7,
    }
    if culprit is not None:
        body["culprit"] = culprit
    return json.dumps(body)


def test_model_sees_the_suspects_and_its_culprit_is_checked() -> None:
    raw = _raw()
    chat = ScriptedChat([_reply(raw, "C1")])
    changes = read_diff_file("-", _diff_text())
    # Groups off: this checks the changes prompt on its own (groups have their own tests).
    brief = explain(raw, load_settings(env=NO_GROUPS), chat, changes=changes)
    assert brief.diagnosis is not None
    assert brief.diagnosis.culprit is not None
    assert brief.diagnosis.culprit.path == REGISTRY
    assert brief.diagnosis.warnings == []
    assert chat.schemas == [CHANGES_SCHEMA]
    system, user = chat.requests[0]
    assert '"culprit"' in system.content
    assert "-changes>" in user.content
    assert f"C1: {REGISTRY} (modified, +23 -1)" in user.content
    assert "detectors.add(PiiDetectors.named(name));" in user.content
    assert brief.changes is not None
    assert brief.changes.suspects[0].path == REGISTRY


def test_a_culprit_outside_the_list_is_dropped_with_a_warning() -> None:
    raw = _raw()
    chat = ScriptedChat([_reply(raw, "C9")])
    brief = explain(raw, load_settings(env={}), chat, changes=read_diff_file("-", _diff_text()))
    assert brief.diagnosis is not None
    assert brief.diagnosis.culprit is None
    assert any("not listed" in w for w in brief.diagnosis.warnings)


def test_with_changes_citations_come_last_so_a_cut_off_reply_keeps_the_culprit() -> None:
    raw = _raw()
    assert list(CHANGES_SCHEMA["properties"])[-1] == "citations"  # type: ignore[call-overload]
    assert list(CHANGES_SCHEMA["properties"])[:3] == [  # type: ignore[call-overload]
        "summary",
        "root_cause",
        "culprit",
    ]
    body = json.loads(_reply(raw, "C1"))
    citations = body.pop("citations")
    head = json.dumps(body)[:-1]
    cut = f'{head}, "citations": [{json.dumps(citations[0])}, {{"line": 1, "text": "Caused by'
    chat = ScriptedChat([cut], finish_reason="length")
    brief = explain(raw, load_settings(env={}), chat, changes=read_diff_file("-", _diff_text()))
    assert brief.diagnosis is not None
    assert brief.diagnosis.attempts == 1
    assert brief.diagnosis.culprit is not None
    assert brief.diagnosis.culprit.path == REGISTRY
    assert [c.text for c in brief.diagnosis.citations] == [CAUSE]
    assert any("cut off" in w for w in brief.diagnosis.warnings)


def test_without_a_diff_the_prompt_and_schema_are_unchanged() -> None:
    raw = _raw()
    chat = ScriptedChat([_reply(raw, None)])
    brief = explain(raw, load_settings(env=NO_GROUPS), chat)
    assert chat.schemas == [DIAGNOSIS_SCHEMA]
    assert "culprit" not in chat.requests[0][0].content
    assert brief.changes is None
    assert brief.diagnosis is not None
    assert brief.diagnosis.culprit is None


def test_a_different_diff_is_a_different_cache_entry(tmp_path: Path) -> None:
    raw = _raw()
    cache = BriefCache(tmp_path)
    settings = load_settings(env={})
    changes = read_diff_file("-", _diff_text())
    first = explain(raw, settings, FakeChat(), cache=cache, changes=changes)
    assert not first.cached
    assert explain(raw, settings, FakeChat(), cache=cache, changes=changes).cached
    other = read_diff_file("-", gzip.decompress((DIFFS / "af71256.diff.gz").read_bytes()).decode())
    assert not explain(raw, settings, FakeChat(), cache=cache, changes=other).cached
    assert not explain(raw, settings, FakeChat(), cache=cache).cached


def test_render_shows_the_suspects_and_the_pick() -> None:
    raw = _raw()
    brief = explain(
        raw,
        load_settings(env={}),
        ScriptedChat([_reply(raw, "C1")]),
        changes=read_diff_file("-", _diff_text()),
    )
    text = render_text(brief)
    assert f"culprit     {REGISTRY}" in text
    assert "Changes the log points at (diff from stdin: 8 file(s), +542 -38)" in text
    assert f"{REGISTRY}  modified +23 -1  <- the model's pick" in text
    assert "is inside the changed hunk @@ -144,7 +149,24 @@" in text
    markdown = render_markdown(brief)
    assert f"**Likely culprit:** `{REGISTRY}`" in markdown
    assert "← **the model's pick**" in markdown
    assert f"Likely culprit: {REGISTRY}" in github_annotation(brief)


def test_no_suspects_says_the_cause_may_be_outside_the_change() -> None:
    text = gzip.decompress((FIXTURES / "smoke-test-missing-metrics.log.gz").read_bytes())
    raw = RawLog(text=text.decode("utf-8", "replace"), source="smoke")
    diff = gzip.decompress((DIFFS / "af71256.diff.gz").read_bytes()).decode()
    brief = explain(raw, load_settings(env={}), None, changes=read_diff_file("-", diff))
    assert "none of the 4 changed file(s) is referenced near the failure" in render_text(brief)


def _run(argv: list[str], stdin: bytes = b"") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = run(argv, env={}, stdin=io.BytesIO(stdin), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_cli_diff_file_and_stdin(tmp_path: Path) -> None:
    diff = tmp_path / "pr.diff"
    diff.write_text(_diff_text(), encoding="utf-8")
    code, out, _ = _run(["explain", str(LOG), "--diff", str(diff), "--no-llm"])
    assert code == EXIT_OK
    assert "Changes the log points at (diff pr.diff" in out
    code, out, _ = _run(
        ["explain", str(LOG), "--diff", "-", "--no-llm", "-f", "json"], _diff_text().encode()
    )
    assert code == EXIT_OK
    report = json.loads(out)["changes"]
    assert report["source"] == "diff from stdin"
    assert report["suspects"][0]["path"] == REGISTRY


def test_cli_diff_usage_errors(tmp_path: Path) -> None:
    code, _, err = _run(["explain", "-", "--diff", "-", "--no-llm"], b"x")
    assert code == EXIT_USAGE
    assert "cannot both come from stdin" in err
    code, _, err = _run(["explain", str(LOG), "--diff", str(tmp_path / "nope.diff")])
    assert code == EXIT_USAGE
    assert "cannot read diff" in err
    code, _, err = _run(["explain", str(LOG), "--diff-base=--output=x"])
    assert code == EXIT_USAGE
    assert "not a git revision" in err


def test_parse_accepts_a_wrapped_or_numeric_culprit() -> None:
    from ci_pinpoint.diagnose import parse_diagnosis

    raw = _raw()
    wrapped = json.loads(_reply(raw, None)) | {"culprit": {"id": "C2"}}
    assert parse_diagnosis(json.dumps(wrapped)).culprit == "C2"
    numeric = json.loads(_reply(raw, None)) | {"culprit": 1}
    assert parse_diagnosis(json.dumps(numeric)).culprit == "1"
