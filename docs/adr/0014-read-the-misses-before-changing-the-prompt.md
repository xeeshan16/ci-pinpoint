# ADR 0014: Read the misses before changing the prompt

- Status: accepted
- Date: 2026-12-19

## Context

ADR 0013 ended with the model citing no labelled line in 80 of the 187 held-out logs that
showed it one, and guessed that the next gain was in the prompt. Nothing said what the
model cited instead.

## What the misses show

`scripts/misses_report.py` sorts them without a model call. On the dev split (189 logs,
`qwen2.5:3b`, 2,000 tokens,
[run 50490198456](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50490198456), read by
[run 50493513088](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50493513088)) a
labelled line was shown in 161 logs and cited in 120. Of the 41 misses, 16 cite another
error, 10 a line next to the labelled one, 6 another copy of the same message, 5 a line
with no failure signal, and 4 gave no usable diagnosis. Two things stood out:

1. **The same lines were shown for every project.** Travis prints a `system_info` fold with
   the output of `sudo -V`, and the timeout signal matched `Password prompt timeout: 0.0
   minutes`. The block was in up to 91 of 189 excerpts and took 9.9% of all excerpt tokens.
   No line of it is ever labelled.
2. **The line scores often know better than the answer.** The three highest-scored shown
   lines include a labelled one in 22 of the 41 misses.

## Decisions

- **Travis's `system_info` and `worker_info` folds count as set-up**, like GitHub's "Set up
  job". The rule (044881b) was: merge only if recall on all logs does not drop and dev
  diagnoses cite a labelled line at least as often.
- **The model is not told which lines scored highest.** Tried as one sentence after the log
  with up to three line numbers. The rule (1ba0b1b) asked for a net gain of 8 dev logs
  before spending held-out ones; it gained 11 and lost 15
  ([run 50494415991](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50494415991)),
  so the code was removed. Finding a label in 22 misses said nothing about the 120 logs the
  model already had right, where the scores point elsewhere in 44.
- **Read the misses first.** The model-eval workflow prints the report, and `report_only`
  prints it for an earlier run in about two minutes.

## Result

Line recall, no model, all 773 LogChunks logs
([before](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50493513998),
[after](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50498868344)):

| | 500 tokens | 1,000 | 2,000 | 4,000 | failure shown (2,000) | tokens used (2,000) |
|---|---|---|---|---|---|---|
| before | 53.8% | 67.5% | 76.6% | 81.9% | 89.8% | 1,583 |
| after | 56.0% | 69.5% | 77.0% | 82.1% | 90.0% | 1,519 |

Logs whose diagnosis cites a labelled line, `qwen2.5:3b`, shipped prompt: dev 120 to 121 of
189; the 200 held-out logs 107 to 117
([run 50498962631](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50498962631)).
Against `tail` on those 200 (44.0%, unchanged): +14.5 points, 95% interval +4.4 to +25.4.

**That interval is not a confirmation.** It is the second look at the same 200 logs, after a
first look that did not exclude zero, and 8759acf said before the run that it would not be
reported as established. 384 held-out logs are outside this sample, and only those with
several failing tests were diagnosed before (ADR 0010); they are the place to confirm it, once.

## Consequences

- The fix is specific to Travis, and so is LogChunks. On the six GitHub Actions logs nothing
  changed (6 of 6 at every budget). It helps people reading Travis logs; it is not evidence
  about GitHub Actions.
- Text that many repositories share is now a check, not a discovery: the report lists it, and
  after the fix there is none on the dev split.
- Reading the code for this showed that the evaluation asks a slightly different question
  than `explain`: `explain` also names the steps that reported an error. That comes first on
  the roadmap, before those 384 logs are used.
