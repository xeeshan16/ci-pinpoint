"""Runaway replies: loops, bounded schemas and counting cut-off replies."""

from __future__ import annotations

import json
import random
import string
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from ci_pinpoint.diagnose import diagnose, parse_diagnosis
from ci_pinpoint.diagnose.prompt import (
    CHANGES_SCHEMA,
    DIAGNOSIS_SCHEMA,
    FIELD_LIMITS,
    MAX_CITATIONS_ASKED,
    SYSTEM_PROMPT,
    worst_case_chars,
)
from ci_pinpoint.diagnose.runaway import (
    MIN_SPAN,
    collapse_repeats,
    describe,
    find_loop,
    find_runaway,
    looping_field,
)
from ci_pinpoint.heuristics import build_excerpt
from ci_pinpoint.normalize import normalize
from ci_pinpoint.providers import Message
from ci_pinpoint.providers.base import Completion
from ci_pinpoint.providers.counting import CountingChat
from ci_pinpoint.providers.fake import ScriptedChat
from ci_pinpoint.providers.http import JsonHttpClient, RetryPolicy
from ci_pinpoint.providers.openai_compat import (
    AzureOpenAIChat,
    OpenAICompatibleChat,
    strict_subset,
)

from .test_diagnose import LOG, _reply

SENTENCE = "Run ./mvnw spotless:apply and commit the formatted files. "
# The shape of a real cut-off reply (real-model run 46450645191, rerank step):
# a citation whose text degenerated into a repeated path segment.
RESOURCES = (
    '{"summary": "Kafka producer configuration", "root_cause": "acks is missing.", '
    '"citations": [{"line": 1818, "text": "ProducerConfig values: enable.ssl.trust-manager.'
    + "resources." * 40
    + "reso"
)


def _looping_fix(cut_at: int = 25) -> str:
    """A reply whose suggested_fix repeats one sentence until it is cut off."""
    body = json.loads(_reply())
    body.pop("citations")
    body.pop("confidence")
    body.pop("suggested_fix")
    head = json.dumps(body)[:-1]
    loop = SENTENCE * 12
    return f'{head}, "suggested_fix": "{loop[: len(loop) - cut_at]}'


# --- finding loops -----------------------------------------------------------


def test_a_sentence_repeated_until_the_cut_is_a_loop() -> None:
    text = "Check the formatter. " + SENTENCE * 6 + SENTENCE[:17]
    loop = find_loop(text)
    assert loop is not None
    assert loop.repeats >= 6
    assert len(loop.unit) == len(SENTENCE)
    # The first occurrence ends where the first full sentence of the loop ends.
    assert collapse_repeats(text) == "Check the formatter. " + SENTENCE.strip()


def test_a_short_repeated_segment_is_found_and_named_by_its_field() -> None:
    loop = find_loop(RESOURCES)
    assert loop is not None
    assert loop.unit.strip(".").endswith("resources") or "resources" in loop.unit
    assert len(loop.unit) == len("resources.")
    assert looping_field(RESOURCES, loop) == "citations"
    assert describe(RESOURCES, loop).startswith('"citations" repeated "')


@pytest.mark.parametrize(
    "text",
    [
        "Postgres refused the connection on port 5432; start the service first.",
        "Separator at the end " + "=" * (MIN_SPAN - 1),  # too short to be a loop
        "Trailing spaces only" + " " * 200,
        "L12, L13, L14, L15, L16, L17, L18, L19, L20, L21, L22, L23, L24, L25, L26",
        "",
    ],
)
def test_ordinary_text_is_not_a_loop(text: str) -> None:
    assert find_loop(text) is None
    assert collapse_repeats(text) == text


def test_loop_search_stays_fast_on_long_text() -> None:
    rng = random.Random(7)
    text = "".join(rng.choice(string.ascii_letters + " .") for _ in range(50_000))
    assert find_loop(text) is None


def test_a_complete_reply_with_a_looping_field_keeps_its_first_occurrence() -> None:
    diagnosis = parse_diagnosis(_reply(suggested_fix=SENTENCE * 8))
    assert diagnosis.suggested_fix == SENTENCE.strip()


# Reply tails logged by real-model runs 46450645191 and 46424727933 (qwen2.5:3b).
REAL_TAILS = {
    "citation text": (
        "ources.resources.resources.resources.resources.resources.resources.jaas.config = "
        "false\\n\\tenable.ssl.trust-manager.resources.resources.resources.resources."
        "resources.resources.resources.resources.resources.resources.resources.resources."
        "resources = false\\n\\tenable.ssl.trust-manager.resources.resources",
        "resources resources resources",
    ),
    "suggested fix": (
        "est code. If the changes in the workflow are not necessary, revert the changes and "
        "ensure the workflow is not affected by the changes in the test code. If the changes "
        "in the workflow are not necessary, revert the changes and ensure the workflow is not "
        "affected by the changes in the test code. If the",
        "the changes in",
    ),
}


@pytest.mark.parametrize("name", sorted(REAL_TAILS))
def test_real_runaway_tails_are_recognised(name: str) -> None:
    tail, unit = REAL_TAILS[name]
    assert find_loop(tail) is None  # neither is an exact loop of 3 or more
    runaway = find_runaway(tail)
    assert runaway is not None
    assert runaway.unit == unit
    assert runaway.start < runaway.first_end <= len(tail)
    assert tail[runaway.first_end :].count(unit.split()[0]) >= 1


def test_a_long_reply_without_repetition_is_not_a_runaway() -> None:
    rng = random.Random(3)
    words = ["".join(rng.choice(string.ascii_lowercase) for _ in range(6)) for _ in range(400)]
    cut = '{"summary": "x", "root_cause": "' + " ".join(words)
    assert find_runaway(cut) is None
    # JSON keys are not content: many short citations are not a loop by themselves.
    items = ", ".join(f'{{"line": {i}, "text": "{w} {w}x {w}y"}}' for i, w in enumerate(words))
    assert find_runaway('{"citations": [' + items) is None


def test_citations_that_paste_one_stack_trace_line_after_another_are_a_runaway() -> None:
    frames = ", ".join(
        f'{{"line": {500 + i}, "text": "at org.testcontainers.containers.GenericContainer'
        f'.tryStart{i}(GenericContainer.java:{300 + i})"}}'
        for i in range(30)
    )
    text = '{"summary": "x", "root_cause": "y", "citations": [' + frames
    runaway = find_runaway(text)
    assert runaway is not None
    assert looping_field(text, runaway) == "citations"
    assert text[: runaway.first_end].count("org.testcontainers") == 1  # one citation kept


def test_an_exact_loop_is_preferred_to_an_approximate_one() -> None:
    text = "Fix it. " + SENTENCE * 5
    runaway = find_runaway(text)
    assert runaway is not None
    assert runaway.unit.strip() in SENTENCE + SENTENCE


# --- the engine --------------------------------------------------------------


def _run(chat: ScriptedChat):  # type: ignore[no-untyped-def]
    log = normalize(LOG)
    return diagnose(chat, log, build_excerpt(log, budget=500), source="build.log")


def test_a_runaway_reply_gets_a_precise_repair_without_its_loop() -> None:
    chat = ScriptedChat([_looping_fix(), _reply()], finish_reason="length")
    result = _run(chat)
    assert result.attempts == 2
    echoed, repair = chat.requests[1][-2], chat.requests[1][-1]
    assert echoed.role == "assistant"
    # The loop is not shown back to the model: one occurrence, then it stops.
    assert echoed.content.count("spotless:apply") == 1
    assert '"suggested_fix" repeated "Run ./mvnw spotless:apply' in repair.content
    assert "write each field once" in repair.content


def test_an_approximate_loop_in_a_citation_is_cut_from_the_echo() -> None:
    head = RESOURCES[: RESOURCES.index("resources.")]
    chat = ScriptedChat([head + REAL_TAILS["citation text"][0], _reply()], finish_reason="length")
    _run(chat)
    echoed, repair = chat.requests[1][-2].content, chat.requests[1][-1].content
    assert echoed.count("resources") == 1
    assert '"citations" repeated "resources resources resources"' in repair


def test_a_reply_cut_off_without_a_loop_gets_the_usual_hint() -> None:
    chat = ScriptedChat([_reply()[:80], _reply()], finish_reason="length")
    _run(chat)
    repair = chat.requests[1][-1].content
    assert "1024-token output limit" in repair
    assert "repeated" not in repair


def test_a_loop_in_a_reply_that_was_not_cut_off_is_not_called_a_runaway() -> None:
    chat = ScriptedChat([_looping_fix(), _reply()], finish_reason="stop")
    _run(chat)
    assert "repeated" not in chat.requests[1][-1].content


# --- the schema --------------------------------------------------------------


@pytest.mark.parametrize("schema", [DIAGNOSIS_SCHEMA, CHANGES_SCHEMA])
def test_a_reply_within_the_schema_fits_the_default_output_budget(
    schema: dict[str, object],
) -> None:
    # 3 characters per token is conservative for English text and log lines.
    assert worst_case_chars(schema) / 3 <= 1024


@pytest.mark.parametrize("schema", [DIAGNOSIS_SCHEMA, CHANGES_SCHEMA])
def test_every_free_text_field_and_the_citation_list_are_bounded(
    schema: dict[str, object],
) -> None:
    properties: dict[str, dict[str, object]] = schema["properties"]  # type: ignore[assignment]
    for name, spec in properties.items():
        if spec.get("type") == "string" and "enum" not in spec:
            assert isinstance(spec.get("maxLength"), int), name
    citations = properties["citations"]
    assert citations["maxItems"] == MAX_CITATIONS_ASKED
    item: dict[str, dict[str, dict[str, object]]] = citations["items"]  # type: ignore[assignment]
    assert item["properties"]["text"]["maxLength"] == FIELD_LIMITS["citation_text"]


def test_the_prompt_states_the_limits() -> None:
    assert f"max {FIELD_LIMITS['root_cause']} chars" in SYSTEM_PROMPT
    assert f"max {FIELD_LIMITS['suggested_fix']} chars" in SYSTEM_PROMPT
    assert f"Cite 1 to {MAX_CITATIONS_ASKED} lines" in SYSTEM_PROMPT


def test_strict_subset_drops_only_the_limit_keywords() -> None:
    stripped = strict_subset(CHANGES_SCHEMA)
    text = json.dumps(stripped)
    for keyword in ("maxLength", "minLength", "maxItems", "minItems"):
        assert keyword not in text
    assert stripped["required"] == CHANGES_SCHEMA["required"]
    assert list(stripped["properties"]) == list(CHANGES_SCHEMA["properties"])  # type: ignore[call-overload]
    assert stripped["properties"]["category"]["enum"]
    assert "maxLength" in json.dumps(CHANGES_SCHEMA)  # the original is untouched


def _capture() -> tuple[JsonHttpClient, list[dict[str, object]]]:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                "usage": {},
            },
        )

    client = JsonHttpClient(
        transport=httpx.MockTransport(handler), retry=RetryPolicy(max_retries=0)
    )
    return client, seen


def _sent_schema(seen: list[dict[str, object]]) -> str:
    response_format = seen[-1]["response_format"]
    assert isinstance(response_format, dict)
    return json.dumps(response_format["json_schema"]["schema"])


@pytest.mark.parametrize(
    ("provider", "limits"),
    [("ollama", True), ("openai-compatible", True), ("openai", False)],
)
def test_limits_reach_grammar_servers_but_not_openai_strict_mode(
    provider: str, limits: bool
) -> None:
    http, seen = _capture()
    chat = OpenAICompatibleChat(base_url="http://x/v1", model="m", provider=provider, http=http)
    chat.complete([Message("user", "hi")], json_schema=DIAGNOSIS_SCHEMA)
    assert ("maxLength" in _sent_schema(seen)) is limits


def test_azure_gets_the_strict_subset_and_limits_can_be_forced() -> None:
    http, seen = _capture()
    AzureOpenAIChat(
        endpoint="https://x", deployment="d", api_key="k", api_version="v", http=http
    ).complete([Message("user", "hi")], json_schema=DIAGNOSIS_SCHEMA)
    assert "maxItems" not in _sent_schema(seen)
    OpenAICompatibleChat(
        base_url="http://x/v1", model="m", provider="openai", http=http, schema_limits=True
    ).complete([Message("user", "hi")], json_schema=DIAGNOSIS_SCHEMA)
    assert "maxItems" in _sent_schema(seen)


# --- counting ----------------------------------------------------------------


def test_counting_chat_counts_calls_and_replies_cut_off() -> None:
    counter = CountingChat(ScriptedChat(["{}", "{}"], finish_reason="length"))
    counter.complete([Message("user", "a")])
    assert counter.summary() == {"model_calls": 1, "replies_cut_off": 1}
    counter.inner = ScriptedChat(["{}"] * 20, finish_reason="stop")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: counter.complete([Message("user", "b")]), range(20)))
    assert counter.summary() == {"model_calls": 21, "replies_cut_off": 1}
    assert counter.line() == "Model calls: 21, replies stopped at the output limit: 1."
    assert (counter.provider, counter.model) == ("scripted", "scripted")


@pytest.mark.parametrize(
    ("reason", "cut"), [("length", True), ("max_tokens", True), ("stop", False), (None, False)]
)
def test_completion_knows_when_it_was_cut_off(reason: str | None, cut: bool) -> None:
    from ci_pinpoint.models import TokenUsage

    assert Completion("x", "m", TokenUsage(), 0.0, reason).cut_off is cut
