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
    assert [(no, text, labelled) for no, text, labelled, _ in row.silenced] == [(2, PASSING, False)]
    assert row.silenced[0][3] > 0
    assert row.recall == 1.0
    assert row.recall_without == 1.0
    assert heuristics.PASS_VERDICT is not script.NEVER  # restored


def test_a_labelled_pass_line_is_reported(tmp_path: Path) -> None:
    script = _script()
    row = script.measure(_case(tmp_path, frozenset({2})), 2000)
    assert row.silenced[0][2] is True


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
    assert data["cases"][0]["silenced"][0][0] == 2
