# ADR 0015: Confirm the gain over `tail` once, on logs the model was never asked about

- Status: accepted
- Date: 2026-12-20

## Context

On 200 held-out logs the shipped prompt cited a labelled line more often than `tail`, but
the first interval included zero and the second came from looking again
([ADR 0014](0014-read-the-misses-before-changing-the-prompt.md)). The evaluation also asked the
model a slightly different question than users do: `explain` names the steps that reported an error and
`eval --diagnose` did not.

Reading how those names are made turned up three faults in `explain` itself. A name copied
from a failing command kept the command's secrets, after they had been redacted from the
log line. On Travis a command that failed inside a fold was called `(top level)`. And a name
that addressed a model stood outside the fence, unflagged.

## Decisions

- **One way to name failed steps** (`steps.py`), used by `explain` and by every arm of the
  evaluation. A test compares the two prompts word for word. Names are redacted, taken from
  the command Travis quotes when the section has no name, withheld when they address a model,
  and cut to 200 characters and five names.
- **Fresh logs by construction.** `--sample-skip 200` continues the sample order after the
  first 200 logs, so the 384 others share no log with them.
- **One comparison counts, chosen before any answer** (883c190): the shipped prompt against
  `tail` on the logs without failing-test groups, because ADR 0010 had diagnosed the others.
  The README may say "better than `tail`" only if its 95% interval excludes zero.
- **Dev goes first.** If naming the steps had cost 8 of the 121 dev logs whose diagnosis cited
  a labelled line, the held-out logs would have stayed unused. It cited one in 124
  ([run 50628467350](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50628467350)).
- **50,000 bootstrap resamples instead of 2,000.** This came after the answers. The first
  report said +1.5 to +20.8, and on the same answers the lower bound moved by over a point
  between seeds. 728bd3c committed to the recomputed interval before it was known.

## Result

`qwen2.5:3b`, 2,000 tokens, answers from
[run 50632311912](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50632311912), interval
from [run 50646073946](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50646073946), which
calls no model:

| logs | logs / repositories | excerpt cites a label, `tail` does not | the reverse | difference | 95% interval |
|---|---|---|---|---|---|
| **without failing-test groups (the one that counts)** | 365 / 59 | 83 | 43 | **+11.0 points** | **+1.1 to +20.4** |
| with failing-test groups | 18 / 3 | 9 | 1 | +44.4 points | too few repositories |
| all | 383 / 60 | 92 | 44 | +12.5 points | +2.6 to +22.3 |

The interval excludes zero, so the README now says that the excerpt gives this model a better
diagnosis than `tail`.

**How firm that is.** Not very. The first two checks were computed afterwards from the
outcome per log that the run prints:

- One of the 384 logs has no `tail` answer: the model ran into the 900-second limit, twice.
  Counted as if `tail` had cited the failure there, the interval is +0.8 to +20.2.
- Without any one of 57 of the 59 repositories the interval still excludes zero. Without
  `major/MySQLTuner-perl` it starts at -0.3, and without `Tj/git-extras` at 0.0.
- The answers are fresh, the logs are not entirely: line recall was measured on all of them
  without a model, also when ADR 0014 changed the excerpt.

## Consequences

- The claim is about one 3B model and Travis logs from 2018 to 2019. A larger model, and
  GitHub Actions logs, remain to be measured.
- All 584 held-out logs have now been used for this question. A later change to the prompt or
  the excerpt can be compared on them, but not confirmed on them.
- The model cites no labelled line in 139 of the 360 logs that showed it one. The most common
  miss is still another error (73).
- Briefs cached before the redaction fix may hold a secret. They are not served any more, and
  `ci-pinpoint cache clear` deletes them.
