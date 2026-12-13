"""Check every citation against the log. Nothing unverifiable reaches the user.

A citation is:

* ``verified`` when its line number exists and its text matches that line,
* ``relocated`` when the number is wrong but the text is found verbatim on
  exactly one line the model was shown (we fix the number),
* ``nearest`` when the number is wrong and the text is on several shown lines
  (a repeated ``Caused by:`` message, the same error once per test): the closest
  of the best-matching lines to the cited number is taken, and the citation says
  how many lines it was chosen from,
* rejected otherwise (invented text, a line the model never saw, or a line that
  reads like an instruction to the model: see :mod:`ci_pinpoint.injection`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Set
from difflib import SequenceMatcher

from ci_pinpoint.models import (
    Citation,
    CitationStatus,
    LogLine,
    RejectedCitation,
    VerifiedCitation,
)
from ci_pinpoint.tokens import CLIP_MARKER

_WS = re.compile(r"\s+")
_PREFIX = re.compile(r"^\s*L\d+:\s?")
MIN_SUBSTRING_CHARS = 12
MIN_RATIO = 0.85
UNTRUSTED_REASON = "line contains instruction-like text from the log and cannot be evidence"


def _norm(text: str) -> str:
    text = CLIP_MARKER.sub("", _PREFIX.sub("", text))
    return _WS.sub(" ", text).strip().lower()


# How closely a quote matches a line, best first: the same text, the quote a part
# of the line, the line a part of the quote, then a fuzzy match.
EXACT, QUOTE_IN_LINE, LINE_IN_QUOTE, FUZZY = range(4)


def match_tier(cited: str, actual: str) -> int | None:
    """How well ``cited`` matches ``actual`` (lower is closer), or None for no match."""
    a, b = _norm(cited), _norm(actual)
    if not a or not b:
        return None
    if a == b:
        return EXACT
    # Models often quote the meaningful part of a long line, or trim an ellipsis.
    a_core = a.removesuffix("...").removesuffix("…").strip()
    if len(a_core) >= MIN_SUBSTRING_CHARS and a_core in b:
        return QUOTE_IN_LINE
    if len(b) >= MIN_SUBSTRING_CHARS and b in a and len(b) / len(a) > 0.6:
        return LINE_IN_QUOTE
    if SequenceMatcher(None, a, b).ratio() >= MIN_RATIO:
        return FUZZY
    return None


def text_matches(cited: str, actual: str) -> bool:
    return match_tier(cited, actual) is not None


def nearest_match(cited_line: int, tiers: dict[int, int]) -> int:
    """The line to take when a quote matches several lines (``tiers``: line -> tier).

    Only the best-matching lines compete, so a fuzzy match never wins over the
    exact text; among those, the one closest to the cited number, the earlier on
    a tie. A model that copies a repeated line usually gets the number slightly
    wrong, not the text."""
    best = min(tiers.values())
    return min(
        (no for no, tier in tiers.items() if tier == best),
        key=lambda no: (abs(no - cited_line), no),
    )


def verify_citations(
    citations: Iterable[Citation],
    lines: dict[int, LogLine],
    shown: set[int],
    untrusted: Set[int] = frozenset(),
) -> tuple[list[VerifiedCitation], list[RejectedCitation]]:
    """``untrusted`` lines (instruction-like text in the log) are never accepted."""
    verified: list[VerifiedCitation] = []
    rejected: list[RejectedCitation] = []
    seen: set[int] = set()
    citable = shown - untrusted
    for citation in citations:
        actual = lines.get(citation.line)
        if citation.line in untrusted and actual is not None and citation.line in shown:
            rejected.append(
                RejectedCitation(
                    line=citation.line,
                    text=citation.text[:300],
                    reason=UNTRUSTED_REASON,
                )
            )
            continue
        if (
            actual is not None
            and citation.line in shown
            and text_matches(citation.text, actual.text)
        ):
            if citation.line not in seen:
                verified.append(
                    VerifiedCitation(
                        line=actual.no, text=actual.text, status=CitationStatus.VERIFIED
                    )
                )
                seen.add(actual.no)
            continue
        tiers = {
            no: tier
            for no in sorted(citable)
            if no in lines and (tier := match_tier(citation.text, lines[no].text)) is not None
        }
        if tiers:
            if len(tiers) == 1:
                no, status, candidates = next(iter(tiers)), CitationStatus.RELOCATED, None
            else:
                no = nearest_match(citation.line, tiers)
                status, candidates = CitationStatus.NEAREST, len(tiers)
            if no not in seen:
                verified.append(
                    VerifiedCitation(
                        line=no, text=lines[no].text, status=status, candidates=candidates
                    )
                )
                seen.add(no)
            continue
        if actual is None:
            reason = "line number is outside the log"
        elif citation.line not in shown:
            reason = "line was not in the excerpt the model saw"
        else:
            reason = "text does not match the log"
        rejected.append(
            RejectedCitation(line=citation.line, text=citation.text[:300], reason=reason)
        )
    return verified, rejected
