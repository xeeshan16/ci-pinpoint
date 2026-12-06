# ADR 0009: Group failing tests by cause, without a model

- Status: accepted
- Date: 2026-12-06

## Context

A job that fails many tests gets one diagnosis. The opening example in the README is such
a job: kafka-llm-enricher's CI on 2026-10-25, 4,621 lines, 19 failing tests. The excerpt
and the diagnosis name one cause, but a reader cannot tell from them whether that cause
explains all 19 failures or only some, and a coding agent fixing the build has no list to
work through. The roadmap item was "per-test failures as separate findings": find the
failing tests, group them by cause, and let a developer or an agent fix one cause at a
time.

Every test framework prints its failures in a fixed shape (Surefire's `<<< FAILURE!`
blocks, pytest's short summary, Go's `--- FAIL:`, Jest's `●` headers), and the cause of a
failure is a line inside that shape. Three questions had to be answered:

1. **Which line is the cause?** A Java failure can be a chain of five exceptions; a Python
   traceback can hold several; an assertion library may print a message on lines below an
   empty `java.lang.AssertionError:`.
2. **When do two causes match?** The same refused connection prints a different port or
   container id per test, and the same assertion prints different values.
3. **Should a model do this?** It could read each failure and say which ones share a
   cause.

## Decision

- **Parse the report formats deterministically**: Surefire/Failsafe (JUnit 4 and 5, with a
  fallback to the `Failures:` / `Errors:` summary), Gradle, pytest (short summary, else
  sections), unittest, Go (messages before the result line under `-v`, after it without;
  parents of failed subtests dropped), Jest, Vitest, RSpec and Minitest. A format is
  recognised by its own markers only, so a log that matches none gets no failure list
  rather than a guessed one.
- **The cause is the most specific line**: the last `Caused by:` of a Java chain (its
  root), the last exception line of a Python traceback (pytest `E` lines, unittest), or
  the first message line under the test (Go, Jest, RSpec). A cause line that carries no
  message of its own (`java.lang.AssertionError:`, `NoMethodError:`, Jest's
  `expect(received).toBe(expected)`) is joined with the next one or two message lines.
- **Causes match on masked text, assertions on exact text.** Numbers, hashes, UUIDs,
  timestamps and durations are masked with the same masks as the template miner (ADR
  0002), so `Connection to 10.0.0.7:5432 refused` and `... 10.0.0.9:5432 refused` match.
  An assertion message (`assert`, `expected`, `Expecting`, `to be`, ...) must match
  verbatim: two failures with different values are two problems, and masking them would
  merge every `expected:<N> but was:<M>` in a log.
- **No Drain-style fuzzy merging of causes.** Merging "Table 'users' doesn't exist" with
  "Table 'orders' doesn't exist" is sometimes right (one missing migration) and sometimes
  wrong, and a wrong merge hides a failure behind another. A group that is too small is
  visible; a group that is too large is not.
- **No model.** The grouping has to be cheap enough to run on every brief and in
  `--no-llm` mode, exact enough to count on (19 means 19), and its lines must be quotable
  like citations. A model can be given the groups later (see Consequences); deciding the
  groups is not where it adds most.
- **Everywhere the brief goes**: a `failures` section in the JSON (all groups up to 20,
  test names up to 20 per group, exact counts), the five largest groups in text and
  Markdown, one line in the annotation, and a `list_failures` MCP tool that lists every
  group with its tests so an agent can work through them with `get_log_lines`. Cause
  lines that read like instructions to a model are marked, as excerpt lines are (ADR 0004).
- **The excerpt and the prompt are unchanged.** Both are measured (line recall on
  LogChunks, the real-model runs); adding the groups to either is a separate change with
  its own measurement.

## Consequences

- The real 19-failure log now says "18 x L715 `Caused by: java.lang.IllegalArgumentException:
  unknown PII type ...`" and lists one more test whose assertion quotes that message. The
  excerpt already showed the message (at L3567, under another test); what is new is that
  18 of the 19 failures are known to come from it.
- Measured on LogChunks and the fixtures in CI (`scripts/failures_report.py`, README):
  how many logs yield failing tests, how often tests share a cause, and whether the
  largest group's cause line is labelled and already in the excerpt. LogChunks labels the
  failure reason, not each test, so this checks relevance, not that every test was found.
- Formats outside the list (TAP, NUnit, xUnit.net, PHPUnit, Cargo, Mocha's default
  reporter) give no list. Each is a parser of 20 to 40 lines with a fixture.
- Next steps on the roadmap: show the groups to the model so its diagnosis covers the
  largest one, and diagnose each group separately when the causes differ.
