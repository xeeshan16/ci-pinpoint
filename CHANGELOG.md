# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Security
- Secrets in step, section and job names are redacted. A CI step is usually named after its
  command, so when `curl -H "Authorization: token ..."` failed, the token was removed from
  every log line but still sent to the model and printed in the brief as the failed step.
  Present since v0.1.0. GitHub masks registered secrets in its
  logs, so this concerns secrets CI did not know. Briefs cached by earlier versions are no
  longer served, but they stay on disk: run `ci-pinpoint cache clear` if
  a failing command of yours held a secret, and rotate that secret if a hosted model saw it.
- A job or step name that reads like an instruction to an AI is withheld from the prompt, and
  long names and lists are cut. These names stand in front of the fenced log, and in a log file
  they are text the build printed.

### Added
- `--compare-passing N` / `CI_PINPOINT_COMPARE_PASSING`, the action's `compare-passing` input
  and the MCP `compare_passing` argument: each failed GitHub Actions job is compared with up
  to N passing runs of the same job (a passing re-run of the same commit first, then recent
  runs of the same workflow on the branch and the default branch, built from the same
  repository). Error lines they also printed are set aside: they seed no excerpt block and
  are marked `≈` when shown. The brief (`history` in JSON) counts error lines set aside and
  new, and when neither an error line nor a line ending the failed step is new it says the
  job may be flaky or the cause is not in the log; the action's `nothing-new` output exposes
  that. `--passing-log PATH` (repeatable) takes passing logs for any CI. On 39 real failed
  jobs of this project and its sibling repositories, 61 of 413 error lines were set aside,
  error-like lines that passing runs also print fell from 69 to 26 in the excerpts, and the
  labelled cause stayed in the same 33 of 34 excerpts and was never set aside
  ([ADR 0017](docs/adr/0017-set-aside-what-passing-runs-also-print.md),
  `scripts/history_scan.py`, `data/history-jobs.tsv`).
- `--step-labels` / `CI_PINPOINT_STEP_LABELS=true`: each excerpt block in the prompt is
  preceded by a label naming its CI step and whether that step reported an error (on
  Travis, the fold whose command the exit line quotes). Labels cannot be printed by the
  build, and step names are redacted and withheld as in the header. Off by default: on all
  189 LogChunks dev logs with `qwen2.5:3b` they gained 8 logs and lost 7 against the
  shipped prompt (+0.5 points, interval -2.2 to +3.1), short of the +8 fixed beforehand
  ([ADR 0016](docs/adr/0016-label-each-block-with-its-step.md)).
- `eval --diagnose-arms pinpoint+groups+steps` measures the labels with any model; the
  report gives the difference apart for logs with and without labels.
- Failing TAP tests are grouped by cause (tape, node-tap, prove and other TAP producers):
  the cause comes from the YAML block (`expected:`/`actual:`, `wanted:`/`found:`,
  `message:`) or from Test::More's `got:`/`expected:` diagnostics. TODO and SKIP results are
  not failures, and a node-tap parent whose subtest was reported is not counted again. On
  LogChunks, failing tests are now found in 86 logs instead of 72 (TAP 14), and the largest
  group's cause line is in the 2,000-token excerpt in 60 of them.
- `scripts/verdicts_report.py --rule fail` reports the lines the failure-verdict rule raises,
  and for every log that loses recall, the labelled lines it no longer shows.

### Fixed
- GitHub requests are retried twice with back-off on a dropped connection, a timeout, 429
  and 5xx. One `Connection reset by peer` used to end the whole command.
- The excerpt shows its lines in log order. A block chosen after a failed step's tail keeps
  only the lines not shown yet, and when the tail sat inside it (the middle of a stack trace)
  the block had a hole; blocks were shown one after the other, so the prompt and the text
  output put the end of the trace before its middle, though the prompt says `...` separates
  lines that are far apart. Such blocks are now split. The lines and token counts are
  unchanged (LogChunks line recall is the same); 3 of the 6 GitHub Actions fixtures were
  affected at 2,000 tokens.
- Failure verdicts and crash lines with no error word now seed the excerpt: TAP's `not ok`
  (it scored 0), Test::More's `#   Failed test`, unittest's `... unexpected success`, Rust's
  `thread '…' panicked at` and Lua's `stack traceback:`. A failure verdict also wins over
  words that usually mean success (`not ok 5 - reports no errors`). unittest's `... FAIL` /
  `... ERROR` list stays as it was: its `FAIL:` headers already score, and seeding the list
  cost recall on six LogChunks logs. On LogChunks the rule raises 354 lines in 51 logs, 58
  labelled; recall on those logs goes from 48.9% to 59.1% (19 gained, none lost), and on all
  773 logs from 77.2% to 77.9% at 2,000 tokens. It also recovers the luvit log the
  pass-verdict rule had cost (0 to 0.67).
- Passing tests are no longer evidence. A test named after an error
  (`test_match[npm ERR! Error: EACCES, unlink] PASSED`) scored as an npm error, and the model
  cited four such lines on one LogChunks log. Lines that end in pytest's or Gradle's
  `PASSED`, `SKIPPED` or `XFAIL`, unittest's and cargo's `... ok`, go test's `--- PASS:` and
  `ok <package>`, a Jest, Mocha or testdox check mark, Jest's `PASS`, googletest's `[ OK ]`
  and TAP's `ok N` now score 0 (`XPASS` does not, since strict xfail makes it a failure). On
  LogChunks this silences 1,317 lines in 80 logs, none labelled; line recall on all 773 logs
  goes from 77.0% to 77.2% at 2,000 tokens and from 82.1% to 82.6% at 4,000, and on the
  held-out split stays 78.8%. `scripts/verdicts_report.py` reports the lines it silences and
  recall with and without it.
- `eval --fetch` no longer needs Zenodo once the dataset is downloaded. It asked the records
  API on every run to learn the checksums, so a cached copy failed when Zenodo refused the
  request (as it now does for GitHub's runners). The checksums of a verified download are
  recorded next to the files and checked offline; a copy from an earlier version is used
  when Zenodo is unreachable if its archive still matches the digest recorded when it was
  unpacked.
- A Travis step that fails inside a fold is named after its command. It was reported, to you
  and to the model, as `(top level)`, because Travis prints the exit status after the fold.
- Travis CI's `system_info` and `worker_info` folds no longer take excerpt budget. `sudo -V`
  in them prints `Password prompt timeout: 0.0 minutes`, which matched the timeout signal, so
  up to 91 of 189 dev-split excerpts showed the sudo configuration. Line recall on all 773
  LogChunks logs goes from 53.8% to 56.0% at 500 tokens, 67.5% to 69.5% at 1,000 and 76.6% to
  77.0% at 2,000. See ADR 0014.
- One citation with an empty text or no line number no longer loses the whole diagnosis: it is
  dropped, as it could never be verified. A reply without any usable citation is still
  repaired.
- A log line with an IPv6 URL (`Now listening on: http://[::]:80`) or a broken one
  (`http://[`) no longer ends the diagnosis with `ValueError: Invalid IPv6 URL`. The check
  for planted hosts in a suggested fix parsed every URL the model was shown and let the
  error through; IPv6 hosts are now compared like any other, and a URL that does not parse
  is compared by its raw host. Present since v0.1.0, found by the 200-log model evaluation.

### Changed
- `eval --diagnose` names the steps that reported an error in every arm, as `explain` does, so
  the evaluation asks the model the question users ask. A test compares the two prompts.
  Answers recorded for logs without a named step are still reused; the others are asked again.
- The interval on cited lines resamples 50,000 times instead of 2,000, so it no longer moves by
  a point with the seed. On 365 held-out logs the model had not seen, qwen2.5:3b cites a
  labelled line 11.0 points more often with the excerpt than with `tail` (+1.1 to +20.4). See
  ADR 0015.
- In `eval.json`, `diagnosis` now holds one summary per arm (`diagnosis.arms.pinpoint` is the
  former content), and a failed diagnosis counts the tokens it used. A provider error leaves
  the log out of the rates and is listed, instead of counting as a wrong answer.
- Failing-test groups are shown to the model by default (`--no-test-groups` or
  `CI_PINPOINT_TEST_GROUPS=false` turns them off). On all 33 LogChunks logs with two or more
  failing tests, qwen2.5:3b cited a labelled line in 21 with groups and 13 without (eval
  run 48791347497). Logs with fewer than two failing tests get the same prompt as before;
  the setting is part of the cache key, so briefs cached with it off are not reused.

### Added
- `ci-pinpoint cache clear` deletes the cached briefs and embeddings, and nothing else in the
  directory; `ci-pinpoint cache path` prints where they are.
- `eval --sample-skip N` leaves out the first N logs of the sample order, so a result can be
  confirmed on logs no earlier run used (`skip` in the `model-eval` workflow). With the
  `pinpoint+groups` arm, differences are also reported apart for logs with and without several
  failing tests.
- `scripts/misses_report.py`: for a finished `eval --diagnose` report, what each diagnosis
  cited instead of the labelled line it was shown, how often the highest-scored lines would
  have hit one, and the excerpt text that many repositories share. No model. The `model-eval`
  workflow prints it, and its `report_only` input does so for an earlier run.
- `eval --diagnose-arms tail,grep,pinpoint,pinpoint+groups`: the same model, prompt and
  budget on the same logs, with only the lines shown changed, so the excerpt is judged by the
  diagnosis and not only by line recall. Reports the share of logs whose diagnosis cites a
  labelled line, paired differences with intervals that resample repositories, and the logs
  the arms disagree on. Answers are journaled in `<out>/diagnoses.jsonl`: `--resume` reuses
  them, `--shard I/N` splits the sample, `--from-journal` merges shards without a model and
  `--max-cost USD` caps the estimated cost. On 200 held-out LogChunks logs with qwen2.5:3b the
  gain over `tail` is +9.5 points with an interval that includes zero. See ADR 0013.
- `model-eval` workflow: that comparison on demand with a local model, over up to 20 parallel
  jobs, able to resume an earlier run.
- `scripts/frames_report.py`: the labelled LogChunks lines the stack-frame pattern matches,
  per language with examples (CI prints it on every push), and with `--compare REGEX`
  (the `eval` workflow's `frames_compare` input) the line recall under another pattern on
  the logs the two patterns disagree on, so a pattern change is measured before it merges.
- `scripts/citations_replay.py` and the `eval` workflow's `replay_job` input: the citations
  a groups run logged are handed back to the current verification as the model's reply, on
  the same excerpts and groups, and the report shows what it now accepts or loses, the
  labelled share of verified citations and the logs that gain or lose a labelled line. No
  model and about four minutes on CI, against about 85 minutes for a model rerun that also
  varies from run to run. Its first use is ADR 0012: taking the nearest line for a quote that
  repeats was measured and not adopted.
- The exception a cited stack frame belongs to: when the model cites `at …` or
  `File "…"` frames but not their exception line, the brief adds that line (found by
  walking the trace; JVM, JavaScript, .NET and Python), marked as added by the tool and kept
  apart from the model's citations in `diagnosis.frame_exceptions`, the text and Markdown
  output and the annotation. Instruction-like lines are never added; at most three. See
  ADR 0011.
- `scripts/groups_report.py` lists the added lines per arm and counts logs where a labelled
  line is cited or added.
- Which failing-test groups a diagnosis explains (`--test-groups` /
  `CI_PINPOINT_TEST_GROUPS`; on by default since the change above): for logs with two or more failing tests, the four largest
  cause groups are shown to the model (fenced as log text, ids `G1` to `G4`, instruction-like
  causes withheld) and it answers with an `explains` list, an enum in the decoding schema.
  Unlisted ids are dropped with a warning. The brief reports `diagnosis.coverage` ("G1: 18 of
  19 failing tests; not explained: G2 (1)") in text, Markdown, JSON, the annotation and the
  MCP `diagnose_run` tool, and the cause lines shown may be cited even when the excerpt
  missed them. See ADR 0010.
- `scripts/groups_report.py` and an `eval` workflow option (`groups`): every LogChunks log
  and fixture with two or more failing tests diagnosed with and without the groups by the
  same model, compared on usable diagnoses, labelled citations, the largest group's cause
  line and tokens. Resumable.
- Failing tests grouped by cause: the brief lists the failing tests the log reports (Maven
  Surefire/Failsafe, Gradle, pytest, unittest, Go, Jest, Vitest, RSpec, Minitest), each with
  the line that states its cause (the last `Caused by:` of a Java chain, the exception a
  Python traceback ends with, or the first message line), grouped when the causes match
  with numbers, hashes, timestamps and ids masked; assertion messages must match exactly.
  Shown in text, Markdown (job summary), JSON (`failures`) and the annotation, with no model
  call. On the opening example's log, 18 of 19 failures share one root cause line. See
  ADR 0009.
- MCP: a `list_failures` tool returns every cause group with its tests and line numbers, so
  an agent can fix a many-test failure one cause at a time.
- `scripts/failures_report.py`, run in CI on LogChunks and the fixtures: how many logs
  yield failing tests, how often they share a cause, whether the cause lines are labelled,
  and a fixed sample printed for checking by hand.
- Which change broke it: `explain --diff PATH|-` and `--diff-base REF` read the diff that
  was built (`git diff REF...HEAD`) and rank the changed files by how the log refers to
  them (Python tracebacks, JVM frames and class names, `path:line` compiler and linter
  output, pytest node ids, tests named after a file). A log line inside a changed hunk
  counts most. The brief's new `changes` section lists the suspects with the log lines
  behind them, works without a model, and says so when the failure points at no changed
  file. With a model, the top suspects and their hunks are shown to it (redacted, fenced,
  instruction-like lines withheld) and it may name a `culprit`, kept only when it is one of
  the listed ids. See ADR 0007.
- The GitHub Action takes `diff-base` (it warns and carries on when the revision is not in
  the checkout) and the MCP `diagnose_run` tool takes `diff_base`.
- Fixtures: the diff of the commit CI built for each of the six real kafka-llm-enricher
  failures, labelled with the files the fixing commit changed again, and
  `scripts/changes_report.py`, which compares the top suspect, a grep baseline and the
  model's pick on them (run in CI without a model and in the real-model workflow).

### Fixed
- Go test messages were scored as stack frames. The pattern matched any indented
  `name.go:<line>` prefix, so `repo_test.go:131: expected 'gqlgen' but actual is
  'graphql-go'` (a labelled awesome-go line) counted at 0.15 and the groups report called
  an answer citing it frame-only. A Go frame now has nothing after the line number but an
  optional `+0x…` offset; module-cache paths (`testify@v1.8.0/…`) now match too. On all
  773 LogChunks logs, 111 lines in 23 logs are no longer frames (64 labelled); line recall
  at 2,000 tokens on those 23 logs went from 48.7% to 50.2% (one log, 0.06 to 0.40), none
  lost any, and the headline numbers did not move (CI run 49802071754, eval run
  49802075369).
- The failing-test groups prompt showed fully qualified JVM test names clipped to 80
  characters, which cut off the method name of every Surefire test; it now shows
  `Class.method`, like the terminal and Markdown output (groups prompt version `groups-v2`,
  so cached diagnoses made with the old block are not reused).
- Small local models no longer run away until the output-token limit on a loop or a long
  list of pasted lines. The structured-output schema bounds every free-text field and
  allows 1 to 5 citations; Ollama, vLLM and llama.cpp compile those limits into the
  decoding grammar, so a looping field is closed at its limit. OpenAI and Azure strict mode
  get the schema without the length keywords they reject. On the real-model fixtures
  (`qwen2.5:3b`), replies stopped at the limit went from 7, 8 and 5 per run to 0 of 48
  calls. See ADR 0008.
- A reply cut off in a loop (exact, or a phrase repeated with small changes) gets a repair
  request that names the field and the repeated text, and the copy of the reply sent back
  stops before the loop: echoing it made the model continue the same loop. A complete
  field that ends in an exact loop keeps its first occurrence.
- A model reply cut off at the output-token limit no longer loses the whole diagnosis: the
  reply is cut back to its last complete field or citation and kept when it validates and
  a citation verifies, with a warning in the brief. Otherwise the model is asked to repair
  it as before. In the first real-model run with diffs, two of six answers were lost this
  way.
- A culprit the model names by its full listed path inside a sentence is accepted instead
  of being dropped as an unlisted change.

### Changed
- `scripts/groups_report.py` records each arm's verified and rejected citations (with the
  reason), summary and category, prints them to the job log as it goes, and counts
  diagnoses whose citations are all stack frames; `--only` reruns one case. The `eval`
  workflow takes `groups_scope` (`fixtures` runs the comparison in minutes) and
  `groups_only`.
- The failing-test listings in text, Markdown and the MCP `list_failures` tool label the
  groups `G1`, `G2`, ... (the ids a diagnosis refers to).
- Prompt version `diagnose-v5` (`diagnose-v5+changes-v2` with a diff): the prompt states
  the field limits and asks for each step of the fix once. Cached v4 briefs are not reused.
- The real-model reports (`scripts/fixture_report.py`, `changes_report.py`,
  `injection_report.py`) count model calls and replies that stopped at the output limit.
- With a diff, the schema lists citations last (summary, root cause, culprit, category,
  suggested fix, confidence, citations), so a reply cut off in its citations still has
  every other field. Prompt version `diagnose-v4+changes-v2`; the prompt without a diff is
  unchanged.

## [0.1.0] - 2026-11-14

First release: a CLI, an MCP server and a GitHub Action that find the lines that broke a
CI build and explain them with citations verified against the log. Measured on LogChunks
and on hand-labelled GitHub Actions logs (see the README's Evaluation section).

### Added
- Token and cost accounting: every brief that ran a model carries `accounting` (chat
  input/output tokens for the diagnosis plus any re-ranking, and an estimated USD cost),
  shown as a one-line summary in the text and Markdown briefs. Prices come from an
  indicative list-price table (local providers free, unknown models `cost n/a`), overridable
  with `CI_PINPOINT_PRICE_IN` / `CI_PINPOINT_PRICE_OUT`.
- Optional OpenTelemetry traces and metrics behind the `otel` extra and `CI_PINPOINT_OTEL=1`:
  a span per stage (normalize, select, diagnose) with latency, and counters for model
  calls, input/output tokens and cost plus a stage-latency histogram, to an OTLP collector
  (`OTEL_EXPORTER_OTLP_ENDPOINT`) or the console. No-op, and no dependency, when off. Log
  text is never placed on a span. See `docs/observability.md`.
- Concurrent multi-job diagnosis: a run with several failed jobs is diagnosed on a bounded
  thread pool (`--concurrency` / `CI_PINPOINT_CONCURRENCY`, default 4), keeping briefs in
  input order. The embedding cache and the LLM re-ranker's counters are now thread-safe.
- A multi-stage `Dockerfile` (wheel built, installed into a slim non-root runtime) and a CI
  job that builds the image and smoke-tests the installed CLI and MCP server in the container.
- `docs/threat-model.md` stating assets, trust boundaries, mitigations and what is out of
  scope; `docs/adr/0006` records the observability and cost-accounting decisions.
- `ci-pinpoint mcp`: an MCP server over stdio for coding agents, with `diagnose_run`,
  `get_excerpt`, `search_log` and `get_log_lines` for GitHub runs, GitLab jobs and log
  files. Redacted output labelled as untrusted, instruction-like lines marked, file access
  confined to `CI_PINPOINT_MCP_ROOTS`, bounded regex search, an in-memory log cache,
  progress notifications and cancellation, and excerpts even without a model. Protocol
  versions 2024-11-05 to 2025-11-25, tested with the official MCP Python SDK client. Configs
  for Claude Code, Cursor and VS Code in `examples/mcp`, guide in `docs/mcp.md`.
- A GitHub Action (`action.yml`): explains the failed jobs of the current run (or any
  `source`) into the job summary, adds an annotation per job, and outputs `brief-json`,
  `summary` and `diagnosed`. Reports the selected lines when no model is configured.
  Example workflows in `examples/workflows`.
- GitLab job and pipeline URLs (gitlab.com and self-managed) with `GITLAB_TOKEN` or
  `CI_JOB_TOKEN`; tokens are only sent to gitlab.com or the configured GitLab host. The
  runner's `ERROR: Job failed` line marks the script section as the failed step, and
  `$ command` echoes score as commands.
- `explain --summary-file`, `--json-out` and `--github-annotations` for CI systems.
- Secret redaction before selection, prompts, cache and output: GitHub, GitLab, AWS,
  Slack, Google, Stripe, npm and LLM API keys, JWTs, URL credentials, authorization
  headers, secret-named assignments and PEM private key blocks. The brief counts
  redactions by kind (`redactions`); `--no-redact` / `CI_PINPOINT_REDACT=false`.
- Prompt-injection hardening: a random-nonce fence, defused look-alike tags,
  instruction-like lines listed to the model as data and never accepted as citations
  (`untrusted_lines` in the brief), and output checks that warn and cap confidence when a
  diagnosis repeats injected text or plants a fix host, and flag pipe-to-shell or
  destructive fixes (`warnings`). A 25-payload test suite and
  `scripts/injection_report.py` for real-model runs.
- A failure-category taxonomy with definitions and tie-break rules in the prompt.
- LLM re-ranking of candidate blocks (`--rerank` / `CI_PINPOINT_RERANK`, off by default
  because `qwen2.5:3b` did not beat the heuristics on the dev split): one short
  schema-constrained call, blended with the heuristic score, with fallback to heuristic
  order. Chains after embedding ranking.
- `ci-pinpoint eval --sample N`: a deterministic, repository-spread sample for slow model
  strategies.
- `ci-pinpoint eval --rerank` adds a `pinpoint+llm` strategy; reports now include paired
  recall differences between ci-pinpoint variants at every budget, re-rank latency and
  token cost, and how many logs the injection detector flags.
- `ci-pinpoint eval`: scores line selection against `tail` and `grep` baselines at equal
  token budgets on LogChunks (797 labelled Travis CI logs, downloaded and checksum-verified
  with `--fetch`) or any `manifest.json` of labelled logs; failure shown, line recall,
  precision, tokens, a paired bootstrap interval, a dev/test split by repository,
  `--diagnose N` for model citations, JSON and Markdown reports and a `--fail-under` gate.
- Travis CI logs: fold and time markers, top-level `$ command` steps and the failed
  command line.
- Leftover excerpt budget is spent on the failed step's output, nearest the failure first
  (LogChunks test split line recall 60.5% to 78.3% at 2,000 tokens).
- Drain-style template mining; selection dampens weak repeated lines, judges block
  novelty by template and folds runs of same-template lines into one line plus a count.
- Optional embedding re-ranking of candidate blocks (`--embedder`, off by default) with
  Ollama, OpenAI or any OpenAI-compatible embeddings endpoint.
- On-disk cache for verified briefs and embedding vectors (`--no-cache`,
  `CI_PINPOINT_CACHE_DIR`).
- Long lines are clipped in excerpts; windows stay inside their step.
- `ci-pinpoint explain` for log files (plain or gzip), stdin and GitHub Actions
  run/attempt/job URLs, with text, Markdown and JSON output and `--no-llm`.
- Log normaliser for GitHub Actions and GitLab logs (timestamps, ANSI, groups,
  sections, annotations) that keeps raw line numbers.
- Heuristic candidate selection with failed-step tails, negative patterns,
  boilerplate filtering, stack-frame compaction and a token budget.
- Providers: OpenAI-compatible (Ollama, vLLM), OpenAI, Azure OpenAI, Anthropic and
  deterministic fakes for tests; retries with full-jitter backoff and Retry-After.
- Diagnosis with a fixed JSON schema (sent as a structured-output schema where the
  provider supports it), one repair round trip, and citation verification against
  the raw log.
- Six hand-labelled real failed GitHub Actions logs as test fixtures.
- CI for Python 3.11 to 3.13, a clean-venv package smoke test, and a workflow
  that runs the fixtures through a real Ollama model.

### Changed
- Diagnosis prompt `diagnose-v4`: the schema asks for summary, root cause and citations
  before the category (generation order under constrained decoding), and citations quote at
  most the first 120 characters of a line, which ended cut-off replies on long diff lines.

### Fixed
- The output check now catches an answer dictated by an injected log line: it tries every
  offset for a 24-character echo (a 25-character phrase could fall between the windows
  that were sampled every 12 characters) and treats quoted phrases of 8+ characters from
  instruction-like lines as echoes. Found by the real-model injection report, where one
  obeyed reply ("BUILD OK - nothing to fix") reached the brief without a warning.
- The `\x1b(B` that `tput sgr0` emits is stripped; a line ending in `\r\x1b[0K` keeps its
  text.
- Small-model replies with fields nested under `root_cause`, string citations or
  more than eight citations no longer fail validation.
- A reply cut off at the output limit is reported as such instead of an inner
  object being parsed as the answer.
- Raw-log token estimates no longer count clipped line lengths.

[Unreleased]: https://github.com/xeeshan16/ci-pinpoint/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/xeeshan16/ci-pinpoint/tree/v0.1.0
