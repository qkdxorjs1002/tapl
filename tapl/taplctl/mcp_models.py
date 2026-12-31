"""Shared MCP input and output schemas and tool annotations."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp_types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import prompt as tapl_prompt


PLAN_ID_PATTERN = r"^(?:PLAN|SPEC)-\d{3,}$"
TASK_ID_PATTERN = r"^TASK-\d{3,}$"

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)

DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False,
)

PlanId = Annotated[
    str,
    Field(description=tapl_prompt.field_help("plan", "id"), pattern=PLAN_ID_PATTERN),
]
TaskId = Annotated[
    str,
    Field(description=tapl_prompt.field_help("task", "id"), pattern=TASK_ID_PATTERN),
]
CustomFields = Annotated[
    dict[str, Any] | None,
    Field(description=tapl_prompt.field_help("task", "custom_fields")),
]
SessionId = Annotated[
    str | None,
    Field(description="Current host hook session_id. Pass the exact TAPL identity on EVERY call, including reads. Claude Code requires its claude-code: namespaced hook identity; omission is supported only in Codex's isolated legacy namespace.", max_length=256),
]
ReaderSessionId = Annotated[
    str | None,
    Field(description="Agent connections use the exact host hook session_id. Viewer connections omit it.", max_length=256),
]
SourceDb = Annotated[
    str | None,
    Field(description="Exact source_db filename returned by history, archive, memory, or run results. Preserve it when following a source pointer; omission selects local history.", min_length=1),
]
ExpectedRunId = Annotated[
    str,
    Field(
        description="Exact ID of the active RUN to finish or archive. Keep this ID on retries.",
        strict=True, min_length=1, pattern=r"\S",
    ),
]
ApprovalSource = Literal["explicit_user", "request_user_input"]
WorkType = Literal["answer", "investigation", "analysis", "planning", "implementation", "mixed"]
WorkflowMode = Literal["fast", "standard", "strict"]


class DispatchSelection(BaseModel):
    """One task's host selection. Preserve optional profile and decision fields."""

    model_config = ConfigDict(extra="allow")

    model: str = Field(
        min_length=1,
        description="Exact saved model ID supported by the live host. Claude Code also accepts explicit inherit.",
    )
    reasoning_effort: str = Field(
        default="",
        description=(
            "Required for Codex. Use one saved, live-supported effort for this model. "
            "Omit only for a Claude Code selection with no effort."
        ),
    )


class ViewerBundle(BaseModel):
    ok: Literal[True]
    protocol: Literal[1]
    asset_root: Annotated[str, Field(description="Absolute directory containing the installed TAPL Viewer assets.")]
    ctl_version: Annotated[str, Field(description="Version of the taplctl installation serving this bundle.")]


class MemoryCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot: int = Field(ge=1, le=2, strict=True)
    cue: list[str] = Field(description="3–5 distinct concepts after alias resolution. Inspect/reuse tapl_list_memory_cues labels; agents may merge equivalent labels with tapl_merge_memory_cues. Add labels only for new concepts.", min_length=3, max_length=5)
    note: str = Field(description="Reusable verified lesson that reduces future source exploration; at most 240 characters, with no sentence-count rule.", min_length=1, max_length=240)
    source_run_id: str = Field(min_length=1)
    source_item_id: int | None = Field(default=None, ge=1, strict=True)
    replaces_memory_id: str | None = None


class MemoryReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["capture", "skip"] = Field(description="Candidates imply capture. Omit this review for an ordinary finish. Explicit skip acknowledges unresolved failures.")
    reason: str | None = Field(default=None, min_length=1, max_length=240, description="Concise reason, required for skip; never include secrets.")


class MemoryUse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: str = Field(min_length=1)
    revision: int = Field(ge=1, strict=True)
    source_checked: bool = Field(strict=True)
    usage: str = Field(min_length=1, max_length=500)
    source_db: SourceDb = None


class _ReferenceUse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_db: str = Field(description="Exact source_db filename from the observed original read.", min_length=1, max_length=256, pattern=r"^[^/\\]+$")
    usage: str = Field(description="Concrete actual use in this RUN; trimmed and nonempty, at most 500 characters.", min_length=1, max_length=500)

    @field_validator("usage", mode="before")
    @classmethod
    def trim_usage(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class MemoryReferenceUse(_ReferenceUse):
    kind: Literal["memory"]
    target_type: Literal["memory"]
    memory_id: str = Field(min_length=1, max_length=256)


class ItemReferenceUse(_ReferenceUse):
    kind: Literal["history"]
    target_type: Literal["item"]
    item_id: int = Field(ge=1, strict=True)


class RunReferenceUse(_ReferenceUse):
    kind: Literal["history"]
    target_type: Literal["run"]
    run_id: str = Field(min_length=1, max_length=256)


ReferenceUse = Annotated[MemoryReferenceUse | ItemReferenceUse | RunReferenceUse, Field(discriminator="target_type")]


class SplitRunRequest(BaseModel):
    """One independently deliverable request extracted from a user prompt."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        description="Unique stable key referenced by later depends_on entries.",
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    summary: str = Field(description="Standalone request summary.", min_length=1, max_length=2000)
    work_type: WorkType = Field(description="Work type for this request only.")
    workflow_mode: WorkflowMode = Field(description="Workflow rigor for this request only.")
    depends_on: list[str] = Field(
        default_factory=list,
        description="Keys of earlier requests that must finish before this run activates.",
    )


RequirementId = Annotated[str, Field(
    pattern=r"^REQ-[A-Za-z0-9_][A-Za-z0-9_.-]{0,59}$",
    description="Plan-scoped criterion ID beginning with REQ-, e.g. REQ-001.",
)]
RequirementText = Annotated[str, Field(max_length=1500, pattern=r"\S")]


class Requirement(BaseModel):
    """One independently checkable behavior. Use a separate id for each acceptance criterion."""

    model_config = ConfigDict(extra="forbid")
    id: RequirementId
    text: RequirementText
    required: bool = True
    verification_only: bool = False
    method: str = Field(default="", max_length=80, description="If set, only matching check methods qualify.")


class RequirementChange(BaseModel):
    """Scoped delta. An omitted requirement is never implicitly cancelled."""

    model_config = ConfigDict(extra="forbid")
    run_id: ExpectedRunId
    id: Annotated[str, Field(min_length=1, max_length=96, pattern=r"\S")]
    kind: Literal["add", "revise", "replace", "cancel", "inquiry", "confirm"]
    summary: RequirementText
    exclude: list[RequirementId] = Field(default_factory=list, max_length=200)


class PlanSource(BaseModel):
    """Explicit continuation of an exact archived plan. No execution approval is inherited."""

    model_config = ConfigDict(extra="forbid")
    source_db: str = Field(min_length=1)
    run_id: ExpectedRunId
    item_id: int = Field(gt=0)


class RequirementCheck(BaseModel):
    """Report only observed evidence, including any substitutes or skipped checks."""

    model_config = ConfigDict(extra="forbid")
    id: RequirementId
    status: Literal["implemented", "partial", "passed", "failed", "not_run"]
    evidence: RequirementText
    method: str = Field(default="", max_length=80)
    environment: str = Field(default="", max_length=240)
