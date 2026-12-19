"""scripts/misses_report.py: how a missed citation is sorted, and the no-model baseline."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from ci_pinpoint.evaluation.dataset import Case

from .conftest import FIXTURES

ROOT = Path(__file__).resolve().parent.parent
LOG = [
    "$ make test",  # 1
    "compiling 12 files",
    "src/app.c:10:5: error: unknown type name 'sizet'",  # 3
    "    sizet n = 0;",
    "    ^",
    "1 error generated.",  # 6
    *[f"cleaning object {chr(97 + i)} of the build tree" for i in range(20)],
    "ERROR: could not upload the coverage report: connection refused",  # 27
    *[f"finished stage {chr(97 + i)} without output" for i in range(20)],
    "src/app.c:99:5: error: unknown type name 'sizet'",  # 48, labelled: the same message again
    "    sizet n = 0;",
    "    ^",
    "see the build notes",
    "stopping the remaining jobs",  # 52, shown as context of 48
    *[f"leaving directory {chr(97 + i)}" for i in range(16)],
    'The command "make test" exited with 2.',  # 69
]


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "misses_report", ROOT / "scripts" / "misses_report.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script() -> ModuleType:
    return _script()


@pytest.fixture
def case(tmp_path: Path) -> Case:
    path = tmp_path / "1.log"
    path.write_text("\n".join(LOG) + "\n", encoding="utf-8")
    return Case("C/o@r/failed/1", path, "o/r", "dev", (frozenset({48}),), None, "C")


def _answer(*cited: int, error: str | None = None) -> dict[str, Any]:
    return {"cited": list(cited), "error": error, "summary": None if error else "it broke"}


@pytest.mark.parametrize(
    ("cited", "kind"),
    [
        ((3,), "same text"),
        ((50,), "next to it"),
        ((52,), "same block"),
        ((69,), "symptom"),
        ((27,), "another error"),
        ((69, 27), "another error"),
        ((40,), "not a failure line"),
        ((), "no usable diagnosis"),
    ],
)
def test_kinds(script: ModuleType, case: Case, cited: tuple[int, ...], kind: str) -> None:
    row = script.measure(case, _answer(*cited), "pinpoint", 2000)
    assert row.shown
    assert not row.cited_label
    assert row.miss.kind == kind


def test_a_cited_label_is_not_a_miss(script: ModuleType, case: Case) -> None:
    row = script.measure(case, _answer(27, 48), "pinpoint", 2000)
    assert row.cited_label
    assert row.miss is None


def test_the_highest_scored_shown_lines_are_scored_like_citations(
    script: ModuleType, case: Case
) -> None:
    row = script.measure(case, _answer(27), "pinpoint", 2000)
    assert 48 in [no for no, _ in row.miss.top_lines]
    assert row.top_hit[5]


def test_command_reads_an_eval_report(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    entry = json.loads((FIXTURES / "manifest.json").read_text())["cases"]
    report = {
        "settings": {"main_budget": 2000},
        "cases": [
            {"id": Path(str(e["file"])).name.split(".")[0], "diagnosis": {"pinpoint": _answer(1)}}
            for e in entry
        ],
    }
    path = tmp_path / "eval.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    argv = ["--report", str(path), "--dataset", "manifest", "--data", str(FIXTURES)]
    assert script.main([*argv, "--arm", "pinpoint", "--out", str(tmp_path / "out")]) == 0
    printed = capsys.readouterr().out
    assert f"{len(entry)} diagnosed logs" in printed
    assert "the 3 highest-scored shown line(s)" in printed
    assert len(json.loads((tmp_path / "out" / "misses.json").read_text())) == len(entry)
    assert script.main([*argv, "--arm", "tail", "--out", str(tmp_path / "out")]) == 2


def test_text_shown_for_many_repositories(script: ModuleType, tmp_path: Path) -> None:
    rows = []
    for n in range(4):
        path = tmp_path / f"{n}.log"
        path.write_text(
            f"runner version 1.{n}: errors are reported by mail\n"
            f"src/{chr(97 + n)}.c:10:5: error: unknown type name\n",
            encoding="utf-8",
        )
        case = Case(str(n), path, f"o/r{n % 3}", "dev", (frozenset({2}),), None, "C")
        rows.append(script.measure(case, _answer(1), "pinpoint", 2000))
    common = script.common_texts(rows, 3)
    assert [entries[0].line for entries in common.values()] == [1]
    assert script.common_texts(rows, 4) == {}  # four logs, three repositories
    table = script.render_common(rows, 3, 10)
    assert "cited one in 4 of 4 logs" in table
    assert "| 4 | 0 | 4 |" in table
