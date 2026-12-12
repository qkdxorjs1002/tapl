"""Host-independent record schema shared by storage, CLI and workflow guidance."""

from __future__ import annotations

from dataclasses import dataclass


PLAN_KEY_LABELS = (
    "Objective",
    "Requirements trace",
    "Selected approach",
    "Affected files/interfaces",
    "Execution order",
    "Risks",
    "Validation",
    "Approval needs",
)
TASK_STATUSES = ("Pending", "In Progress", "Completed", "Blocked", "Skipped")
EXECUTABLE_TASK_STATUSES = ("Pending", "In Progress", "Blocked")


@dataclass(frozen=True)
class FieldSpec:
    name: str
    flag: str
    help: str
    required: str = ""
    label: str = ""


RUN_FIELDS = (
    FieldSpec("summary", "--summary", "Short description of the current request.", label="Summary"),
    FieldSpec("result", "--result", "Short description of the completed result.", label="Result"),
    FieldSpec(
        "work_type",
        "--work-type",
        "Request kind: answer, investigation, analysis, planning, implementation, or mixed.",
        "required when summarizing",
        "Work type",
    ),
    FieldSpec(
        "workflow_mode",
        "--workflow-mode",
        "Execution rigor selected from fast, standard, or strict.",
        "required when summarizing",
        "Workflow mode",
    ),
)
PLAN_FIELDS = (
    FieldSpec("id", "--id", "Numeric plan/spec id, e.g. PLAN-001 or SPEC-001.", "defaults to PLAN-001", "Plan id"),
    FieldSpec("title", "--title", "Short human-readable plan title.", "recommended when creating", "Title"),
    FieldSpec("summary", "--summary", "Compact requirements trace and approach summary.", "recommended", "Summary"),
    FieldSpec("objective", "--objective", "Plan objective.", "required for detailed plans", "Objective"),
    FieldSpec(
        "requirements_trace",
        "--requirements-trace",
        "REQ-* trace or requirement mapping.",
        "required for detailed plans",
        "Requirements trace",
    ),
    FieldSpec(
        "selected_approach",
        "--selected-approach",
        "Selected implementation approach.",
        "required for detailed plans",
        "Selected approach",
    ),
    FieldSpec(
        "affected_files",
        "--affected-files",
        "Affected files, modules, or interfaces.",
        "required for detailed plans",
        "Affected files/interfaces",
    ),
    FieldSpec(
        "execution_order",
        "--execution-order",
        "Ordered execution steps.",
        "required for detailed plans",
        "Execution order",
    ),
    FieldSpec("risks", "--risks", "Risks, compatibility notes, or tradeoffs.", "required for detailed plans", "Risks"),
    FieldSpec("validation", "--validation", "Validation strategy or commands.", "required for detailed plans", "Validation"),
    FieldSpec("approval_needs", "--approval-needs", "Approval requirements before execution.", label="Approval needs"),
    FieldSpec("notes", "--notes", "Additional notes rendered after standard plan fields.", label="Notes"),
    FieldSpec(
        "custom_fields",
        "--custom-fields",
        "JSON object of history-relevant metadata; values may be any JSON type and top-level null values delete keys.",
        label="Custom fields",
    ),
    FieldSpec("status", "--status", "Plan lifecycle label, e.g. Draft or Finalized.", label="Status"),
)
TASK_FIELDS = (
    FieldSpec("id", "--id", "Numeric task id, e.g. TASK-001.", "CLI required", "Task id"),
    FieldSpec("title", "--title", "Short human-readable task title.", "required when creating", "Title"),
    FieldSpec("status", "--status", "Task lifecycle status.", "required when creating", "Status"),
    FieldSpec(
        "spec_id",
        "--spec-id",
        "Numeric source plan/spec id, e.g. PLAN-001 or SPEC-001.",
        "required for executable tasks",
        "Source plan/spec",
    ),
    FieldSpec("goal", "--goal", "Outcome this task must achieve.", "required for executable tasks", "Goal"),
    FieldSpec("action", "--action", "Concrete work to perform.", "required for executable tasks", "Action"),
    FieldSpec(
        "verification",
        "--verification",
        "Command, check, or review proving completion.",
        "required for executable and completed tasks",
        "Verification",
    ),
    FieldSpec("result", "--result", "Completion note for Completed tasks.", "required for completed tasks", "Result"),
    FieldSpec("blocker", "--blocker", "Reason a Blocked task cannot proceed.", "required for blocked tasks", "Blocker"),
    FieldSpec(
        "next_action",
        "--next-action",
        "Specific action that would unblock a Blocked task.",
        "required for blocked tasks",
        "Next action",
    ),
    FieldSpec(
        "custom_fields",
        "--custom-fields",
        "JSON object of history-relevant metadata; values may be any JSON type and top-level null values delete keys.",
        label="Custom fields",
    ),
)
FINDING_FIELDS = (
    FieldSpec("title", "--title", "Short finding title.", "CLI required", "Title"),
    FieldSpec("source", "--source", "Where the finding came from.", label="Source"),
    FieldSpec("finding", "--finding", "Finding details.", "required for decision-relevant facts", "Finding"),
    FieldSpec(
        "impact",
        "--impact",
        "Why the finding matters.",
        "required when it affects requirements, plan, tasks, or verification",
        "Impact",
    ),
    FieldSpec("related_ids", "--related-ids", "Related plan, task, or item ids.", label="Related ids"),
)
APPROVAL_FIELDS = (
    FieldSpec("kind", "--kind", "Approval kind.", label="Kind"),
    FieldSpec("decision", "--decision", "Approval decision.", "CLI required", "Decision"),
    FieldSpec("prompt", "--prompt", "Approved or rejected execution scope.", "required for meaningful approvals", "Prompt"),
    FieldSpec(
        "source",
        "--source",
        "Approval origin: explicit_user (an instruction clear in context) or request_user_input (an affirmative host-tool answer).",
        "defaults to explicit_user for new approvals",
        "Source",
    ),
)
FIELD_SPECS = {
    "run": RUN_FIELDS,
    "plan": PLAN_FIELDS,
    "task": TASK_FIELDS,
    "finding": FINDING_FIELDS,
    "approval": APPROVAL_FIELDS,
}
PLAN_BODY_FIELDS = (
    "summary",
    "objective",
    "requirements_trace",
    "selected_approach",
    "affected_files",
    "execution_order",
    "risks",
    "validation",
    "approval_needs",
    "notes",
)
TASK_BODY_FIELDS = ("goal", "action", "verification", "result", "blocker", "next_action")
AGENT_STATUS_FIELDS = {
    "plan": ("id", "stable_id", "title", "status", "summary", "custom_fields"),
    "task": (
        "id",
        "stable_id",
        "title",
        "status",
        "spec_id",
        "goal",
        "action",
        "verification",
        "result",
        "blocker",
        "next_action",
        "custom_fields",
    ),
    "finding": ("id", "stable_id", "title", "source"),
}
AGENT_ITEM_FIELDS = {
    "plan": ("plan_id", *PLAN_BODY_FIELDS, "custom_fields"),
    "task": ("spec_id", "goal", "action", "verification", "result", "blocker", "next_action", "custom_fields"),
    "finding": ("body", "impact", "related_ids"),
}

NATURAL_LANGUAGE_FIELDS = {
    "run": ("summary", "result"),
    "plan": ("title", *PLAN_BODY_FIELDS),
    "task": ("title", *TASK_BODY_FIELDS),
    "finding": ("title", "source", "finding", "impact"),
    "approval": ("prompt",),
}
RECORD_TEXT_HELP = "Human-readable text; preserve natural word spacing and literal identifiers."


def field_specs(record: str) -> tuple[FieldSpec, ...]:
    return FIELD_SPECS[record]


def field_spec(record: str, name: str) -> FieldSpec:
    for spec in field_specs(record):
        if spec.name == name:
            return spec
    raise KeyError(f"unknown {record} field: {name}")


def field_help(record: str, name: str) -> str:
    spec = field_spec(record, name)
    if name in NATURAL_LANGUAGE_FIELDS.get(record, ()):
        return f"{spec.help} {RECORD_TEXT_HELP}"
    return spec.help


def field_flag(record: str, name: str) -> str:
    return field_spec(record, name).flag


def field_label(record: str, name: str) -> str:
    spec = field_spec(record, name)
    return spec.label or spec.name.replace("_", " ").title()


def field_required_note(
    record: str,
    spec: FieldSpec,
) -> str:
    return spec.required


def field_contract_lines(record: str) -> list[str]:
    lines: list[str] = []
    for spec in field_specs(record):
        note = field_required_note(record, spec)
        required = f" ({note})" if note else ""
        lines.append(f"{spec.flag}{required}: {field_help(record, spec.name)}")
    return lines


def field_contract_section(
    record: str,
    *,
    indent: str = "  ",
) -> str:
    return "\n".join(f"{indent}{line}" for line in field_contract_lines(record))


def markdown_body_fields(record: str) -> tuple[tuple[str, str], ...]:
    names = PLAN_BODY_FIELDS if record == "plan" else TASK_BODY_FIELDS
    return tuple((field_label(record, name), name) for name in names)


def agent_status_fields(record: str) -> tuple[str, ...]:
    return AGENT_STATUS_FIELDS[record]


def agent_item_fields(record: str) -> tuple[str, ...]:
    return AGENT_ITEM_FIELDS[record]


def task_required_field_names(status: str) -> tuple[str, ...]:
    if status in EXECUTABLE_TASK_STATUSES:
        fields = ["spec_id", "goal", "action", "verification"]
        if status == "Blocked":
            fields.extend(("blocker", "next_action"))
        return tuple(fields)
    if status == "Completed":
        return ("verification", "result")
    return ()


def task_required_field_flags(status: str) -> tuple[str, ...]:
    return tuple(field_flag("task", field) for field in task_required_field_names(status))
