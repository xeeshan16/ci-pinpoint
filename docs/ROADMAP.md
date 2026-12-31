# Roadmap

Where ci-pinpoint goes after v0.1.0. Items are ordered by how much they would help
someone using it today. Each "good first issue" item is small enough for a first PR
and names the files to start from; see [CONTRIBUTING.md](../CONTRIBUTING.md).

## Next (v0.2)

- **A GitHub Actions evaluation set.** LogChunks is Travis CI from 2018 to 2019; the
  GitHub Actions evidence is six hand-labelled logs. Collect 100+ public failed Actions
  logs across languages, label the root-cause lines, and publish the labels (not the
  logs) with a fetch script, so the eval measures today's CI.
- **A repeated group cause cited at the wrong number.** Taking the nearest of the lines a
  repeated quote matches was measured and not merged
  ([ADR 0012](adr/0012-keep-rejecting-repeated-quotes-at-the-wrong-number.md)): 1 of the 29
  citations it would accept on LogChunks is labelled. A narrower rule: accept such a quote
  only when its text is the cause of a failing-test group the log reports (the README's
  `unknown PII type` message is G1's cause; whether the Lantern settings errors are causes
  is not checked yet). It was suggested by that replay, so test it on a later groups run: dispatch `eval` with
  `replay_job` set to that run's job id and apply ADR 0012's rule.
  *Good first issue:* `src/ci_pinpoint/diagnose/citations.py`, `scripts/citations_replay.py`.
- **Cite the failure that is shown.** On 384 held-out logs, qwen2.5:3b was shown a labelled
  line in 360 and cited none in 139 of them. The most common miss on dev is an error from a
  step that did not fail the build (a missing Ruby binary that was then built, a
  `permission denied` during clean-up). Naming the strongest lines was tried and dropped
  ([ADR 0014](adr/0014-read-the-misses-before-changing-the-prompt.md)), and so was labelling
  each block with its step and whether that step failed: 8 dev logs gained, 7 lost
  ([ADR 0016](adr/0016-label-each-block-with-its-step.md)). Next to try, judged with
  `scripts/misses_report.py`: a second call that picks citations from the first answer's
  candidates, on dev with the rule fixed first. Every held-out log has been diagnosed once
  (ADR 0015), so a confirmation needs the GitHub Actions set below.
- **The model-level comparison with a larger model.** `eval --diagnose-arms` can run a hosted
  model with `--max-cost` and `--resume`; only a 3B local model has been measured. It needs a
  key, or a bigger local model on a machine with a GPU. Also run calls concurrently: today
  one process asks one question at a time and `--shard` is the only parallelism.
- **One diagnosis per failing-test group.** The model can now be told the groups and say
  which it explains (below, opt-in). When it leaves groups out, diagnose those separately
  (one call per group, capped), and decide from the `groups_report.py` numbers how often a
  single diagnosis leaves groups unexplained before paying for the extra calls.
- **A labelled set of failures with their diffs.** Diff-aware diagnosis (below) was built
  against six real failures from one Java project. Mine failed runs of public pull
  requests whose next commit fixed the build, across languages, label the fixed files, and
  report top-1 and top-3 accuracy of the linking and the model's pick against the grep
  baseline, so the reference weights can be measured and tuned.
- **Citations last without a diff.** The diff prompt lists citations last so a cut-off
  reply keeps its other fields; the prompt without a diff still lists them before the
  category. Since the schema limits (below) no reply has been cut off, so this matters only
  for hosted models and servers without grammar support; measure it on LogChunks before
  changing the order whose effect on the category was measured.
- **Measure "nothing new" on real flakes.** None of the 39 failed jobs in
  `data/history-jobs.tsv` was flaky. Collect public jobs that failed and passed on a re-run of
  the same commit, label them, and report how often the brief says nothing is new, against
  the 39 real failures where it never did. Then decide whether the prompt should hear it.
  *Good first issue:* `scripts/history_scan.py`, `data/history-jobs.tsv`.
- **MCP protocol 2026-07-28.** Support the newer handshake and `server/discover` so
  clients that only speak it can connect (today the server relies on their fallback).

## Done since v0.1.0

- **What passing runs also print is set aside** (unreleased): `--compare-passing` /
  `--passing-log`, the action's `compare-passing` input and `nothing-new` output, MCP
  `compare_passing`. On 39 real failed jobs, error-like excerpt lines passing runs also print
  went from 69 to 26 with no labelled cause lost
  ([ADR 0017](adr/0017-set-aside-what-passing-runs-also-print.md)).

- **The excerpt is in log order** (unreleased): a block with a hole that a failed step's tail
  fills is split, so no block reaches past another (3 of 6 GitHub Actions fixtures were
  affected). Same lines and tokens.
- **Step labels, measured and left off** (unreleased): `--step-labels` and the
  `pinpoint+groups+steps` arm. +0.5 points on 189 dev logs (interval -2.2 to +3.1)
  ([ADR 0016](adr/0016-label-each-block-with-its-step.md)).

- **Failure verdicts are evidence** (unreleased): TAP's `not ok`, Test::More's `Failed test`,
  `... unexpected success`, Rust panics and Lua tracebacks seed the excerpt. 354 lines raised
  in 51 LogChunks logs, 58 labelled; recall on those logs 48.9% to 59.1% (19 gained, none
  lost), all 773 logs 77.2% to 77.9%
  ([run 51792354710](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51792354710)).
  unittest's `... FAIL` list was tried and left out: its headers already score. The luvit log
  the pass-verdict rule cost needed Lua's `stack traceback:`, not a TAP signal.
- **TAP failing tests are grouped by cause** (unreleased): 14 more LogChunks logs get groups.
- **Passing tests are not evidence** (unreleased): a line ending in a test runner's pass
  verdict scores 0. 1,317 lines silenced in 80 LogChunks logs, none labelled; recall on
  those logs 59.8% to 61.8% (7 gained, 1 lost), all 773 logs 77.0% to 77.2%
  ([run 51340508962](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51340508962)).
- **The dataset is verified offline once downloaded** (unreleased): `eval --fetch` stopped
  depending on Zenodo's API after the first verified download.

- **The evaluation asks `explain`'s question, and the gain over `tail` is confirmed**
  (unreleased): every arm names the failed steps, and on 365 held-out logs no model had been
  asked about, qwen2.5:3b cites a labelled line 11.0 points more often with the excerpt than
  with `tail` (interval +1.1 to +20.4, rule fixed beforehand). The held-out logs are used up for
  this question ([ADR 0015](adr/0015-confirm-once-on-logs-nobody-asked-about.md)).
- **Step names are redacted, useful and bounded** (unreleased): see the changelog's security
  section; `ci-pinpoint cache clear` removes briefs cached before the fix.
- **The build machine's details stay out of the excerpt** (unreleased): Travis's `system_info`
  and `worker_info` folds count as set-up. Line recall on all logs +2.2, +2.0, +0.4 and +0.2
  points at 500 to 4,000 tokens; found by `scripts/misses_report.py`
  ([ADR 0014](adr/0014-read-the-misses-before-changing-the-prompt.md)).

- **Model-level evaluation against a baseline** (unreleased): `eval --diagnose-arms` gives the
  same model the excerpt, the `tail` or the `grep` lines; resumable, sharded, with a cost cap
  and intervals over repositories. On 200 held-out logs with qwen2.5:3b a labelled line is
  cited in 53.5% with the shipped prompt and 44.0% with `tail` (+9.5 points, interval -0.5 to
  +20.2, not established); 58.5% after the excerpt changed in ADR 0014.

- **Go test messages are not stack frames** (unreleased): a Go frame ends after the line
  number (optionally ` +0x…`), so `t.Error` output such as `repo_test.go:131: expected …`
  is scored as a message again. Measured with `scripts/frames_report.py --compare` on all
  773 LogChunks logs: 23 logs affected, none lost recall, one gained (0.06 to 0.40), and
  the headline numbers did not move.

- **Verification changes measured by replay** (unreleased): `scripts/citations_replay.py`
  replays a groups job's logged citations through the current verification, with no model,
  in about four minutes on CI. Its first use kept the "ambiguous" rejection as it is
  ([ADR 0012](adr/0012-keep-rejecting-repeated-quotes-at-the-wrong-number.md)).
- **Failing-test groups on by default** (unreleased): on the complete LogChunks rerun with
  qwen2.5:3b, a labelled line was cited in 21 of 33 logs with groups and 13 without (12
  gained, 4 lost, p ≈ 0.077), the largest group's cause line in 20 against 5, and frame-only
  answers were not more common; `--no-test-groups` turns them off
  ([ADR 0010](adr/0010-show-the-model-the-failing-test-groups.md), amended).
- **A cited stack frame brings its exception** (unreleased): the exception line a cited
  frame's trace belongs to is added to the brief, marked as added by the tool; on the
  README example it is the labelled line the model left out
  ([ADR 0011](adr/0011-add-the-exception-a-cited-frame-belongs-to.md)).

- **The failing-test groups in the prompt** (unreleased; opt-in at first, now the default): the
  model sees the four largest groups with their cause lines (citable, fenced, instruction-like
  causes withheld) and answers which it explains; the brief reports the coverage. With
  qwen2.5:3b on 30 LogChunks logs with several failing tests, a labelled line was cited in
  17 with groups against 12 without (7 gained, 2 lost), but the README's own example lost
  it ([ADR 0010](adr/0010-show-the-model-the-failing-test-groups.md)).

- **Failing tests grouped by cause** (unreleased): nine report formats, the root-cause line
  per test, groups by masked cause (assertions verbatim), in every output and the MCP
  `list_failures` tool. On LogChunks, 72 of 773 logs report failing tests; in 25 of the 33
  with two or more, tests share a cause
  ([ADR 0009](adr/0009-group-failing-tests-by-cause-without-a-model.md)).

- **Runaway replies from small models** (unreleased): the schema bounds every text field
  and allows 1 to 5 citations, which Ollama compiles into the decoding grammar; a reply
  cut off in a loop gets a repair that names it and is not echoed back with it. On the
  real-model fixtures, replies stopped at the output limit went from 7, 8 and 5 per run to
  0 of 48 calls ([ADR 0008](adr/0008-bound-replies-in-the-decoding-grammar.md)). A
  repetition penalty was rejected because citations must copy log lines verbatim.

- **Diff-aware diagnosis** (unreleased): `--diff` / `--diff-base`, the action's
  `diff-base` input and the MCP `diff_base` argument rank the changed files the log points
  at, and the model may blame one of them ([ADR 0007](adr/0007-link-failures-to-the-diff-deterministically-then-let-the-model-pick.md)).

## Later

- **Passing runs from GitLab.** `--compare-passing` reads GitHub Actions only; GitLab's
  jobs API can list the same job's successful runs on a ref.
- **Other CI systems by URL.** CircleCI, Buildkite and Jenkins console URLs (files and
  stdin already work for any CI).
- **A PR comment mode for the action**, updating one comment per run instead of the job
  summary only.
- **A tokenizer-exact budget** using the target model's tokenizer when it is available
  locally, instead of the 3.5 characters-per-token estimate.
- **Redaction plug-ins:** let teams add organisation-specific secret formats from the
  config file.

## Good first issues

- **One more test report format** for failing-test groups (NUnit, xUnit.net, PHPUnit,
  Cargo or Mocha's default reporter), with a real log snippet as the test:
  `src/ci_pinpoint/failures.py`, `tests/test_failures.py`.

- **A `ci-pinpoint lines <source> <start> <end>` subcommand** that prints a line range
  with the same caps as the MCP `get_log_lines` tool, to follow a citation from a shell:
  `src/ci_pinpoint/cli.py`, `src/ci_pinpoint/mcp_server/tools.py`.
- **More failure signals for one ecosystem you know** (for example Rust `error[E…]`,
  Go `--- FAIL`, .NET `error CS…`), each with a labelled log fixture:
  `src/ci_pinpoint/heuristics.py`, `tests/test_heuristics.py`.
- **Recognise Buildkite and CircleCI section markers** in the normaliser:
  `src/ci_pinpoint/normalize.py`, `tests/test_normalize.py`.
- **A `--format sarif` output**, so citations show up in code-scanning UIs:
  `src/ci_pinpoint/render.py`.
- **Price table entries** for more hosted models, with a source link in the comment:
  `src/ci_pinpoint/pricing.py`, `tests/test_pricing.py`.
