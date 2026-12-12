# ADR 0011: Add the exception a cited stack frame belongs to, marked as the tool's

- Status: accepted
- Date: 2026-12-12

## Context

With the failing-test groups shown (ADR 0010), qwen2.5:3b answered the README's opening
example with four citations, all `at …` frames (`PipelineRegistry.from`,
`EnricherAutoConfiguration.enricherPipelineRegistry` and two JDK frames). Every one is a
real log line, so the citation check accepts them and the brief counts as usable. But a
frame says where an exception was thrown, not what it said: the line a developer needs,
`Caused by: java.lang.IllegalStateException: … unknown PII type 'pan,iban,email,phone'`,
sits directly above those frames and was not cited.

In the complete rerun (eval run 48791347497) this was rare: one log with groups and one
without, of 34 per arm. It matters anyway, because it is the log the README is built around
and groups are now on by default.

## Decision

- **Walk the trace, not the model.** For every verified citation that is a stack frame,
  find the exception line its trace belongs to: up over `at …` / `... N more` frames
  (JVM, JavaScript, .NET), allowing up to three lines of a multi-line message or a
  `Stack Trace:` heading, to a line that reads as an exception header (`Caused by:`,
  `Suppressed:`, `SomethingError:`, `SomethingException :`, pytest's `E   …Error:`); or
  down over `File "…", line N` frames and their indented source lines (Python) to the
  exception the traceback ends with. No header found means nothing is added.
- **Mark it as the tool's.** The line goes into `diagnosis.frame_exceptions` (line, text and
  the frames that led to it), not into `citations`. The text output shows it with `+` and
  "added, not cited", Markdown says "added by ci-pinpoint, not cited", and the annotation
  lists it separately. Evaluation counts model citations only; `scripts/groups_report.py`
  reports separately whether a labelled line is cited or added.
- **Same guard as citations.** A line flagged as instruction-like in the excerpt, or one
  that reads like an instruction anywhere in the log, is never added. A line the model
  already cited is not added again. At most three lines are added.

## Alternatives considered

- **Reject frame-only answers and ask for a repair.** Costs a model call (about a minute on
  a CPU runner) to get a line the log already determines, and a small model may cite frames
  again.
- **Tell the model in the prompt to cite exception lines, not frames.** Changes the prompt
  for every log and needs its own measurement; frames are sometimes the right evidence
  (the culprit file of ADR 0007 is found from them).
- **Add the innermost `Caused by:` of the chain instead.** Often the root, but not always
  the exception the cited frames belong to; the owning exception is what the model pointed
  at, and the failing-test groups already carry the innermost cause per test (ADR 0009).

## Consequences

- No extra model call or tokens; the walk is bounded (400 lines up or down).
- Go goroutine dumps and other frame layouts get nothing added yet.
- The model's evidence and the tool's addition are separate fields, so a consumer that
  trusts only verified model citations is unaffected.
