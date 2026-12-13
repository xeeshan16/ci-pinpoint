# ADR 0012: Keep rejecting a repeated quote cited at the wrong number, and measure verification changes by replay

- Status: accepted
- Date: 2026-12-13

## Context

A citation is verified when its text matches the line it names, relocated when the text
is on exactly one other shown line, and rejected otherwise (ADR 0001). In the complete
groups rerun ([eval run 48791347497](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48791347497),
qwen2.5:3b) 39 of the 62 rejected citations were "ambiguous elsewhere": the quoted text is
on several shown lines and the number is none of them. On 2026-12-12 that is how the README
example lost its citation of the labelled `IllegalArgumentException: unknown PII type`
message, which is printed once per failing test.

The obvious fix: take the matching line nearest the cited number (closest match first:
the same text, then the quote inside the line, then a fuzzy match), marked as corrected.
It changes verification for every log, so it was measured before it could ship.

## How it was measured

A model rerun of the 33 LogChunks logs with two or more failing tests takes about 85
minutes, and the same model at temperature 0 gave a different answer on the README log
on consecutive days. The groups job log already holds every citation each arm gave, and
the excerpt and groups are deterministic. `scripts/citations_replay.py` rebuilds them,
hands the logged citations back as the model's reply, and compares the outcome with the
log. That isolates the verification change from model variance and needs no model. Through
unchanged verification it gives back the logged outcome: on main, every count is equal
before and after on all 34 cases ([eval run 49116051548](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49116051548)),
and a test pins this on the README log.

The rule was set before the LogChunks replay was read (commit 0d1b09b on the branch):
nearest becomes the default only if no logged verified citation is lost, no arm loses a
case citing a labelled line, and the newly accepted citations are labelled at least as
often as the citations the run already verified.

## Result

Replaying job 150004949306 of run 48791347497 through branch `nearest-citations`
([eval run 49115500337](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49115500337)):

| LogChunks, 33 logs | without groups | with groups |
|---|---|---|
| rejected citations, before → after | 48 → 21 | 13 → 2 |
| newly accepted (labelled) | 19 (1) | 10 (0) |
| labelled share of verified citations, before → after | 30.4% → 26.4% | 34.4% → 31.0% |
| logs citing a labelled line, before → after | 13 → 13 | 21 → 21 |

Nothing was lost, but 1 of the 29 newly accepted citations is labelled (3.4%), against 62
of 192 (32.3%) already verified. 20 of the 29 come from six Lantern logs that repeat the
same settings-file and GLib errors; the rest are repeated stack frames, `sudo version`, and
scikit-learn's BLAS search lines. In none of the 29 was another line with the same text a
labelled one, so the problem is not which repeat gets picked: a line that repeats is
usually not the cause, and the model citing it at a number where it is not was a useful
sign. On the README log, the 2026-12-11 answer gains a frame; the 2026-12-12 answer would
gain the labelled message (replayed locally, the fixture is in the repository).

## Decision

- **Keep the rule as it is.** A quote on several shown lines that does not match the cited
  one is rejected. The nearest rule stays on the `nearest-citations` branch (b5d9af2), not
  on main.
- **Measure verification changes by replay first.** `scripts/citations_replay.py` and the
  `eval` workflow's `replay_job` input are on main; a change to `diagnose/citations.py` gets
  a replay of the latest groups job before it merges, and a model rerun only when the
  replay passes.

## Alternatives considered

- **Ship nearest as an opt-in setting.** It would add a flag few would turn on, to accept
  evidence that is mostly noise by this measure.
- **Accept a repeated quote only when it is a failing-test group's cause.** The README case
  is one (the message is G1's cause); whether the Lantern lines are is not checked. It came
  from reading this replay, so the same 33 logs cannot confirm it; it is on the roadmap with a
  replay of a later run as its test.

## Consequences

- The README example with groups still has no labelled citation on the 2026-12-12 answer;
  the message is shown in its failing-test group in the same brief.
- The replay can see only the final reply of each arm: a diagnosis that was kept after a
  repair, or a model that would answer differently once a citation verifies, is outside
  it. Logged texts are clipped to 160 characters; citations that matched no line are not
  replayed for that reason.
