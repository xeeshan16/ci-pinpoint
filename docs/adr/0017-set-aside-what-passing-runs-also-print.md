# ADR 0017: Set aside what passing runs of the same job also print

- Status: accepted
- Date: 2026-12-31

## Context

A failed job's log is full of lines that look like errors and are printed on every run,
passing or not. In this project's own CI, setup-uv prints `Could not find file: .../uv.toml`
(it scores as a missing file) before every job; Maven's `Downloading from central:
.../failureaccess-1.0.1.pom` scores as a failure; Node actions print deprecation warnings
that say "errors". A test suite that logs expected exceptions (`java.lang.IllegalStateException:
boom` in kafka-llm-enricher) looks like a crash. These lines take excerpt budget, and the
roadmap's most common model miss is citing an error that did not fail the build
([ADR 0014](0014-read-the-misses-before-changing-the-prompt.md)).

The other question a developer asks first, "is this my change or is it flaky?", cannot be
answered from one log. Both need the same input: logs of the same job when it passed.

## Decisions

- **Opt-in, from GitHub Actions or files.** `--compare-passing N` (also
  `CI_PINPOINT_COMPARE_PASSING`, the action's `compare-passing` input and the MCP tools'
  `compare_passing` argument) fetches up to N (at most 10) passing runs of the same job:
  other attempts of the same workflow run first (a passing re-run of the same commit), then
  the newest completed runs of the same workflow on the same branch, then on the default
  branch. A run counts when its job of the same name succeeded, whatever the rest of the
  run did. `--passing-log PATH` takes passing logs for any CI. Off by default because it
  costs a log download per run and up to about 40 API calls per job.
- **Exact match of masked lines, no model.** A line matches when its text, with numbers,
  hashes, timestamps and durations masked (the template miner's masking), was printed by a
  passing run. Lines under 8 characters after masking never match. Nothing is learned
  across runs and nothing is sent to a model, so the comparison is deterministic and the
  passing logs are never prompt input.
- **Set aside, not removed.** A matched line keeps a tenth of its score: it seeds no block,
  so the budget goes to lines only the failed run printed, but it can still be context inside
  a block something new seeded, and the failed step's tail is still shown whole. The excerpt
  marks such lines with `≈`. The prompt is unchanged.
- **"Nothing new" needs the step's end too.** The brief counts error lines (lines that would
  seed a block, the exit status excluded) set aside and new. The first version said "nothing
  new" when no error line was new; on real failures that was wrong twice in 39 (below): a
  cause such as `the response contains terminal escape sequences; pass
  --allow-escape-sequences` uses no error word and never seeds. So the last lines of each
  failed step count as well: any of them that no passing run printed is new, whatever its
  score. When nothing is new, the brief says the job may be flaky (likely flaky when a
  passing run built the same commit) or that the cause is not in the log, instead of
  presenting old noise as the cause. The action's `nothing-new` output exposes it.
- **Only runs of the same repository.** The workflow-runs `branch` filter matches a name,
  and a fork's pull request runs under the fork's branch name. A stranger's run could then
  set aside the lines that explain this failure, so a candidate run must be built from the
  same head repository (the base repository on the default branch).
- **Fetching passing runs never fails the brief.** A GitHub error while fetching them is
  logged and the job is diagnosed without the comparison. The GitHub client now retries a
  dropped connection, a timeout, 429 and 5xx twice with back-off (the first measurement run
  died on a connection reset).

## Measurement

`scripts/history_scan.py` on every failed job of a failed run that GitHub still kept logs
for in this project and its two sibling repositories (39 jobs, `data/history-jobs.tsv`;
cause lines labelled by hand in 34), up to 3 passing runs each, 2,000-token budget, no model,
2026-12-31 ([results](../results/passing-runs-2026-12-31.md)):

- A passing run of the same job was found for all 39. None was on the same commit.
- 61 of 413 error lines were set aside (14.8%).
- Error-like lines that a passing run also printed, in the excerpt: 69 before, 26 after; jobs
  with any: 21 before, 11 after. 15 of the 26 are in one job, an eval gate whose failed step's
  tail is a results table.
- The labelled cause line was in the excerpt in 33 of 34 before and in the same 33 after,
  and it was never set aside (34 of 34 still count as new). The comparison freed budget but
  added no labelled line on these logs: the excerpt already had the cause.
- "Nothing new": 2 of 39 with the first rule, both wrong (the escape-sequences cause above,
  and an eval gate whose threshold is only in the command), 0 of 39 with the step's end
  counted. None of the 39 was a flaky failure, so how often "nothing new" catches a real
  flake is not measured.

## Consequences

- A cause line that is also printed by passing runs (a warning that becomes fatal only
  under a flag the failed run set) is set aside. It stays visible as context when something
  new is near it, and the brief lists the set-aside lines, but it seeds nothing.
- The verdict depends on which passing runs are found: the newest ones, which may be built
  from later commits. A change that fixed the failure makes its lines new, which is right; a
  change that also altered unrelated output makes more lines new, which only makes "nothing
  new" rarer.
- GitLab and other CI systems need `--passing-log` until their APIs are wired in.
