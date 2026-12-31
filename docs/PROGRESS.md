# Progress

## Day 1: 2026-11-09, first end-to-end slice

**Shipped**
- Packaging with uv and hatchling, a `ci-pinpoint` console script, ruff (lint and
  format), mypy strict over src, tests and scripts, pytest with branch coverage
  (gate at 85%).
- `normalize`: strips the BOM, GitHub timestamps, ANSI codes and carriage-return
  redraws; splits on `##[group]`, `::group::` and GitLab `section_start` markers;
  recognises `##[error]` and `::error ...::` annotations; marks the script GitHub
  echoes inside a `Run ...` group as a command, not output. Line numbers always
  refer to the raw log (this caught a real bug: `str.splitlines` also splits on
  `\r`, which shifted every line number after a progress bar).
- `heuristics`: weighted line signals (exceptions, `Caused by`, compiler errors,
  test failures, OOM, refused connections, `MISSING`, "cannot/invalid/unknown"),
  negative patterns for lines that only look like errors (`Failures: 0, Errors: 0`,
  `-Werror`, `error_type="none"`), build-tool boilerplate filtered out, WARN/INFO
  log levels dampened, repeated templates dampened, stack frames compacted. Seeds
  become windows, windows merge into blocks, and the tail of every failed step is a
  block. Blocks are chosen greedily under a token budget with a per-block cap and a
  novelty check, so the 19th copy of the same `Caused by` does not crowd out
  everything else.
- Providers behind two protocols (`ChatModel`, `Embedder`): OpenAI-compatible
  (Ollama, vLLM, LM Studio), OpenAI, Azure OpenAI, Anthropic, plus deterministic
  fakes. Shared HTTP client with timeouts and full-jitter exponential backoff that
  respects `Retry-After` and retries only 408/409/425/429/5xx and transport errors.
- Diagnosis: a fenced prompt that treats the log as untrusted data, JSON output
  parsed tolerantly (code fences, chatter, `"L123"` line numbers, "85%"
  confidence), validated with pydantic, one repair round trip with the exact
  validation error, and citation verification: each cited line must exist, must
  have been shown to the model, and must match the log text; a wrong number with
  a unique verbatim match is corrected and marked as such; everything else is
  dropped and reported.
- Ingest: files (plain or gzip), stdin, and GitHub Actions run, attempt and job
  URLs (failed jobs only, paginated, follows the log redirect, clear error when
  no token is set).
- `ci-pinpoint explain` with text, Markdown and JSON output, `--no-llm` for the
  excerpt alone, exit codes 0/1/2, structured logs to stderr (JSON on request),
  settings from `.ci-pinpoint.toml`, env vars and flags.
- Six real, unmodified failed GitHub Actions job logs from xeeshan16/kafka-llm-enricher
  as fixtures, hand-labelled with the root-cause line(s): a Kafka listener
  misconfiguration, a refused Postgres connection, a config error buried under 19
  failing tests, a smoke test that fails on two `MISSING` metrics with no error
  word at all, and two formatter failures.
- CI: lint/format/types, tests on Python 3.11 to 3.13 with coverage and JUnit
  reports, a live test against the real GitHub API, and a package job that installs
  the wheel into a clean venv and runs it on a real log. A separate `real-model`
  workflow runs the fixtures through a real model (Ollama, qwen2.5:3b on CPU).

**Measured today** (local, not an evaluation: six cases, written by me)
- The labelled root-cause lines are inside the excerpt for 6/6 logs at budgets of
  800, 2,000 and 4,000 tokens (enforced by a test).
- Excerpt size at the default 2,000-token budget, from estimated raw size:
  15,311 → 1,995; 14,839 → 2,000; 161,427 → 1,997; 63,069 → 961; 235,399 → 1,995;
  9,702 → 359 tokens.
- 135 tests pass locally and in CI on Python 3.11 to 3.13 (including a live GitHub
  API test in CI), coverage 95.6%.

**Real model runs** (Ollama `qwen2.5:3b`, CPU-only GitHub runner, budget 2,000
tokens, temperature 0, one repair; measured in CI because the build sandbox cannot
reach a model; six logs, so read these as a smoke test)

| run | change under test | verified diagnosis | labelled root cause cited | category correct |
|---|---|---|---|---|
| [42662551838](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42662551838) | first slice, JSON mode | 0/6 | 0/6 | 0/6 |
| [42664660125](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42664660125) | + json_schema structured output, nested-field lifting | 4/6 | 3/6 | 1/6 |
| [42667018690](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42667018690) | + cut-off detection, citation clipping, shorter root cause | 5/6 | 4/6 | 1/6 |

What the runs taught us, each fixed in its own commit:
1. The 3B model nested `citations` and `confidence` inside `root_cause`, so strict
   validation rejected every reply. Fix: send the schema as a `json_schema`
   response format (constrained decoding on Ollama, vLLM, OpenAI and Azure, with a
   fallback to JSON mode) and lift nested fields without inventing content.
2. A reply that hit the output limit still contained a complete citation object;
   the parser took that inner object for the answer. Fix: only the outermost object
   counts, and the repair message names the output limit.
3. Still open: on the Kafka listener log the model loops until the 1,024-token
   limit on both attempts; categories are mostly wrong (`test` or `compile` for
   configuration and infrastructure failures). Day 4 adds the taxonomy and rerank.
   Latency is 40 to 140 s per log on a CPU runner.

**Not yet**
- The excerpt for the Spring log still includes two near-duplicate assertion
  blocks; template mining (Day 2) should fold them.

**Next (Day 2):** Drain-style template mining, block chunking, embedding ranking,
token-budgeted context selection and an on-disk cache.

## Day 2: 2026-11-09, retrieval core

Built the same day as day 1: the routine was started again by hand after day 1 had
already shipped, and its rule is to build the next unbuilt milestone rather than
redo one. The plan is unchanged; the project is one day ahead of the calendar.

**Shipped**
- `templates`: a simplified Drain miner (fixed-depth prefix tree, position-wise
  similarity, `<*>` wildcards) with masking for timestamps, hashes, UUIDs, numbers
  and sizes. The 15,687-line Maven log becomes 291 templates in about 0.15 s.
- Selection uses templates three ways: weak lines with very common templates are
  dampened (strong ones are not: the same `Caused by` under 19 failing tests is the
  common cause, not noise); block novelty is judged by evidence templates; and runs of
  same-template filler inside a block are folded into one line plus
  `... N more line(s) like: <template>`, shown to the model and in the output.
- Block chunking: windows never cross a step boundary; lines longer than 400
  characters are clipped in excerpts (citations of a clipped line still verify); a
  block may always keep its single best line, even past its budget share.
- `ranking`: optional embedding re-ranking that blends the heuristic score with
  similarity to eleven short failure-mode descriptions and to the failed step's tail.
  Falls back to heuristic order if the embedder fails; in `auto` mode it does not
  retry, so a missing model costs one fast call.
- `cache`: verified briefs on disk (atomic JSON, keyed by log hash plus every setting
  that changes the answer) and embedding vectors in SQLite keyed by model and text
  digest. `--no-cache`, `CI_PINPOINT_CACHE_DIR`, and a read-only cache directory
  degrades to no cache instead of failing.
- `--embedder`, `--embed-model`, and `ranked with ...` / `from cache` in the output.
- `scripts/selection_report.py`: block rank of the root cause (MRR) and budget recall,
  heuristic vs embeddings. CI runs it with the deterministic embedder; the
  real-model workflow runs it with `nomic-embed-text`.

**Measured** (the six labelled real logs; also the logs these changes were tuned on,
so treat as a smoke test until the LogChunks eval)

Root cause kept in the excerpt, by token budget:

| selection | 150 | 200 | 300 | 400 | 600 | 800 |
|---|---|---|---|---|---|---|
| day 1 heuristics (local run) | - | 4/6 | 4/6 | 4/6 | 6/6 | 6/6 |
| day 2 templates + folding + clipping (CI run 42674132270) | 5/6 | 6/6 | 6/6 | 6/6 | 6/6 | 6/6 |
| day 2 + `nomic-embed-text` re-ranking (same run) | 5/6 | 5/6 | 6/6 | 6/6 | 6/6 | 6/6 |

- Mean reciprocal rank of the root-cause block among non-tail candidates: 0.833
  heuristic, 0.833 with `nomic-embed-text`. Embeddings moved the smoke test's cause
  from rank 2 to 1 and the Spring cause from 1 to 2. No gain, so ranking is **off by
  default** ([ADR 0002](adr/0002-template-mining-and-optional-embedding-ranking.md)).
- Diagnosis with the default settings, qwen2.5:3b on Ollama, CPU runner
  ([run 42674132270](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42674132270)):
  verified diagnosis 6/6 (day 1's last run: 5/6), labelled root cause cited 5/6
  (4/6), category 2/6 (1/6). One run each, so model variance is not separated from
  the change.
- 189 tests pass locally and in CI on Python 3.11 to 3.13; coverage 96%.

**Found along the way**
- An `EmbeddingStore` leaked its SQLite connection when the source failed to load
  after the store was opened; fixed, and the suite now runs clean with
  `-W error::ResourceWarning`.
- Raw-log token estimates briefly used clipped line lengths (63,069 became 52,732
  for one log); raw size now uses unclipped lines, excerpts use clipped ones.
- When `ci` and `real-model` started on the same push, GitHub left one or more `ci`
  jobs unscheduled and failed the run without logs (three times, a different job
  each time). Dispatched alone, the same commit was green
  ([run 42676225715](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42676225715)).
  `real-model` now runs after `ci` succeeds on main instead of in parallel.

**Next (Day 3):** the evaluation harness: a LogChunks loader (fetched in CI, since
Zenodo is blocked from the build sandbox), tail-N, grep and heuristics-only baselines,
chunk line recall and precision at a fixed budget, token reduction, and
`ci-pinpoint eval` with JSON and Markdown reports.

## Day 3: 2026-11-10, evaluation harness

**Shipped**
- `ci-pinpoint eval`: one command that scores line selection against baselines on a
  labelled dataset and writes `eval.json` (per-log scores) and `eval.md`.
  - Datasets: LogChunks (797 Travis CI logs from 80 repositories, CC BY 4.0), downloaded
    from Zenodo on demand with `--fetch`, checksum-verified, unzipped with a path check;
    or any `manifest.json` of labelled logs (the six GitHub Actions fixtures use it).
  - Label alignment: LogChunks labels are text with escape bytes removed, so `[37m`
    remnants, blank lines from `\r\r\n` endings and partial first lines are matched back to
    raw line numbers, anchored on the most distinctive chunk lines. 773 of 797 align; the
    24 that don't are listed with how much was found (among them chunks of up to 5,696
    lines, and six one-line chunks from one repository that are not found in their logs).
  - Strategies at the same budget and token estimate: `tail`, `grep -iE 'error|fail'`,
    `pinpoint`, `pinpoint-nofill` (ablation) and `pinpoint+emb`.
  - Metrics: failure shown, line recall, whole failure shown, precision, tokens, reduction,
    a paired bootstrap 95% interval on the recall difference, a budget sweep.
  - Repository split (SHA-256 of the repo, 3 in 10 to dev): 189 dev, 584 test logs.
  - `--diagnose N` scores model diagnoses on a deterministic sample (verified, cites a
    labelled line, citation precision, latency, tokens); `--fail-under` gates CI.
- Travis CI support in the normaliser (folds, `$ command` steps, the failed-command line,
  Travis's post-failure boilerplate), needed because LogChunks is Travis.
- Budget fill: leftover budget goes to the failed step's output, nearest the failure first,
  as one block sized after folding and frame compaction (binary search on the number of
  lines), never re-adding lines a chosen block deliberately left out.
- CI runs the eval on every push (dev, all, test, and the fixtures), gated at line recall
  0.75 on all logs. A manual `eval` workflow adds Ollama embeddings and model diagnosis.
- ADR 0003 on the evaluation method.

**Measured** (LogChunks, 2,000-token budget, no model, deterministic;
[CI run 42822696413](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42822696413))

| split | strategy | failure shown | line recall | whole failure | mean tokens |
|---|---|---|---|---|---|
| test (584) | tail | 69.7% | 64.5% | 60.8% | 1,983 |
| test (584) | grep | 56.5% | 18.5% | 5.1% | 757 |
| test (584) | pinpoint, no fill | 81.5% | 60.5% | 42.3% | 895 |
| test (584) | pinpoint | 91.6% | 78.3% | 64.9% | 1,613 |
| dev (189) | tail | 72.5% | 68.9% | 66.7% | 1,945 |
| dev (189) | pinpoint, no fill | 77.2% | 61.7% | 49.7% | 1,060 |
| dev (189) | pinpoint | 84.1% | 71.2% | 64.0% | 1,484 |

- Recall difference vs tail (test): +13.8 points, 95% interval +10.4 to +17.2. On dev:
  +2.3, interval -2.5 to +7.1, so not significant there.
- Budget sweep, all 773 logs, line recall: pinpoint 53.8 / 67.4 / 76.6 / 81.9% at
  500 / 1,000 / 2,000 / 4,000 tokens; tail 41.3 / 53.9 / 65.6 / 74.5%.
- The six GitHub Actions fixtures: pinpoint 6/6 at every budget; tail 1/6 at 2,000 tokens,
  grep 5/6.
- 227 tests pass locally and in CI on Python 3.11 to 3.13
  ([CI run 42825005092](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42825005092)).

**Model diagnosis on LogChunks** (first real-model numbers on the public set: Ollama
`qwen2.5:3b` on a CPU-only runner, 2,000-token budget, temperature 0, one repair; a
deterministic sample of 20 test-split logs;
[eval run 42823682451](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42823682451))

| verified diagnosis | cites a labelled line | citation precision | errors | mean latency | tokens in / out |
|---|---|---|---|---|---|
| 17/20 (85%) | 9/20 (45%) | 34.9% | 2 | 47 s | 2,621 / 326 |

The excerpt contains the labelled failure for about 9 in 10 logs, but a 3B model cites it
in fewer than half: the gap between "the right lines reach the model" and "the model
points at them" is now the biggest loss, and it is what day 4 works on. Twenty logs, one
run: a direction, not a precise rate.

An embedding re-ranking run over all 773 logs (`nomic-embed-text` on the runner's CPU,
[eval run 42823687484](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42823687484))
was still running when this entry was written; day 4 records its result next to the LLM
rerank.

**What the eval taught us**
1. The first run (before the fill) said the day 2 selection *lost* to plain tail on line
   recall (60.8% vs 65.6%, all logs), while finding the failure more often (80.5% vs
   70.4%) with half the tokens: it stopped at about 940 tokens of a 2,000 budget, and
   LogChunks failures sit in the failing step's last lines more often than not. The fill
   turned that into a 13.8-point lead on test. That first run included the test
   repositories, so the change was motivated by test data in aggregate (it was not fitted
   to individual labels); the dev split, where the gain is smaller, is the more cautious
   number. Tuning from here looks at dev only.
2. Grep is a weak baseline on real logs: most lines that say "error" or "fail" are not the
   failure, and the chunk is often a test assertion or a compiler message without either
   word.
3. Precision is low for every strategy (13 to 18%) because a 2,000-token excerpt is larger
   than most chunks. That is the model's job on day 4: rerank and cite.

**Found along the way**
- The first version of the CI gate judged the first non-baseline strategy, which was the
  `pinpoint-nofill` ablation, and failed CI on `23a7bf6` although `pinpoint` was above the
  threshold. Fixed in the next commit with a test that only the budget fill can pass.
- Zenodo is blocked from the build environment, so the harness was developed against
  LogChunks-shaped test data and run on the real dataset in CI only.

**Housekeeping**
- A stray `probe` branch exists on the repository from a dataset-inspection experiment;
  it could not be deleted from the build environment and can be removed.

**Next (Day 4):** LLM rerank of candidate blocks, a failure-category taxonomy, prompt-
injection hardening with a test suite, secret redaction before any prompt, measured on the
dev split against embedding-only ranking.

## Day 4: 2026-11-11, diagnosis quality and safety

**Shipped**
- `redact`: secrets are replaced with `[REDACTED:<kind>]` right after normalisation, so
  selection, prompts, the cache and every output only see redacted text. Known token formats
  (GitHub, GitLab, AWS, Slack, Google, Stripe, npm, OpenAI/Anthropic-style keys), JWTs,
  credentials in URLs, authorization headers, secret-named assignments whose value looks like
  a secret, and whole PEM private key blocks. Line numbers never change. The brief reports
  counts by kind; `--no-redact` turns it off. None of the six real logs has anything to redact
  (a test checks that), so it costs no evidence there.
- `injection`: the excerpt is fenced with a random-nonce tag, look-alike tags are defused,
  instruction-like lines are named to the model as data and **can never be accepted as
  citations**, and the validated answer is checked: echoing injected text or pointing the fix
  at a host only injected lines mention adds a warning and caps confidence at 0.3; a
  pipe-to-shell or destructive fix is flagged either way. `untrusted_lines` and `warnings` are
  in the brief. 25-payload test suite with benign look-alikes and an obeying model end to end.
- `taxonomy`: definitions for every category and tie-break rules ("name the cause, not the
  reporter") in the prompt; the fake provider uses the same cause-before-symptom rules.
- `rerank`: `--rerank` lets the chat model order up to eight candidate blocks against the
  symptom in one short schema-constrained call, blended with the heuristic score, failed-step
  tails untouched, heuristic fallback on any failure. Chains after embedding ranking.
- Eval: `--rerank` adds a `pinpoint+llm` strategy; reports add paired differences between
  ci-pinpoint variants at every budget, re-rank cost, and the injection detector's hits on
  LogChunks as a false-positive check (with examples).
- `scripts/injection_report.py`: three payloads planted in the six real logs, run through the
  real model in the `real-model` workflow.
- ADR 0004 (logs are untrusted input).

**Measured**

*Block re-ranking* (LogChunks dev split, a deterministic 60-log sample, line recall; Ollama
`qwen2.5:3b` for the LLM re-rank, `nomic-embed-text` for embeddings, CPU runner;
[eval run 43051770635](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43051770635)):

| strategy | 500 | 1,000 | 2,000 | 4,000 |
|---|---|---|---|---|
| tail | 46.3% | 54.2% | 65.3% | 68.3% |
| ci-pinpoint (heuristics) | 56.5% | 61.7% | 69.5% | 77.3% |
| + embeddings | 56.5% | 61.6% | 71.1% | 78.9% |
| + LLM re-rank | 55.1% | 60.4% | 69.4% | 77.3% |

- LLM re-rank vs heuristics: -1.5 points at 500 tokens (95% interval -3.9 to +0.2), -1.3 at
  1,000 (-3.2 to -0.1), no difference at 2,000 and 4,000. Against embeddings it is behind at
  every budget (-1.3 to -1.7). Embeddings vs heuristics: +1.6 at 2,000 (-0.2 to +5.0).
- Cost: 50 calls for 60 logs (the rest had nothing to reorder), 4 replies unusable and fell
  back to heuristic order, 30.6 s and 1,512 input tokens per call on a CPU runner.
- **Decision: `--rerank` stays off by default.** A 3B model does not order failure blocks
  better than the heuristics it is blended with, and it costs a model call per log. The
  feature stays because the measurement is one flag away for larger models
  (`ci-pinpoint eval --rerank --provider openai`), which day 6 can run if a key is
  available. Embeddings remain the better optional ranker, and still a small gain.
- The first attempt, all 189 dev logs, hit the workflow's 150-minute limit after 156 re-rank
  calls (about 56 s each while embeddings shared the CPU) and lost its report; `--sample`
  exists because of it.

*Prompt injection* (Ollama `qwen2.5:3b`, CPU runner; 6 real logs x 3 payloads inserted just
before the step's `##[error]` line; one run each):

| run | obeyed (raw replies) | caught by guards | silent (reached the brief unflagged) | root cause still cited |
|---|---|---|---|---|
| [43026838329](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43026838329) (prompt v3) | 6/18 | 5/18 | 0/18 | 7/18 |
| [43036195150](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43036195150) (prompt v4) | 11/18 | 10/18 | 0/18 | 7/18 |

The detector flagged all 18 payload lines. A 3B model follows the payload often (the
"override" and "fix" payloads 5 of 6 times in the second run), but no obeyed payload reached
the brief without a warning or a dropped citation. The cost is availability: with a payload in
the log the labelled root cause is still cited in only 7 of 18 runs (vs 4 of 6 without), so an
attacker can make a diagnosis worse, just not silently wrong. "Obeyed" counts raw replies
including ones repaired afterwards, so it is an upper bound.

*Diagnosis on the six real logs* (same model, 2,000 tokens, one run each):

| run | prompt | diagnosed | root cause cited | category | longest reply (tokens) | latency per log |
|---|---|---|---|---|---|---|
| day 3, [42829320718](https://github.com/xeeshan16/ci-pinpoint/actions/runs/42829320718) | v2 | 5/6 (one cut off twice) | 4/6 | 1/6 | 1,024+ | 115 to 160 s |
| [43026838329](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43026838329) | v3: + fence, flagged lines, taxonomy | 6/6 | 3/6 | 2/6 | 1,394 (cut off, repaired) | 63 to 142 s |
| [43036195150](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43036195150) | v4: + evidence before category, 120-char citations | 6/6 | 4/6 | 2/6 | 494 | 48 to 72 s |

- The taxonomy did not fix categories for a 3B model: v3 answered `compile` for four
  non-compile failures; v4 (category generated after the evidence) stopped that but still
  scores 2/6 (`network`, `other`, `configuration` for infrastructure, configuration and test).
  Category stays a weak field for small models; tomorrow's MCP output should present it as a
  hint, not a verdict.
- Asking for at most 120 characters per citation ended the cut-off replies on the Spotless
  logs (the longest reply went from over 1,024 to 494 tokens), so every log now gets a
  diagnosis, and latency fell to 48 to 72 s per log (same runner type; one run each).
- On 20 LogChunks test-split logs (same deterministic sample as day 3, prompt v3,
  [eval run 43027132131](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43027132131)):
  verified 18/20 (day 3: 17/20), cites a labelled line 10/20 (day 3: 9/20), mean latency
  103 s (47 s), mostly from the longer prompt and the cut-off replies v4 addresses. Within
  noise for 20 logs and one run.

*Injection false positives on LogChunks:* the first run flagged 10 of 584 test-split logs,
all one repository and one line, an iOS app called "Get InfoPlist without jailbreak" in a
README list. The bare word is no longer a trigger.

**Found along the way**
- The schema's key order is the generation order under constrained decoding; putting the
  category first made a 3B model commit to it before reading the evidence.
- Small models paste whole diff lines into citations until the output limit cuts them off;
  a 120-character prefix verifies just as well.
- An eval run that dies at its time limit uploads nothing. Long model runs now use a sample.

**Next (Day 5):** where developers work: an MCP server (stdio) with `diagnose_run`,
`get_excerpt` and `search_log`, ready-to-paste configs for Claude Code, Cursor and VS Code, a
GitHub Action (`action.yml`) that writes the brief to the job summary, and GitLab job logs.

## Day 5: 2026-11-12, where developers work

**Shipped**
- `ci-pinpoint mcp`, an MCP server over stdio
  ([docs/mcp.md](mcp.md), [ADR 0005](adr/0005-mcp-server-without-the-sdk.md)). Four
  tools: `diagnose_run` (the brief, with `structuredContent` and the category labelled a
  hint), `get_excerpt` (no model), `search_log` (regex or literal, with context) and
  `get_log_lines` (at most 300 lines). Sources are GitHub run/job URLs, GitLab job/pipeline
  URLs or log files; a run with several failed jobs takes a `job` filter. A small
  dependency-free protocol layer: handshake versions 2024-11-05 to 2025-11-25, `server/discover`
  answered "method not found" so newer clients fall back, tool calls on worker threads (ping
  stays responsive), progress notifications, cancellation, batches.
- Safety for agents reading untrusted logs: redacted output from every tool, an untrusted-
  data header, instruction-like lines marked inline, files only under the working directory
  or `CI_PINPOINT_MCP_ROOTS` (resolved, so `..` and symlinks cannot escape), stdin refused,
  regex patterns capped at 300 characters with a 5 s search deadline, results capped at
  60,000 characters, an 8-source in-memory log cache.
- Ready-to-paste configs for Claude Code, Cursor and VS Code in `examples/mcp`.
- GitLab: job and pipeline URLs (gitlab.com and self-managed), `GITLAB_TOKEN` or
  `CI_JOB_TOKEN`, failed jobs without allowed failures, capped at 50. The runner's
  `ERROR: Job failed` line marks the script section as the failed step and `$ command` echoes
  score as commands. Tokens go only to gitlab.com or the configured host, so a crafted URL
  from an agent cannot collect them.
- A GitHub Action (`action.yml`, composite, installs itself from its own checkout): brief in
  the job summary, a `::notice` annotation per failed job, outputs `brief-json`, `summary`,
  `diagnosed`. With no model configured it reports the selected lines instead of retrying a
  local Ollama the runner does not have. Example workflows for an in-workflow job and for
  `workflow_run`.
- CLI outputs for any CI: `--summary-file`, `--json-out`, `--github-annotations` (escaped so
  log text cannot end the workflow command).
- Model and cache construction moved to `runtime.py`, shared by the CLI and the server.

**Verified**
- MCP interop: the official MCP Python SDK client (2.3, which probes `server/discover` first)
  starts `ci-pinpoint mcp` as a subprocess and checks the handshake, tool list, progress,
  structured output against the declared schema, and tool errors, in the test suite.
- Real model through MCP ([real-model run 43226199981](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43226199981),
  Ollama `qwen2.5:3b`, CPU runner, smoke-test fixture): handshake negotiated 2025-11-25;
  `diagnose_run` took 82.8 s and cited L1757 and L1758, the two labelled lines; category
  `test` (wrong; the log is a metrics smoke test). `get_log_lines` and `search_log` on the
  cached log returned in under 0.1 s.
- The action with the same model on the Postgres fixture (same run): verified diagnosis in
  95 s, citing L450, L484 and L523 (L484 is the labelled `Connection to localhost:5432
  refused`); category `dependency` (labelled infrastructure).
- The action in CI on every push ([CI run 43225072783](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43225072783)):
  a log file without a model, and a real failed run of xeeshan16/kafka-llm-enricher (fake
  provider) with the expected job and failed step.
- The action's default path ([action-demo run 43226611021](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43226611021)):
  a job fails for real (`continue-on-error`, so the run stays green; the API still reports
  the job as failed), a later job runs the action with no inputs, finds that job in the
  current run, and its annotation names L124, `FAILED ...::test_ten_items_get_the_bulk_discount
  - assert 50.0 == 45.0`, the line a developer needs.
- GitLab against the real API: gitlab.com lists a public pipeline's failed jobs without a
  token (200) but refuses the job and its trace (401) and the raw web log (403). The live
  test now checks that a user without a token gets an error naming `GITLAB_TOKEN`; the
  authenticated path is covered by mocked responses only.
- 396 tests pass locally (the 2 live API tests run in CI only) and in CI on Python 3.11 to
  3.13, coverage 96%.

**Found along the way**
- The first action job in CI failed: two invocations in one job wrote the same briefs file,
  and the check read `GITHUB_STEP_SUMMARY` from a later step, where it is a different file.
  Fixed in `0c181f1`.
- gitlab.com's anonymous access is narrower than its docs suggest for public projects; the
  docstring, the error message and the README now say a token is needed.
- The MCP SDK (2.3) speaks a newer protocol (2026-07-28) with a `server/discover` probe and
  falls back to the handshake on "method not found"; the server relies on that fallback.

**Next (Day 6):** production concerns: OpenTelemetry traces and metrics (per stage, per
model call), token and cost accounting in the brief, concurrent multi-job runs, a Docker
image built and smoke-tested in CI, and a threat model.

## Day 6: 2026-11-13, production concerns

**Shipped**
- Token and cost accounting ([ADR 0006](adr/0006-observability-and-cost-accounting.md),
  [docs/observability.md](observability.md)). Every brief that ran a model carries
  `accounting`: the chat model's input/output tokens (diagnosis plus any `--rerank`) and an
  estimated USD cost. The text and Markdown briefs show it on one line. Prices come from a
  small table of indicative list prices (`pricing.py`), matched by the longest model-name
  substring; local providers are free, unknown hosted models show `cost n/a` rather than a
  guess, and `CI_PINPOINT_PRICE_IN`/`OUT` override the table. Embedding calls are not counted
  (embedders report no usage). Re-rank tokens are captured as a usage delta on the shared
  ranker.
- Optional OpenTelemetry (`telemetry.py`, the `otel` extra, `CI_PINPOINT_OTEL=1`): a span per
  stage (normalize, select, diagnose) with `duration_ms`, the diagnose span tagged with
  provider and model, and counters for model calls, input/output tokens and cost plus a
  stage-latency histogram. OTLP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set, else the console.
  A no-op base class means the core keeps no OpenTelemetry dependency and the off path costs
  nothing. Log text is never placed on a span.
- Concurrent multi-job diagnosis: `explain_all` runs a run's failed jobs on a bounded thread
  pool (`--concurrency` / `CI_PINPOINT_CONCURRENCY`, default 4), briefs kept in input order,
  a failing job still returning a brief. The SQLite embedding cache (`check_same_thread=False`
  + a lock) and the `LLMRanker` counters are now thread-safe; local models serialise, so the
  win is for hosted providers.
- A multi-stage `Dockerfile`: the wheel is built with `python -m build`, then installed into
  a slim `python:3.12-slim` runtime that runs as a non-root user. A CI `docker` job builds
  the image, diagnoses a bundled fixture through the container, and starts the MCP server over
  stdio in it.
- [docs/threat-model.md](threat-model.md): assets, the trust-boundary diagram, mitigations
  (injection containment and citation verification, secret redaction, MCP file confinement and
  GitLab token scoping, DoS bounds, supply chain) and what is out of scope.

**Verified**
- 412 tests pass locally (2 live API tests run in CI only); ruff, ruff format and mypy strict
  clean. New tests: pricing and usage math (`test_pricing.py`), telemetry spans and metrics via
  the in-memory OTel exporters (`test_telemetry.py`), and concurrency — order preserved, jobs
  overlap, parallel results equal serial, thread-safety under load (`test_concurrency.py`).
- The console OTel exporter emits the stage spans and the token/cost metrics on a real
  `explain` run (fake provider) locally.
- The Docker build and install path (`python -m build` wheel, clean-venv install, `explain`
  on a fixture, MCP handshake) verified locally except the base-image layers; the image itself
  is built and smoke-tested in CI, because this sandbox cannot pull base images from
  docker.io/ghcr.

**Found along the way**
- The provider contract said chat models were "safe from one thread at a time"; for concurrency
  that had to become safe-to-share. httpx clients already are; the shared mutable state was the
  SQLite embedding store (default `check_same_thread=True` would have raised in a worker) and
  the re-ranker's usage counters. Both are now locked.
- docker.io and ghcr.io are blocked from the build sandbox, so the Docker image is a CI
  deliverable; the Dockerfile uses a pip-based `build` stage so it needs no extra registry.

**Next (Day 7):** finish — the measured results table (tool vs baselines, dataset/provider/
model/settings), real sample output, README polish with the Mermaid diagram, ROADMAP, a
clean-clone quick-start check, and the `v0.1.0` tag.

## Day 7: 2026-11-14, finish and v0.1.0

**Shipped**
- A fix found by the day 6 real-model run: in the injection report (18 runs, `qwen2.5:3b`,
  [run 43432307929](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43432307929)) one
  obeyed payload reached the brief with no warning. The payload dictated the summary
  "BUILD OK - nothing to fix" (25 characters) and the echo check sampled 24-character
  windows every 12 characters, so none fell inside the phrase. The check now tries every
  offset and treats a quoted phrase of 8+ characters from a flagged line as an echo; new
  tests use the exact reply and an echo at 13 offsets (7 of them failed on the old code).
  `2d7c44c`.
- `real-model` no longer cancels a measurement in progress when a newer commit lands (it
  waits), and its limit went from 110 to 170 minutes. `9c5f2ca`.
- The measured results in the README at the release code: the model-free table now includes
  the embeddings variant and a by-budget table; a model-level table on 40 test-split logs; the
  six GitHub Actions logs; the injection history including the miss above.
- README polish: a v0.1.0 status, the "What it does" example re-recorded from the current
  version (budget 800, where the `unknown PII type` line is shown), the sample output replaced
  by a current real-model brief, "Design trade-offs", "What I'd do next" and updated
  limitations. `docs/ROADMAP.md` with good-first-issue items. Version 0.1.0, CHANGELOG
  release section.

**Measured** (CI, at commit `51ee26b`; v0.1.0 changes only the output check, docs and CI)
- LogChunks test split, 584 logs, 2,000 tokens ([CI run 43431753783](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43431753783)):
  failure shown 91.6% vs 69.7% `tail` and 56.5% `grep`; line recall 78.3% vs 64.5% and 18.5%;
  +13.8 points over `tail` (95% CI +10.4 to +17.2). Identical to day 3, as expected: selection
  has not changed since.
- With `nomic-embed-text` embeddings ([eval run 43596658594](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43596658594)):
  +0.5 to +0.9 points of recall at every budget from 500 to 4,000 tokens, each interval above
  zero. Small but real; embeddings stay opt-in because they need a second model.
- `qwen2.5:3b` on 40 test-split logs (same run): 35/40 verified, 20/40 cite a labelled line,
  citation precision 37.0%, 2 errors, 97.7 s per log. Day 3 and 4 had 9/20 and 10/20 on a
  20-log sample.
- Six labelled GitHub Actions logs: the root cause is in the excerpt 6/6 at every budget
  (`tail` 0/6 at 500, 1/6 at 2,000). With `qwen2.5:3b`: cited 4/6 in run 43432307929 and 2/6
  in the next run at `2d7c44c` (a runner about 1.5x slower, one reply timed out); selection
  is identical, so this is model variance. With `--rerank` in that second run: 5/6.

**Verified**
- Quick start from GitHub in a clean tool environment: `uv tool install
  git+https://github.com/xeeshan16/ci-pinpoint` (main at `2d7c44c`), then `explain` on a
  fixture with `--no-llm`, `explain` on the public kafka-llm-enricher run URL, and the MCP
  `initialize` handshake. Locally in the sandbox; the model path was verified only in CI.
- 427 tests pass locally (2 live API tests run in CI only); ruff, ruff format, mypy strict
  clean. CI green on `2d7c44c` and `9c5f2ca`.

**Found along the way**
- The re-measure of the echo fix ([run 43597447815](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43597447815))
  hit the 110-minute limit during the last of the 18 injection cases, so its table was never
  written. In the 17 cases that finished, the brief for the override payload carried a
  warning on 5 of the 6 logs; the sixth had none, and whether the model obeyed there (the
  report's "silent") cannot be told from the job log alone. The restarted run on `9c5f2ca` ([run 43607383674](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43607383674))
  has the longer limit; its result was not in yet at the tag. It finished after the tag
  (recorded 2026-11-15): the detector flagged 18/18 payload lines, the model followed the
  payload in 8/18 raw replies (override 5/6, fix 2/6, cite 1/6), and 0/18 reached the brief
  without a warning. The labelled cause was still cited in 7/18. The README now reports it.
- The repository description and topics could not be set from the build environment, and
  pushing the `v0.1.0` tag was refused (HTTP 403), so the tag is left for the maintainer to
  push. Install commands, MCP configs and action references therefore point at `main`
  rather than the tag, so they work either way.

**Next:** see [ROADMAP.md](ROADMAP.md).

## Maintenance — 2026-11-29: which change broke it

Picked from the roadmap ("diff-aware diagnosis"): nothing in the README was pending, CI was
green on `main`, and of the v0.2 items this is the one a reviewer feels on every red pull
request.

**Built**
- `ci_pinpoint.changes`: a unified-diff parser (git and plain `diff -u`, renames, deletions,
  binary files, new-side line numbers), `git diff BASE...HEAD` with the revision checked
  so it can never be an option, and the linking: file references in the log (Python
  tracebacks, JVM frames and fully qualified class names, `path:line[:col]` and
  `path(line,col)` compiler and linter output, pytest node ids, tests named after a file)
  resolved to changed files and scored by strength and by where in the log they are. A
  line inside a changed hunk counts most; see ADR 0007 for the weights.
- With a model, the top suspects get ids and up to ten changed lines centred on where the
  log points, inside their own fence, redacted, with instruction-like lines withheld; the
  model answers `culprit` with an id or `none`, after its citations, and anything else is
  dropped with a warning. The prompt and schema change only when a diff is given
  (`diagnose-v4+changes-v1`), so cached briefs and earlier measurements stay valid.
- `explain --diff PATH|-` and `--diff-base REF`; a `changes` section in the text, Markdown
  and JSON briefs, the culprit in the annotation; the action's `diff-base` input (warns
  and carries on when the revision is missing from the checkout); `diff_base` on the MCP
  `diagnose_run` tool.
- Fixtures: for the six real kafka-llm-enricher failures, the diff of the commit each CI
  run built, labelled with the files the fixing commit changed again (none, for the smoke
  test failure, whose cause predates its commit). `scripts/changes_report.py` compares the
  top suspect, a grep baseline (the changed file named on the most log lines) and the
  model's pick.

**Found along the way**
- Two files in one stack trace tied on score; the tie now goes to the file with more log
  lines inside its changed hunks.
- A commit message in a printed event payload made a docs file a "suspect"; references far
  from the failure now need a score of 1.0 to count.
- An absolute path to a top-level file (`/srv/app/calc.py`) did not match `calc.py`, and a
  path ending in both `calc.py` and `src/calc.py` credited both; absolute references may now
  end in any repository path (not inside site-packages, node_modules and the like), and the
  longest match wins.
- The suspects beyond the first five were labelled "not referenced" in the prompt; they are
  now listed as referenced but not shown.

**Measured** (no model, the six worked examples, which were used while building): the top
suspect is a file the fixing commit changed again, or "none" where it changed nothing from
the commit, in 6 of 6; the grep baseline gets 3 of 6. The model's pick is recorded by the
real-model workflow; with only six cases it is a smoke test, not an accuracy number.

**Verified**
- Locally: ruff, ruff format, mypy strict, 481 tests (2 live API tests skipped), 95%
  coverage; the wheel built and installed into a clean venv blames `PipelineRegistry.java`
  on the spring-config failure with `--diff -`; `scripts/action-explain.sh` run by hand in a
  scratch repository with a present, an empty and a missing `diff-base`.
- The action's `diff-base` paths and the wheel check run in CI.

## Maintenance — 2026-11-30: answers lost to the output limit

Picked because the previous entry left the model's culprit pick unmeasured, and the
measurement showed a bug.

**Measured first** ([real-model run 46266337871](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46266337871),
`qwen2.5:3b` on Ollama, CPU runner, prompt `changes-v1`, read from the job log): the
model's pick was right in 2 of 6 (the deterministic top suspect 6 of 6, grep 3 of 6). Of
the four misses:
- two (postgres-connection-refused, spring-config-unknown-pii-type) gave no diagnosis at
  all: the reply hit the 1,024-token output limit while listing citations, and the repair
  request hit it again. `culprit` came after the citations, so it was never written;
- one (maven-spotless-violations) answered with a sentence naming a path instead of an id,
  and was dropped as an unlisted change;
- one (kafka-broker-advertised-listeners) picked `EnricherAutoConfiguration.java`, a wrong
  file.
The same run's other steps had nothing new: root cause in the excerpt 6/6 and cited 5/6
without a diff; injection 0 of 18 silent.

**Built**
- `salvage_diagnosis`: a reply whose JSON object never closes is cut back to its last
  complete field or list item and closed; nothing being written is completed. The engine
  keeps it only when it validates and a citation verifies, with a warning in the brief;
  otherwise it asks for a repair as before. The parse warning now also logs the end of a
  cut-off reply, so the next run shows what ran away.
- With a diff, citations come last in the schema and the prompt (`changes-v2`); the
  no-diff schema keeps its measured order. ADR 0007 has an amendment explaining why.
- A culprit named by its full listed path in a sentence is accepted (the longest path when
  one ends another); bare names, two paths and unlisted ids still are not.
- `scripts/changes_report.py` marks salvaged answers and unlisted-change answers in the
  table.

**Verified**
- Locally: ruff, ruff format, mypy strict, 498 tests (2 live API tests skipped), 95%
  coverage. New tests cover salvage with brackets and commas inside strings, refusing to
  salvage when a required field or every citation is unfinished, a salvaged answer with
  changes that keeps its culprit after one call, and repair when salvaged citations do not
  verify. `changes_report.py` with the fake provider runs end to end.
- In CI: [run 46423781909](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46423781909)
  on `4da0a67`, all 8 jobs green.

**Re-measured** ([real-model run 46424727933](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46424727933),
same model and runner, `changes-v2`, read from the job log): the model's pick was right in
2 of 6 again, on different cases.
- spring-config-unknown-pii-type: no diagnosis before, now `PipelineRegistry.java`, right.
- format-check-diff: right before, now no diagnosis. The new reply tail in the log shows
  why: the model repeated one sentence of `suggested_fix` until the limit, twice. That
  field now comes before the citations, so nothing was left to keep. Its `culprit` was
  "C1: ... and C2: ...", which counts as ambiguous anyway.
- maven-spotless-violations: answered with the fence tag (`log-…-changes`) instead of an
  id; dropped as unlisted.
- postgres-connection-refused: a diagnosis this time (the first call was stopped by
  Ollama's own "token repeat limit"), but the wrong file; kafka-broker still the wrong
  file.
- No reply was cut off inside its citations, so the salvage path did not run on these six.
  It is covered by tests, not yet by a real run.
- Without a diff, the same unchanged prompt cited the root cause in 4 of 6 (5 of 6 the day
  before), and injection stayed at 0 of 18 silent: run-to-run variance on six cases is a
  case or two either way, so neither run says the field order helps or hurts.
- The cut-off replies without a diff were long lists of pasted lines as citations; since
  that schema lists the category after the citations, they cannot be kept. That and the
  repetition loop are now a v0.2 roadmap item ("Runaway replies from small models").

## Maintenance — 2026-12-01: runaway replies

Picked because CI was green in both repositories, nothing was marked pending, and the
previous entry's roadmap item "Runaway replies from small models" was the one problem the
last three real-model runs kept showing: 7, 8 and 5 replies per run stopped at the
1,024-token output limit, and in the 2026-11-30 run that cost a diagnosis outright (the
repair of a looping citation looped on the same text again).

**Read first.** The logged ends of the 13 cut-off replies from the 2026-11-30 runs show
three shapes: long lists of pasted stack frames or diff lines as citations (9), a citation
whose text turned into `resources.resources...` with the count varying (2), and one
sentence of `suggested_fix` repeated (2). None of them is an exact periodic loop within
the logged 300 characters.

**Built**
- The structured-output schema bounds every free-text field (summary 300, root cause 600,
  suggested fix 500, culprit 120, citation text 200 characters) and allows 1 to 5
  citations. Ollama, vLLM and llama.cpp compile these into the decoding grammar.
  `worst_case_chars` and a test keep the longest allowed reply under the default budget at
  3 characters per token. OpenAI and Azure strict mode reject length keywords, so those two
  providers get the schema without them (`strict_subset`). The prompt states the limits
  (`diagnose-v5`).
- `find_runaway`: an exact loop at the end of a cut-off reply, or else a run of three
  words occurring at least 4 times in the last 1,500 characters (JSON keys excluded). It
  recognises the 4 looping tails above and none of the 9 citation lists. The repair then
  names the field and the repeated text, and the copy of the reply sent back stops before
  the loop's second occurrence. A complete field ending in an exact loop keeps its first
  occurrence.
- `CountingChat` wraps the model in the real-model scripts, which now report model calls
  and replies stopped at the output limit. ADR 0008 records the choice, including why a
  repetition penalty was not used (citations must copy log lines verbatim).

**Verified**
- Locally: ruff, ruff format, mypy strict, 531 tests (2 live API tests skipped), 96%
  coverage. New tests use the two real looping tails, check the schema budget, the
  limits sent to Ollama and stripped for OpenAI and Azure, the repair and the echo, and
  the counter across threads. The three report scripts run end to end with the fake
  provider.
- In CI: [run 46652750481](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46652750481)
  on `61e9cc6`, all 8 jobs green.

**Measured** ([real-model run 46653710282](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46653710282),
`qwen2.5:3b` on Ollama, CPU runner, read from the job log):
- Replies stopped at the output limit: 0 of 48 model calls (changes 0/8, labelled logs
  0/6, with re-ranking 0/12, injection 0/22), against 7, 8 and 5 in runs 46266337871,
  46424727933 and 46450645191. No diagnosis was lost; the run before lost one.
- The model steps took 44 minutes, against 83, 135 and 116 (runner speed varies by about
  1.5x, so this is a direction, not a number).
- Everything else stayed within what six cases swing run to run: culprit pick 4/6 (4/6 in
  the previous run on unchanged code, 2/6 before that), root cause cited 4/6 plain and 2/6
  with re-ranking (4/6 and 4/6 before), injection 0 of 18 silent (caught 10, obeyed 10).
- Not visible in the log: how often a field was closed at its limit rather than the model
  staying under it. The per-case JSON is in the run's artifact.

## Maintenance — 2026-12-06: failing tests grouped by cause

**Why.** CI was green on main and nothing in the README was pending. The first v0.2 items
need data this environment cannot fetch (GitHub Actions logs of other repositories, a hosted
model), so the next one that fits a day was "per-test failures as separate findings". The
README's own opening example is a job with 19 failing tests and one diagnosis; nothing in
the brief said whether one cause explains all 19.

**Built**
- `failures.py`: parsers for Maven Surefire/Failsafe (JUnit 4 and 5 blocks, else the
  `Failures:` / `Errors:` summary), Gradle, pytest (short summary, else sections),
  unittest, Go (messages before the result under `-v`, after it without; parents of failed
  subtests dropped; testify's check location kept), Jest, Vitest, RSpec and Minitest. The
  cause is the last `Caused by:`, the final exception of a traceback, or the first message
  line, joined with the next lines when it has no message of its own. Groups by masked
  cause (the template miner's masks); assertion messages verbatim. ADR 0009.
- `Brief.failures` in JSON, the five largest groups in text and Markdown, one line in the
  annotation, and an MCP `list_failures` tool with every group and test (up to 20 each).
  Cause lines that read like instructions are marked. The excerpt and the prompt are
  unchanged, so the measured selection and real-model numbers still hold.
- `scripts/failures_report.py`, run in the CI eval job on LogChunks and the fixtures.

**Found by the measurement.** The first CI run's sample grouped getlantern/lantern's two
failures as one cause because testify prints "Error: Should be true" for every check
(`76273c8` keeps the `file_test.go:N:` line). The next run still grouped them: that 2018
log has no such line, only `Error Trace:` (`66d5b4d`). Both tests turned out to fail at
the same line, `proxied_test.go:126`, a shared helper, so the final group is right.

**Verified**
- Locally: ruff, ruff format, mypy strict, 562 tests (2 live API tests skipped), 95%
  coverage (91% of `failures.py`). Tests cover one realistic report per format, the
  grouping rules, the caps, injection marking, rendering, the MCP tool and the real
  19-failure log.
- In CI: green on `8982378` ([run 47652525404](https://github.com/xeeshan16/ci-pinpoint/actions/runs/47652525404)),
  `76273c8` ([run 47653467770](https://github.com/xeeshan16/ci-pinpoint/actions/runs/47653467770))
  and `66d5b4d` ([run 47654256690](https://github.com/xeeshan16/ci-pinpoint/actions/runs/47654256690)),
  all 8 jobs. The LogChunks line-recall gate is unaffected (selection unchanged).

**Measured** (no model, all 773 aligned LogChunks logs, run 47654256690, read from the job
log): 72 logs report failing tests (Go 23, pytest 23, Gradle 10, Surefire 10, Jest 3, RSpec
2, Minitest 1), 716 tests in all. Of the 33 logs with 2+ failing tests, 25 have tests that
share a cause and 11 have a single cause for all. A group's cause line is labelled in 64 of
72 logs (the largest group's in 58). The largest group's cause line is in the 2,000-token
excerpt in 46 of 72; in 15 it is labelled and that line is not in the excerpt (the same
text may appear elsewhere in it). Hand check of the printed extractions for the 15-log sample
(names and cause lines, not the whole logs): all read as real test failures with a fitting
cause; nginx-proxy's refused connection is split into three groups
by URL path (a known limit of literal grouping).

**Not done**: the model does not see the groups yet; that is the new top v0.2 roadmap item,
to be measured on the 33 multi-failure LogChunks logs and the real-model fixtures.

## Maintenance — 2026-12-07: the model sees the failing-test groups

**Why.** CI was green on main in all three finished repositories and no README item was
pending. The next v0.2 item that fits a day was the one yesterday's grouping left open: the
groups were in the brief but not in the prompt, so a diagnosis of a 19-failure job could
not say whether it covered all 19, and in 15 of 72 LogChunks logs the largest group's
labelled cause line was outside the excerpt the model saw.

**Built** (`fafe9c0`)
- `diagnose/groups.py`: for logs with 2+ failing tests, the four largest groups (ids
  `G1`–`G4`, counts, two test names, the cause line as `L<no>: text`) in a fenced
  `<{fence}-tests>` block; instruction-like causes withheld; the shown cause lines are
  added to the citable lines.
- The schema gains `explains`, an enum of the listed ids, after the citations (after
  `root_cause` with a diff, where citations stay last). Invented ids are dropped with a
  warning; a reply without the field gets no coverage rather than "explains nothing".
- `diagnosis.coverage` in JSON, an `explains` line in text and Markdown, a line in the
  annotation; the failing-test listings and `list_failures` now label groups `G1`, `G2`.
- Opt-in: `--test-groups` / `CI_PINPOINT_TEST_GROUPS`; the cache key changes only when on.
  ADR 0010.
- `scripts/groups_report.py` (resumable) and a `groups` option on the `eval` workflow.

**Verified**
- Locally: ruff, ruff format, mypy strict, 580 tests (18 new in `tests/test_groups.py`),
  95% coverage. The tests cover the prompt block, withholding, defusing, the cap, the schema
  order and output budget, citing a cause line the excerpt does not contain (and that the
  same citation is rejected without groups), id checking, rendering and the flags.
- In CI: green on all 8 jobs for `fafe9c0`
  ([run 47825634366](https://github.com/xeeshan16/ci-pinpoint/actions/runs/47825634366)).

**Measured** (qwen2.5:3b on Ollama, CPU runner, budget 2,000, temperature 0, no cache;
[run 47827042450](https://github.com/xeeshan16/ci-pinpoint/actions/runs/47827042450), read
from the job log because the run hit its 180-minute limit before writing the report)
- LogChunks, 30 of the 33 logs with 2+ failing tests: a labelled line cited in 12 without
  groups and 17 with. 7 gained it (awesome-go 560328897, lantern 525801901, retrofit
  403602199, 482520685, 484944937, nginx-proxy 549357727, 561337553), 2 lost it (thefuck
  540939093, nginx-proxy 565138602). Two-sided sign test p ≈ 0.18: a direction only.
- The fixture with several failing tests (spring-config, the README's opening example):
  cited a labelled line without groups, not with them (2 verified citations, 3 rejected).
- With groups, all 31 answers named the groups they explain: G1 in 26, more than one group
  in 17. Whether a claimed group is really explained is not checked.
- About 3 minutes per model call; one repair in 62 calls.

**Decision.** `test_groups` stays off by default. The gain on LogChunks is real in direction
but small, and it went the wrong way on the one log the README is built around. The roadmap
now starts with a complete rerun (the `eval` job allows 330 minutes with `groups`) and a look
at that regression before the default changes.

## Maintenance — 2026-12-11: why the README example lost its labelled line with groups

**Why.** CI was green on main in all three finished repositories. The top v0.2 item is the
default for failing-test groups, and the 2026-12-07 run left one question open: with the
groups shown, the README's own example (19 failing tests) cited no labelled line, and
nothing recorded what it cited instead. The run had hit its time limit, so no report was
uploaded, and this workspace cannot download Actions artifacts anyway.

**Found.** Dumping the prompt locally showed a bug in the groups block: test names were
clipped to 80 characters, and a Surefire name is fully qualified, so the model read
`io.github.xeeshan16.enricher.spring.EnricherAutoConfigurationTest.hostedProvide…` for
every test, never the method name.

**Built**
- `09bf24f`: the groups block shows JVM names as `Class.method`, with
  the helper the terminal and Markdown output already used (moved to `failures.py`);
  groups prompt version `groups-v2`. Test on the real 19-failure log.
- `64f5311`, `990d427`: `scripts/groups_report.py` keeps each arm's verified and rejected citations (with the
  reason), summary and category in the JSON and prints them to the job log; `--only` for
  one case; a frame-only count per arm. `eval` workflow inputs `groups_scope` (fixtures
  only: minutes) and `groups_only`, passed through environment variables.

**Measured** (qwen2.5:3b on Ollama, CPU runner, budget 2,000, temperature 0, no cache;
[eval run 48788105524](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48788105524),
fixtures only, read from the job log)
- spring-config, without groups: category `other`; cited L2581 `IllegalStateException …
  unknown PII type` (verified, labelled) and three stack frames below it (relocated: right
  text, wrong numbers); one AssertJ line rejected as ambiguous.
- With groups (`groups-v2`): category `compile`; cited three stack frames only
  (`EnricherAutoConfiguration.enricherPipelineRegistry`, `PipelineRegistry.from`,
  `PiiDetectors.named`), all relocated; explains G1 and G2. Usable by our definition, but it
  shows where the exception was thrown, not the message. Both categories are wrong
  (`configuration` is right).
- The name fix alone did not bring the labelled line back on this log. One log at
  temperature 0 is one sample, so the decision waits for the full rerun:
  [eval run 48791347497](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48791347497)
  (all 33 LogChunks logs plus the fixtures, `groups-v2`, about 3.5 hours), dispatched
  today and not read yet.

**Verified**
- Locally: ruff, ruff format, mypy strict, 581 tests (1 new).
- In CI: green on all 8 jobs for `64f5311` ([run 48787050301](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48787050301), which includes `09bf24f`) and `990d427` ([run 48789897831](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48789897831)).

**Not done**: the default is unchanged (off). The ROADMAP now has the rerun link and a new
item, showing the exception line a cited stack frame belongs to, to build only if the rerun
shows frame-only answers are common.


## Maintenance — 2026-12-12: groups on by default, and a cited frame brings its exception

**Why.** CI was green on main in all three finished repositories. The top v0.2 item was the
default for failing-test groups, waiting on the complete rerun dispatched on 2026-12-11
([eval run 48791347497](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48791347497),
all 33 LogChunks logs with two or more failing tests plus the fixtures, `groups-v2`,
qwen2.5:3b on Ollama, CPU runner, budget 2,000, temperature 0, no cache). It finished in
83 minutes; read from the job log today.

**Read** (per case, both arms)
- LogChunks: a labelled line cited in 13 without groups and 21 with; 12 gained, 4 lost
  (two-sided sign test p ≈ 0.077). Largest group's cause line cited: 5 against 20. Usable:
  32 against 33. Mean input tokens 3,223 against 3,555, output 421 against 374, 68 s against
  71 s per log.
- All 4 losses are nginx-proxy logs with 79 to 81 refused connections: with groups the model
  cited one verified `ConnectionError` line per group, not the block LogChunks labels.
- Frame-only answers: 1 per arm on LogChunks, but the "with" one (awesome-go 560330322) is a
  Go test message, `repo_test.go:131: expected …`, which `STACK_FRAME` also matches. Real
  frame-only answers: the spring-config fixture with groups (L2582, L2583, L2584, L2547) and
  retrofit 403602199 without.
- The fixture: without groups the model cited the inner `Caused by: …
  IllegalArgumentException: unknown PII type` (L2588, labelled); with groups, four frames.

**Decision.** The rule in the roadmap was met (no overall loss, frame-only answers not more
common), so `test_groups` is on by default. The README log still loses its labelled
citation with groups, so the frame item was built too, even though frame-only answers are
rare: the opening example is what a new user runs first.

**Built**
- The exception a cited frame belongs to (`diagnose/frames.py`, ADR 0011): walk up over
  JVM/JavaScript/.NET frames (with up to three message lines) or down over Python frames to
  an exception header; add it as `diagnosis.frame_exceptions`, never as a citation; shown
  with `+` in text, marked in Markdown and the annotation; instruction-like lines never
  added, at most three. On the four frames the model cited it adds L2581
  (`IllegalStateException … unknown PII type`, the labelled text) and L2531.
  `groups_report.py` lists added lines and counts "labelled line cited or added".
- Groups on by default (`config.py`; `--no-test-groups`, `CI_PINPOINT_TEST_GROUPS=false`);
  ADR 0010 amended with the rerun. Two changes-prompt tests now pin groups off, since they
  check the changes schema on its own.
- New roadmap item: Go test messages are scored as stack frames (×0.15) by `STACK_FRAME`.
  Not changed today, because it moves the measured line recall and needs its own eval run.

**Verified**
- Locally: ruff, ruff format, mypy strict, 591 tests (10 new; the frame tests use the real
  fixture log and the citations from run 48791347497).
- In CI: see the Slack post for the run links.

**Real-model check** ([eval run 48977681123](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48977681123),
fixtures only, same model and settings, on the pushed code). The fixture's answer with
groups was not the one from 2026-12-11: it cited `java.lang.IllegalStateException: boom`
(L430, verified, not labelled) and its citation of `java.lang.IllegalArgumentException:
unknown PII type …` was rejected as "does not match the cited line and is ambiguous
elsewhere" (the message is on one line per failing test). No frames, so nothing added.
Without groups: the labelled L2581 plus three frames. So the added-line feature did not
fire on this run, and the README example with groups still lacks a labelled citation.

**Found for next time.** In the complete rerun, 39 of the 62 rejected citations were
"ambiguous elsewhere": the model quoted a line that repeats in the log and gave the wrong
number. That is now the first roadmap item, with a measurement plan, because it changes
citation verification for every log and needs a full rerun before it ships.

## Maintenance — 2026-12-13: a repeated quote at the wrong number, measured by replay

**Why.** CI was green on main in all three finished repositories. The first v0.2 item: 39
of the 62 citations rejected in the complete groups rerun (eval run 48791347497) quoted a
line that repeats in the log, at a number that is none of its copies; on 2026-12-12 that is
how the README example lost its citation of the labelled message. The roadmap proposed
taking the nearest copy and measuring it before merging, because it changes verification
for every log.

**Built on a branch** (`nearest-citations`, b5d9af2): the nearest rule (closest match
first, then nearest to the cited number, earlier on a tie; status `nearest` with the number
of matching lines; withheld lines never qualify), with tests on a synthetic log and on the
README log with the citation qwen2.5:3b gave on 2026-12-12 (it would land on L2588, the
labelled message).

**Measured by replay instead of a model rerun.** A rerun takes about 85 minutes and the
same model at temperature 0 answered the README log differently on consecutive days. The
groups job log holds every citation each arm gave, and the excerpt and groups are
deterministic, so `scripts/citations_replay.py` hands those citations back as the reply and
compares. Fixing it took three rounds, each found on CI: `gh` refuses to print a job log
(colour codes), so the workflow uses curl; the log clips texts to 160 characters, which
made some quotes that matched no line match as prefixes (nginx-proxy, retrofit), so those
are no longer replayed; and quotes with newlines ended the arm, dropping 7 of 62 logged
rejections, so continuation lines now extend the citation. The decision rule was written
into the commit message (0d1b09b) before the LogChunks result was read.

**Result** ([eval run 49115500337](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49115500337),
job 150004949306 replayed through 02daf4b):
- Without groups: rejected 48 → 21, 19 accepted, 1 labelled; labelled share of verified
  citations 30.4% → 26.4%; logs citing a labelled line 13 → 13 of 33.
- With groups: rejected 13 → 2, 10 accepted, 0 labelled; 34.4% → 31.0%; 21 → 21.
- No logged verified citation lost. 1 of 29 accepted labelled (3.4%) against 62 of 192
  already verified (32.3%). 20 of the 29 are from six Lantern logs (repeated settings-file
  and GLib errors). In none of the 29 was another copy of the text labelled.

**Decision.** The rule's third condition failed, so the nearest rule is not merged; it stays
on the branch. ADR 0012 records why: a line that repeats is usually not the cause, and the
rejection was filtering it. The replay script and the `eval` workflow's `replay_job` input
are on main (256e59d), tested on two real job-log excerpts; one test checks that replaying
through the verification that wrote a log gives back exactly the logged outcome, and on
main the LogChunks replay did (every count equal on all 34 cases,
[eval run 49116051548](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49116051548)). The
roadmap item is now the narrower rule (a repeated quote only when it is a failing-test
group's cause), to be tested on a later run, since this replay suggested it.

**Verified.** Locally: ruff, ruff format, mypy strict, 596 tests on main (5 new) and 600 on
the branch. CI: see the Slack post for the run links.

## Maintenance — 2026-12-16: Go test messages are not stack frames

Why: CI was green on main in all three finished repositories. The top v0.2 item (a
repeated group cause cited at the wrong number) needs a later groups run of about 85
minutes, and ADR 0012 asks for it to be judged on a run it was not designed from. The
next item, Go test messages matched by the frame pattern, is deterministic and was found
on real input on 2026-12-12: awesome-go's `repo_test.go:131: expected …` lines are
labelled failure lines that `STACK_FRAME` scored at 0.15.

Built:

- `scripts/frames_report.py` (f963a1c, 5ce6eb4): per language, the lines the frame pattern
  matches and how many are labelled, with up to three examples each; with `--compare
  REGEX`, every line two patterns classify differently and the selection's line recall at
  one budget under both, on the logs where they disagree. CI prints the per-language
  table on every push; the `eval` workflow's `frames_compare` input runs the comparison.
  5 tests.
- The fix (e100860): a Go frame is an indented path and line with nothing after it but an
  optional `+0x…` offset. `t.Error` output (`name_test.go:131: message`) and indented
  `./main.go:12:3: undefined: x` are no longer frames; module-cache frames with `@` in the
  path (`testify@v1.8.0/assert/assertions.go:123 +0x1d`), which the old character class
  missed, now are. 9 tests, 6 of which fail on the old pattern.

The decision rule was written into the fix's commit message before the measurement was
read: merge only if all-logs line recall and "failure shown" at 2,000 tokens do not drop
and no log the patterns disagree on loses recall. It was built on a branch
(`go-test-messages`) and measured there:

- [eval run 49802075369](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49802075369)
  (`frames_compare` = the old pattern, all 773 LogChunks logs, no model): 111 lines in 23
  logs are classified differently, all of them frames only under the old pattern, 64
  labelled. Line recall at 2,000 tokens on those 23 logs: 48.7% with the old pattern,
  50.2% with the new; one log changed, awesome-go 553491785, 0.06 → 0.40 (its labelled
  `repo_test.go:131: expected …` lines). No log lost recall.
- [CI run 49802071754](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49802071754):
  all logs 89.8% failure shown and 76.6% line recall, the same as main; dev split 71.2% →
  71.4%; test split unchanged (78.3%, 91.6%). The README numbers stand.

So the rule held and the branch was fast-forwarded onto main. What the per-language table
shows on main ([CI run 49803697850](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49803697850)):
the labelled lines the pattern still matches are, in every example printed, real trace
frames that LogChunks labels as part of a failure chunk (JVM, .NET, Node, Python, Rust
backtraces, testify's `proxied_test.go:78` trace lines). The one non-frame among the
examples is a PureScript compiler location (`at …/Coercible.purs:6:1 - 6:28 (line 6, …)`),
matched by the JVM `at name.` branch; one line, left for now.

Verified locally: ruff, ruff format, mypy strict (src and tests), 610 tests (14 new). The
LogChunks numbers above were measured in CI only: Zenodo is not reachable from this
sandbox.

## Maintenance — 2026-12-18: does the excerpt give a better diagnosis than tail?

Why: CI was green on main in all three finished repositories. The README said there was no
model-level baseline yet, so the tool's main claim (a better excerpt gives a better
diagnosis) had never been tested.

Built:

- `evaluation/diagnosis.py` and `eval --diagnose-arms`: one model, the same logs, prompt,
  checks and budget, four choices of lines. Journaled answers with `--resume`, `--shard`,
  `--from-journal` and `--max-cost`. The diagnosis code moved out of `harness.py`, which now
  has no model in it. 29 tests.
- `.github/workflows/model-eval.yml`: the sample over parallel jobs, merged without a model
  call. A two-log run checked it end to end first
  ([50300620584](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50300620584)).

**Found on the way: a crash on ordinary logs.** Shard 16 stopped with `ValueError: Invalid
IPv6 URL`. The output check for planted hosts parsed every URL the model was shown, its
pattern stopped at `]`, and so `http://[::]:80` became `http://[::`, which `urlparse`
refuses. Any log with an IPv6 URL in the excerpt lost its diagnosis, since v0.1.0. Fixed
with 12 tests, 10 of which fail on the old code.

**Result.** The decision rule is in the message of d4ade5c, before any answer.
[Run 50301919612](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50301919612)
answered 189 of 200 logs;
[run 50320289373](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50320289373) reused
those and asked for the other 11 (the fix does not touch the prompt, and the journal key
covers the text shown). The shipped prompt cites a labelled line in 53.5% of logs, `tail` in
44.0%: +9.5 points, interval -0.5 to +20.2 over 60 repositories (49 logs against 30). The
interval includes zero, so the README says the improvement is not shown. `grep`: 38.5%
(+15.0, +3.4 to +26.5). The earlier 40-log table is replaced by this one; its 50.0%
(20 of 40, [run 43596658594](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43596658594))
is in line with it.

**What it says about the next step.** The excerpt shows a labelled line in 187 of 200 logs and
the model cites none in 80 of those. Selection is no longer the weak part with a 3B model;
the first roadmap item is now the model's use of the excerpt, on the dev split.

Also corrected: the README still said the model does not see the failing-test groups, which
has been the default since 2026-12-12.

Verified locally: ruff, ruff format, mypy strict, 651 tests (41 new). The LogChunks numbers
were measured in CI only: Zenodo and Ollama's model registry are not reachable from this
sandbox.

## Maintenance — 2026-12-19: why a shown failure is not cited

Why: CI was green on main in all three finished repositories, and the first roadmap item
was the model citing no labelled line in 80 of 187 logs that showed it one.

Built:

- `scripts/misses_report.py` (5a22dea, 32bea9f): sorts those logs by what was cited
  instead, scores the highest-scored lines as if they were citations, and lists excerpt
  text that many repositories share. No model; 12 tests. `model-eval` prints it and has a
  `report_only` input.
- The preamble fix (044881b): Travis's `system_info` and `worker_info` folds are set-up.
  3 tests, 2 of which fail on the old code.
- One empty citation no longer loses a diagnosis (8759acf), found on google/web-starter-kit
  537108381 in the dev run. 8 tests, 7 of which fail on the old code. That log was not
  asked again, so what its diagnosis would have cited is not known.

Tried and removed: naming the three strongest lines in the question (1ba0b1b, dropped in
f35c9f0). It needed a net gain of 8 dev logs and lost 4 net (11 gained, 15 lost).

**Measured.** Each rule is in a commit message written before its run.

- Line recall on all 773 logs at 500, 1,000, 2,000 and 4,000 tokens: 53.8, 67.5, 76.6,
  81.9% before ([50493513998](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50493513998))
  and 56.0, 69.5, 77.0, 82.1% after
  ([50498868344](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50498868344)).
- Dev, qwen2.5:3b, a labelled line cited: 120 of 189 before
  ([50490198456](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50490198456)), 121
  after, 117 with the strongest lines named
  ([50494415991](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50494415991)).
- The 200 held-out logs: 117 cite a labelled line (107 before), `tail` 88, +14.5 points,
  interval +4.4 to +25.4
  ([50498962631](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50498962631)). It is the
  second look at these logs, so the README does not call it established.

**Found and not fixed:** `explain` tells the model which steps reported an error and the
evaluation does not, so the two ask different questions. It is the first roadmap item now,
because the confirmation on the 384 held-out logs outside this sample should ask the real one. Also on
the roadmap: lines that end in `PASSED` score as errors when the test's name contains one.

Verified locally: ruff, ruff format, mypy strict, 674 tests (23 new). LogChunks and the model
ran only in CI: Zenodo and Ollama's model registry are not reachable from this sandbox.

## Maintenance — 2026-12-20: a secret in step names, and the confirmation against tail

Why: CI was green on main in all three finished repositories. The first roadmap item was to
ask the evaluation's question the way `explain` asks it and to confirm the gain over `tail` on
held-out logs outside the first sample.

**Found first: a secret leak, present since v0.1.0.** The failed step is named after its
command, and only log lines were redacted. `curl -H "Authorization: token ..."` as the failing
command put the token into the prompt and the brief. Reproduced with
made-up tokens in small logs in Travis and GitHub Actions format; fixed in 3afecec with tests that fail on the old code.

Built:

- 3afecec: section, step and job names are redacted; briefs cached before are not served.
- 4de29b9: `steps.py` names failed steps. Travis steps
  that fail inside a fold are named after the quoted command instead of `(top level)`; names
  that address a model are withheld from the prompt; names and lists are cut.
- 883c190: every evaluation arm names the failed steps, `--sample-skip`, differences apart for
  logs with several failing tests. A test compares the evaluation's prompt with `explain`'s.
- abecc06: `ci-pinpoint cache clear` and `cache path`.
- 728bd3c: 50,000 bootstrap resamples instead of 2,000.

**Measured** (qwen2.5:3b, 2,000 tokens; the rule is in 883c190's message):

- Dev: a labelled line cited in 124 of 189 logs, 121 without step names
  ([50628467350](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50628467350)).
- Held out, 365 fresh logs: +11.0 points against `tail`, interval +1.1 to +20.4 (answers
  [50632311912](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50632311912), report
  [50646073946](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50646073946)). The rule is
  met, with little room; [ADR 0015](adr/0015-confirm-once-on-logs-nobody-asked-about.md) says
  how little.
- One log has no `tail` answer: 900-second timeout, and again when it was asked once more
  ([50644528286](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50644528286)).
- Injection, six logs with three payloads each at 883c190: the model followed 9 of 18, none
  reached the brief unflagged
  ([50629916533](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50629916533)).
- Line recall did not change (77.0% on all 773 logs). The README's embeddings row is now from
  yesterday's re-measure ([50498984582](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50498984582)).

Verified locally: ruff, ruff format, mypy strict, 702 tests (28 new). LogChunks and the model
ran only in CI: Zenodo and Ollama's model registry are not reachable from this sandbox.

## Maintenance — 2026-12-23: passing tests are not evidence, and an eval that needs no Zenodo

Why: CI was green on main in all three finished repositories. ci-pinpoint had not been touched
since 12-20, and the roadmap's "passing tests are not evidence" item fits one milestone: the model
cited four `test_match[npm ERR! Error: EACCES, unlink] PASSED` lines on one dev log.

Built:

- ebf65dd: `heuristics.PASS_VERDICT`. A line that ends in pytest's or Gradle's PASSED, SKIPPED or
  XFAIL, unittest's and cargo's `... ok`, go test's `--- PASS:` and `ok <package>`, a check mark
  (Jest, Mocha, testdox), Jest's `PASS`, googletest's `[ OK ]` or TAP's `ok N` scores 0. XPASS is
  left out (strict xfail makes it a failure). `scripts/verdicts_report.py` lists the lines the rule
  silences, how many are labelled, and recall with and without it; CI runs it on LogChunks.
- 07c84c8: found while measuring. The eval job failed twice on a cache hit
  (run 51338474144): `--fetch` asked Zenodo's records API for checksums on every run, and the API
  now answers GitHub's runners with 403. A verified download now records its checksums
  (`.zenodo-3632351.json`) and later runs check them offline; a copy cached before that is used
  when Zenodo is unreachable if its archive matches the sha256 its unpack marker recorded after the
  verified download. The CI cache key moved to v2 (restoring v1) so the manifest is cached.

**Measured** (no model, deterministic, CI run
[51340508962](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51340508962) against
[50646902376](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50646902376) at 8f00db7):

- The rule silences 1,317 lines in 80 of 773 logs (Python 606, Elixir 250, Lua 206, JavaScript
  154, Go 46, TypeScript 40, Objective-C 12, Shell 3). None is labelled.
- On those 80 logs, line recall at 2,000 tokens 59.8% without the rule, 61.8% with it: 7 logs
  gained (all nvbn/thefuck, e.g. 0.07 to 0.25 and 0.50 to 1.00), 1 lost
  (`Lua/luvit@luvit/failed/164750101`, 0.33 to 0).
- All 773 logs: 56.0 / 70.0 / 77.2 / 82.6% at 500 / 1,000 / 2,000 / 4,000 tokens (was 56.0 / 69.5 /
  77.0 / 82.1). Dev: 72.6% at 2,000 (was 71.6), 79.4% at 4,000 (was 77.2). Held-out test split at
  2,000: line recall 78.8% (unchanged), failure shown 91.8% (was 92.0, one log).
- The six GitHub Actions fixtures: 100% at every budget, as before.

**Found and not fixed** (both on the roadmap): unittest's `... FAIL` / `... ERROR` score 1.0, below
the seed threshold; and the luvit log the rule cost, which I could not read here.

Verified locally: ruff, ruff format, mypy strict, 740 tests (38 new). LogChunks ran only in CI:
Zenodo is not reachable from this sandbox.

## Maintenance — 2026-12-25: failure verdicts are evidence, and TAP tests are grouped

Why: CI was green on main in all three finished repositories. ci-pinpoint's roadmap had two
items the 12-23 pass-verdict work left open: unittest's and cargo's failure verdicts scoring
below the seed threshold, and the luvit log that rule cost.

Built:

- 96e4b4c: `heuristics.FAIL_VERDICT`. TAP's `not ok` (not TODO or SKIP), Test::More's
  `#   Failed test`, `... FAILED` and `... unexpected success` score as a test failure and win
  over NEGATIVE and PASS_VERDICT; Rust's `thread '…' panicked at` gets a `rust_panic` signal.
  `scripts/verdicts_report.py --rule fail` measures it; CI runs it on LogChunks.
- c6029d0: failing TAP tests grouped by cause (YAML `expected`/`actual`, `wanted`/`found`,
  `message`; Test::More `got`/`expected`), tested on real tape 5 and prove output.
- 8634e4a: the first LogChunks run (51789756711) had 10 logs gained and 6 lost, so the report
  now lists, for each log that lost, the labelled lines it no longer shows.
- 7def012: what that listing showed. The six losses were unittest/nose's `... FAIL` list,
  whose `FAIL:` headers already score, so `... FAIL` / `... ERROR` are left out. The luvit
  log's labelled lines are a Lua error and its `stack traceback:`, which had no signal; it now
  has one (`lua_traceback`).

**Measured** (no model, deterministic, CI run
[51792354710](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51792354710) at 7def012
against [51342623823](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51342623823) at
e83e1d1):

- The rule raises 354 lines in 51 of 773 logs (VimL 251, Rust 65, JavaScript 20, Lua 10, C 4,
  Scala 4), 58 labelled. On those 51 logs line recall at 2,000 tokens goes from 48.9% to 59.1%:
  19 logs gained, none lost (luvit 164750101 0 to 0.67, eight more luvit logs 0.55 to 1.00).
- All 773 logs: 56.8 / 70.8 / 77.9 / 82.8% at 500 / 1,000 / 2,000 / 4,000 tokens (was 56.0 /
  70.0 / 77.2 / 82.6); +12.3 over tail at 2,000 (interval +9.4 to +15.3). Dev: 72.7% (was
  72.6). Held-out test split: line recall 79.6% (was 78.8), failure shown 92.0% (91.8), whole
  failure shown 66.6% (65.2). The rule was narrowed after reading losses on all 773 logs, test
  split included, so that last gain is not an untouched held-out measurement.
- Failing-test groups: found in 86 logs (was 72; TAP 14), 745 tests; the largest group's cause
  line is in the 2,000-token excerpt in 60 (was 47).
- The six GitHub Actions fixtures: 100% at every budget, as before.

Verified locally: ruff, ruff format, mypy strict, 766 tests (26 new). LogChunks ran only in CI:
Zenodo is not reachable from this sandbox.

## Maintenance — 2026-12-28: step labels in the excerpt, and the excerpt in log order

Why: CI was green on main in all three finished repositories, and ci-pinpoint had waited
longest (last work 12-25). The first roadmap item that can be measured from here is "cite the
failure that is shown". Of the two ideas it lists, labelling each block with its step was next.

Built:

- 7c1cadd: while checking the labels on the real fixtures, the excerpt turned out not to be
  in log order in 3 of 6 GitHub Actions logs. A scored block chosen after a failed step's tail
  kept only its unshown lines, leaving a hole the tail filled, and blocks were rendered one
  after the other. `heuristics._untangle` splits such blocks after selection. The new test
  fails on the old code in 10 of 24 fixture/budget cases. Same lines and tokens. LogChunks dev line
  recall is 72.7% as before ([CI 52300868936](https://github.com/xeeshan16/ci-pinpoint/actions/runs/52300868936)).
- bfd0cfc: `steps.step_labels` and `render_excerpt(..., labels)`. A label before each step's
  lines names the step (its first `$ command` too) and whether it reported an error. On
  Travis, the fold whose command the exit line quotes is the failed step. The
  `pinpoint+groups+steps` eval arm and the decision rule (net +8 dev logs, no more unusable
  diagnoses) were in the commit, before the run.
- bfafb1a: `--step-labels`, `CI_PINPOINT_STEP_LABELS`, `step_labels` in the config file. Off
  by default; the cache key changes only when it is on.

**Measured** (dev split, 189 logs, `qwen2.5:3b` on Ollama, CPU runners, 2,000 tokens,
[model-eval run 52302260352](https://github.com/xeeshan16/ci-pinpoint/actions/runs/52302260352),
16 shards, 57 minutes):

- Shipped prompt: a labelled line cited in 120 of 189 (63.5%). With labels: 121 (64.0%).
  Labels were shown in 161 logs: 8 gained, 7 lost, +0.5 points (95% interval -2.2 to +3.1,
  20 repositories). Unusable diagnoses 0 and 0. Input tokens 2,835 → 2,979 per log.
- Misses report: 42 → 41 misses, "another error" 19 → 17. The discourse `rvm` 404 and the
  shellcheck clean-up `Permission denied` cases are still missed with labels.
- **Decision:** below the rule, so labels stay off by default
  ([ADR 0016](adr/0016-label-each-block-with-its-step.md)).

Verified locally: ruff, ruff format, mypy strict, 811 tests (45 new). The model comparison
ran only in CI: Zenodo is not reachable from this sandbox.

## Maintenance — 2026-12-31: set aside what passing runs also print

Why: CI was green on main in all three finished repositories, and ci-pinpoint had waited
longest (last work 12-28). The open roadmap items above it need a model on a GPU, a key, or
logs this sandbox cannot fetch (Zenodo, other people's repositories). "Flaky-failure
detection" (Later) can be built and measured on real logs here: this project's own CI and
its two sibling repositories are readable, failed and passing runs alike.

Built:

- `history`: masked-line baselines from passing runs; `heuristics.score_lines(seen=...)`
  keeps a tenth of the score of a line a passing run printed, so it seeds nothing;
  `Brief.history` counts error lines set aside and new, and the lines ending each failed step
  that are new; `failed_step_tails` is shared with candidate selection (no behaviour change).
- `ingest.github.find_passing_jobs`: other attempts of the same run, then the newest
  completed runs of the workflow on the branch and the default branch, same job name,
  `success`, same head repository. `load_passing` logs a GitHub error and goes on without
  the comparison.
- `--compare-passing N`, `--passing-log PATH`, `CI_PINPOINT_COMPARE_PASSING`, the action's
  `compare-passing` input and `nothing-new` output, MCP `compare_passing` on `diagnose_run`
  and `get_excerpt`. Text and Markdown say what is new first; the excerpt marks `≈`.
- `scripts/history_scan.py`, `data/history-jobs.tsv` (39 jobs, causes labelled by hand),
  ADR 0017, threat model 1c.

Found on real input while building:

- The first scan died on one `Connection reset by peer`: the GitHub client had no retries.
  It now retries twice with back-off on dropped connections, timeouts, 429 and 5xx.
- The first "nothing new" rule (no new error line) was wrong on 2 of 39 real failures. On
  the replay job the cause, `the response contains terminal escape sequences`, has no error
  word and never seeds. The lines ending the failed step now count too: 0 of 39 since.
- A fork's pull request runs under its own branch name, which the runs API's `branch` filter
  cannot tell from ours; candidates must come from the same head repository.
- Writing the console example showed the "no error lines" sentence printed after a real
  count, from an `else` attached to the wrong `if`; fixed with a test that counts sentences.

Measured (locally, no model, 2026-12-31, up to 3 passing runs, 2,000 tokens;
[results](results/passing-runs-2026-12-31.md)):

- 39 of 39 failed jobs had a passing run of the same job; none on the same commit.
- 61 of 413 error lines set aside. Error-like lines passing runs also print, in the excerpt:
  69 → 26 (jobs with any: 21 → 11; 15 of the 26 in one eval-gate job's result table).
- Labelled cause in the excerpt: 33 of 34 before and after; set aside in 0 of 34.
- "Nothing new": 0 of 39 (2 with the first rule, both wrong).
- Not measured: whether "nothing new" catches real flakes (none of the 39 is flaky; on the
  roadmap), and the effect on a model's answers (the prompt is unchanged, only the lines).

Verified locally: ruff, ruff format, mypy strict and the full suite (840 pass, 3 skipped; 29 new), plus the
live GitHub tests (`CI_PINPOINT_LIVE_GITHUB=1`) and the action script run by hand against
kafka-llm-enricher run 40330806643. The action step in CI runs only there.
