"""A chat model wrapper that counts replies, for reports and real-model runs."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from typing import Any

from ci_pinpoint.models import TokenUsage
from ci_pinpoint.providers.base import ChatModel, Completion, Message


class CountingChat:
    """Passes every call through to ``inner`` and counts the replies.

    ``cut_off`` counts replies that stopped at the output-token limit: a reply
    that ran away (a loop, a list of pasted lines) shows up here even when the
    engine later kept its finished part or a repair succeeded. ``usage`` adds up
    every reply's tokens, including those of diagnoses that failed. Safe to share
    between the threads of :func:`ci_pinpoint.pipeline.explain_all`.
    """

    def __init__(self, inner: ChatModel) -> None:
        self.inner = inner
        self.calls = 0
        self.cut_off = 0
        self.usage = TokenUsage()
        self._lock = threading.Lock()

    @property
    def provider(self) -> str:
        return self.inner.provider

    @property
    def model(self) -> str:
        return self.inner.model

    def complete(
        self,
        messages: Sequence[Message],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.0,
        json_mode: bool = False,
        json_schema: Mapping[str, Any] | None = None,
    ) -> Completion:
        completion = self.inner.complete(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=json_mode,
            json_schema=json_schema,
        )
        with self._lock:
            self.calls += 1
            self.usage = self.usage + completion.usage
            if completion.cut_off:
                self.cut_off += 1
        return completion

    def summary(self) -> dict[str, int]:
        with self._lock:
            return {"model_calls": self.calls, "replies_cut_off": self.cut_off}

    def line(self) -> str:
        """One line for a Markdown report."""
        counts = self.summary()
        return (
            f"Model calls: {counts['model_calls']}, replies stopped at the output limit: "
            f"{counts['replies_cut_off']}."
        )
