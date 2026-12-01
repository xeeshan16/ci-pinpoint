# ADR 0008: Bound replies in the decoding grammar, and do not echo a loop

- Status: accepted
- Date: 2026-12-01

## Context

The diagnosis is one JSON object. A small local model sometimes never finishes it: the
reply runs into the output-token limit (1,024 by default) and the object does not close.
In the real-model run of 2026-11-30 (`qwen2.5:3b` on Ollama, CPU runner,
[run 46450645191](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46450645191)),
5 replies stopped at the limit. The logged ends of those replies, and of the run before,
show three shapes:

1. **Long citation lists**: one stack frame or diff line after another, dozens of them,
   although the prompt asks for 1 to 5.
2. **A degenerate citation**: the text of one citation turned into
   `trust-manager.resources.resources.resources...`, with the count varying between
   repeats.
3. **A looping field**: one sentence of `suggested_fix` repeated until the limit.

The salvage path (ADR 0007 amendment) keeps the finished part of a cut-off reply, but only
when every required field was written before the cut. With citations before the category
(the schema without a diff), shapes 1 and 2 leave nothing to keep; shape 3 can hit any
field. Worse, the repair request echoed the reply back, loop included, and the model
continued the loop: the `resources` reply was repeated, nearly word for word, on the
repair and the diagnosis was lost.

Three remedies were considered:

- **A repetition or frequency penalty.** Citations must copy log lines verbatim, and log
  lines repeat tokens (`org.testcontainers.containers.GenericContainer` appears in every
  frame). A penalty works against the one thing that has to be exact, so it was not used.
- **Citations last in the schema without a diff, too.** That makes shape 1 salvageable
  but not shapes 2 and 3, and it changes the order whose effect on the category was
  measured (day 4). Not done; it stays a candidate for the roadmap item.
- **Length and count limits in the schema.** Ollama, vLLM and llama.cpp compile the JSON
  Schema they get into a grammar, and `maxLength` and `maxItems` become grammar rules:
  after 5 citations the only legal token closes the list, and after 500 characters of
  `suggested_fix` the only legal token closes the string. On a server that honours the
  keywords, none of the shapes above can then reach the output limit.

## Decision

- **The schema bounds every free-text field and the citation list**: summary 300
  characters, root cause 600, suggested fix 500, culprit 120, citation text 200, citations
  1 to 5. The prompt states the same limits, so the model rarely meets the hard stop.
  `worst_case_chars` computes the longest reply the schema allows, and a test keeps it under
  the default budget at a conservative 3 characters per token.
- **OpenAI and Azure get the schema without those keywords.** Their strict structured
  outputs reject `maxLength` (and their support for item counts varies), and a rejected
  schema would make the provider fall back to plain JSON mode for the rest of the process.
  Pydantic still enforces its own, wider limits on every reply.
- **A cut-off reply that loops is named and not echoed.** `find_runaway` looks for an exact
  loop at the end of the reply, or else a run of three words that occurs at least four times
  in the last 1,500 characters (JSON keys excluded). The repair request then says which
  field repeated what, and the copy of the reply sent back stops before the second
  occurrence. Without a loop the repair is unchanged.
- **A complete field that ends in an exact loop keeps its first occurrence.** Nothing is
  added; only the repeats go.
- **The real-model reports count replies that stopped at the limit**, so this is measured
  run to run rather than read from log tails.

## Consequences

- Measured on the same real-model steps (six labelled logs diagnosed plain and with
  re-ranking, the six diffs, 18 injection runs; `qwen2.5:3b`, CPU runner): replies cut off
  at the output limit went from 7, 8 and 5 in the three runs before to 0 of 48 calls in
  [run 46653710282](https://github.com/xeeshan16/ci-pinpoint/actions/runs/46653710282),
  and those steps took 44 minutes instead of 83 to 135 (runner speed varies by about
  1.5x). The job log does not show how often a field was actually closed at its limit
  rather than the model staying under it.

- A loop now costs at most one field's limit instead of the whole answer, on servers that
  decode against the schema. A field closed at its limit can end mid-sentence; that is
  shown as written, not completed.
- Hosted models get no grammar limit. They rarely loop, and the loop-aware repair still
  applies to them.
- The prompt version is `diagnose-v5` (`diagnose-v5+changes-v2` with a diff), so cached
  briefs from v4 are not reused.
- The approximate detector is only consulted for replies that already stopped at the
  limit, because ordinary text can repeat a phrase four times.
