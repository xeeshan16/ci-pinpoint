"""Core data types shared by every stage of the pipeline.

The pipeline is: raw log -> normalised lines and sections -> scored candidate
blocks -> a budgeted excerpt -> an LLM diagnosis whose citations are checked
against the original log -> a brief.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, computed_field


@dataclass(frozen=True, slots=True)
class RawLog:
    """A log exactly as it was fetched, plus where it came from."""

    text: str
    source: str
    job_name: str | None = None
    job_url: str | None = None
    failed_steps: tuple[str, ...] = ()


class LineKind(StrEnum):
    TEXT = "text"
    GROUP = "group"
    ENDGROUP = "endgroup"
    COMMAND = "command"  # the script echo GitHub prints inside a "Run ..." group header
    ERROR_ANNOTATION = "error_annotation"
    WARNING_ANNOTATION = "warning_annotation"


@dataclass(frozen=True, slots=True)
class LogLine:
    """One normalised line. ``no`` is the 1-based line number in the raw log."""

    no: int
    text: str
    section: int
    kind: LineKind = LineKind.TEXT


@dataclass(frozen=True, slots=True)
class Section:
    """A run of lines under one ``##[group]`` / ``::group::`` / GitLab section header."""

    index: int
    title: str
    first_line: int
    last_line: int
    has_error: bool


@dataclass(frozen=True, slots=True)
class NormalizedLog:
    lines: tuple[LogLine, ...]
    sections: tuple[Section, ...]

    def by_number(self) -> dict[int, LogLine]:
        return {line.no: line for line in self.lines}


@dataclass(frozen=True, slots=True)
class ScoredLine:
    line: LogLine
    score: float
    signals: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Elision:
    """``count`` lines after line ``after`` were folded because they share ``template``."""

    after: int
    count: int
    template: str


@dataclass(frozen=True, slots=True)
class Block:
    """A contiguous range of lines that is a candidate explanation for the failure."""

    start: int  # raw line number, inclusive
    end: int  # raw line number, inclusive
    score: float
    signals: tuple[str, ...]
    lines: tuple[LogLine, ...] = field(repr=False)
    elided: tuple[Elision, ...] = ()


@dataclass(frozen=True, slots=True)
class Excerpt:
    """The blocks chosen to fit a token budget, in log order."""

    blocks: tuple[Block, ...]
    tokens: int
    budget: int
    candidates: int

    def line_numbers(self) -> set[int]:
        return {line.no for block in self.blocks for line in block.lines}


class FailureCategory(StrEnum):
    COMPILE = "compile"
    TEST = "test"
    LINT_FORMAT = "lint_format"
    DEPENDENCY = "dependency"
    CONFIGURATION = "configuration"
    INFRASTRUCTURE = "infrastructure"
    NETWORK = "network"
    TIMEOUT = "timeout"
    RESOURCE = "resource"
    PERMISSION = "permission"
    OTHER = "other"


class Citation(BaseModel):
    """A log line the model cites as evidence."""

    model_config = ConfigDict(extra="ignore")

    line: int = Field(
        ge=1, description="Line number exactly as shown in the excerpt (the L prefix)."
    )
    text: str = Field(min_length=1, description="The cited line copied verbatim from the excerpt.")


class Diagnosis(BaseModel):
    """What the model must return. Validated before anything is shown to a user."""

    model_config = ConfigDict(extra="ignore")

    category: FailureCategory
    summary: str = Field(min_length=1, max_length=300)
    root_cause: str = Field(min_length=1, max_length=2000)
    citations: list[Citation] = Field(min_length=1, max_length=8)
    suggested_fix: str = Field(min_length=1, max_length=2000)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    culprit: str | None = Field(
        default=None,
        description="Only when changes were shown: the id (C1, C2, ...) of the change that "
        "most likely broke the build, or 'none'.",
    )
    explains: list[str] | None = Field(
        default=None,
        description="Only when failing-test groups were shown: the ids (G1, G2, ...) of the "
        "groups the root cause accounts for.",
    )


class CitationStatus(StrEnum):
    VERIFIED = "verified"
    RELOCATED = "relocated"


class VerifiedCitation(BaseModel):
    line: int
    text: str
    status: CitationStatus


class RejectedCitation(BaseModel):
    line: int
    text: str
    reason: str


class FrameException(BaseModel):
    """Added by ci-pinpoint, not cited by the model: the exception line a cited stack
    frame belongs to, found by walking the trace in the log (no model involved)."""

    line: int
    text: str
    frames: list[int] = Field(description="The cited frame lines whose trace this line heads.")


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )

    def __sub__(self, other: TokenUsage) -> TokenUsage:
        """Non-negative difference, for a usage delta over one call."""
        return TokenUsage(
            input_tokens=max(0, self.input_tokens - other.input_tokens),
            output_tokens=max(0, self.output_tokens - other.output_tokens),
        )

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class Accounting(BaseModel):
    """What the model work for one brief used and, where priced, cost.

    Covers the chat model (diagnosis plus any LLM re-ranking). Embedding calls
    are not counted: embedders do not report token usage.
    """

    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = Field(
        default=None,
        description="Estimated USD cost, or null when no price is known for the model. "
        "Based on indicative list prices; override with CI_PINPOINT_PRICE_IN/OUT.",
    )


class SuspectEvidence(BaseModel):
    """A log line that points at a changed file, and how."""

    line: int
    text: str
    reason: str


class Suspect(BaseModel):
    """A changed file the failed log points at, scored by how directly it does."""

    path: str
    status: str = Field(description="added, modified, renamed, deleted or binary")
    score: float = Field(
        description="Sum of weighted references: a log line naming a line inside a changed "
        "hunk counts most, then the file, a class name, the file name alone, a test name."
    )
    added_lines: int = 0
    removed_lines: int = 0
    hunks: list[str] = Field(default_factory=list)
    evidence: list[SuspectEvidence] = Field(default_factory=list)
    log_lines: int = Field(default=0, description="How many log lines reference the file.")


class ChangeReport(BaseModel):
    """How the change that was built relates to the failure (from ``--diff``/``--diff-base``)."""

    source: str
    files_changed: int
    added_lines: int = 0
    removed_lines: int = 0
    suspects: list[Suspect] = Field(default_factory=list)
    also_referenced: list[str] = Field(
        default_factory=list,
        description="Further changed files the log points at, beyond the listed suspects.",
    )
    unreferenced: int = Field(default=0, description="Changed files the log never refers to.")
    build_files: list[str] = Field(
        default_factory=list,
        description="Changed build, dependency or CI files. The log rarely names them even "
        "when they are the cause, so they are listed separately.",
    )


class FailedTest(BaseModel):
    """One failing test the log reports, and the line that states its cause."""

    name: str
    framework: str = Field(
        description="surefire, gradle, pytest, unittest, go, jest, rspec or minitest"
    )
    line: int = Field(description="The line that reports the test as failed.")
    cause_line: int = Field(description="The line that states the cause.")
    cause: str


class FailureGroup(BaseModel):
    """Failing tests whose causes match once volatile parts are masked."""

    signature: str = Field(description="The masked cause text the tests share.")
    count: int
    cause: str = Field(description="The cause as the first test of the group reports it.")
    cause_line: int
    tests: list[str] = Field(description="Test names, at most 20 (count is exact).")
    lines: list[int] = Field(description="The line reporting each listed test.")
    untrusted: bool = Field(
        default=False,
        description="The cause text reads like an instruction to an AI model: data only.",
    )


class FailureReport(BaseModel):
    """The failing tests in a log, grouped by shared cause (no model involved)."""

    total: int
    distinct_causes: int
    frameworks: list[str]
    groups: list[FailureGroup] = Field(description="Largest group first, at most 20.")


class Culprit(BaseModel):
    """The suspect the model named as the most likely cause, checked against the list."""

    id: str
    path: str


class GroupCoverage(BaseModel):
    """Which failing-test groups the diagnosis says it explains, checked against the list."""

    explained: list[str] = Field(
        description="Ids of the groups the model said its root cause accounts for (G1 is the "
        "largest group of ``Brief.failures``, G2 the next, ...)."
    )
    not_explained: list[str] = Field(
        description="Ids of the groups shown to the model that it did not claim: causes the "
        "diagnosis does not cover, to look at separately."
    )
    explained_tests: int
    total_tests: int


class DiagnosisResult(BaseModel):
    diagnosis: Diagnosis
    citations: list[VerifiedCitation]
    rejected_citations: list[RejectedCitation]
    model: str
    provider: str
    attempts: int
    usage: TokenUsage
    latency_s: float
    warnings: list[str] = Field(
        default_factory=list,
        description="Output checks that failed: signs the log steered the model, or a "
        "risky suggested fix. Read these before acting on the diagnosis.",
    )
    culprit: Culprit | None = Field(
        default=None,
        description="The changed file the model blamed, when changes were given and it named "
        "one of the listed suspects. Answers outside the list are dropped.",
    )
    coverage: GroupCoverage | None = Field(
        default=None,
        description="When the log reports two or more failing tests: which groups of them "
        "the diagnosis explains. Ids the model invented are dropped.",
    )
    frame_exceptions: list[FrameException] = Field(
        default_factory=list,
        description="Added by the tool, not by the model: for cited stack frames, the "
        "exception line their trace belongs to when the model did not cite it. A frame says "
        "where an exception was thrown; this line says what it was.",
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def verified(self) -> bool:
        return bool(self.citations)


class ElisionOut(BaseModel):
    after: int
    count: int
    template: str


class ExcerptBlockOut(BaseModel):
    start: int
    end: int
    score: float
    signals: list[str]
    lines: list[tuple[int, str]]
    elided: list[ElisionOut] = Field(default_factory=list)


class LogStats(BaseModel):
    raw_lines: int
    raw_tokens: int
    excerpt_tokens: int
    sections: int
    failed_sections: list[str]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reduction(self) -> float:
        if self.raw_tokens == 0:
            return 0.0
        return 1.0 - self.excerpt_tokens / self.raw_tokens


class PassingRunOut(BaseModel):
    """A passing run of the same job whose log was compared."""

    source: str
    same_commit: bool = Field(
        default=False, description="The run built the same commit as the failed one."
    )


class HistoryReport(BaseModel):
    """What comparing the failed log with passing runs of the same job found."""

    passing_runs: list[PassingRunOut]
    set_aside: int = Field(
        description="Error lines that also appear in a passing run, scored as context only."
    )
    set_aside_lines: list[int] = Field(default_factory=list, description="The first 20.")
    new_errors: int = Field(description="Error lines no passing run printed.")
    new_error_lines: list[int] = Field(default_factory=list, description="The first 20.")
    new_tail_lines: list[int] = Field(
        default_factory=list,
        description="Other lines at the end of a failed step that no passing run printed "
        "(the cause often uses no error word). The first 20.",
    )
    tail_seen: int = Field(
        default=0, description="Lines at the end of a failed step a passing run also printed."
    )
    excerpt_seen: list[int] = Field(
        default_factory=list,
        description="Excerpt lines that look like errors but also appear in a passing "
        "run (shown as context only).",
    )
    passed_on_same_commit: bool = Field(
        default=False, description="A passing run built the same commit: likely flaky."
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def nothing_new(self) -> bool:
        """No error line and no line ending a failed step is new, and something was seen."""
        return (
            self.new_errors == 0
            and not self.new_tail_lines
            and (self.set_aside > 0 or self.tail_seen > 0)
        )


class Brief(BaseModel):
    """The output of ``ci-pinpoint explain`` for one job."""

    source: str
    job_name: str | None
    job_url: str | None
    failed_steps: list[str] = Field(
        default_factory=list,
        description="Step names from the CI API when known, else titles of sections with errors.",
    )
    stats: LogStats
    excerpt: list[ExcerptBlockOut]
    diagnosis: DiagnosisResult | None
    error: str | None = None
    ranked_with: str | None = Field(
        default=None, description="Embedding model that re-ranked the blocks, if any."
    )
    cached: bool = False
    untrusted_lines: list[int] = Field(
        default_factory=list,
        description="Excerpt lines that read like instructions to an AI model. They were "
        "shown to the model as data only and can never be cited as evidence.",
    )
    redactions: dict[str, int] = Field(
        default_factory=dict,
        description="Secrets replaced with [REDACTED:<kind>] before anything was selected "
        "or sent to a model, counted by kind. The values are never kept.",
    )
    accounting: Accounting | None = Field(
        default=None,
        description="Model tokens and estimated cost for this brief, when a model ran.",
    )
    changes: ChangeReport | None = Field(
        default=None,
        description="Changed files the log points at, when a diff was given.",
    )
    failures: FailureReport | None = Field(
        default=None,
        description="Failing tests found in the log, grouped by the cause they share. "
        "Absent when the log reports no failing test.",
    )
    history: HistoryReport | None = Field(
        default=None,
        description="The comparison with passing runs of the same job, when it was asked for.",
    )
