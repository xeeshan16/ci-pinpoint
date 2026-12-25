"""scripts/verdicts_report.py on a pytest log shaped like LogChunks nvbn/thefuck 545320732."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from ci_pinpoint import heuristics
from ci_pinpoint.evaluation.dataset import Case

ROOT = Path(__file__).resolve().parent.parent
PASSING = "tests/rules/test_npm.py::test_match[npm ERR! Error: EACCES, unlink] PASSED"
QUIET = "tests/rules/test_misc.py::test_plain PASSED"  # matches, but scored 0 anyway


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "verdicts_report", ROOT / "scripts" / "verdicts_report.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _case(tmp_path: Path, labels: frozenset[int]) -> Case:
    lines = [
        "$ pytest -v",
        PASSING,
        QUIET,
        "tests/rules/test_git_push.py::test_get_new_command FAILED",
        "E       AssertionError: assert 'git push --set-upstream origin master' == 'git push'",
        "===== 1 failed, 2 passed in 0.21s =====",
    ]
    path = tmp_path / "545320732.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Case("Python/nvbn@thefuck/failed/545320732", path, "nvbn/thefuck", "dev",
                (labels,), None, "Python")  # fmt: skip


def test_silenced_lines_and_recall_with_and_without_the_rule(tmp_path: Path) -> None:
    script = _script()
    row = script.measure(_case(tmp_path, frozenset({4, 5})), 2000)
    assert [(no, text, labelled) for no, text, labelled, _ in row.changed] == [(2, PASSING, False)]
    assert row.changed[0][3] > 0
    assert row.recall == 1.0
    assert row.recall_without == 1.0
    assert heuristics.PASS_VERDICT is not script.NEVER  # restored


def test_a_labelled_pass_line_is_reported(tmp_path: Path) -> None:
    script = _script()
    row = script.measure(_case(tmp_path, frozenset({2})), 2000)
    assert row.changed[0][2] is True


def test_report_renders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _script()
    case = _case(tmp_path, frozenset({4, 5}))

    class _Dataset:
        name = "test"
        cases = (case,)
        citation = "test data."
        license = "MIT"

    def load(_path: Path, _split: str) -> _Dataset:
        return _Dataset()

    monkeypatch.setattr(script, "load_logchunks", load)
    out = tmp_path / "out"
    assert script.main(["--data", str(tmp_path), "--out", str(out)]) == 0
    md = (out / "verdicts.md").read_text(encoding="utf-8")
    assert "| Python | 1 | 1 | 1 | 0 |" in md
    assert "100.0% without the rule, 100.0% with it; 0 logs changed (0 gained, 0 lost)" in md
    assert "L2 (was " in md
    data = json.loads((out / "verdicts.json").read_text(encoding="utf-8"))
    assert data["cases"][0]["changed"][0][0] == 2


def _unittest_case(tmp_path: Path, labels: frozenset[int]) -> Case:
    lines = [
        "$ make test",
        "ok 1 - opens the pool",
        "not ok 2 - closes the pool",
        "not ok 3 - reports no errors on empty input",
        "thread 'tests::parses' panicked at src/lib.rs:9:5:",
        "test_close (tests.test_pool.PoolTest) ... ERROR",  # not changed: see FAIL_VERDICT
    ]
    path = tmp_path / "1.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Case("Lua/acme@pool/failed/1", path, "acme/pool", "dev", (labels,), None, "Lua")


def test_the_fail_rule_reports_the_lines_it_raises(tmp_path: Path) -> None:
    script = _script()
    signals, fail_verdict = heuristics.SIGNALS, heuristics.FAIL_VERDICT
    row = script.measure(_unittest_case(tmp_path, frozenset({3})), 2000, rule="fail")
    assert [(no, labelled) for no, _, labelled, _ in row.changed] == [
        (3, True),
        (4, False),
        (5, False),
    ]
    assert row.changed[0][3] == 0.0  # no signal before
    assert row.changed[1][3] == 0.0  # NEGATIVE used to silence a failing test
    assert row.recall == 1.0
    assert heuristics.SIGNALS is signals  # restored
    assert heuristics.FAIL_VERDICT is fail_verdict


def test_the_fail_report_renders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _script()
    case = _unittest_case(tmp_path, frozenset({3}))

    class _Dataset:
        name = "test"
        cases = (case,)
        citation = "test data."
        license = "MIT"

    monkeypatch.setattr(script, "load_logchunks", lambda _p, _s: _Dataset())
    out = tmp_path / "out"
    assert script.main(["--rule", "fail", "--data", str(tmp_path), "--out", str(out)]) == 0
    md = (out / "fail-verdicts.md").read_text(encoding="utf-8")
    assert md.startswith("### Failure-verdict lines on test (1 logs, no model)")
    assert "| Lua | 1 | 1 | 3 | 1 |" in md
    assert "L3 (was 0.00, labelled)" in md
    data = json.loads((out / "fail-verdicts.json").read_text(encoding="utf-8"))
    assert data["rule"] == "fail"
    assert "panicked at" in data["pattern"]


def test_a_log_that_lost_lists_the_lines_it_no_longer_shows() -> None:
    script = _script()
    row = script.CaseVerdicts(
        id="Lua/acme@face/failed/2",
        language="Lua",
        changed=[(40, "test_represent (tests.FaceTest) ... ERROR", False, 1.0)],
        recall=0.5,
        recall_without=1.0,
        hidden=[(90, "IOError: [Errno 2] No such file or directory: 'models/dlib.dat'")],
    )

    class _Dataset:
        name = "test"
        citation = "test data."
        license = "MIT"

    md = script.render([row], _Dataset(), 2000, "fail")
    assert "1 logs changed (0 gained, 1 lost)" in md
    assert "  - raised L40: `test_represent (tests.FaceTest) ... ERROR`" in md
    assert "  - hidden L90: `IOError: [Errno 2] No such file or directory: 'models/dlib.dat'`" in md
