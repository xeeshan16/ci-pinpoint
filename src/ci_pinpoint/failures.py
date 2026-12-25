"""Failing tests as separate findings, grouped by the cause they share.

A job with 19 failing tests gets one diagnosis, but a developer (or a coding
agent) fixes failures one cause at a time. This stage reads the failing tests
out of the log, picks the line that states each one's cause, and groups tests
whose causes match. It needs no model.

Supported report formats, each read from the plain log text:

* Maven Surefire / Failsafe (JUnit 4 and 5): ``name -- Time elapsed: ... <<< FAILURE!``
  blocks, or the ``Failures:`` / ``Errors:`` summary when the blocks are absent;
* Gradle: ``FooTest > bar FAILED`` and the indented lines under it;
* pytest: the short test summary (``FAILED path::test - Error: ...``) and the
  ``____ test ____`` sections, whose last ``E   SomeError`` line is the cause;
* Python unittest: ``FAIL: test (module.Class)`` blocks;
* Go: ``--- FAIL: TestX`` with its messages (before it under ``-v``, after it without);
* Jest (``\u25cf suite name test name`` headers) and Vitest (``FAIL  file > suite > test``) blocks;
* RSpec (``1) description`` / ``Failure/Error:``) and Minitest (``1) Failure:``);
* TAP (tape, node-tap, prove and anything else that prints ``not ok N``), with the
  cause from its YAML block (``expected:`` / ``actual:``, ``wanted:`` / ``found:``,
  ``message:``) or from Test::More's ``#   Failed test`` diagnostics (``got:`` /
  ``expected:``); a TODO or SKIP directive is not a failure.

The cause of one failure is, in order of preference: the last ``Caused by:``
line of a Java chain (the root of the chain), the exception line a Python
traceback ends with, or the first message line under the test. Causes are
grouped by their text with volatile parts (numbers, hashes, timestamps, UUIDs)
masked, so ``Connection to localhost:5432 refused`` under nine tests is one
group. Assertion messages are compared verbatim instead: two different
``expected 3 but was 4`` failures are two problems, not one.

Every line number is a raw log line, so a group's cause can be quoted and
checked like any citation.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from ci_pinpoint.injection import flag_lines
from ci_pinpoint.models import FailedTest, FailureGroup, FailureReport, LogLine, NormalizedLog
from ci_pinpoint.templates import tokenize

MAX_BLOCK_LINES = 400  # how far below a test header its cause may be
MAX_CAUSE_CHARS = 300
MAX_TESTS_PER_GROUP = 20  # names kept per group in the report; the count is exact
MAX_GROUPS = 20

_FRAME = re.compile(
    r"^\s*(?:at\s+\S|\.\.\. \d+ more|File \"[^\"]+\", line \d+|#\s+\./|\d+\s+\||>\s*\d+\s+\||\||"
    r"\u276f\s)"  # the last one is Vitest's frame marker
)
_CAUSED_BY = re.compile(r"^\s*Caused by:\s*\S")
_EXCEPTION_LINE = re.compile(
    r"^\s*(?:[\w$]+\.)*[A-Z][\w$]*(?:Error|Exception|Exit|Interrupt|Failure|Failed|Warning)\b"
    r"(?::|\s*$)"
)
_ASSERTION = re.compile(
    r"\bassert|\bexpect(?:ed|ing)?\b|AssertionFailedError|ComparisonFailure|"
    r"\bto (?:be|equal|have|include|match|contain)\b|"
    r"\bshould\b|\bnot equal\b|\bwant\b|\bgot\b",  # testify and Go's "got X, want Y"
    re.IGNORECASE,
)
_RUBY_EXCEPTION = re.compile(r"^\s*(?:[A-Z]\w*::)*[A-Z]\w+:\s*$")  # "ActiveRecord::RecordInvalid:"
_PREFIX = re.compile(r"^\[(?:ERROR|INFO|WARNING|WARN)\]\s?")


@dataclass(frozen=True, slots=True)
class _Failure:
    name: str
    framework: str
    line: int
    cause_line: int
    cause: str


def _bare(text: str) -> str:
    return _PREFIX.sub("", text)


def _blank(line: LogLine) -> bool:
    return not _bare(line.text).strip()


def _content(lines: Iterable[LogLine]) -> list[LogLine]:
    """Non-blank lines that are not stack frames or code frames."""
    return [line for line in lines if not _blank(line) and not _FRAME.match(_bare(line.text))]


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_CAUSE_CHARS else text[: MAX_CAUSE_CHARS - 1] + "…"


def _joined(
    first: LogLine, following: Sequence[LogLine], extra: int = 2, *, force: bool = False
) -> str:
    """The cause line, plus up to ``extra`` message lines when it carries no message
    of its own (``java.lang.AssertionError:``, ``NoMethodError:``, or Jest's
    ``expect(received).toBe(expected)``, whose values follow on the next lines)."""
    text = _bare(first.text).strip()
    if force or text.endswith(":") or text.startswith("expect("):
        more = [_bare(line.text).strip() for line in following[:extra]]
        text = " ".join([text, *more])
    return _clip(text)


def _java_cause(block: Sequence[LogLine]) -> tuple[LogLine, str] | None:
    """The root of a Java exception chain: the last ``Caused by:`` line, else the
    first message line."""
    caused = [line for line in block if _CAUSED_BY.match(_bare(line.text))]
    if caused:
        last = caused[-1]
        return last, _clip(_bare(last.text).strip())
    content = _content(block)
    if not content:
        return None
    return content[0], _joined(content[0], content[1:])


def _first_message(block: Sequence[LogLine]) -> tuple[LogLine, str] | None:
    content = _content(block)
    if not content:
        return None
    return content[0], _joined(content[0], content[1:])


def _until(lines: Sequence[LogLine], start: int, stop: Callable[[LogLine], bool]) -> list[LogLine]:
    """Lines after ``start`` up to (not including) the first one ``stop`` accepts."""
    out: list[LogLine] = []
    for line in lines[start + 1 : start + 1 + MAX_BLOCK_LINES]:
        if stop(line):
            break
        out.append(line)
    return out


# --- Maven Surefire / Failsafe ------------------------------------------------

_SUREFIRE = re.compile(
    r"^(?:\[(?:ERROR|INFO)\]\s+)?(?P<name>\S.*?)\s+(?:--\s+)?Time elapsed:\s*[\d.,]+\s*s(?:ec)?\b"
    r".*<<<\s*(?:FAILURE|ERROR)!"
)
_SUREFIRE_END = re.compile(
    r"^(?:\[(?:ERROR|INFO|WARNING)\]\s+)?(?:Tests run:|Results ?:|Running \S|Failures:\s*$|"
    r"Errors:\s*$|Tests in error:|Failed tests:)|^\[(?:INFO|WARNING)\]"
)
# Maven 3 prefixes the summary with [ERROR]; older Surefire prints "Failed tests:" bare.
_SUREFIRE_SUMMARY_HEAD = re.compile(
    r"^\[ERROR\]\s+(?:Failures|Errors):\s*$|^(?:\[ERROR\]\s+)?(?:Failed tests|Tests in error):\s*$"
)
_SUREFIRE_SUMMARY_ITEM = re.compile(
    r"^(?:\[ERROR\])?\s{2,}(?P<name>[\w$]+\.[\w$]+[\w$.:>\-()\[\]]*)(?P<rest>.*)$"
)


def _surefire(lines: Sequence[LogLine]) -> list[_Failure]:
    out: list[_Failure] = []
    for i, line in enumerate(lines):
        m = _SUREFIRE.match(line.text)
        if not m or "Tests run:" in line.text:
            continue
        block = _until(
            lines, i, lambda ln: bool(_SUREFIRE.match(ln.text) or _SUREFIRE_END.match(ln.text))
        )
        cause = _java_cause(block)
        if cause is None:
            continue
        out.append(_Failure(m["name"].strip(), "surefire", line.no, cause[0].no, cause[1]))
    if out:
        return out
    return _surefire_summary(lines)


def _surefire_summary(lines: Sequence[LogLine]) -> list[_Failure]:
    """``[ERROR] Failures:`` / ``Errors:`` lists, for logs without the detailed blocks."""
    out: list[_Failure] = []
    in_list = False
    for i, line in enumerate(lines):
        if _SUREFIRE_SUMMARY_HEAD.match(line.text):
            in_list = True
            continue
        if not in_list:
            continue
        m = _SUREFIRE_SUMMARY_ITEM.match(line.text)
        if m is None:
            if re.match(r"^(?:\[ERROR\]\s+)?Tests run:", line.text) or line.text.startswith(
                ("[INFO]", "[WARNING]")
            ):
                in_list = False
            continue
        rest = m["rest"].strip().lstrip("»").strip()
        cause_line = line
        if not rest:
            following = _content(lines[i + 1 : i + 4])
            if following and not _SUREFIRE_SUMMARY_ITEM.match(following[0].text):
                cause_line, rest = following[0], _bare(following[0].text).strip()
        if rest:
            out.append(_Failure(m["name"], "surefire", line.no, cause_line.no, _clip(rest)))
    return out


# --- Gradle ---------------------------------------------------------------------

_GRADLE = re.compile(r"^\s*(?P<cls>[\w$.]+) > (?P<test>.+?) FAILED\s*$")


def _gradle(lines: Sequence[LogLine]) -> list[_Failure]:
    out: list[_Failure] = []
    for i, line in enumerate(lines):
        m = _GRADLE.match(line.text)
        if not m or line.text.lstrip().startswith(">"):
            continue
        indent = len(line.text) - len(line.text.lstrip())

        def outdented(ln: LogLine, indent: int = indent) -> bool:
            return not _blank(ln) and len(ln.text) - len(ln.text.lstrip()) <= indent

        block = _until(lines, i, outdented)
        cause = _java_cause(block)
        if cause is None:
            continue
        out.append(_Failure(f"{m['cls']} > {m['test']}", "gradle", line.no, cause[0].no, cause[1]))
    return out


# --- pytest -------------------------------------------------------------------------

_PYTEST_SUMMARY = re.compile(
    r"^(?P<kind>FAILED|ERROR) (?P<name>[\w./\\-]+\.py(?:::\S+(?: \S+)*?)?)(?: - (?P<msg>.+))?$"
)
_PYTEST_SECTION = re.compile(r"^_{3,} (?P<title>.+?) _{3,}$")
_PYTEST_E = re.compile(r"^E\s+(?P<text>\S.*)$")


def _pytest_sections(lines: Sequence[LogLine]) -> dict[str, tuple[int, LogLine, str]]:
    """Section title -> (header line, cause line, cause text)."""
    sections: dict[str, tuple[int, LogLine, str]] = {}
    for i, line in enumerate(lines):
        m = _PYTEST_SECTION.match(line.text)
        if not m:
            continue
        block = _until(
            lines, i, lambda ln: bool(_PYTEST_SECTION.match(ln.text) or ln.text.startswith("==="))
        )
        e_lines = [ln for ln in block if _PYTEST_E.match(ln.text)]
        if not e_lines:
            continue
        exceptions = [ln for ln in e_lines if _EXCEPTION_LINE.match(ln.text[1:])]
        cause = exceptions[-1] if exceptions else e_lines[0]
        text = _PYTEST_E.match(cause.text)
        assert text is not None
        sections.setdefault(m["title"], (line.no, cause, _clip(text["text"])))
    return sections


def _pytest_title(nodeid: str) -> str:
    """The section title pytest prints for a node id: ``Class.test`` or ``test``."""
    parts = nodeid.split("::")[1:]
    return ".".join(parts) if parts else nodeid


def _pytest(lines: Sequence[LogLine]) -> list[_Failure]:
    sections = _pytest_sections(lines)
    out: list[_Failure] = []
    seen: set[str] = set()
    for line in lines:
        m = _PYTEST_SUMMARY.match(line.text)
        if not m or m["name"] in seen:
            continue
        seen.add(m["name"])
        section = sections.get(_pytest_title(m["name"])) or sections.get(
            f"ERROR collecting {m['name']}"
        )
        if section is not None:
            _, cause_line, cause = section
            out.append(_Failure(m["name"], "pytest", line.no, cause_line.no, cause))
        elif m["msg"]:
            out.append(_Failure(m["name"], "pytest", line.no, line.no, _clip(m["msg"])))
    if out:
        return out
    # No short summary (pytest without -r): one failure per section.
    return [
        _Failure(title, "pytest", header, cause_line.no, cause)
        for title, (header, cause_line, cause) in sections.items()
        if not title.lower().startswith(("summary", "warnings"))
    ]


# --- Python unittest ------------------------------------------------------------------

_UNITTEST = re.compile(r"^(?P<kind>FAIL|ERROR): (?P<test>\S+) \((?P<cls>[\w.]+)\)")
_UNITTEST_END = re.compile(r"^(?:={20,}|-{20,}\s*$|Ran \d+ tests?)")


def _unittest(lines: Sequence[LogLine]) -> list[_Failure]:
    out: list[_Failure] = []
    for i, line in enumerate(lines):
        m = _UNITTEST.match(line.text)
        if not m:
            continue
        # The header is followed by a ----- rule, then the traceback.
        start = i + 1 if i + 1 < len(lines) and lines[i + 1].text.startswith("---") else i
        block = _until(lines, start, lambda ln: bool(_UNITTEST_END.match(ln.text)))
        exceptions = [ln for ln in block if _EXCEPTION_LINE.match(ln.text)]
        if not exceptions:
            continue
        cause = exceptions[-1]
        cls = m["cls"]
        name = cls if cls.endswith("." + m["test"]) else f"{cls}.{m['test']}"
        out.append(_Failure(name, "unittest", line.no, cause.no, _clip(cause.text)))
    return out


# --- Go -----------------------------------------------------------------------------------

_GO_FAIL = re.compile(r"^(?P<indent>\s*)--- FAIL: (?P<name>\S+) \(")
_GO_TRACE = re.compile(r"^\s*Error Trace:\s+(?P<where>\S+\.go:\d+)")
_GO_LOCATION = re.compile(r"^\s+[\w.\-/]+\.go:\d+:")
_GO_MESSAGE = re.compile(r"^\s+(?:[\w.\-/]+\.go:\d+:(?:\s|$)|Error Trace:|Error:|panic:)")
_GO_STOP = re.compile(
    r"^\s*(?:--- (?:FAIL|PASS|SKIP):|=== (?:RUN|PAUSE|CONT|NAME))|^(?:FAIL|ok|PASS)\b"
)


def _go_block(lines: Sequence[LogLine], i: int, name: str) -> list[LogLine]:
    """The output of one failed Go test: after its result line without ``-v``,
    between ``=== RUN   TestX`` and the result line with it."""
    after = _until(lines, i, lambda ln: bool(_GO_STOP.match(ln.text)))
    if any(_GO_MESSAGE.match(ln.text) or ln.text.startswith("panic:") for ln in after):
        return after
    before: list[LogLine] = []
    own_run = re.compile(rf"^=== (?:RUN|CONT|NAME)\s+{re.escape(name)}\s*$")
    for ln in reversed(lines[max(0, i - MAX_BLOCK_LINES) : i]):
        if own_run.match(ln.text):
            break
        if re.match(r"^=== (?:RUN|CONT|NAME)\s+", ln.text) or _GO_FAIL.match(ln.text):
            before = []  # another test's output: keep only what follows it
            continue
        before.append(ln)
    return list(reversed(before))


def _go(lines: Sequence[LogLine]) -> list[_Failure]:
    found: list[tuple[str, LogLine, list[LogLine]]] = []
    for i, line in enumerate(lines):
        m = _GO_FAIL.match(line.text)
        if m:
            found.append((m["name"], line, _go_block(lines, i, m["name"])))
    # A parent test fails because one of its subtests did: report the subtests.
    parents = {name.rsplit("/", 1)[0] for name, _, _ in found if "/" in name}
    out: list[_Failure] = []
    for name, line, block in found:
        if name in parents:
            continue
        messages = [
            ln for ln in block if _GO_MESSAGE.match(ln.text) or ln.text.startswith("panic:")
        ]
        if not messages:
            out.append(_Failure(name, "go", line.no, line.no, _clip(line.text)))
            continue
        # testify prints "file_test.go:12:" and then the message on an "Error:" line.
        errors = [ln for ln in messages if re.match(r"^\s*Error:\s+\S", ln.text)]
        first = errors[0] if errors else messages[0]
        rest = _content(block[block.index(first) + 1 :])
        cause = _joined(first, rest)
        if errors:
            # Keep where testify says the check failed: "Error: Should be true" alone is
            # the same text for every failed check. Newer versions print a
            # "file_test.go:N:" line first; older ones only "Error Trace:  file_test.go:N".
            earlier = messages[: messages.index(first)]
            located = [ln.text.strip() for ln in earlier if _GO_LOCATION.match(ln.text)]
            traces = [m["where"] for ln in earlier if (m := _GO_TRACE.match(ln.text)) is not None]
            where = located[-1] if located else (f"{traces[-1]}:" if traces else None)
            if where:
                cause = _clip(f"{where} {cause}")
        out.append(_Failure(name, "go", line.no, first.no, cause))
    return out


# --- Jest / Vitest -------------------------------------------------------------------------

_JEST = re.compile(r"^\s*\u25cf (?P<name>\S.*?)\s*$")
_JEST_STOP = re.compile(r"^\s*(?:\u25cf |Test Suites:|Tests:|Snapshots:|PASS |FAIL )")
_VITEST = re.compile(r"^\s*FAIL\s+(?P<name>\S+\.[cm]?[jt]sx? > .+?)\s*$")
_VITEST_STOP = re.compile(r"^\s*(?:FAIL\s|\u23af{3,}|Test Files\s|Tests\s+\d)")


def _jest(lines: Sequence[LogLine]) -> list[_Failure]:
    out: list[_Failure] = []
    for i, line in enumerate(lines):
        m = _JEST.match(line.text)
        if not m or m["name"].startswith("Console"):
            continue
        block = _until(lines, i, lambda ln: bool(_JEST_STOP.match(ln.text)))
        cause = _first_message(block)
        if cause is None:
            continue
        out.append(_Failure(m["name"], "jest", line.no, cause[0].no, cause[1]))
    return out


def _vitest(lines: Sequence[LogLine]) -> list[_Failure]:
    out: list[_Failure] = []
    for i, line in enumerate(lines):
        m = _VITEST.match(line.text)
        if not m:
            continue
        cause = _first_message(_until(lines, i, lambda ln: bool(_VITEST_STOP.match(ln.text))))
        if cause is not None:
            out.append(_Failure(m["name"], "vitest", line.no, cause[0].no, cause[1]))
    return out


# --- RSpec / Minitest -------------------------------------------------------------------

_NUMBERED = re.compile(r"^\s{1,4}(?P<n>\d+)\) (?P<name>\S.*?)\s*$")
_RSPEC_STOP = re.compile(r"^(?:Finished in |Failed examples:|\d+ (?:examples?|runs?|tests?),)")


def _ruby(lines: Sequence[LogLine]) -> list[_Failure]:
    out: list[_Failure] = []
    in_failures = False
    for i, line in enumerate(lines):
        if re.match(r"^\s*Failures:\s*$", line.text):
            in_failures = True
            continue
        m = _NUMBERED.match(line.text)
        if not m:
            continue
        minitest = m["name"] in ("Failure:", "Error:")
        if not (in_failures or minitest):
            continue
        block = _until(
            lines, i, lambda ln: bool(_NUMBERED.match(ln.text) or _RSPEC_STOP.match(ln.text))
        )
        if minitest:
            content = _content(block)
            if len(content) < 2:
                continue
            name = re.split(r" \[|:$", content[0].text.strip(), maxsplit=1)[0]
            cause = content[1]
            failure = m["name"] == "Failure:"  # "Expected: 2" is followed by "Actual: 3"
            joined = _joined(cause, content[2:], 1, force=failure)
            out.append(_Failure(name, "minitest", line.no, cause.no, joined))
            continue
        after = block
        for j, ln in enumerate(block):
            if "Failure/Error:" in ln.text:
                after = block[j + 1 :]
                break
        content = _content(after)
        if not content:
            continue
        exceptions = [
            ln for ln in content if _EXCEPTION_LINE.match(ln.text) or _RUBY_EXCEPTION.match(ln.text)
        ]
        first = exceptions[0] if exceptions else content[0]
        rest = content[content.index(first) + 1 :]
        out.append(_Failure(m["name"], "rspec", line.no, first.no, _joined(first, rest)))
    return out


# --- TAP ------------------------------------------------------------------------------

_TAP_NOT_OK = re.compile(
    r"^(?P<indent>\s*)not ok\b(?:\s+\d+)?(?:\s+-)?\s*(?P<desc>[^#]*?)\s*(?:#.*)?$"
)
_TAP_DIRECTIVE = re.compile(r"#\s*(?:todo|skip)\b", re.IGNORECASE)
_TAP_OK = re.compile(r"^\s*ok\b")
# Lines a TAP stream is made of: results, YAML and subtests (indented), comments, the plan.
_TAP_LINE = re.compile(r"^\s*(?:not )?ok\b|^\s|^#|^$|^1\.\.\d+|^TAP version|^Bail out!")
_TAP_YAML_START = re.compile(r"^\s+---\s*$")
_TAP_YAML_END = re.compile(r"^\s+\.\.\.\s*$")
_TAP_MESSAGE = re.compile(r"^\s+message:\s*\S")
_TAP_EXPECTED = re.compile(r"^\s+(?:expected|wanted|found|actual):\s*\S")
# tape prints the test's name as a comment before its assertions; not its summary lines.
_TAP_COMMENT = re.compile(r"^# (?!tests\b|pass\b|fail\b|ok\b|Subtest:)(?P<name>\S.*?)\s*$")
# Test::More: ``#   Failed test 'parses dates'`` / ``#   at t/date.t line 2.`` / ``#  got: …``.
_TAP_MORE = re.compile(r"^#\s+Failed test\s+(?:'(?P<q>.*)'|(?P<plain>.*?))\s*$")
_TAP_MORE_AT = re.compile(r"^#\s+at .+ line \d+\.?\s*$")
_TAP_MORE_GOT = re.compile(r"^#\s+(?:got|expected):")
_TAP_MORE_END = re.compile(r"^#\s+(?:Failed test\b|Looks like you)|^\s*(?:not )?ok\b|^[^#\s]")


def _tap_yaml_cause(lines: Sequence[LogLine], i: int) -> tuple[LogLine, str] | None:
    """The cause in the YAML block that follows a ``not ok`` line, if it has one."""
    if i + 1 >= len(lines) or not _TAP_YAML_START.match(lines[i + 1].text):
        return None
    block = _until(lines, i + 1, lambda ln: bool(_TAP_YAML_END.match(ln.text)))
    for j, line in enumerate(block):
        if _TAP_MESSAGE.match(line.text):
            return line, _clip(line.text.strip())
        if _TAP_EXPECTED.match(line.text):
            following = [ln for ln in block[j + 1 : j + 2] if _TAP_EXPECTED.match(ln.text)]
            return line, _joined(line, following, 1, force=bool(following))
    return None


def _test_more(lines: Sequence[LogLine]) -> list[_Failure]:
    out: list[_Failure] = []
    for i, line in enumerate(lines):
        m = _TAP_MORE.match(line.text)
        if not m:
            continue
        name = (m["q"] if m["q"] is not None else m["plain"]) or f"line {line.no}"
        block = _until(lines, i, lambda ln: bool(_TAP_MORE_END.match(ln.text)))
        got = [j for j, ln in enumerate(block) if _TAP_MORE_GOT.match(ln.text)]
        if got:
            cause = block[got[0]]
            pair = block[got[0] : got[0] + 2]
            text = _clip(" ".join(ln.text.lstrip("#").strip() for ln in pair))
        else:
            at = next((ln for ln in block if _TAP_MORE_AT.match(ln.text)), None)
            cause = at or line
            text = _clip(cause.text.lstrip("# ").strip())
        out.append(_Failure(name, "tap", line.no, cause.no, text))
    return out


def _tap(lines: Sequence[LogLine]) -> list[_Failure]:
    """``not ok`` results. A subtest's parent (node-tap indents subtests and then fails
    the parent too) is left out when one of its subtests was reported, so one broken
    assertion is one failure."""
    out = _test_more(lines)
    named = {f.name for f in out}
    comment = ""  # tape's current test name, from the comment before its assertions
    reported: set[int] = set()  # indents of subtests reported since their parent
    for i, line in enumerate(lines):
        text = line.text
        c = _TAP_COMMENT.match(text)
        if c and not _TAP_MORE.match(text):
            comment = c["name"]
            continue
        if not _TAP_LINE.match(text):
            comment = ""  # back to the build's own output: the name no longer applies
        m = _TAP_NOT_OK.match(text)
        if not m:
            if _TAP_OK.match(text):
                depth = len(text) - len(text.lstrip())
                reported = {d for d in reported if d <= depth}
            continue
        depth = len(m["indent"])
        children = {d for d in reported if d > depth}
        reported -= children
        if children or _TAP_DIRECTIVE.search(text):
            continue
        desc = m["desc"] or f"test at line {line.no}"
        if desc in named:
            continue  # Test::More already reported it with its diagnostics
        name = f"{comment} > {desc}" if comment and comment != desc else desc
        found = _tap_yaml_cause(lines, i)
        cause, cause_text = found if found else (line, _clip(text.strip()))
        out.append(_Failure(name, "tap", line.no, cause.no, cause_text))
        reported.add(depth)
    return out


_PARSERS: tuple[Callable[[Sequence[LogLine]], list[_Failure]], ...] = (
    _surefire,
    _gradle,
    _pytest,
    _unittest,
    _go,
    _jest,
    _vitest,
    _ruby,
    _tap,
)


def extract_failures(log: NormalizedLog) -> list[FailedTest]:
    """Every failing test the log reports, with the line that states its cause."""
    lines = log.lines
    seen: set[tuple[str, str]] = set()
    out: list[FailedTest] = []
    for parser in _PARSERS:
        for f in parser(lines):
            key = (f.framework, f.name)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                FailedTest(
                    name=f.name,
                    framework=f.framework,
                    line=f.line,
                    cause_line=f.cause_line,
                    cause=f.cause,
                )
            )
    out.sort(key=lambda t: t.line)
    return out


def short_test_name(name: str) -> str:
    """``Class.method`` for a fully qualified JVM test name; other names unchanged."""
    if "::" in name or "/" in name or " > " in name:
        return name
    parts = name.split(".")
    if len(parts) > 2 and parts[-2][:1].isupper():
        return ".".join(parts[-2:])
    return name


def signature(cause: str) -> str:
    """What two causes must share to be grouped: the masked text, or the exact
    text for assertion messages."""
    text = re.sub(r"^Caused by:\s*", "", cause.strip())
    if _ASSERTION.search(text):
        return " ".join(text.split())
    return " ".join(tokenize(text))


def group_failures(
    tests: Sequence[FailedTest], log: NormalizedLog | None = None
) -> FailureReport | None:
    """Group failing tests by cause, largest group first. None when no test failed."""
    if not tests:
        return None
    groups: dict[str, list[FailedTest]] = {}
    for test in tests:
        groups.setdefault(signature(test.cause), []).append(test)
    flagged: set[int] = set()
    if log is not None:
        by_no = log.by_number()
        cause_lines = [by_no[t.cause_line] for t in tests if t.cause_line in by_no]
        flagged = flag_lines(cause_lines)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[1][0].line))
    out = [
        FailureGroup(
            signature=sig,
            count=len(members),
            cause=members[0].cause,
            cause_line=members[0].cause_line,
            tests=[t.name for t in members[:MAX_TESTS_PER_GROUP]],
            lines=[t.line for t in members[:MAX_TESTS_PER_GROUP]],
            untrusted=any(t.cause_line in flagged for t in members),
        )
        for sig, members in ordered[:MAX_GROUPS]
    ]
    return FailureReport(
        total=len(tests),
        distinct_causes=len(groups),
        frameworks=sorted({t.framework for t in tests}),
        groups=out,
    )


def failure_report(log: NormalizedLog) -> FailureReport | None:
    return group_failures(extract_failures(log), log)
