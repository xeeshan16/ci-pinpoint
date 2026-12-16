"""scripts/frames_report.py on a Go test log shaped like LogChunks 560330322."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

from ci_pinpoint import heuristics
from ci_pinpoint.evaluation.dataset import Case

ROOT = Path(__file__).resolve().parent.parent
OLD_GO_FRAME = re.compile(r"^\s+[\w./\-]+\.go:\d+")
MESSAGE = "    repo_test.go:131: expected 'gqlgen' but actual is 'graphql-go'"
FRAME = "\t/usr/local/go/src/testing/testing.go:1396 +0x24e"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "frames_report", ROOT / "scripts" / "frames_report.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _case(tmp_path: Path) -> Case:
    lines = [
        "=== RUN   TestReadme",
        MESSAGE,
        "--- FAIL: TestReadme (0.01s)",
        "panic: runtime error: index out of range [3] with length 3 [recovered]",
        "goroutine 7 [running]:",
        "testing.tRunner.func1.2({0x5c2f60, 0xc0000a2018})",
        FRAME,
        "FAIL\tgithub.com/avelino/awesome-go\t0.020s",
    ]
    path = tmp_path / "560330322.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Case("Go/avelino@awesome-go/failed/560330322", path, "avelino/awesome-go", "dev",
                (frozenset({2}),), None, "Go")  # fmt: skip


def test_labelled_message_is_not_a_frame_and_the_difference_is_reported(tmp_path: Path) -> None:
    script = _script()
    row = script.measure(_case(tmp_path), 2000, OLD_GO_FRAME)
    assert row.frames == 1  # the testing.go frame
    assert row.labelled_frames == []
    assert row.changed == [(2, MESSAGE, True, False)]
    assert row.recall == 1.0
    assert row.recall_compare is not None


def test_the_old_pattern_reports_the_labelled_message_as_a_frame(tmp_path: Path) -> None:
    script = _script()
    with script.frame_pattern(OLD_GO_FRAME):
        row = script.measure(_case(tmp_path), 2000, None)
    assert row.labelled_frames == [(2, MESSAGE)]
    assert heuristics.STACK_FRAME is not OLD_GO_FRAME  # restored


def test_no_difference_means_no_rescoring(tmp_path: Path) -> None:
    script = _script()
    row = script.measure(_case(tmp_path), 2000, heuristics.STACK_FRAME)
    assert row.changed == []
    assert row.recall is None


def test_report_renders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _script()
    case = _case(tmp_path)

    class _Dataset:
        name = "test"
        cases = (case,)
        citation = "test data."
        license = "MIT"

    def load(_path: Path, _split: str) -> _Dataset:
        return _Dataset()

    monkeypatch.setattr(script, "load_logchunks", load)
    out = tmp_path / "out"
    code = script.main(
        ["--data", str(tmp_path), "--out", str(out), "--compare", OLD_GO_FRAME.pattern]
    )
    assert code == 0
    md = (out / "frames.md").read_text(encoding="utf-8")
    assert "| Go | 1 | 1 | 0 | 0 |" in md
    assert "1 lines in 1 logs are classified differently: 0 are frames only now" in md
    assert "(frame before, labelled)" in md
    assert "Labelled lines matched" not in md  # the new pattern matches no labelled line
    data = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    assert data["cases"][0]["recall"] == 1.0


def test_labelled_examples_are_listed_per_language(tmp_path: Path) -> None:
    script = _script()
    rows = [
        script.CaseFrames("Go/a/1", "Go", 3, [(1, "x"), (2, "y"), (3, "z"), (4, "w")]),
        script.CaseFrames("Rust/b/2", "Rust", 1, [(9, "   at src/lib.rs:1")]),
    ]

    class _Dataset:
        name = "test"
        citation = "test data."
        license = "MIT"

    md = script.render(rows, _Dataset(), None, 2000)
    assert "`Go/a/1` L3" in md
    assert "`Go/a/1` L4" not in md
    assert "`Rust/b/2` L9" in md
