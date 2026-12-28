from __future__ import annotations

import pytest

from ci_pinpoint.heuristics import (
    SEED_THRESHOLD,
    STACK_FRAME,
    block_tokens,
    build_excerpt,
    score_lines,
    score_text,
)
from ci_pinpoint.normalize import normalize
from ci_pinpoint.tokens import (
    clip_line,
    estimate_line_tokens,
    estimate_lines_tokens,
    estimate_tokens,
)

from .conftest import RealCase
from .test_normalize import TRAVIS_LOG


@pytest.mark.parametrize(
    "line",
    [
        "[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0, Time elapsed: 0.1 s",
        "Found 0 errors in 12 files",
        'metric{error_type="none"} 1.0',
        "gcc -Werror -o main main.c",
        "[ERROR] Re-run Maven using the -X switch to enable full debug logging.",
        "> Run with --stacktrace option to get the stack trace.",
        "",
    ],
)
def test_success_lines_score_zero(line: str) -> None:
    assert score_text(line)[0] == 0.0


@pytest.mark.parametrize(
    ("line", "signal"),
    [
        ("Caused by: java.net.ConnectException: Connection refused", "caused_by"),
        ("src/main.c:12:5: error: 'x' undeclared", "compiler_error"),
        ("error[E0425]: cannot find value `x` in this scope", "compiler_error"),
        ("FAILED tests/test_api.py::test_login - AssertionError", "test_failure"),
        ("Traceback (most recent call last):", "traceback"),
        ("npm ERR! code ELIFECYCLE", "npm_error"),
        ("panic: runtime error: index out of range", "panic"),
        ("The runner has received a shutdown signal. Killed", "oom"),
        ("MISSING              gen_ai_request_model", "missing"),
    ],
)
def test_failure_lines_score(line: str, signal: str) -> None:
    score, names = score_text(line)
    assert score >= 2.0
    assert signal in names


def test_warning_level_is_dampened() -> None:
    fatal = score_text("java.lang.IllegalStateException: boom")[0]
    logged = score_text("12:00:00 [main] WARN Foo -- IllegalStateException: boom")[0]
    assert logged < fatal


def test_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcdefg") == 2
    assert estimate_lines_tokens(["abc", ""]) == 1 + 3 + 0 + 3
    assert clip_line("x" * 450) == "x" * 400 + " … [+50 chars]"
    assert estimate_line_tokens("x" * 10_000) < 130  # long lines are clipped, not paid in full


def test_runs_of_same_template_lines_are_folded() -> None:
    lines = [f"Progress ({i}): {i * 4} kB" for i in range(40)]
    text = "\n".join(
        [
            "##[group]Run mvn verify",
            "##[endgroup]",
            *lines,
            "error: compilation failed",
            "##[error]Process completed with exit code 1.",
        ]
    )
    excerpt = build_excerpt(normalize(text), budget=2000)
    elided = [e for block in excerpt.blocks for e in block.elided]
    shown = [line.text for block in excerpt.blocks for line in block.lines]
    assert elided
    assert elided[0].template == "Progress (<*>): <*> kB"
    assert sum(1 for t in shown if t.startswith("Progress")) < 5
    assert "error: compilation failed" in shown


def test_evidence_lines_are_never_folded() -> None:
    text = "\n".join([f"FAILED tests/test_{i}.py::test_x - AssertionError" for i in range(6)])
    excerpt = build_excerpt(normalize(text), budget=2000)
    assert not [e for block in excerpt.blocks for e in block.elided]


def test_a_long_root_cause_line_fits_a_tight_budget() -> None:
    """Seen on a real Kafka log: the cause is one 600-char ##[error] line."""
    cause = "Exception in thread main: requirement failed: advertised.listeners " + "x" * 600
    text = "\n".join(
        [
            "##[group]Run tests",
            "##[endgroup]",
            *(f"ok {i}" for i in range(50)),
            f"##[error]{cause}",
            "##[error]Process completed with exit code 1.",
        ]
    )
    excerpt = build_excerpt(normalize(text), budget=200)
    assert any("advertised.listeners" in line.text for b in excerpt.blocks for line in b.lines)


def test_failed_step_tail_is_selected_even_without_error_words() -> None:
    lines = [f"2026-01-01T00:00:00.0000000Z ok step {i}" for i in range(200)]
    lines += [
        "2026-01-01T00:00:00.0000000Z ##[group]Run ./check-dashboards.sh",
        "2026-01-01T00:00:00.0000000Z ##[endgroup]",
        "2026-01-01T00:00:00.0000000Z dashboards: 2 metric(s) not exported",
        "2026-01-01T00:00:00.0000000Z ##[error]Process completed with exit code 1.",
    ]
    excerpt = build_excerpt(normalize("\n".join(lines)), budget=300)
    texts = [line.text for block in excerpt.blocks for line in block.lines]
    assert "dashboards: 2 metric(s) not exported" in texts
    assert excerpt.tokens <= 300


def test_command_echo_is_not_evidence() -> None:
    log = normalize("##[group]Run make\necho 'error: will not happen'\n##[endgroup]\nall good\n")
    echo = next(s for s in score_lines(log) if s.line.no == 2)
    assert echo.score < 1.0
    assert "command_echo" in echo.signals


def test_stack_frames_are_compacted() -> None:
    frames = [f"\tat com.example.C{i}.m(C{i}.java:{i})" for i in range(30)]
    text = "\n".join(["java.lang.IllegalStateException: boom", *frames, "BUILD FAILURE"])
    excerpt = build_excerpt(normalize(text), budget=2000)
    kept = [line.text for block in excerpt.blocks for line in block.lines]
    assert sum(1 for t in kept if t.startswith("\tat ")) < 10  # of 30


@pytest.mark.parametrize(
    "line",
    [
        "\t/usr/local/go/src/testing/testing.go:1259 +0x102",
        "\t/home/runner/go/pkg/mod/github.com/stretchr/testify@v1.8.0/assert/"
        "assertions.go:123 +0x1d",
        "        \t            \t/src/sum_test.go:9",
        "\tmain.go:12",
    ],
)
def test_go_frames_are_stack_frames(line: str) -> None:
    assert STACK_FRAME.match(line)


@pytest.mark.parametrize(
    "line",
    [
        # LogChunks 560330322 (avelino/awesome-go), the labelled line.
        "    repo_test.go:131: expected 'gqlgen' but actual is 'graphql-go'",
        "    calc_test.go:21: Divide(1, 0) = 0, want error",
        "    ./main.go:12:3: undefined: x",
        "    sum_test.go:9: ",
    ],
)
def test_go_test_messages_are_not_stack_frames(line: str) -> None:
    assert not STACK_FRAME.match(line)


def test_a_go_test_message_outscores_the_frames_around_it() -> None:
    text = "\n".join(
        [
            "=== RUN   TestReadme",
            "    repo_test.go:131: expected 'gqlgen' but actual is 'graphql-go'",
            "--- FAIL: TestReadme (0.01s)",
            "panic: runtime error: index out of range [3] with length 3 [recovered]",
            "goroutine 7 [running]:",
            "testing.tRunner.func1.2({0x5c2f60, 0xc0000a2018})",
            "\t/usr/local/go/src/testing/testing.go:1396 +0x24e",
            "FAIL\tgithub.com/avelino/awesome-go\t0.020s",
        ]
    )
    scored = {s.line.no: s for s in score_lines(normalize(text))}
    message, frame = scored[2], scored[7]
    assert "stack_frame" not in message.signals
    assert "assertion" in message.signals
    assert "stack_frame" in frame.signals
    assert message.score > 1.0 > frame.score


def test_repeated_evidence_is_not_selected_twice() -> None:
    chunk = [
        "[ERROR] com.example.FooTest.case -- <<< FAILURE!",
        "Caused by: java.lang.IllegalArgumentException: unknown PII type 'x'",
    ]
    filler = [f"[INFO] building module {i}" for i in range(20)]
    text = "\n".join((chunk + filler) * 5)
    excerpt = build_excerpt(normalize(text), budget=2000, fill=False)
    cause_lines = [
        line for block in excerpt.blocks for line in block.lines if "unknown PII type" in line.text
    ]
    assert len(cause_lines) == 1


def test_empty_log_gives_empty_excerpt() -> None:
    excerpt = build_excerpt(normalize(""), budget=500)
    assert excerpt.blocks == ()
    assert excerpt.tokens == 0


@pytest.mark.parametrize("budget", [200, 400, 800, 2000, 4000])
def test_real_logs_root_cause_is_in_the_excerpt(real_case: RealCase, budget: int) -> None:
    """On real failed GitHub Actions jobs, every labelled root-cause line survives selection."""
    log = normalize(real_case.text())
    excerpt = build_excerpt(log, budget=budget)
    selected = [line.text for block in excerpt.blocks for line in block.lines]
    for anchor in real_case.anchors:
        assert any(anchor in text for text in selected), anchor
    assert excerpt.tokens <= budget
    raw = estimate_lines_tokens(line.text for line in log.lines)
    # Without filling leftover budget, the scored blocks alone are a small share.
    assert build_excerpt(log, budget=budget, fill=False).tokens < raw * 0.35


@pytest.mark.parametrize("budget", [500, 1000, 2000, 4000])
def test_real_excerpts_show_their_lines_in_log_order(real_case: RealCase, budget: int) -> None:
    """A block chosen after a failed step's tail keeps only the lines not shown yet; if
    that leaves a hole the tail fills, it is split, so no block reaches past another."""
    excerpt = build_excerpt(normalize(real_case.text()), budget=budget)
    shown = [line.no for block in excerpt.blocks for line in block.lines]
    assert shown == sorted(shown)
    assert len(shown) == len(set(shown))
    for earlier, later in zip(excerpt.blocks, excerpt.blocks[1:], strict=False):
        assert earlier.end < later.start
    assert sum(block_tokens(block) for block in excerpt.blocks) == excerpt.tokens


def test_travis_failed_command_tail_and_boilerplate() -> None:
    log = normalize(TRAVIS_LOG)
    excerpt = build_excerpt(log, 400)
    shown = {line.no: line.text for block in excerpt.blocks for line in block.lines}
    assert shown[11] == "An error occured while installing Cake."
    assert 13 in shown  # the failed-command line orients the reader
    assert 14 not in shown  # "Done. Your build exited with 1." is boilerplate
    assert score_text("Done. Your build exited with 1.")[0] == 0.0
    noise = "/home/travis/.travis/job_stages: line 166: shell_session_update: command not found"
    assert score_text(noise)[0] == 0.0


def test_leftover_budget_goes_to_the_failed_step_nearest_the_failure() -> None:
    # Varied lengths, so no run of same-template lines gets folded.
    output = ["out " * (i % 4 + 1) + "end" for i in range(200)]
    text = "\n".join(
        [
            "##[group]Run make test",
            "make test",
            "##[endgroup]",
            *output,
            "error: the build broke",
            "##[error]Process completed with exit code 2.",
            "##[group]Run actions/upload-artifact@v4",
            "uploading",
            "##[endgroup]",
        ]
    )
    log = normalize(text)
    plain = build_excerpt(log, budget=600, fill=False)
    filled = build_excerpt(log, budget=600)
    assert plain.line_numbers() < filled.line_numbers()
    assert plain.tokens < filled.tokens <= 600
    added = filled.line_numbers() - plain.line_numbers()
    assert 194 in added  # the output right before the failed-step tail comes first
    assert all(n <= 205 for n in added)  # never the upload step after the failure
    assert any("failed_step_context" in b.signals for b in filled.blocks)


def test_fill_uses_the_end_of_the_log_when_no_step_failed() -> None:
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]
    text = "\n".join(f"{words[i % 8]} {words[(i // 8) % 8]} done" for i in range(100))
    excerpt = build_excerpt(normalize(text), budget=100)
    assert max(excerpt.line_numbers()) == 100
    assert excerpt.tokens <= 100


def test_fill_keeps_walking_back_past_folded_runs() -> None:
    text = "\n".join(
        [*("out " * (i % 4 + 1) + "end" for i in range(10)), *(f"line {i}" for i in range(60))]
    )
    excerpt = build_excerpt(normalize(text), budget=200)
    assert excerpt.tokens <= 200
    folded = {
        n
        for b in excerpt.blocks
        for e in b.elided
        for n in range(e.after + 1, e.after + e.count + 1)
    }
    assert 70 in folded
    assert 10 in excerpt.line_numbers()  # reached the lines before the repeated run


# As in LogChunks' Travis logs: 91 of the 189 dev-split excerpts showed these lines.
SUDO_DUMP = [
    "Sudo version 1.8.9p5",
    "Configure options: --prefix=/usr --with-timeout=15 --with-password-timeout=0",
    "Visudo will honor the EDITOR environment variable",
    "Authentication timestamp timeout: 15.0 minutes",
    "Password prompt timeout: 0.0 minutes",
    "Number of tries to enter a password: 3",
]


def _travis(preamble_fold: str) -> str:
    return "\n".join(
        [
            f"travis_fold:start:{preamble_fold}\r\x1b[0KBuild system information\r",
            *SUDO_DUMP,
            f"travis_fold:end:{preamble_fold}\r\x1b[0K\r",
            "travis_time:start:bb\r\x1b[0K$ make test\r",
            *[f"compiled unit {chr(97 + i)}" for i in range(26)],
            "src/app.c:10:5: error: unknown type name 'sizet'",
            "travis_time:end:bb:start=1,finish=2,duration=1\r\x1b[0K\r",
            '\x1b[31;1mThe command "make test" exited with 2.\x1b[0m\r',
        ]
    )


@pytest.mark.parametrize("fold", ["system_info", "worker_info"])
def test_travis_machine_information_is_not_shown(fold: str) -> None:
    log = normalize(_travis(fold))
    shown = [line.text for block in build_excerpt(log, 2000).blocks for line in block.lines]
    assert not set(SUDO_DUMP) & set(shown)
    assert "src/app.c:10:5: error: unknown type name 'sizet'" in shown


def test_a_timeout_in_a_travis_install_fold_is_still_shown() -> None:
    log = normalize(_travis("install"))
    shown = [line.text for block in build_excerpt(log, 2000).blocks for line in block.lines]
    assert "Password prompt timeout: 0.0 minutes" in shown


# A passing test whose name or parameters carry error words is not evidence. The first
# line is the shape of the four the model cited on LogChunks nvbn/thefuck 545320732.
PASS_VERDICT_LINES = [
    "tests/rules/test_npm.py::test_match[npm ERR! Error: EACCES, unlink] PASSED",
    "tests/rules/test_npm.py::test_match[npm ERR! Error: EACCES, unlink] PASSED   [ 45%]",
    "SKIPPED [1] tests/test_live.py:12: could not resolve host in sandbox",
    "ok  \tgithub.com/pkg/errors\t0.012s",
    "ok  \tgithub.com/acme/api/errors\t(cached)",
    "  \u2713 throws on invalid config (3 ms)",
    "    \u2714 should fail when the file does not exist",
    "PASS src/errors.test.ts (5.2 s)",
    "ok 3 - throws a TypeError on invalid input",
    "com.acme.ClientTest > failsOnTimeout() PASSED",
    "tests/test_net.py::test_connection_refused SKIPPED (needs a network)",
    "test_permission_denied (tests.test_fs.FsTest) ... skipped 'cannot run as root'",
    "test parser::tests::rejects_unknown_token ... ok",
    "--- PASS: TestInvalidConfigIsRejected (0.01s)",
    "[       OK ] ParserTest.RejectsInvalidInput (0 ms)",
    "[gw1] [ 33%] PASSED tests/test_api.py::test_login_fails_with_invalid_token",
]


@pytest.mark.parametrize("line", PASS_VERDICT_LINES)
def test_a_pass_verdict_is_not_evidence(line: str) -> None:
    assert score_text(line) == (0.0, ("pass_verdict",))


@pytest.mark.parametrize(
    "line",
    [
        "tests/test_api.py::test_login FAILED                                      [ 50%]",
        "FAILED tests/test_api.py::test_login - AssertionError: expected 200, got 500",
        "--- FAIL: TestConnectionRefused (0.01s)",
        "FAIL\tgithub.com/acme/api\t0.020s",
        "FAIL src/errors.test.ts",
        "  \u2715 throws on invalid config (3 ms)",
        "[  FAILED  ] ParserTest.RejectsInvalidInput (0 ms)",
        "com.acme.ClientTest > failsOnTimeout() FAILED",
        "not ok 2 - throws a TypeError on invalid input",
        "E   AssertionError: assert 'ok' == 'PASSED'",
        "Error: build PASSED to the next stage failed",
        # Strict xfail turns an unexpected pass into a failure, so XPASS is not a pass.
        "tests/test_parse.py::test_known_bug XPASS (strict) unexpected pass",
    ],
)
def test_failure_verdicts_still_score(line: str) -> None:
    score, names = score_text(line)
    assert score > 0
    assert "pass_verdict" not in names


def test_passing_tests_named_after_errors_do_not_seed_the_excerpt() -> None:
    passing = [
        f"tests/rules/test_npm.py::test_match[npm ERR! Error: EACCES, unlink {i}] PASSED"
        for i in range(4)
    ]
    filler = [f"tests/rules/test_misc.py::test_case_{i} PASSED" for i in range(40)]
    text = "\n".join(
        [
            "$ pytest -v",
            *passing,
            *filler,
            "tests/rules/test_git_push.py::test_get_new_command FAILED",
            "E       AssertionError: assert 'git push --set-upstream origin master' == 'git push'",
            *[f"tests/rules/test_zz.py::test_tail_{i} PASSED" for i in range(12)],
            "===== 1 failed, 56 passed in 3.21s =====",
            'The command "pytest -v" exited with 1.',
        ]
    )
    log = normalize(text)
    scored = {s.line.no: s for s in score_lines(log)}
    assert all(scored[no].score == 0.0 for no in range(2, 6))
    # Without the leftover-budget fill, only seeded windows and the failed step's tail.
    excerpt = build_excerpt(log, 200, fill=False)
    shown = {line.text for block in excerpt.blocks for line in block.lines}
    assert not shown & set(passing)
    assert any("AssertionError" in text for text in shown)


# A failing test's verdict line often carries no error word of its own. Without
# FAIL_VERDICT these scored nothing (TAP) or 1.0 (``unexpected success``).
FAIL_VERDICT_LINES = [
    "test_flaky (tests.test_net.NetTest) ... unexpected success",
    "test parser::tests::keeps_order ... FAILED",
    "not ok 134 net-connect-handle-econnrefused",
    "    not ok 2 - keeps the order of keys",  # a TAP subtest
    "not ok 7",
    "#   Failed test 'parses ISO dates'",
    # The runner's verdict wins over words that usually mean success.
    "not ok 5 - reports no errors on empty input",
]


@pytest.mark.parametrize("line", FAIL_VERDICT_LINES)
def test_a_fail_verdict_seeds_a_window(line: str) -> None:
    score, names = score_text(line)
    assert names[0] == "fail_verdict"
    assert score >= SEED_THRESHOLD


@pytest.mark.parametrize(
    "line",
    [
        "not ok 3 - parses leap seconds # TODO not implemented",
        "not ok 4 - talks to the database # SKIP no database here",
        "not ok 5 - offline # skip",
        "test_x (pkg.T) ... ok",
        "ok 133 net-connect-handle-econnrefused",
        # unittest repeats these as FAIL:/ERROR: headers over the traceback, which score.
        "test_close (tests.test_pool.PoolTest) ... ERROR",
        "test_round_trip (tests.test_codec.CodecTest) ... FAIL",
        "## Failed tests are retried once",  # a Markdown heading, not Test::More
        "notok 3",
    ],
)
def test_lines_that_are_not_failure_verdicts(line: str) -> None:
    assert "fail_verdict" not in score_text(line)[1]


def test_a_rust_panic_states_the_cause() -> None:
    score, names = score_text("thread 'tests::parses' panicked at src/lib.rs:9:5:")
    assert "rust_panic" in names
    assert score >= SEED_THRESHOLD


def test_a_lua_traceback_seeds_a_window_around_the_error() -> None:
    # The shape of LogChunks Lua/luvit 164750101, whose labelled lines are these.
    lines = [f"ok {i} dns - resolve case {i}" for i in range(1, 22)]
    lines += [
        "# Starting Test: dns - resolveTxtTCP",
        "/Users/travis/build/luvit/luvit/tests/libs/tap.lua:85: Missing 1 expected call",
        "stack traceback:",
        "\t[C]: in function 'error'",
    ]
    lines += [f"ok {i} fs - case {i}" for i in range(22, 300)]
    log = normalize("\n".join(lines) + "\n")
    assert "lua_traceback" in score_lines(log)[23].signals
    excerpt = build_excerpt(log, 300, fill=False)
    shown = [line.text for block in excerpt.blocks for line in block.lines]
    assert lines[22] in shown


def test_a_tap_failure_far_above_the_tail_is_shown() -> None:
    # TAP output with the failing test early, then many passing tests before the job
    # ends. Nothing but ``not ok`` says which test failed.
    lines = [f"ok {i} test-case-{i}" for i in range(1, 134)]
    lines.append("not ok 134 parses-chunked-bodies")
    lines += [f"ok {i} test-case-{i}" for i in range(135, 400)]
    lines += ["1..399", "make: *** [test] Error 1"]
    log = normalize("\n".join(lines) + "\n")
    assert "fail_verdict" in score_lines(log)[133].signals
    # Without the leftover-budget fill, only seeded windows and the log's tail are shown.
    excerpt = build_excerpt(log, 500, fill=False)
    shown = [line.text for block in excerpt.blocks for line in block.lines]
    assert "not ok 134 parses-chunked-bodies" in shown
