# ADR 0013: Judge the excerpt by the model's answer, not only by what it shows

- Status: accepted; the numbers were measured again after the excerpt changed, see
  [ADR 0014](0014-read-the-misses-before-changing-the-prompt.md)
- Date: 2026-12-18

## Context

The evaluation so far (ADR 0003) measures which lines are shown: on the held-out split the
excerpt shows a labelled line in 91.6% of logs, `tail` in 69.7%. What a user wants is a
better diagnosis, and nothing measured that. The one model-level number (a labelled line
cited in 20 of 40 logs) had nothing to compare it with: the same model might do as well
with the last 2,000 tokens of the log, which cost nothing to select.

## Decision

`eval --diagnose-arms` asks one model about the same logs several times and changes only
the lines it sees: `tail`, `grep`, our excerpt, and our excerpt with the failing-test
groups (what `explain` sends). Redaction, fence, prompt, schema, repair, citation checks
and token budget are the same for all.

- **Score:** the share of logs where a verified citation is a labelled line. Prose is not
  graded: that needs a second model as judge, and its errors would be harder to see than
  the difference being measured.
- **Interval:** a paired bootstrap that resamples *repositories*. The sample has about three
  logs per repository and one project's failures look alike; resampling logs would treat
  them as independent. Below five repositories no interval is printed.
- **Failures:** an answer that never becomes a usable diagnosis counts against its arm. A
  provider error says nothing about the lines, so that log leaves every arm and is counted.
- **Cost:** each answer is journaled under a hash of the model, settings, prompt versions and
  the exact text shown. Runs can be resumed, split into shards and merged without a model
  call, arms that show the same text share an answer, and `--max-cost` stops before a log
  that could pass the cap.
- **The rule came first.** Commit d4ade5c says, before any result, that the main comparison is
  the shipped prompt against `tail` on 200 held-out logs, and that the README claims a
  better diagnosis only if the interval excludes zero.

## Result

`qwen2.5:3b` on CPU runners, 2,000 tokens, 200 test-split logs from 60 repositories. The
[first run](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50301919612) answered 189
before one shard crashed, and the
[resumed run](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50320289373) asked only
for the other 11 and reports all 200:

| the model is shown | a labelled line was shown | cites a labelled line | tokens in |
|---|---|---|---|
| excerpt + failing-test groups (shipped) | 93.5% | 53.5% | 3,070 |
| excerpt | 91.5% | 53.5% | 3,057 |
| `tail` | 66.5% | 44.0% | 3,499 |
| `grep` | 58.0% | 38.5% | 1,779 |

Shipped against `tail`: **+9.5 points, interval -0.5 to +20.2**. It includes zero, so by the
rule this is not a demonstrated improvement. It cites a labelled line in 49 logs where
`tail` does not, and the reverse happens in 30. Against `grep`: +15.0 points (+3.4 to +26.5);
that was not the main comparison and is not corrected for looking at several.

The excerpt's lead shrinks from 27 points of logs *shown* a labelled line to 9.5 of logs
*citing* one. With the excerpt, the model cited none in 80 of the 187 logs where one was in
front of it. At this model size the next gain is in what the model does with the excerpt.

The groups changed nothing here (one log gained, one lost), because few logs have two or
more failing tests. Their effect is measured on those logs in ADR 0010.

## Consequences

- The README reports the comparison with its interval and does not say the excerpt improves
  the diagnosis. Line recall stays the headline because that difference is established.
- A change to selection or to the prompt can be judged on answers in under two hours
  of wall time (16 parallel jobs), and a change that keeps some prompts identical pays only
  for the others.
- The same 200 logs should not be used to tune: they are the held-out split. Work on the
  model's use of the excerpt belongs on dev.
- One 3B model was measured. Whether a larger one closes the gap between shown and cited, for
  both arms, needs a hosted model and someone's key; the command is in the README.
- The run also found a crash: an IPv6 URL in the log ended the diagnosis (fixed in e42dbdf,
  see the changelog). Unexpected errors therefore still stop a shard: its finished answers
  are kept, and hiding the error would have hidden the bug.
