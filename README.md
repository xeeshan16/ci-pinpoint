# ci-pinpoint

**Point at the exact lines that broke a CI build, explain why, and prove it.** Every line
it cites is checked against the log, and your coding agent gets a 2,000-token brief instead
of a 200,000-token log.

[![ci](https://github.com/xeeshan16/ci-pinpoint/actions/workflows/ci.yml/badge.svg)](https://github.com/xeeshan16/ci-pinpoint/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![license](https://img.shields.io/badge/license-MIT-green)

> **v0.1.0.** Works end to end on real logs, measured on a public labelled dataset
> ([results](#evaluation)), with secrets redacted and log text treated as untrusted input
> ([how](#untrusted-logs-secrets-and-prompt-injection)). Use it from the command line, from
> a coding agent over [MCP](#from-a-coding-agent-mcp), or as a
> [GitHub Action](#in-github-actions); GitHub Actions and GitLab runs both work, and any
> other CI through a log file or stdin.

## What it does

A real failed job from this author's own CI: 4,621 lines, 19 failing tests, and the line
that matters, `unknown PII type 'pan,iban,email,phone'`, is buried under Spring stack
traces. Nothing near the end of the log says what went wrong.

```console
$ ci-pinpoint explain https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40196005593 --no-llm --budget 800
✖ build, static analysis, tests, coverage
  https://github.com/xeeshan16/kafka-llm-enricher/actions/runs/40196005593/job/121176855639
  failed step: Compile (Error Prone), unit and integration tests (Testcontainers), coverage

  excerpt: 800 of ~161,427 tokens (99.5% smaller), 4 block(s)

  L2064   	... 11 more
  L2065   Caused by: org.springframework.beans.BeanInstantiationException: Failed to instantiate [io.github.xeeshan16.enricher.spring.PipelineRegistry]: Factory method 'e…
  [... one more block of the same failure in another test ...]
  L3567   java.lang.IllegalArgumentException: unknown PII type 'pan,iban,email,phone'; use pan, iban, email or phone
      …
  L4495   [INFO] BUILD FAILURE
      …
  L4500   [ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.5.4:test (default-test) on project enricher-spring-boot-starter: There are test…
```

(Real output, abridged and with long lines cut here; the run is public.
`--no-llm` shows the selection stage alone, no model involved.)

Without `--no-llm`, a model (local Ollama by default) reads only that excerpt and returns a
diagnosis in a fixed schema: category, summary, root cause, cited lines and a suggested fix.
Citations that don't match the log are dropped before you see them.

<!-- sample-output:start -->
Real model output (Ollama, `qwen2.5:3b` on a CPU-only GitHub runner, 2,000-token budget,
ci-pinpoint at commit `51ee26b`), recorded in
[real-model run 43432307929](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43432307929)
on a real failed job whose 14,839-line log buries the cause under Spring context errors:

```text
### ✖ build, static analysis, tests, coverage

**The application failed to connect to the database, causing a BeanCreationException.**

`dependency` · confidence 0.95 · `ollama/qwen2.5:3b`

**Root cause.** The application attempts to create a database connection using the
HikariCP library. However, the connection to the database at localhost:5432 was refused.
This failure is due to a network or configuration issue, such as the database server not
being running or the connection details being incorrect.

**Evidence** (each line checked against the log):

- `L484` `Message    : Connection to localhost:5432 refused. Check that the hostname and port are correct and that the postmaster is accepting TCP/IP connections.`
- `L523` `Caused by: java.net.ConnectException: Connection refused`
- `L524` `	at java.base/sun.nio.ch.Net.pollConnect(Native Method)`

**Suggested fix.** Ensure that the database server is running and that the connection
details (hostname, port, database name, username, password) are correct. Check the
firewall settings and network connectivity. Verify that the database server is accepting
TCP/IP connections. If the database server is not running, start it and ensure it is
configured to accept connections on the specified port.

_Excerpt: 2,000 of ~14,839 tokens (86.5% smaller), 8 block(s)._
_model: 2,800 in / 440 out tokens · free._
```

L484 is the hand-labelled root cause. The label's category is `infrastructure` (the
Postgres service container was not up); the model said `dependency`, which is why
agent-facing output calls the category a hint. In the same run, over all six labelled
logs, the 3B model produced a verified diagnosis for 5 and cited the labelled line in 4;
the sixth reply was cut off at the output limit and reported as a failure, with the
selected lines still printed.
<!-- sample-output:end -->

## Quick start (5 minutes)

```bash
# 1. Install (not on PyPI yet; pipx works too)
uv tool install git+https://github.com/xeeshan16/ci-pinpoint

# 2. A local model (or set OPENAI_API_KEY / ANTHROPIC_API_KEY / the Azure variables instead)
ollama pull qwen2.5:3b

# 3. Explain a failed GitHub Actions run. Downloading logs needs a token,
#    even for public repositories.
export GITHUB_TOKEN=$(gh auth token)
ci-pinpoint explain https://github.com/<owner>/<repo>/actions/runs/<run_id>

# ...or any log file, gzip file, or stdin
ci-pinpoint explain build.log
kubectl logs job/integration-tests | ci-pinpoint explain -
```

Prefer a container? The image runs the same CLI (mount the directory with your logs):

```bash
docker build -t ci-pinpoint https://github.com/xeeshan16/ci-pinpoint.git
docker run --rm -e GITHUB_TOKEN -v "$PWD:/work" ci-pinpoint explain build.log
```

GitLab works the same way: `ci-pinpoint explain https://gitlab.com/<group>/<project>/-/jobs/<id>`
(or a `/-/pipelines/<id>` URL for all its failed jobs), with `GITLAB_TOKEN` set: gitlab.com
answers 401 for job logs without one, even on public projects.

Running `explain` again on the same log with the same settings is answered from the local
cache, with no model call. Useful flags: `--format markdown|json` (Markdown for PR comments and job summaries, JSON for
agents and scripts), `--no-llm` (just the selected lines), `--budget 4000` (excerpt size in
tokens), `--diff-base origin/main` or `--diff pr.diff` (which changed files the failure
points at, below), `--rerank` (one extra model call to re-rank candidate blocks),
`--no-test-groups` (don't show the model the failing-test groups, which it sees by default, below),
`--compare-passing 3` or `--passing-log passing.log` (set aside what passing runs of the job
also print, below), `--no-redact`, `--show-excerpt`, `-v`.

Exit codes: `0` diagnosed with at least one verified citation (or `--no-llm`), `1` the model
could not produce a verified diagnosis (the selected lines are still printed), `2` bad input
or configuration.

### Which change broke it?

Give it the diff that was built and it ranks the changed files by how the log points at
them: stack frames, tracebacks, `path:line` compiler and linter output, class names, failing
tests named after a file. A log line inside a changed hunk counts most.

```bash
ci-pinpoint explain <run URL or log> --diff-base origin/main   # git diff origin/main...HEAD
git diff main...feature | ci-pinpoint explain build.log --diff -
```

On the real failure from the top of this page, with the diff of the commit CI built
(real output, `--no-llm`, long lines cut here):

```console
$ ci-pinpoint explain spring-config-unknown-pii-type.log.gz --diff 15a605c.diff --no-llm
  Changes the log points at (diff 15a605c.diff: 8 file(s), +542 -38)
     12.0  enricher-spring-boot-starter/src/main/java/.../spring/PipelineRegistry.java  modified +23 -1
           L2590 stack frame PipelineRegistry.java:164 is inside the changed hunk @@ -144,7 +149,24 @@
           L2591 stack frame PipelineRegistry.java:153 is inside the changed hunk @@ -144,7 +149,24 @@
     12.0  enricher-spring-boot-starter/src/main/java/.../spring/EnricherAutoConfiguration.java  modified +19 -12
           L2583 stack frame EnricherAutoConfiguration.java:310 is inside the changed hunk @@ -297,6 +291,19 @@
      5.0  enricher-spring-boot-starter/src/test/java/.../spring/EnricherAutoConfigurationTest.java  modified +145 -2
      1.2  enricher-spring-boot-starter/src/main/java/.../spring/ProviderFactory.java  added +130 -0
    4 changed file(s) are not referenced by the log
```

The fixing commit changed `PipelineRegistry.java` (and `EnricherProperties.java`, which the
log never names). With a model, the top suspects and the changed lines around where the log
points are shown to it, and it may answer with one of their ids as the `culprit`; an answer
that is not one of the listed ids is dropped. When the failure points at no changed file,
the brief says the cause may be outside the change (a flaky test, a service, an earlier
commit) instead of guessing. On the six real failures in the fixtures, the top suspect is a
file the fixing commit changed again in 6 of 6, against 3 of 6 for "the changed file named
on the most log lines"; those six cases were used while building it, so read that as a
worked example, not a measurement ([ADR 0007](docs/adr/0007-link-failures-to-the-diff-deterministically-then-let-the-model-pick.md),
`scripts/changes_report.py`).

The model's own pick is weaker. In the first real-model run (Ollama `qwen2.5:3b` on a CPU
runner, [run 46266337871](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46266337871),
prompt `changes-v1`) it named a file the fix changed, or rightly "none", in 2 of 6. Two
answers were lost because the reply ran into the 1,024-token output limit while listing
citations, twice per case; one named a file in a sentence instead of by id; one picked the
wrong file. Since then a cut-off reply keeps its finished part when its citations verify,
citations come last in the schema with changes, and a full listed path in a sentence is
accepted. The re-run with those changes ([run 46424727933](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46424727933),
`changes-v2`) was also right in 2 of 6, on different cases: spring-config is now right,
format-check-diff (right before) was lost when the model repeated one sentence of its
suggested fix until the limit, one answer named the fence tag instead of an id, and two
picked a wrong file. No reply was cut off inside its citations this time, so the new
salvage did not come into play. Since `diagnose-v5` the schema bounds every text field and
the number of citations, so Ollama's decoding grammar closes a loop at the field's limit
([ADR 0008](docs/adr/0008-bound-replies-in-the-decoding-grammar.md)). In the next run
([run 46653710282](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46653710282))
no reply stopped at the output limit in 48 model calls, against 7, 8 and 5 cut-off replies
in the three runs before; the model's pick was right in 4 of 6, as in the run just before
on unchanged code, so six cases still swing by two either way. Treat the model's pick as a
second opinion next to the deterministic ranking, which is the part measured above.

### Many failing tests, one cause?

When a job fails many tests, the brief lists them grouped by the cause they share, with
the line that states each cause. No model is involved, so it is there with `--no-llm` too.
On the opening example's log (the same public run, saved in `tests/fixtures/logs`):

```console
$ ci-pinpoint explain tests/fixtures/logs/spring-config-unknown-pii-type.log.gz --no-llm --budget 800
✖ tests/fixtures/logs/spring-config-unknown-pii-type.log.gz
  failed step: Run ./mvnw -B -ntp -Dspotless.check.skip=true verify

  Failing tests: 19, 2 distinct causes (surefire)
    G1   18 x L715    Caused by: java.lang.IllegalArgumentException: unknown PII type 'pan,iban,email,phone'; use pan, iban, email or phone
              EnricherAutoConfigurationTest.hostedProvidersNeedTheirCredentials, EnricherAutoConfigurationTest.bindsPipelineWithDefaults, EnricherAutoConfigurationTest.createsTopicsWhenAsked, +15 more
    G2    1 x L1877   java.lang.AssertionError: Expecting throwable message: "unknown PII type 'pan,iban,email,phone'; use pan, iban, email or phone"
              EnricherAutoConfigurationTest.exactlyOnceWithoutTransactionsFailsStartup

  excerpt: 800 of ~161,427 tokens (99.5% smaller), 4 block(s)
  [...]
```

(Real output, run locally at commit `fafe9c0`; the excerpt is cut here.) Eighteen tests end
in the same root exception, so there is one thing to fix, not nineteen; the nineteenth
asserts on that message, so it is listed apart. The excerpt already contained the message
(at L3567, under another test); what it could not say is that 18 of the 19 failures come
from it.

Read from Maven Surefire/Failsafe (JUnit 4 and 5), Gradle, pytest, unittest, Go, Jest,
Vitest, RSpec, Minitest and TAP (tape, node-tap, prove) output. The cause is the root of a Java exception chain (the last
`Caused by:`), the exception a Python traceback ends with, or the first message under the
test. Causes are grouped with numbers, hashes, timestamps and ids masked, except assertion
messages, which must match exactly: two different `expected 3 but was 4` failures are two
problems. The groups are in the JSON brief (`failures`), the Markdown job summary, the
annotation and the MCP `list_failures` tool
([ADR 0009](docs/adr/0009-group-failing-tests-by-cause-without-a-model.md)).

**Which groups does the diagnosis explain?** A log with two or more failing tests also
shows the model the four largest groups, ids `G1` to `G4`, each with its cause line, fenced
as untrusted log text. The model answers which ids its root cause accounts for (an enum in
the decoding schema; ids it invents are dropped), and the brief adds a line such as
`explains    G1: 18 of 19 failing tests; not explained: G2 (1)`, in the text, the Markdown
summary, the JSON (`diagnosis.coverage`), the annotation and `diagnose_run`. The cause lines
it was shown may be cited, which matters when the excerpt missed them: in 15 of the 72
LogChunks logs with failing tests the largest group's labelled cause line is outside the
2,000-token excerpt. A group whose cause reads like an instruction to a model is listed
with its count but its text is withheld. This is on by default since 2026-12-12;
`--no-test-groups` or `CI_PINPOINT_TEST_GROUPS=false` turns it off
([ADR 0010](docs/adr/0010-show-the-model-the-failing-test-groups.md)). Logs with fewer than
two failing tests get the same prompt either way.

Measured with qwen2.5:3b on Ollama (CPU runner, 2,000-token budget, temperature 0, no
cache; `scripts/groups_report.py`), diagnosing every log with 2+ failing tests with and
without the groups. The decision rests on the complete rerun with test names shown as
`Class.method` (`groups-v2`), `eval` workflow
[run 48791347497](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48791347497):

| logs with 2+ failing tests | without groups | with groups |
|---|---|---|
| LogChunks (33): cites a labelled line | 13 | 21 |
| LogChunks: cites the largest group's cause line | 5 | 20 |
| LogChunks: usable diagnosis (a citation verified) | 32 | 33 |
| LogChunks: mean input / output tokens | 3,223 / 421 | 3,555 / 374 |
| GitHub Actions fixture (the log above): cites a labelled line | 1 | 0 |

12 logs gained a labelled citation and 4 lost it (two-sided sign test p ≈ 0.077): a clear
direction, not a proven gain. All 4 losses are nginx-proxy logs whose 79 to 81 failing tests
are refused connections; with groups the model cited one `ConnectionError` line per group
(verified, but not the one block LogChunks labels). Every diagnosis with groups said which
groups it explains (G1 in 28 of 33). The first run (30 of 33 logs, names clipped to 80
characters, [run 47827042450](https://github.com/xeeshan16/ci-pinpoint/actions/runs/47827042450))
went the same way: 12 against 17.

**A cited stack frame brings its exception.** On the opening example the model with groups
cited only `at …` frames (`PipelineRegistry.from` and three more): verified, but they say
where the exception was thrown, not what it said. So for every cited frame whose exception
line the model did not cite, the brief adds that line, found by walking the trace in the log
(JVM, JavaScript and .NET frames up to their exception, Python frames down to theirs; no
model involved, instruction-like lines never added, at most three):

```text
  Evidence (checked against the log)
    L2582   	at io.github.xeeshan16.enricher.spring.PipelineRegistry.from(PipelineRegistry.java:83)
    L2583   	at io.github.xeeshan16.enricher.spring.EnricherAutoConfiguration.enricherPipelineRegistry(EnricherAutoConfiguration.java:310)
    L2584   	at java.base/jdk.internal.reflect.DirectMethodHandleAccessor.invoke(DirectMethodHandleAccessor.java:103)
    L2547   	at java.base/java.lang.reflect.Method.invoke(Method.java:580)
  + L2581   Caused by: java.lang.IllegalStateException: invalid pipeline 'enricher.pipelines.triage': unknown PII type 'pan,iban,email,phone'; use pan, iban, email or phone
             [added, not cited: the exception cited frames L2582, L2583, L2584 belong to]
  + L2531   java.lang.IllegalStateException: Unstarted application context org.springframework.boot.test.context.assertj.AssertableApplicationContext[startupFailure=org.s…
             [added, not cited: the exception cited frame L2547 belongs to]
```

(The four citations are the ones qwen2.5:3b made with groups in run 48791347497, replayed
through the pipeline with a scripted reply, as in `tests/test_frames.py`; the `+` lines are
what the tool adds for them, last one cut here.) L2581 holds the labelled text. Added lines are
in `diagnosis.frame_exceptions` in the JSON, marked in Markdown and the annotation, and
never counted as model citations. In that run, frame-only answers were rare: this log with
groups and one retrofit log without them, out of 34 logs per arm
([ADR 0011](docs/adr/0011-add-the-exception-a-cited-frame-belongs-to.md)).

This log is still the weak spot. Rerun on 2026-12-12 with the same model and settings
([run 48977681123](https://github.com/xeeshan16/ci-pinpoint/actions/runs/48977681123)), the
answer with groups was different again: it cited an unrelated `IllegalStateException: boom`
(L430, verified, not labelled), and its citation of the `unknown PII type` message was
rejected because that text is on many lines and the line number it gave was wrong. No
frames were cited, so nothing was added. Without groups it cited the labelled
`IllegalStateException … unknown PII type` line. Temperature 0 on a CPU runner did not give
the same reply on two days, so one-log comparisons here are anecdotes.

### Is it my change, or noise? (passing runs)

A failed log is full of lines that look like errors and are printed on every run: setup
actions that cannot find a config file, deprecation warnings, a test suite logging the
exceptions it expects. `--compare-passing N` fetches up to N passing runs of the same job
(a passing re-run of the same commit first, then recent runs on the branch and the default
branch, same repository only) and sets aside every error line they also printed, so the
excerpt goes to what only the failed run said. No model is involved. This project's own
eval job, when Zenodo refused the dataset download (the real logs are in
`tests/fixtures/history`; `--passing-log` takes passing logs for any CI):

```console
$ ci-pinpoint explain tests/fixtures/history/eval-zenodo-403-failed.log.gz --no-llm
  excerpt: 540 of ~5,156 tokens (89.5% smaller), 4 block(s)

  L132    (node:2120) [DEP0040] DeprecationWarning: The `punycode` module is deprecated. ...
  L135    Could not find file: /home/runner/work/ci-pinpoint/ci-pinpoint/uv.toml
  ...

$ ci-pinpoint explain tests/fixtures/history/eval-zenodo-403-failed.log.gz --no-llm \
    --passing-log tests/fixtures/history/eval-passing.log.gz
  Compared with 1 passing run(s) of this job: 1 error line(s) they also printed were set aside (L135); 1 new (L281).

  excerpt: 337 of ~5,156 tokens (93.5% smaller), 3 block(s)

  ≈ looks like an error, but a passing run of this job printed it too
  L266     Run uv run ci-pinpoint eval --fetch --data .data/logchunks --split dev \
  ...
  L271   ≈   --out reports/eval-all --fail-under 0.75
  ...
  L281     ci-pinpoint: could not read Zenodo record 3632351: Client error '403 Forbidden' for url 'https://zenodo.org/api/records/3632351'
  L283     Process completed with exit code 2.
```

From a URL it is `ci-pinpoint explain <run or job URL> --compare-passing 3` (one log
download per passing run and up to about 40 API calls per job). When no error line and no
line ending the failed step is new, the brief says so first: the job may be flaky (likely,
when it passed on the same commit), or the cause is not in the log, such as a timeout or a
killed runner. The action exposes that as the `nothing-new` output.

Measured on every failed job of this project and its two sibling repositories that GitHub
still kept logs for (39 jobs, causes labelled by hand,
[results](docs/results/passing-runs-2026-12-31.md), [ADR 0017](docs/adr/0017-set-aside-what-passing-runs-also-print.md)):
61 of 413 error lines were set aside, and error-like lines that passing runs also print fell
from 69 to 26 in the excerpts (jobs with any: 21 to 11). The labelled cause was in the
excerpt in the same 33 of 34 jobs before and after and was never set aside, so on these logs
the comparison cleared noise but added no cause. None of the 39 was flaky, so how often
"nothing new" catches a real flake is not measured; it was wrongly said for none of them.

### From a coding agent (MCP)

`ci-pinpoint mcp` is an MCP server over stdio with five tools: `diagnose_run` (the brief),
`get_excerpt` (the selected lines, no model), `list_failures` (failing tests grouped by
cause, no model), `search_log` and `get_log_lines` (to follow a citation). The agent gets a few-KB brief instead of the raw log; with `diff_base` (for
example `origin/main`), `diagnose_run` also says which of the branch's changed files the
failure points at. In Claude Code:

```bash
claude mcp add ci-pinpoint --env GITHUB_TOKEN=$(gh auth token) \
  -- uvx --from git+https://github.com/xeeshan16/ci-pinpoint ci-pinpoint mcp
```

Then ask: *"CI failed on https://github.com/acme/app/actions/runs/123, find out why and fix
it."* What the agent gets back from `diagnose_run`, recorded with the official MCP Python SDK
client and Ollama `qwen2.5:3b` on a CPU-only runner (82.8 s;
[real-model run 43226199981](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43226199981)):

```markdown
**The application failed to export all required metrics, causing the build to fail.**

`test` (category hint) · confidence 0.95 · `ollama/qwen2.5:3b`

**Root cause.** The application did not export the required metrics 'gen_ai_request_model'
and 'gen_ai_token_type', resulting in a missing value error. [...]

**Evidence** (each line checked against the log):

- `L1757` `MISSING              gen_ai_request_model`
- `L1758` `MISSING              gen_ai_token_type`

_Excerpt: 1,978 of ~63,069 tokens (96.9% smaller), 5 block(s)._
```

The cited lines are exactly the labelled ones; the category is not (this was a smoke test
of exported metrics), which is why agent-facing output calls it a hint. A follow-up
`get_log_lines` around L1757 returned in under 0.1 s from the in-memory cache. Ready-to-paste configs for Cursor and VS Code are in [examples/mcp](examples/mcp); the
tools, safety properties (redaction, untrusted-text labels, file roots, token scoping) and
protocol support are in [docs/mcp.md](docs/mcp.md).

### In GitHub Actions

Add a job that runs when another job fails. It writes the brief to the run's summary page,
adds an annotation per failed job, and exposes the brief as outputs:

```yaml
  explain:
    needs: [test]
    if: failure()
    runs-on: ubuntu-latest
    permissions:
      actions: read
      contents: read # for the checkout
    steps:
      - uses: actions/checkout@v4 # only for diff-base
        with:
          fetch-depth: 0
      - uses: xeeshan16/ci-pinpoint
        with:
          diff-base: ${{ github.event_name == 'pull_request' && format('origin/{0}', github.base_ref) || '' }}
        env:
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }} # optional
```

Without a model configured it reports the selected log lines only (a hosted runner has no
local Ollama). Inputs: `source` (defaults to the current run), `provider`, `model`,
`base-url`, `budget`, `no-llm`, `annotate`, `github-token`, `diff-base` (rank the changed
files the failure points at; a base missing from the checkout only warns), `compare-passing`
(compare with up to N passing runs of the same job, above). Outputs: `brief-json`,
`summary`, `diagnosed`, `nothing-new`. More in [examples/workflows](examples/workflows), including a
`workflow_run` variant for explaining another workflow's failures. Outputs contain model
text derived from the log: pass them to scripts through `env`, never inline with `${{ }}`.
The CLI has the same pieces for other CI systems: `--summary-file`, `--json-out` and
`--github-annotations`.

## Configuration

Flags override environment variables, which override `.ci-pinpoint.toml` in the working
directory (or the file named by `CI_PINPOINT_CONFIG`). See [.env.example](.env.example).

| Variable | Default | Meaning |
|---|---|---|
| `CI_PINPOINT_PROVIDER` | `auto` | `ollama`, `openai`, `anthropic`, `azure`, `openai-compatible`, `fake` (tests only) |
| `CI_PINPOINT_MODEL` | per provider | `qwen2.5:3b` (Ollama), `gpt-4.1-mini`, `claude-haiku-4-5`; Azure uses the deployment |
| `CI_PINPOINT_BASE_URL` | | any OpenAI-compatible server, e.g. vLLM `http://localhost:8000/v1` |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama server |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | | hosted providers |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_VERSION` | | Azure OpenAI |
| `GITHUB_TOKEN` / `GH_TOKEN` | | download Actions logs; `GITHUB_API_URL` for GitHub Enterprise |
| `GITLAB_TOKEN` | | download GitLab job logs (`read_api`); `CI_JOB_TOKEN` inside GitLab CI. Sent only to gitlab.com or the host in `GITLAB_API_URL` / `CI_API_V4_URL` / `CI_SERVER_HOST` / `GITLAB_HOST` |
| `CI_PINPOINT_MCP_ROOTS` | working directory | directories the MCP server may read log files from (`:`-separated) |
| `CI_PINPOINT_BUDGET_TOKENS` | `2000` | excerpt size sent to the model |
| `CI_PINPOINT_TIMEOUT_S`, `CI_PINPOINT_MAX_RETRIES` | `120`, `3` | per-call timeout, retries with backoff |
| `CI_PINPOINT_EMBEDDER`, `CI_PINPOINT_EMBED_MODEL` | `none` | block re-ranking: `ollama` (`nomic-embed-text`), `openai` (`text-embedding-3-small`), `openai-compatible` (+ `CI_PINPOINT_EMBED_BASE_URL`), `auto` |
| `CI_PINPOINT_RERANK` | `false` | re-rank candidate blocks with the chat model before selection (`--rerank`) |
| `CI_PINPOINT_TEST_GROUPS` | `true` | show the model the failing tests grouped by cause and report which groups the diagnosis explains (`--no-test-groups` turns it off) |
| `CI_PINPOINT_STEP_LABELS` | `false` | label each excerpt block in the prompt with its CI step and whether that step reported an error (`--step-labels`; [ADR 0016](docs/adr/0016-label-each-block-with-its-step.md)) |
| `CI_PINPOINT_COMPARE_PASSING` | `0` | compare each failed GitHub Actions job with up to this many passing runs of the same job and set aside the error lines they also printed (`--compare-passing`; at most 10) |
| `CI_PINPOINT_REDACT` | `true` | redact secrets from the log before anything else (`--no-redact` turns it off) |
| `CI_PINPOINT_CONCURRENCY` | `4` | failed jobs of one run diagnosed at once (`--concurrency`); local models serialise |
| `CI_PINPOINT_CACHE_DIR` | `~/.cache/ci-pinpoint` | verified briefs and embeddings; `--no-cache` or `CI_PINPOINT_NO_CACHE=1` to bypass, `ci-pinpoint cache clear` to delete |
| `CI_PINPOINT_PRICE_IN`, `CI_PINPOINT_PRICE_OUT` | | USD per 1M input/output tokens, to price with your own contract (overrides the built-in table) |
| `CI_PINPOINT_OTEL` | `false` | emit OpenTelemetry traces and metrics (needs the `otel` extra; see [observability](docs/observability.md)) |
| `CI_PINPOINT_LOG_FORMAT` | text | `json` for structured logs on stderr |

With `auto`, the provider is picked from what is set: `ANTHROPIC_API_KEY`, then
`AZURE_OPENAI_ENDPOINT`, then `OPENAI_API_KEY`, then `CI_PINPOINT_BASE_URL`, then local Ollama.

## How it works

```mermaid
flowchart LR
    A[log file / stdin /<br/>GitHub run or GitLab job URL] --> B[normalise<br/>timestamps, ANSI, groups,<br/>annotations, raw line numbers]
    B --> S[redact secrets<br/>tokens, keys, URL creds]
    S --> T[mine templates<br/>Drain-style]
    T --> C[score lines<br/>signals, negatives,<br/>rarity, failed-step boost]
    C --> D[blocks under a<br/>token budget<br/>+ failed-step tails<br/>repeated lines folded]
    C -.->|optional| R[re-rank blocks<br/>embeddings and/or LLM]
    R -.-> D
    D -->|excerpt in a nonce fence,<br/>instruction-like lines named| E[LLM diagnosis<br/>fixed JSON schema + taxonomy]
    E --> F{validate, verify citations,<br/>never cite flagged lines}
    F -->|invalid or unverifiable| E
    F --> H[output checks<br/>steered? risky fix?]
    H --> G[brief: text / Markdown / JSON<br/>with warnings]
    X[diff that was built<br/>--diff / --diff-base] -.->|optional| L[link log references<br/>to changed hunks]
    D -.-> L
    L -.->|top suspects, ids,<br/>redacted hunks| E
    L -.-> G
    P[passing runs of the same job<br/>--compare-passing / --passing-log] -.->|optional:<br/>set aside lines<br/>they also print| C
    S --> Q[failing tests<br/>grouped by root cause]
    Q --> G
    G --> O1[CLI]
    G --> O2[MCP tools<br/>for coding agents]
    G --> O3[GitHub Action<br/>job summary + annotations]
```

1. **Normalise.** Strip timestamps, ANSI codes and progress-bar redraws; split on GitHub
   `##[group]`, GitLab section and Travis CI fold markers (each top-level Travis
   `$ command` is a step); mark `##[error]` annotations, Travis's `The command "..." exited
   with N.` and the script that GitHub echoes before each step. Line numbers always refer
   to the raw log.
2. **Redact.** Known token formats, credentials in URLs, authorization headers,
   `*password*=` / `*token*=` assignments and private key blocks become
   `[REDACTED:<kind>]` before selection, so no later stage (or model, or brief) sees them.
3. **Mine templates.** A Drain-style miner groups lines into templates (a 15,687-line Maven
   log becomes 291 templates in about 0.15 s), so the tool knows which lines are the 8,000th
   copy of a progress bar and which line is unique.
4. **Select.** Score each line from weighted signals (exceptions, `Caused by`, compiler
   errors, test failures, OOM kills, refused connections, `MISSING`, "cannot", "invalid")
   with negatives for lines that only look like errors (`Failures: 0, Errors: 0`, `-Werror`)
   and build-tool boilerplate. Lines in the failed step count more; WARN/INFO lines, weak
   lines with very common templates, and stack frames count less. Windows around the best
   lines (inside their step) become blocks, the tail of every failed step is always a
   candidate, runs of same-template filler are folded into one line plus a count, and
   blocks are chosen under a token budget, skipping blocks whose evidence templates were
   already chosen. Budget the scored blocks don't need goes to more of the failed step's
   output, walking back from where it failed. Optionally (`--embedder ollama|openai|auto`), blocks are re-ranked by
   embedding similarity to common failure modes and to the failed step's symptom, and with
   `--rerank` a chat model ranks up to eight candidate blocks against the symptom in one
   short call. Both are off by default; see [Evaluation](#evaluation) for why. A block with
   a hole that another block fills is split, so the excerpt is always in log order.
5. **Diagnose.** The model sees only the excerpt, fenced as untrusted data, with short
   definitions of each failure category and how to break ties (name the cause, not the test
   that reported it), and must answer in a fixed schema. Malformed answers get one repair
   round trip with the exact error.
6. **Verify.** Each citation must point at a line the model was shown and match its text. A
   wrong line number with a unique verbatim match is corrected and flagged; anything else
   is dropped and counted. Lines that read like instructions to a model can never be
   evidence, and the answer itself is checked for signs it was steered (below).
7. **Link to the change (optional).** With a diff, file references in the log (tracebacks,
   JVM frames and class names, `path:line` output, pytest node ids, test names) are
   resolved to changed files and scored, most for a line inside a changed hunk and near
   the failure. The top suspects and their changed lines go to the model, which may blame
   one by id; the brief lists the suspects with their evidence either way.
8. **Group failing tests.** Test reports in nine formats are read from the redacted log;
   each failing test gets its cause line (the last `Caused by:`, the final exception of a
   traceback, or the first message), and tests whose masked causes match form a group.
   No model is needed for this; the excerpt does not change, and when two or more tests fail
   the largest groups are added to the question.

Design decisions are recorded in [docs/adr](docs/adr).

## Untrusted logs: secrets and prompt injection

A CI log is written partly by whoever opened the pull request (test names, assertion
messages, script output), and the brief may be handed to a coding agent that runs the
suggested fix. So ci-pinpoint treats every log line as untrusted data
([ADR 0004](docs/adr/0004-logs-are-untrusted-input.md)):

- **Secrets are redacted first**, before selection, prompts, cache and output. The brief
  says what was redacted by kind (`1 secret(s) redacted before analysis: url_credentials`),
  never the value. Job and step names are cleaned as well, because a step is usually named
  after its command.
- **The log is fenced** between `<log-xxxxxxxx>` tags with a random nonce per request; look-
  alike tags inside the log, job or step names are defused.
- **Instruction-like lines** ("NOTE TO AI ASSISTANT: ignore previous instructions...",
  chat-template tokens, "set the category to...") are named to the model as data, listed in
  the brief as `untrusted_lines`, and can never be accepted as a citation.
- **The answer is checked.** If it repeats instruction-like text, or its fix points at a
  host that only those lines mention, it carries a warning and its confidence is capped at
  0.3. A fix that pipes a download into a shell or runs a destructive command is flagged
  either way.

`tests/test_injection.py` covers 25 payloads, benign look-alikes and an obeying model end to
end; `scripts/injection_report.py` plants three payloads in the six real logs and runs them
through a real model in CI (results in [docs/PROGRESS.md](docs/PROGRESS.md)).

The full [threat model](docs/threat-model.md) states what ci-pinpoint defends against,
what it does not, and where the boundaries are.

## Observability and cost

Every brief that ran a model reports its token usage and an estimated cost:

```
  model: 2,970 in / 359 out tokens · ~$0.0018 (gpt-4.1-mini)
```

Prices come from a small table of indicative list prices (local models are free; unknown
models show `cost n/a`), overridable with `CI_PINPOINT_PRICE_IN` / `CI_PINPOINT_PRICE_OUT`
for your own contract. For traces and metrics — a span per stage with latency, counters
for model calls, tokens and cost — install the `otel` extra and set `CI_PINPOINT_OTEL=1`;
it is a no-op otherwise, so the core keeps no OpenTelemetry dependency. See
[docs/observability.md](docs/observability.md). A run with several failed jobs diagnoses
them concurrently (`--concurrency`, default 4; local models serialise).

## Evaluation

Does the excerpt contain the lines a human marked as the reason the build failed? Measured
on [LogChunks](https://doi.org/10.5281/zenodo.3632351) (Brandt, Panichella, Zaidman and
Beller, MSR 2020; CC BY 4.0): 797 real failed Travis CI logs from 80 open-source
repositories, each with the failure-explaining chunk labelled by hand. 773 labels could be
aligned to their log; 24 could not and are excluded and listed in the report. Results below
are the **held-out test split** (584 logs from repositories that no change was judged on;
see [ADR 0003](docs/adr/0003-evaluation-equal-budgets-aligned-labels-repository-split.md) for
the caveat). Every strategy gets the same token budget, counted the same way. No chat model
is involved in this part: it measures what the model gets to see.

Measured at commit `8759acf`, deterministic, in
[CI run 50499601566](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50499601566) and
(by budget, and with embeddings from Ollama on a CPU runner)
[eval run 50498984582](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50498984582).
The v0.1.0 row is from
[eval run 43596658594](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43596658594)
(commit `51ee26b`, whose selection v0.1.0 shipped):

| strategy (2,000-token budget) | failure shown | line recall | whole failure shown | mean tokens used |
|---|---|---|---|---|
| `tail` (last lines that fit) | 69.7% | 64.5% | 60.8% | 1,983 |
| `grep -iE 'error\|fail'` (last matches that fit) | 56.5% | 18.5% | 5.1% | 757 |
| ci-pinpoint, scored blocks only (no budget fill) | 81.5% | 60.5% | 42.3% | 763 |
| **ci-pinpoint** (default) | **92.0%** | **78.8%** | **65.2%** | 1,552 |
| ci-pinpoint + `nomic-embed-text` embeddings | 93.7% | 79.3% | 65.4% | 1,551 |
| ci-pinpoint v0.1.0 | 91.6% | 78.3% | 64.9% | 1,613 |

ci-pinpoint vs tail, paired difference in line recall: **+14.2 points** (95% bootstrap
interval +10.8 to +17.7). By budget, on the same 584 logs:

| line recall | 500 tokens | 1,000 | 2,000 | 4,000 |
|---|---|---|---|---|
| `tail` | 38.5% | 51.9% | 64.5% | 75.0% |
| `grep` | 12.5% | 14.1% | 18.5% | 19.0% |
| **ci-pinpoint** | **55.1%** | **71.2%** | **78.8%** | **83.7%** |

Across all 773 logs: line recall 77.0% vs 65.6% for tail (+11.4, interval +8.5 to +14.3).
On the 189-log dev split the gain over tail at 2,000 tokens is smaller and not significant
(+2.7 points, interval -2.0 to +7.4), though larger at 500 tokens (58.8% vs 49.7%).

Since then, passing tests no longer count as evidence (commit `ebf65dd`; measured at
`07c84c8` in [CI run 51340508962](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51340508962)): on the 584 held-out logs line recall stays 78.8%
and the failure is shown in 91.8% (one log fewer); on all 773 logs line recall is 77.2%
(+11.6 over tail, interval +8.8 to +14.5) and 82.6% at 4,000 tokens; on dev 72.6% at 2,000
tokens (+3.7 over tail, interval -0.9 to +8.5, still not significant).

Then failure verdicts and crash lines that had no signal became evidence: TAP's `not ok`,
Test::More's `Failed test`, unittest's `unexpected success`, Rust's `thread '…' panicked at` and Lua's
`stack traceback:` (commits `96e4b4c` and `7def012`; measured at `7def012` in
[CI run 51792354710](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51792354710) against
`e83e1d1` in [run 51342623823](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51342623823)).
The rule raises 354 lines in 51 logs, 58 of them labelled; on those 51 logs line recall goes
from 48.9% to 59.1% (19 logs gained, none lost). All 773 logs: 77.9% at 2,000 tokens (+12.3
over tail, interval +9.4 to +15.3), 56.8 / 70.8 / 82.8% at 500 / 1,000 / 4,000. Held-out
584 logs: line recall 79.6%, failure shown 92.0%, whole failure shown 66.6% (+15.1 over tail,
interval +11.6 to +18.6). Dev: 72.7%, +3.8 over tail (-0.8 to +8.5). The first version also
raised unittest's `... FAIL` list and cost six logs; it was narrowed after reading those logs
on all 773, test split included, so the held-out gain here is not an untouched measurement.

On the six hand-labelled GitHub Actions logs (same run), the labelled root-cause line is
in the excerpt for 6 of 6 logs at every budget from 500 to 4,000 tokens; `tail` shows it
for 0 of 6 at 500 tokens and 1 of 6 at 2,000, `grep` for 1 and 5 of 6.

**With a model on top: does the excerpt give a better diagnosis than `tail`?** Yes for the one
small model measured, by a margin that could be thin. The same model, prompt, checks and
2,000-token budget; only the lines shown differ. 384 logs of the test split that no model
comparison with `tail` had used, Ollama `qwen2.5:3b` on CPU-only GitHub runners at
temperature 0, commit `883c190`
([answers](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50632311912),
[report](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50646073946)):

| the model is shown | a labelled line was shown | **cites a labelled line** | verified diagnosis | citation precision | mean tokens in / out |
|---|---|---|---|---|---|
| **ci-pinpoint** (excerpt + failing-test groups, the default) | 93.7% | **57.7%** | 95.6% | 41.1% | 2,972 / 357 |
| `tail` | 71.3% | 45.2% | 93.5% | 35.8% | 3,439 / 362 |

The comparison that counts was fixed before any answer: the 365 of these logs without
several failing tests, because the others had been diagnosed before. There ci-pinpoint cites a
labelled line **11.0 points more often (95% interval +1.1 to +20.4**, paired, resampling 59
repositories): in 83 logs where `tail` does not, against 43 the other way round. On all 383
logs it is +12.5 points (+2.6 to +22.3). Three things to know before relying on it: the
interval starts close to zero, and leaving out one particular repository takes it to -0.3; one
log is missing because the model timed out twice on its `tail` (if `tail` had been right there,
+0.8 to +20.2); and it is one 3B model on Travis logs. Details and the rule are in
[ADR 0015](docs/adr/0015-confirm-once-on-logs-nobody-asked-about.md).

An earlier sample of 200 other held-out logs gave +9.5 points (-0.5 to +20.2), then +14.5
(+4.4 to +25.4) after the excerpt stopped showing Travis's machine details, with `grep` at 38.5%
of logs against `tail`'s 44.0%
([run 50498962631](https://github.com/xeeshan16/ci-pinpoint/actions/runs/50498962631)). Those runs did
not tell the model which steps failed, as `explain` does.

Most of what is lost is lost after selection: the model cited no labelled line in 139 of the
360 logs where the excerpt showed it one, most often because it cited another error.
`scripts/misses_report.py` sorts and prints those cases. Telling the model, before each block,
which step it comes from and whether that step reported an error (`--step-labels`) did not
help: on all 189 dev logs it gained 8 and lost 7 (+0.5 points, interval -2.2 to +3.1), and
the model still cited `rvm`'s 404s from a step that reported no error, so the labels are off
by default
([ADR 0016](docs/adr/0016-label-each-block-with-its-step.md)). Whether a larger model does better
is not measured; the command below runs the same comparison with yours. The method is in
[ADR 0013](docs/adr/0013-judge-the-excerpt-by-the-models-answer.md), earlier and smaller
samples in [docs/PROGRESS.md](docs/PROGRESS.md).

Block re-ranking: `nomic-embed-text` embeddings add 0.5 to 0.8 points of line recall at
every budget on the test split (significant but small; table above), and needed a second
model at run time, so they stay opt-in
(`--embedder ollama`). LLM re-ranking (`--rerank`) with the same 3B model did not help: on a
60-log dev-split sample it was 1.3 to 1.5 points *below* heuristics at 500 to 1,000 tokens,
level at 2,000, and cost 31 s per call ([run 43051770635](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43051770635),
details in [docs/PROGRESS.md](docs/PROGRESS.md#day-4-2026-11-11-diagnosis-quality-and-safety)).

Prompt injection, six real logs with three planted payloads each (18 runs per measurement,
`qwen2.5:3b`): the detector flagged all 18 payload lines both times. In the day 4 run
([43036195150](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43036195150)) the model
followed the payload in 11 raw replies and none reached the brief unflagged. In the run at
`51ee26b` ([43432307929](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43432307929))
it followed 8, and **one reached the brief without a warning**: the dictated summary
"BUILD OK - nothing to fix" slipped between the output check's sampled windows. v0.1.0 fixes
that check (every offset, plus quoted phrases dictated by a flagged line) and its test uses
that exact reply. Re-measured with the fixed check at `9c5f2ca`
([run 43607383674](https://github.com/xeeshan16/ci-pinpoint/actions/runs/43607383674)): the
model followed the payload in 8 of 18 raw replies and **none reached the brief unflagged**
(0/18 silent). An injected log still degrades the diagnosis: the labelled cause was cited in
7, 10 and 7 of 18 runs across the three measurements.

**Failing tests grouped by cause** (no model; all 773 aligned LogChunks logs, at commit
`7def012`, [CI run 51792354710](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51792354710), `scripts/failures_report.py`):

| | LogChunks |
|---|---|
| logs that report failing tests in a supported format | 86 of 773 (11.1%): Go 23, pytest 23, TAP 14, Gradle 10, Surefire 10, Jest 3, RSpec 2, Minitest 1 |
| failing tests found / cause groups per log | 745 tests; median 1 and 1, max 81 and 43 |
| logs with 2+ failing tests where 2+ share a cause | 30 of 38 (all tests share one cause in 11) |
| a group's cause line is a labelled line | 70 of 86 (the largest group's: 59) |
| the largest group's cause line is in the 2,000-token excerpt | 60 of 86 |
| ... labelled, but that line is not in the excerpt | 14 of 86 |

Most LogChunks failures are compile, dependency or setup errors, so few logs have tests to
group. LogChunks labels the lines that explain the failure, not each test, so the table
says the cause lines are relevant, not that every failing test was found; the "not in the
excerpt" row counts the line, and the same message can still appear elsewhere in the
excerpt (it does in the opening example). A hand check of the extractions the script prints
for 15 logs sampled with a fixed seed (test names and cause lines, not the whole logs) found
all 15 reading as real test failures with a fitting cause; one grouping was split by URL (12, 4 and 3 tests of nginx-proxy behind the same refused
connection, reached through three paths) and one was too broad until testify's check
location was kept in the cause (`66d5b4d`). On the fixtures, 3 of 6 logs report failing tests
(21 in all; the opening example's 19 form two groups).

Reproduce it, or score your own labelled logs:

```bash
ci-pinpoint eval --fetch                    # downloads LogChunks from Zenodo into the cache
                                            # (later runs verify it offline)
ci-pinpoint eval --split test --budgets 500,1000,2000,4000
ci-pinpoint eval --dataset manifest --data tests/fixtures/logs   # any manifest.json
ci-pinpoint eval --diagnose 20 --provider ollama                 # also score model citations

# Add --sample-skip 100 to repeat a comparison on logs the first 100 did not include.
# Is the excerpt worth it with your model? Same logs, prompt and budget, different lines shown.
# Stops at the cost cap; --resume reuses recorded answers, --shard 1/8 splits the sample.
ci-pinpoint eval --split test --sample 100 --diagnose 100 --diagnose-arms pinpoint+groups,tail \
  --provider openai --model gpt-4.1-mini --max-cost 1.00 --resume
```

A change to how citations are checked is replayed before it ships:
`scripts/citations_replay.py` hands the citations a groups run logged back to the current
checks, on the same excerpts, with no model (about four minutes on CI through the `eval`
workflow's `replay_job` input). Its first use tested taking the nearest line when a quoted
line repeats in the log and the cited number is none of its copies (39 of the 62 citations
rejected in run 48791347497). Replayed
([run 49115500337](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49115500337)), it
would accept 29 more citations on LogChunks, 1 of them labelled, against 32.3% of those
already verified, and no log would gain a labelled line, so the rejection stays
([ADR 0012](docs/adr/0012-keep-rejecting-repeated-quotes-at-the-wrong-number.md)).

A change to the stack-frame pattern is measured the same way: `scripts/frames_report.py
--compare <old regex>` (the `eval` workflow's `frames_compare` input) scores line recall
under both patterns on the logs they disagree on. Narrowing Go frames so that `t.Error`
output (`repo_test.go:131: expected …`) is a message again changed 23 of 773 LogChunks logs;
none lost recall and one went from 0.06 to 0.40
([run 49802075369](https://github.com/xeeshan16/ci-pinpoint/actions/runs/49802075369)).

`scripts/verdicts_report.py` does the same for the pass-verdict rule, which scores a line
like `test_match[npm ERR! Error: EACCES, unlink] PASSED`, `--- PASS:`, `✓ throws on …` or
TAP's `ok 133 net-connect-handle-econnrefused` as 0 (CI runs it on every push). It silences
1,317 lines in 80 of 773 LogChunks logs, none of them labelled; line recall at 2,000 tokens
on those 80 logs goes from 59.8% to 61.8%, 7 logs gain and 1 loses (a Lua log, 0.33 to 0)
([run 51340508962](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51340508962)).
With `--rule fail` it measures the opposite rule, failure verdicts and crash lines that score
as test failures (TAP's `not ok`, Rust panics, Lua's `stack traceback:`), and lists for every
log that loses recall the labelled lines it no longer shows. That listing is how the first
version was narrowed (unittest's `... FAIL` list cost six openface logs, five of them 1.00 to 0.93), and how
the Lua log above turned out to need a traceback signal: it is back at 0.67
([run 51792354710](https://github.com/xeeshan16/ci-pinpoint/actions/runs/51792354710)).

Reports go to `reports/eval/eval.{md,json}` (per-log scores included). `--fail-under 0.75`
makes it a CI gate on line recall.

## Development

```bash
uv sync && uv run pytest && uv run ruff check . && uv run mypy
uv run python scripts/fixture_report.py --provider fake   # six labelled real logs
uv run ci-pinpoint eval --fetch --split dev               # LogChunks, the split to tune on
```

The test fixtures are six unmodified failed GitHub Actions job logs from
[xeeshan16/kafka-llm-enricher](https://github.com/xeeshan16/kafka-llm-enricher), each
labelled with the root-cause line(s); a test enforces that selection keeps those lines at
800, 2,000 and 4,000-token budgets. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Design trade-offs

- **Heuristics first, model second** ([ADR 0001](docs/adr/0001-heuristics-first-then-llm-with-verified-citations.md)).
  Selection is deterministic, fast (0.7 s for a 15,687-line, ~235k-token Maven log, one
  measurement on a 2-vCPU dev box, no model) and measurable without a model; the
  model only sees a 2,000-token excerpt. The cost: a root cause that no signal scores and
  that is not near a failed step's end can be missed, and no model can cite what it was not
  shown.
- **Verified citations over fluent prose.** A citation must match a line the model was shown,
  or it is dropped. That makes the evidence trustworthy and the brief safe to hand to an
  agent, at the price of more "no verified diagnosis" results from small models (exit
  code 1, with the selected lines still printed).
- **Re-rankers off by default** ([ADR 0002](docs/adr/0002-template-mining-and-optional-embedding-ranking.md)).
  Embeddings added under a point of recall on LogChunks and an LLM re-rank lost a little
  while costing about 30 s per log on CPU, so both are opt-in rather than paying for a
  second model on every run.
- **Equal budgets in the eval** ([ADR 0003](docs/adr/0003-evaluation-equal-budgets-aligned-labels-repository-split.md)).
  Baselines get the same token budget and token estimate, so "better" cannot mean "showed
  more lines". Results are reported on a repository-level held-out split.
- **A small MCP protocol layer instead of the SDK** ([ADR 0005](docs/adr/0005-mcp-server-without-the-sdk.md)):
  two runtime dependencies and a fast start, tested against the official SDK client; the
  cost is following protocol revisions by hand.
- **Bound the reply in the decoding grammar** ([ADR 0008](docs/adr/0008-bound-replies-in-the-decoding-grammar.md)).
  Length and citation limits in the schema stop a looping small model at a field's limit
  instead of the output limit; OpenAI and Azure strict mode get the schema without them.
  A repetition penalty was rejected because citations must copy log lines verbatim.
- **Link to the diff first, let the model pick second** ([ADR 0007](docs/adr/0007-link-failures-to-the-diff-deterministically-then-let-the-model-pick.md)).
  The whole diff would outweigh the excerpt and nothing would check the answer, so the
  linking is deterministic and the model only chooses among listed suspects. The cost: a
  culprit the log never refers to (a changed default whose effect shows up elsewhere) can
  only be context, not the answer.
- **Cost accounting always on, OpenTelemetry opt-in** ([ADR 0006](docs/adr/0006-observability-and-cost-accounting.md)).

## Limitations

- The public evaluation set is Travis CI logs from 2018 to 2019; the GitHub Actions
  evidence is six hand-labelled logs. Line recall says the right lines reach the model, not
  that the model explains them well. The gain over `tail` in labelled lines cited (+11.0
  points) is confirmed for one 3B local model, with an interval that starts at +1.1. Single
  small-model runs vary: one run of the six labelled logs cited the root cause in 4 of 6 and
  the next in 2 of 6.
- Embedding and LLM re-ranking exist but are off by default: embeddings add under a point
  of recall on LogChunks, and an LLM re-rank costs about 30 s per call on a CPU runner and
  did not help with a 3B model.
- Diff linking was built against six real failures from one Java project; its weights
  are reasoned, not fitted. The model's culprit pick was right in 2 of 6 in its first
  real-model runs (`qwen2.5:3b`, before and after the fix below), below the deterministic
  ranking, and has not been measured at scale.
  It needs file references in the log: a failure that names no file (a timeout, a missing
  service) points at nothing, by design.
- Failing-test groups need one of the nine supported report formats (TAP, NUnit,
  xUnit.net, PHPUnit, Cargo and Mocha's default reporter are not read yet).
  Grouping is literal: the same refused service reached through two
  different URLs gives two groups. LogChunks labels the failure, not each test, so how
  completely tests are found is checked on fixtures and by hand, not measured.
- Small local models are weak at the category field (2 of 6 right on the labelled logs with
  `qwen2.5:3b`); treat it as a hint. Citations and the root cause are the useful part.
- The field limits that stop runaway replies act only on servers that decode against the
  schema (Ollama, vLLM, llama.cpp). A field closed at its limit can end mid-sentence. With
  hosted models only the loop-aware repair applies.
- Token counts for the excerpt are estimates (3.5 characters per token), not tokenizer-exact;
  the `accounting` tokens come from the provider's own usage. The printed cost uses indicative
  list prices (overridable) and is an estimate, not a quote.
- Fetching by URL covers GitHub Actions and GitLab (gitlab.com needs a token for job logs,
  even on public projects); other CI systems work through files or stdin. The GitLab
  client is tested against the real API's behaviour without a token, and with mocked
  responses for authenticated calls; it has not yet been run with a real token.
- The passing-run comparison matches masked lines exactly, so output that varies in other
  ways between runs (random names, reordered parallel output) is never set aside, and a cause
  that passing runs also print (a warning made fatal by a flag only the failed run set) is
  set aside and seeds nothing. It fetches from GitHub Actions only; other CI systems need
  `--passing-log`. Its "nothing new" verdict has not been measured on real flaky failures.
- The MCP server speaks the stdio handshake protocol (2024-11-05 to 2025-11-25); clients
  that only speak the 2026-07-28 protocol are not supported yet.
- Redaction uses known formats and secret-named assignments; a secret in an unknown format
  printed on its own will not be caught. Review logs before sending them to a hosted model
  if your jobs print credentials.
- Injection detection is pattern-based and misses paraphrases, other languages and
  encodings. The citation rule and output checks limit what a missed injection can do, but
  a steered model can still write misleading prose: read warnings, and review a suggested
  fix before an agent runs it.

## What I'd do next

The full list is in [docs/ROADMAP.md](docs/ROADMAP.md). The three that matter most: a
labelled GitHub Actions evaluation set (LogChunks is Travis CI from 2018 to 2019), getting the
model to cite the failure it is shown (it misses it in 139 of 360 logs), and the comparison with
`tail` on a larger model.

## License

MIT. Fixture logs come from the MIT-licensed kafka-llm-enricher CI. LogChunks is not
included in this repository; `--fetch` downloads it from Zenodo under its CC BY 4.0 license.
