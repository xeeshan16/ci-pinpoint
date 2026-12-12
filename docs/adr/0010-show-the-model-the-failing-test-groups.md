# ADR 0010: Show the model the failing-test groups and check which it claims

- Status: accepted; on by default since 2026-12-12 (see the amendment at the end)
- Date: 2026-12-07

## Context

ADR 0009 groups the failing tests of a log by the cause they share, without a model. The
groups are in the brief, but not in the prompt: the model diagnoses the excerpt and never
learns that the job failed 19 tests in two groups. Two things follow.

1. **The diagnosis cannot say what it covers.** On the README's opening example (18 tests
   share one root exception, a 19th asserts on its message) the diagnosis names one cause,
   and a reader still has to work out by hand whether it explains all 19 failures.
2. **The model may not see the cause at all.** The excerpt has a 2,000-token budget. In 15
   of the 72 LogChunks logs with failing tests, the largest group's labelled cause line is
   not in the excerpt (`scripts/failures_report.py`, maintenance 2026-12-06). The groups
   know that line; the excerpt does not.

The roadmap item asked for both: give the model the largest groups' cause lines so its
diagnosis says which group it explains, and measure that before keeping it.

## Decision

- **List the groups in the prompt, fenced as log text.** When the log reports two or more
  failing tests, the four largest groups are listed between `<{fence}-tests>` tags, after
  the excerpt: id (`G1` is the largest), the number of tests, two test names and the cause
  line as `L<no>: <text>`, the same form as excerpt lines. Smaller groups are counted, not
  listed. One failing test has nothing to group, so nothing changes for it.
- **Cause lines are log text.** They get the excerpt's treatment: clipped, fence
  look-alikes defused, and a line that reads like an instruction to a model is withheld
  (its group is still listed with its count, so the numbers stay true, but its text is not
  shown and it cannot be cited). The system prompt says the block is untrusted.
- **The shown cause lines are citable.** They are added to the lines the model saw, so a
  citation of a cause line outside the excerpt verifies like any other. This is the part
  that can add evidence, not only a label.
- **`explains` is an enum, checked after the fact.** The schema gains an `explains` list
  whose items are the listed ids, so servers that decode against the schema (Ollama, vLLM,
  llama.cpp) can only produce listed ids. It comes after the citations in the measured key
  order (the model states the cause and its evidence, then says what that covers) and
  after `root_cause` in the changes order, where citations stay last (ADR 0007). Any id
  not listed is dropped with a warning, as an unlisted culprit is.
- **A missing answer is not a claim.** A reply without `explains` (a provider that does
  not decode against the schema) gets no coverage at all, rather than "explains nothing".
- **The brief says what is covered.** `coverage` in the JSON (explained ids, ids not
  explained, tests explained, total), an `explains` line in text and Markdown ("G1: 18 of
  19 failing tests; not explained: G2 (1)"), one line in the annotation, and the
  `diagnose_run` MCP tool through the Markdown brief. The failing-test listings carry the
  same ids.
- **Off by default, one switch.** `--test-groups` / `CI_PINPOINT_TEST_GROUPS`. The prompt
  without groups is the measured one (selection on LogChunks, the real-model fixture
  numbers, the injection runs). Groups add 429 input tokens on the opening example by the
  built-in token estimate (one more fenced block and the rules for it) and change what a 3B model reads; they
  become the default only after `scripts/groups_report.py` shows on LogChunks that they do
  not make the diagnosis worse. The cache key includes the groups prompt version only when
  the switch is on, so existing cache entries stay valid.

## Alternatives considered

- **One diagnosis per group.** The roadmap's second half: when causes differ, diagnose
  each group separately. That is one model call per group (four times the cost and, on a
  CPU runner, the time) for logs where the groups often turn out to share a root that the
  grouping could not see (a refused connection split by URL path, ADR 0009). Claiming
  coverage first shows how often the single diagnosis leaves groups unexplained, which is
  what would justify the extra calls.
- **Let the model regroup the tests.** It could merge groups the literal grouping keeps
  apart. A merge it gets wrong hides a failure behind another, and the counts would no
  longer be exact. The model only says which listed groups its diagnosis covers; the
  groups themselves stay deterministic.
- **Put the cause lines into the excerpt.** That changes the measured selection (line
  recall on LogChunks) and the budget for every log, not only for logs with failing tests.
  A separate block keeps the excerpt as it was and makes the extra evidence visible as
  such.
- **Free-text `explains`.** Without the enum a small model writes "all tests" or test
  names; ids it cannot invent are easier to check and cheaper to emit.

## Consequences

- With the switch on, a log with two or more failing tests costs a few hundred more input
  tokens (429 on the opening example) and has a different prompt version in the cache key.
- Coverage is the model's claim, checked only for well-formed ids. Whether a claimed group
  is really explained is not verified: the cause line of a claimed group need not be cited.
  `scripts/groups_report.py` reports how often the claims cover every test and how often
  they leave groups out, and the diagnoses with and without groups side by side, so the
  claim can be read against the evidence.
- The default changes only with a measurement: the run, the model and the numbers go into
  `docs/PROGRESS.md` and the README.

## Measurement (2026-12-07)

qwen2.5:3b on Ollama, CPU runner, 2,000-token budget, temperature 0, no cache, `eval`
workflow run 47827042450. Each log with two or more failing tests was diagnosed without
and with the groups. LogChunks: 30 of the 33 such logs before the job's 180-minute limit
(now 330 minutes for this option). A labelled line was cited in 12 without and 17 with;
7 logs gained it and 2 lost it (two-sided sign test p ≈ 0.18). On the one fixture with
several failing tests (the README's opening example) the labelled line was cited without
groups and not with them. The default stays off until a complete rerun and a look at that
regression.

## Amendment (2026-12-12): on by default

The complete rerun (`eval` workflow run 48791347497; qwen2.5:3b on Ollama, CPU runner,
2,000-token budget, temperature 0, no cache) used `groups-v2`, which shows JVM test names
as `Class.method` instead of fully qualified names clipped to 80 characters, and recorded
every citation. All 33 LogChunks logs with two or more failing tests finished:

- a labelled line was cited in 13 without groups and 21 with them; 12 logs gained it and 4
  lost it (two-sided sign test p ≈ 0.077);
- the largest group's cause line was cited in 5 without and 20 with;
- a usable diagnosis in 32 without and 33 with;
- diagnoses citing only stack frames: 1 in each arm (the one "with" case is a Go
  `repo_test.go:131: expected …` message that the frame pattern also matches);
- all 4 losses are nginx-proxy logs (79 to 81 refused connections), where the model with
  groups cited one verified `ConnectionError` line per group rather than the block
  LogChunks labels;
- mean input tokens 3,223 without and 3,555 with, output 421 and 374.

The rule the roadmap set was "on by default only if it does not lose labelled citations
overall, and only after checking frame-only answers". It gains 8 overall and frame-only
answers are not more common, so the default is now on. The README's opening example still
loses its labelled citation with groups (it cites four frames of the labelled exception);
ADR 0011 adds the exception line those frames belong to, so the brief shows the message
anyway. `--no-test-groups` and `CI_PINPOINT_TEST_GROUPS=false` turn the groups off. Because
the setting is part of the cache key, entries stored with it off are not reused.

