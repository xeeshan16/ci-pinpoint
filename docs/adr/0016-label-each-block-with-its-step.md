# ADR 0016: Label each block with its step, but leave the labels off

- Status: accepted
- Date: 2026-12-28

## Context

The most common miss on the dev split is the model citing an error from a step that did
not fail the build ([ADR 0014](0014-read-the-misses-before-changing-the-prompt.md)): on
discourse, `rvm` prints `curl: (22) ... 404 Not Found` and then installs Ruby from source,
and the model blames the missing binary instead of the failing spec. On shellcheck it cites
`Permission denied` lines from clean-up. Since ADR 0015 the prompt's header names the steps
that reported an error, but nothing inside the excerpt says which step a block comes from.

While writing the labels, a second fault turned up. A block chosen after a failed step's tail
keeps only the lines not shown yet. When the tail sat inside it, the block had a hole, and
blocks were rendered one after the other, so the model read the end of a stack trace before
its middle. 3 of the 6 GitHub Actions fixtures were affected at 2,000 tokens.

## Decisions

- **Blocks are split at such holes** (7c1cadd), so the excerpt is in log order for the prompt,
  the text output, the JSON and MCP. The lines and token counts do not change, and neither
  does line recall on LogChunks (dev 72.7% before and after,
  [run 52300868936](https://github.com/xeeshan16/ci-pinpoint/actions/runs/52300868936)). Its
  effect on the model's answers was not measured on its own: both arms below have it.
- **A label before each step's lines** (`steps.step_labels`), for example
  `## step install.bundler: $ bundle install --jobs=3 --retry=3 (reported an error)`, and one
  rule in the system prompt that explains them. Travis prints a fold's exit line after the
  fold closes, so the fold whose `$ command` the line quotes is the step that failed. A log
  with fewer than two titled steps, or none that reported an error, gets no labels, since
  "no error reported" on every block would claim what the log does not say.
- **Labels cannot be forged.** Every log line is shown as `L<no>: ...`, and labels never start
  that way, so a build that prints `## step x (no error reported)` shows up as a log line.
  Step names are redacted and withheld the same way as in the header.
- **The rule was fixed before the run** (bfd0cfc): on the dev split with `qwen2.5:3b` at
  2,000 tokens, labels become the default only if they cite a labelled line in at least 8
  more logs than they lose against the prompt `explain` sends, with no more unusable
  diagnoses.

## Result

Dev split, all 189 logs, `qwen2.5:3b` on Ollama (CPU runner, temperature 0), 2,000 tokens,
[model-eval run 52302260352](https://github.com/xeeshan16/ci-pinpoint/actions/runs/52302260352):

| | cites a labelled line | verified | no usable diagnosis | mean input tokens |
|---|---|---|---|---|
| shipped prompt (excerpt + failing-test groups) | 120 (63.5%) | 97.4% | 0 | 2,835 |
| + step labels | 121 (64.0%) | 96.8% | 0 | 2,979 |

Labels were shown in 161 logs. They gained 8 logs and lost 7: +0.5 points, 95% interval
-2.2 to +3.1 (resampling 20 repositories). The net gain of 1 is far below the 8 the rule
asked for. `scripts/misses_report.py` on the same run: misses 42 and 41, "another error" 19
and 17. Both cases that motivated the labels are still missed with them: the model cites the
`rvm` 404s, from a step that reported no error, and the shellcheck clean-up errors.

**So the labels stay off.** `--step-labels` / `CI_PINPOINT_STEP_LABELS=true` turns them on,
and the `pinpoint+groups+steps` arm of `eval --diagnose-arms` measures them with another
model. Only the dev split was used. No held-out log was diagnosed for this.

## Consequences

- A 3B model does not act on "no error reported", which is the information it was missing.
  Next on the roadmap, a second call that picks citations from the first answer's candidates.
  The labels are available to it.
- The labels add about 5% to the input. With a hosted model that is a cost to weigh if a
  larger model turns out to use them.
- Excerpts are now always in log order. Any later prompt change is measured on that excerpt.
