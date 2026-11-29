# ADR 0007: Link the failure to the diff deterministically, then let the model pick

- Status: accepted
- Date: 2026-11-29

## Context
A brief says which log lines broke the build. The next question a reviewer, or a coding
agent on a branch, asks is which part of the change did it. CI knows what it built: a pull
request's diff, or a push's commits. Given that diff, the tool can answer the question
directly instead of leaving the reader to map stack frames to files by hand.

Two ways to answer it:

1. **Give the model the whole diff** next to the excerpt and ask. Simple, but diffs are
   large (the six real cases range from 4 to 28 files and up to 155 KB), so a 2,000-token
   excerpt would be outweighed by the diff, a small local model would drown, and nothing
   would check the answer.
2. **Link deterministically first.** Logs name source files in a few recognisable shapes:
   Python tracebacks, JVM stack frames and class names, `path:line[:col]` compiler and
   linter output, pytest node ids, formatter reports. Each reference that resolves to a
   changed file is evidence, and a reference to a line inside a changed hunk is about the
   strongest evidence a log can give.

## Decision

Linking is deterministic and needs no model (`changes/link.py`). Each changed file is
scored by the log's references to it, weighted by their strength (a line inside a changed
hunk 6, the file 3, a fully qualified class name 2.5, a unique bare file name 1, a failing
test named after the file 1) and by where the line is (inside the selected excerpt 1.0, in
a failed step 0.4, elsewhere 0.15, a command echo 0.1). Per file, the best line counts in
full and the others add at most as much again, so a 200-frame stack trace cannot outweigh
one line inside a hunk. Files below a score of 1.0 are mentioned in passing, not
implicated. Paths are matched by suffix with at least two parts, after stripping known CI
workspace prefixes; an absolute path may end in a top-level file unless it points into
installed third-party code.

With a model, only the top suspects (up to five, plus changed build or CI files, which
logs rarely name) are shown, each with an id, its log evidence and up to ten changed lines
centred on the line the log pointed at, within about 1,000 tokens. The model answers
`culprit` with an id or `none`, after its citations. An id that was not offered, or an
ambiguous answer, is dropped with a warning; a culprit is never a free-text path.

The diff is untrusted input like the log: secrets are redacted, lines that read like
instructions to a model are withheld, look-alike fence tags are defused, and lines are
clipped.

## Consequences

- Without a model the tool already answers "which change", with the evidence for each
  suspect, in well under a second; that is what the GitHub Action shows when no model is
  configured.
- The model can only blame a file the log points at (or a changed build file). A culprit
  the log never mentions, such as a configuration default whose effect surfaces in another
  file, can be named only as context. On the spring-config case the fix touched both the
  file in the stack trace and one the log never names; the tool ranks the first.
- The weights were set while looking at six real failures from one Java project, so they
  are a reasoned starting point, not a fitted model. A labelled set of failures with their
  diffs across languages is needed to measure and tune them; it is on the roadmap.
- The prompt changes only when a diff is given (`diagnose-v4+changes-v1`), so cached
  briefs and measured numbers without a diff stay valid.
