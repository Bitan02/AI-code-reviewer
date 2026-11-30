"""All data shapes used by the pipeline.

Two kinds of models live here:
- *LLM output* models (IntentSummary, FindingDraft, SpecialistResponse): the model must return
  exactly these, and Pydantic validates every response. The model is never trusted.
- *Internal* models (diff structures, Finding, ReviewResult): what our code passes around and
  what the CLI writes as JSON.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class Category(StrEnum):
    SECURITY = "security"
    ERROR_HANDLING = "error_handling"
    TEST_COVERAGE = "test_coverage"
    CORRECTNESS = "correctness"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


SEVERITY_RANK: dict[Severity, int] = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
}


# ---------------------------------------------------------------- diff structures


class DiffLine(BaseModel):
    kind: Literal["add", "del", "context"]
    content: str
    old_line: int | None  # line number in the old file (None for added lines)
    new_line: int | None  # line number in the new file (None for deleted lines)


class Hunk(BaseModel):
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    section: str = ""  # text after the second @@, usually the enclosing function
    lines: list[DiffLine]


class FileDiff(BaseModel):
    old_path: str | None
    new_path: str | None
    status: Literal["added", "deleted", "modified", "renamed"]
    is_binary: bool = False
    hunks: list[Hunk] = Field(default_factory=list)

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or "<unknown>"

    def commentable_lines(self) -> set[int]:
        """New-file lines that appear in the diff (added or context).

        GitHub only accepts inline comments on lines that are part of the diff, so this is
        the set a finding's line number must belong to.
        """
        return {
            ln.new_line for h in self.hunks for ln in h.lines if ln.new_line is not None
        }


class UnitItem(BaseModel):
    """One file's slice inside a review unit."""

    file_path: str
    status: str
    hunks: list[Hunk]
    part: int = 1  # a huge file is split into several parts
    parts: int = 1
    context_before: list[DiffLine] = Field(default_factory=list)  # from the source file,
    context_after: list[DiffLine] = Field(default_factory=list)  # not part of the diff


class ReviewUnit(BaseModel):
    """A piece of the diff small enough for one LLM call."""

    id: str
    items: list[UnitItem]
    est_tokens: int

    @property
    def files(self) -> list[str]:
        return [i.file_path for i in self.items]


class SkippedFile(BaseModel):
    path: str
    reason: str


class ReviewPlan(BaseModel):
    files: list[FileDiff]
    units: list[ReviewUnit]
    skipped: list[SkippedFile]


# ---------------------------------------------------------------- LLM outputs


class IntentSummary(BaseModel):
    summary: str = Field(description="2-4 sentences: what the change does and why.")
    change_type: Literal["feature", "bugfix", "refactor", "tests", "docs", "config", "other"]
    risky_areas: list[str] = Field(
        description="Short notes on parts of the change that deserve careful review."
    )


class FindingDraft(BaseModel):
    """One issue as returned by a specialist pass."""

    file: str = Field(description="File path exactly as shown in the diff header.")
    line: int = Field(description="A numbered line from the diff (new-file line number).")
    severity: Severity
    title: str = Field(description="One short sentence naming the problem.")
    explanation: str = Field(description="Why this is a real problem, concretely.")
    suggested_fix: str = Field(description="A concrete fix, code if short.")
    confidence: float = Field(
        ge=0.0, le=1.0, description="0.0-1.0: how sure you are this is a real problem."
    )


class SpecialistResponse(BaseModel):
    findings: list[FindingDraft]


class SingleFinding(FindingDraft):
    """Baseline reviewer: one prompt for all categories, so the model picks the category."""

    category: Category


class SingleResponse(BaseModel):
    findings: list[SingleFinding]


# ---------------------------------------------------------------- results


class Finding(FindingDraft):
    id: str
    category: Category
    unit_id: str
    source: Literal["llm", "rule"] = "llm"  # "rule" = deterministic detector, not the model


DropReason = Literal["invalid_location", "duplicate", "low_confidence", "over_cap"]


class DroppedFinding(BaseModel):
    finding: Finding
    reason: DropReason


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: Usage) -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost_usd += other.cost_usd


class StageReport(BaseModel):
    name: str
    status: Literal["ok", "partial", "failed", "skipped"]
    duration_ms: int
    usage: Usage = Field(default_factory=Usage)


class Failure(BaseModel):
    """A piece of work that did not complete. Shown to the user, never hidden."""

    stage: str
    unit_id: str | None = None
    category: Category | None = None
    files: list[str] = Field(default_factory=list)
    error: str


class Coverage(BaseModel):
    complete: bool
    units_total: int
    passes_total: int  # units x specialist categories
    passes_ok: int
    skipped_files: list[SkippedFile]
    failures: list[Failure]
    intent_from_partial_diff: bool = False
    injection_suspected: bool = False  # the deterministic detector fired on diff or PR text


class ReviewResult(BaseModel):
    run_id: str
    model: str
    served_models: list[str]
    intent: IntentSummary | None
    findings: list[Finding]
    dropped: list[DroppedFinding]
    raw_findings: list[Finding] = Field(default_factory=list)  # before aggregation (ablations)
    coverage: Coverage
    stages: list[StageReport]
    usage: Usage
    cost_inr: float
    duration_ms: int
    llm_attempts: int = 0  # HTTP attempts incl. retries
    llm_reasks: int = 0  # re-asks after invalid output
    pacing_wait_s: float = 0.0  # time spent waiting to stay under rate limits
    settings: dict[str, float | int | str]
