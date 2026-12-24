"""Domain dataclasses and value objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from backend.models.schemas.base import ArtifactType, ExecutionPhase
    from backend.models.schemas.recipes import RecipeSelection
    from backend.models.usage import UsageAmount


class JobState(StrEnum):
    preparing = "preparing"
    queued = "queued"
    running = "running"
    waiting_for_approval = "waiting_for_approval"
    review = "review"
    completed = "completed"
    failed = "failed"
    canceled = "canceled"


# Terminal states have no further transitions
TERMINAL_STATES: frozenset[JobState] = frozenset(
    {
        JobState.completed,
        JobState.failed,
        JobState.canceled,
    }
)

# Failure reasons recorded when a server restart, not the work itself, ended a job.
RESTART_MANUAL_RECOVERY_REASON = (
    "Interrupted by a server restart. This job's execution profile recovers manually: resume it when ready."
)
RESTART_PLAN_APPROVAL_LOST_REASON = "Server restarted while plan was awaiting approval. Please re-run the job."
RESTART_RECOVERY_FAILED_REASON = (
    "Interrupted by a server restart and could not continue automatically. Resume it to pick up where it left off."
)
RESTART_INTERRUPTION_REASONS: frozenset[str] = frozenset(
    {RESTART_MANUAL_RECOVERY_REASON, RESTART_PLAN_APPROVAL_LOST_REASON, RESTART_RECOVERY_FAILED_REASON}
)

# Stored reasons are matched exactly, so wording that misdirects the user is replaced only when presented.
_PRESENTED_FAILURE_REASONS = {
    RESTART_PLAN_APPROVAL_LOST_REASON: (
        "Interrupted by a server restart while its plan awaited approval. Resume it to continue."
    ),
}


def present_failure_reason(reason: str | None) -> str | None:
    """Return the user-facing wording for a stored failure reason."""
    return _PRESENTED_FAILURE_REASONS.get(reason, reason) if reason else reason


# Active states (job is occupying a worktree)
ACTIVE_STATES: frozenset[JobState] = frozenset(
    {
        JobState.preparing,
        JobState.queued,
        JobState.running,
        JobState.waiting_for_approval,
        JobState.review,
    }
)


class Resolution(StrEnum):
    """User-facing disposition of a completed job.

    Distinct from ``Job.merge_status`` which tracks only the *git merge
    operation* outcome.  ``resolution`` captures the *user's decision* about
    what to do with the agent's work after it finishes.
    """

    unresolved = "unresolved"
    merged = "merged"
    pr_created = "pr_created"
    discarded = "discarded"
    conflict = "conflict"


class DecisionResolution(StrEnum):
    """Outcome of an operator's approval decision."""

    approved = "approved"
    rejected = "rejected"


class DecisionKind(StrEnum):
    tool_approval = "tool_approval"
    workflow_gate = "workflow_gate"
    plan_review = "plan_review"
    question = "question"


class DecisionCategory(StrEnum):
    """Who may answer: authorization needs a proven human session."""

    authorization = "authorization"
    judgment = "judgment"
    outside = "outside"


class ResolutionChannel(StrEnum):
    web = "web"
    mobile = "mobile"
    mcp_operator = "mcp-operator"
    policy = "policy"


class PullRequestState(StrEnum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    MERGED = "MERGED"


class PullRequestChecks(StrEnum):
    """One verdict for all of a pull request's checks."""

    success = "success"
    failure = "failure"
    pending = "pending"


class PullRequestReview(StrEnum):
    APPROVED = "APPROVED"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class GitMergeOutcome(StrEnum):
    """Outcome of the automatic git merge operation after an agent session.

    Distinct from :class:`Resolution` which captures the *user's decision*.
    This enum tracks only the mechanical result of the merge-back attempt.
    """

    not_merged = "not_merged"
    merged = "merged"
    conflict = "conflict"
    pr_created = "pr_created"


# Job state machine — authoritative transition table.
#
#   None ──► preparing ──► queued ──► running ──► review ──► completed
#                │            │          │  ▲        │  ▲        │
#                ▼            ▼          ▼  │        ▼  │        ▼
#             failed      canceled   waiting_for_approval     running
#               │                        │                      │
#               ▼                        ▼                      ▼
#            running                  canceled               running
#
# Terminal states (completed, failed, canceled) allow transition back
# to running for job resumption.
#
# Enforced by validate_state_transition(); all external callers go
# through JobService.transition_state().
_VALID_TRANSITIONS: dict[JobState | None, set[JobState]] = {
    None: {JobState.preparing, JobState.running, JobState.queued},
    JobState.preparing: {JobState.queued, JobState.failed, JobState.canceled},
    # A queued Job whose start is refused (integration disabled, shutdown) fails.
    JobState.queued: {JobState.running, JobState.failed, JobState.canceled},
    JobState.running: {
        JobState.waiting_for_approval,
        JobState.review,
        JobState.failed,
        JobState.canceled,
    },
    JobState.waiting_for_approval: {
        JobState.running,
        JobState.failed,
        JobState.canceled,
    },
    # Review: agent exited cleanly, awaiting operator decision
    JobState.review: {
        JobState.running,  # operator reruns / sends follow-up
        JobState.completed,  # operator resolves (merge, PR, discard)
        JobState.canceled,
    },
    # Terminal states can transition back to running for job resumption
    JobState.completed: {JobState.running},
    JobState.failed: {JobState.running},
    JobState.canceled: {JobState.running},
}


class CodePlaneError(Exception):
    """Base exception for all CodePlane domain errors."""


class ServiceInitError(CodePlaneError):
    """Raised when a service is used before required dependencies are configured."""


class JobNotFoundError(CodePlaneError):
    """Raised when a job ID does not exist."""


class StateConflictError(CodePlaneError):
    """Raised when a job action conflicts with its current state."""


class StartDeclinedError(StateConflictError):
    """Raised when a job leaves its startable state (for example a cancel) before its start is claimed."""


class JobIdConflictError(StateConflictError):
    """Raised when a concurrent create already inserted a job with the same ID."""


class ChildDepthExceededError(StateConflictError):
    """Raised when an automated spawn would exceed ``runtime.max_child_depth``."""


class ReviewCommentNotFoundError(CodePlaneError):
    """Raised when a review comment does not exist on the given job."""


class RepoNotAllowedError(CodePlaneError):
    """Raised when a repo path is not in the allowlist."""


class DecisionNotFoundError(CodePlaneError):
    """Raised when an approval request is not found."""


class DecisionAlreadyResolvedError(CodePlaneError):
    """Raised when attempting to resolve an already-resolved approval."""


class DecisionNotResolvedError(CodePlaneError):
    """Raised when acknowledging a decision that has no answer yet."""


class SDKModelMismatchError(CodePlaneError):
    """Raised when a model is incompatible with the selected SDK."""


class ProjectNotFoundError(CodePlaneError):
    """Raised when a Project ID does not exist."""


class RepoAlreadyAssignedError(CodePlaneError):
    """Raised when a repo path already belongs to a different Project (NFR5)."""


class TaskLinkNotFoundError(CodePlaneError):
    """Raised when a TaskLink ID does not exist (Story 5.3)."""


class CatalogNotFoundError(CodePlaneError):
    """Raised when a catalog source or item does not exist."""


class CatalogValidationError(CodePlaneError):
    """Raised when a catalog request is malformed or names unusable content."""


class CatalogVendorError(CodePlaneError):
    """Raised when a vendor plugin CLI or git fetch fails."""


class TaskLinkState(StrEnum):
    """Lifecycle state for a persisted TaskLink."""

    waiting = "waiting"
    ready = "ready"
    starting = "starting"
    running = "running"
    completed = "completed"
    failed = "failed"


class AgentSDK(StrEnum):
    """Supported agent SDK backends."""

    copilot = "copilot"
    claude = "claude"


class JobMode(StrEnum):
    """Execution mode for a job.

    standard          — Normal execution: agent receives task and runs freely.
    plan              — Plan-first: a planning session produces a structured plan,
                        the operator reviews it, then a fresh implementation session
                        executes the approved plan.
    plan_implementing — The planning phase is done and the implementation session
                        is running.  Persisted so crash recovery knows which phase
                        the job is in.
    """

    standard = "standard"
    plan = "plan"
    plan_implementing = "plan_implementing"


class JobSource(StrEnum):
    """How the job was created."""

    managed = "managed"
    copilot_cli = "copilot_cli"
    claude_cli = "claude_cli"
    integration = "integration"


class InvalidStateTransitionError(CodePlaneError):
    """Raised when a job state transition is not allowed."""

    def __init__(self, from_state: JobState | None, to_state: JobState) -> None:
        self.from_state = from_state
        self.to_state = to_state
        super().__init__(f"Invalid state transition: {from_state!r} -> {to_state!r}")


def validate_state_transition(from_state: JobState | None, to_state: JobState) -> None:
    """Validate a job state transition. Raises InvalidStateTransitionError if invalid."""
    valid_targets = _VALID_TRANSITIONS.get(from_state, set())
    if to_state not in valid_targets:
        raise InvalidStateTransitionError(from_state, to_state)


class Preset(StrEnum):
    """Application-owned posture for the standalone action policy.

    Hard gates and incomplete evidence remain explicit human decisions.
    Currency thresholds use verified USD only.
    """

    autonomous = "autonomous"
    supervised = "supervised"
    locked = "locked"


# Valid values for SessionConfig.session_kind — used for telemetry grouping.
SessionKind = Literal["job", "planning", "preflight", "memory_extraction", "memory_compaction", "narrator", "sidecar"]


# -- Sidecar session configuration -------------------------------------------

# When in the job lifecycle a sidecar runs.
SidecarPhase = Literal["preflight", "midflight", "postflight"]

# How long a sidecar session lives.
#   ephemeral  — single completion call, then discarded
#   windowed   — lives for a bounded window (max_turns or timeout_s), then expires
#   persistent — lives for the entire job
SidecarLifetime = Literal["ephemeral", "windowed", "persistent"]


@dataclass
class SidecarConfig:
    """Declares a named sidecar session attached to a job."""

    name: str
    phase: SidecarPhase
    lifetime: SidecarLifetime
    system_prompt: str
    # Only meaningful for windowed lifetime — session expires after this many
    # LLM calls (None = no turn limit).
    max_turns: int | None = None
    # Only meaningful for windowed lifetime — session expires after this many
    # seconds of wall-clock time (None = no time limit).
    timeout_s: float | None = None
    # Telemetry dimension — defaults to "sidecar" but preflight/postflight
    # sidecars may use their own session_kind for separate cost tracking.
    session_kind: SessionKind = "sidecar"


# Well-known sidecar names used by built-in consumers.
SIDECAR_ARBITER = "arbiter"  # stall detection
SIDECAR_PLANNER = "planner"  # plan inference + turn classification
SIDECAR_ENRICHER = "enricher"  # trail enrichment + activity titles


@dataclass
class StoryVersion:
    """One append-only generated code-review story for a job (``job_story_versions``)."""

    id: str
    job_id: str
    version: int
    story: dict[str, Any]
    model: str | None
    created_at: datetime


@dataclass
class ReviewComment:
    """An inline review comment on a job's diff (``review_comments``)."""

    id: str
    job_id: str
    file_path: str
    hunk_key: str | None
    side: str
    line: int | None
    end_line: int | None
    body: str
    author: str
    parent_comment_id: str | None
    resolved: bool
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass
class SidecarTemplate:
    """A saved sidecar definition in the user's library."""

    id: str
    name: str
    description: str
    definition_json: str  # serialized SidecarDefinition JSON
    created_at: datetime
    last_used_at: datetime | None = None
    enabled: bool = True


# -- Telemetry TypedDicts -----------------------------------------------------
# Typed structures for data flowing through the telemetry persistence layer.


class TelemetrySpanRow(TypedDict, total=False):
    """Shape of a row returned by TelemetrySpansRepository.list_for_job()."""

    id: int
    job_id: str
    session_kind: str
    span_type: str  # "tool" | "llm"
    name: str
    started_at: float
    duration_ms: float
    attrs: dict[str, Any]
    tool_category: str | None
    tool_target: str | None
    turn_number: int | None
    execution_phase: ExecutionPhase | None
    is_retry: bool | None
    retries_span_id: int | None
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    cost_usd: float | None
    tool_args_json: str | None
    result_size_bytes: int | None
    error_kind: str | None
    turn_id: str | None
    preceding_context: str | None
    motivation_summary: str | None
    edit_motivations: str | None
    created_at: str | None


class FileChurnRow(TypedDict):
    """Shape of a row returned by TelemetrySpansRepository.file_write_churn()."""

    tool_target: str
    write_count: int
    retry_count: int


class FileAccessStatsRow(TypedDict, total=False):
    """Shape returned by FileAccessRepository.reread_stats()."""

    total_accesses: int
    unique_files: int
    total_reads: int
    total_writes: int
    reread_count: int


class CostAttributionRow(TypedDict, total=False):
    """Shape of a row returned by CostAttributionRepository.for_job()."""

    dimension: str
    bucket: str
    cost_usd: float | None
    input_tokens: int
    output_tokens: int
    call_count: int
    cache_read_tokens: int
    cache_write_tokens: int
    model: str | None


class TelemetrySummaryRow(TypedDict, total=False):
    """Shape of a row returned by TelemetrySummaryRepository.get()."""

    job_id: str
    session_kind: str
    sdk: str
    model: str
    repo: str
    branch: str
    status: str
    created_at: str
    completed_at: str | None
    duration_ms: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    total_cost_usd: float | None
    premium_requests: float
    llm_call_count: int
    total_llm_duration_ms: int
    tool_call_count: int
    tool_failure_count: int
    total_tool_duration_ms: int
    compactions: int
    tokens_compacted: int
    approval_count: int
    approval_wait_ms: int
    agent_messages: int
    operator_messages: int
    context_window_size: int
    current_context_tokens: int
    quota_json: str | None
    updated_at: str
    # Added by 0009_cost_attribution
    total_turns: int
    retry_count: int
    retry_cost_usd: float | None
    file_read_count: int
    file_write_count: int
    unique_files_read: int
    file_reread_count: int
    peak_turn_cost_usd: float | None
    avg_turn_cost_usd: float | None
    cost_first_half_usd: float | None
    cost_second_half_usd: float | None
    diff_lines_added: int
    diff_lines_removed: int
    # Added by 0012_error_kind
    agent_error_count: int
    # Added by 0017_add_subagent_cost
    subagent_cost_usd: float | None
    # Latency attribution fields
    parallelism_ratio: float
    idle_ms: int
    # Joined from jobs by TelemetryAnalyticsRepository.query()
    parent_job_id: str | None


# -- Analytics aggregation TypedDicts -----------------------------------------


class AggregateStats(TypedDict, total=False):
    """Shape returned by TelemetrySummaryRepository.aggregate()."""

    total_jobs: int
    review: int
    completed: int
    succeeded: int
    failed: int
    cancelled: int
    running: int
    total_cost_usd: float | None
    total_tokens: int
    avg_duration_ms: float
    total_premium_requests: float
    total_tool_calls: int
    total_tool_failures: int
    total_tool_unknown: int
    total_agent_errors: int
    total_cache_read: int
    total_input_tokens: int
    total_subagent_cost_usd: float | None
    total_retry_cost_usd: float | None
    total_retry_count: int


class CostByDayRow(TypedDict):
    """Shape returned by TelemetrySummaryRepository.cost_by_day()."""

    date: str
    cost: float | None
    jobs: int


class CostByRepoRow(TypedDict):
    """Shape returned by TelemetrySummaryRepository.cost_by_repo()."""

    repo: str
    job_count: int
    succeeded: int
    failed: int
    total_cost_usd: float | None
    total_tokens: int
    tool_calls: int
    avg_duration_ms: float
    premium_requests: float


class CostByModelRow(TypedDict, total=False):
    """Shape returned by TelemetrySummaryRepository.cost_by_model()."""

    model: str
    sdk: str
    job_count: int
    total_cost_usd: float | None
    total_tokens: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    avg_duration_ms: float
    premium_requests: float
    total_turns: int
    total_tool_calls: int
    total_diff_lines: int
    cost_per_job: float | None
    cost_per_minute: float | None
    cost_per_turn: float | None
    cost_per_tool_call: float | None
    cost_per_diff_line: float | None
    cost_per_mtok: float | None
    cache_hit_rate: float


class ToolStatsRow(TypedDict, total=False):
    """Shape returned by TelemetrySpansRepository.tool_stats()."""

    name: str
    count: int
    avg_duration_ms: float
    total_duration_ms: float
    failure_count: int
    unknown_count: int
    p50_duration_ms: float
    p95_duration_ms: float
    p99_duration_ms: float


class ShellCommandRow(TypedDict):
    """Shape returned by TelemetrySpansRepository.shell_command_breakdown()."""

    command: str
    call_count: int
    total_cost_usd: float | None
    avg_duration_ms: float
    job_count: int


class RetryCostSummary(TypedDict):
    """Shape returned by TelemetrySpansRepository.retry_cost_summary()."""

    retry_cost_usd: float | None
    retry_count: int
    total_spans: int
    total_cost_usd: float | None


class CostDimensionRow(TypedDict):
    """Shape returned by CostAttributionRepository.by_dimension()."""

    bucket: str
    cost_usd: float | None
    input_tokens: int
    output_tokens: int
    call_count: int
    cache_read_tokens: int
    cache_write_tokens: int
    job_count: int


class FleetCostRow(TypedDict):
    """Shape returned by CostAttributionRepository.fleet_summary()."""

    dimension: str
    bucket: str
    cost_usd: float | None
    input_tokens: int
    output_tokens: int
    call_count: int
    cache_read_tokens: int
    cache_write_tokens: int
    job_count: int
    avg_cost_per_job: float | None


class LatencyAttributionRow(TypedDict, total=False):
    """Shape of a row returned by LatencyAttributionRepository.for_job()."""

    dimension: str
    bucket: str
    wall_clock_ms: int
    sum_duration_ms: int
    span_count: int
    p50_ms: int
    p95_ms: int
    max_ms: int
    pct_of_total: float


class FleetLatencyRow(TypedDict):
    """Shape returned by LatencyAttributionRepository.fleet_summary()."""

    dimension: str
    bucket: str
    avg_wall_clock_ms: float
    avg_sum_duration_ms: float
    total_span_count: int
    job_count: int
    avg_pct_of_total: float


class FileAccessRow(TypedDict):
    """Shape returned by FileAccessRepository.most_accessed_files()."""

    file_path: str
    access_count: int
    read_count: int
    write_count: int
    job_count: int


class ModelComparisonRow(TypedDict, total=False):
    """Shape returned by TelemetrySummaryRepository.model_comparison()."""

    model: str
    sdk: str
    job_count: int
    avg_cost: float | None
    avg_duration_ms: float
    total_cost_usd: float | None
    premium_requests: float
    merged: int
    pr_created: int
    discarded: int
    failed: int
    avg_verify_turns: float | None
    verify_job_count: int
    avg_diff_lines: float
    cache_hit_rate: float
    cost_per_job: float | None
    cost_per_minute: float | None
    cost_per_turn: float | None
    cost_per_tool_call: float | None
    cost_per_diff_line: float | None
    # All-role usage totals from this row's owning jobs, present only when requested.
    cost_usage: list[UsageAmount]


@dataclass
class SessionConfig:
    workspace_path: str
    prompt: str
    job_id: str = ""
    sdk: str = "copilot"
    copilot_credential_id: str | None = None
    model: str | None = None
    mcp_servers: dict[str, MCPServerConfig] = field(default_factory=dict)
    protected_paths: list[str] = field(default_factory=list)
    blocking_permission_handler: Callable[[str, str], Awaitable[str]] | None = None
    # Set when resuming a job to reconnect to an existing Copilot SDK session
    resume_sdk_session_id: str | None = None
    # Curated context injected via system_message (hidden from transcript)
    memory_context: str | None = None
    # When set, REPLACES the default CODEPLANE_SYSTEM_PROMPT entirely.
    # Used by sidecars and preflight to define their own identity instead of
    # inheriting the main agent's "proceed with task execution" framing.
    system_prompt_override: str | None = None
    # Role instructions appended to the system message (hidden from the transcript),
    # for example the orchestrator's identity and how it uses CodePlane's tools.
    system_instructions: str | None = None
    # Maximum agent turns before the session is forcibly ended (None = SDK default)
    max_turns: int | None = None
    # Built-in tools to block (e.g. ["Bash", "Write", "Edit"] for read-only sessions)
    disallowed_tools: list[str] = field(default_factory=list)
    # Telemetry dimension — classifies this session for cost tracking.
    # "job" for main agent sessions, or "preflight", "narrator", "sidecar" for sidecar sessions.
    session_kind: SessionKind = "job"
    peer_directory_handler: Callable[[int, str | None, str], Awaitable[dict[str, Any]]] | None = None
    peer_message_handler: (
        Callable[[str, str, str, str | None, str | None, str | None], Awaitable[dict[str, Any]]] | None
    ) = None
    # Raises a non-blocking question for the operator; receives the tool's validated fields.
    decision_request_handler: Callable[..., Awaitable[dict[str, Any]]] | None = None
    execution_capabilities: frozenset[str] | None = None
    # Agent definition the pinned execution profile names (for example "factory").
    agent: str | None = None
    # Approved catalog content the pinned profile delivers, as plugin directories.
    catalog_plugin_dirs: list[str] = field(default_factory=list)
    recipe_run_id: str | None = None
    recipe_revision: int | None = None
    step_instance_id: str | None = None
    attempt_id: str | None = None
    execution_epoch: str | None = None
    execution_token: str | None = None
    defer_start: bool = False
    # Pause tools before the first prompt is sent, so a hold placed before the session existed is honored.
    start_tools_paused: bool = False


@dataclass(frozen=True)
class CurrentExecutionContext:
    job_id: str
    execution_token: str | None


@dataclass(frozen=True)
class CurrentExecutionDispatchResult:
    job_id: str
    execution_token: str | None
    status: str
    reason: str | None = None
    message_event_id: str | None = None


@dataclass
class JobSpec:
    """Parameters for creating a new job — bundles the inputs to JobService.create_job."""

    repo: str
    prompt: str
    project_id: str | None = None
    base_ref: str | None = None
    branch: str | None = None
    title: str | None = None
    description: str | None = None
    worktree_name: str | None = None
    preset: Preset = Preset.supervised
    model: str | None = None
    sdk: str | None = None
    copilot_credential_id: str | None = None
    verify: bool | None = None
    self_review: bool | None = None
    max_turns: int | None = None
    verify_prompt: str | None = None
    self_review_prompt: str | None = None
    enable_stall_detection: bool | None = None
    enable_plan_tracking: bool | None = None
    parent_job_id: str | None = None
    parent_job_context: str | None = None
    mode: JobMode = JobMode.standard
    workflow: RecipeSelection | None = None
    # Pinned from the launch profile. A workflow run leaves these unset.
    role: str = "worker"
    agent: str | None = None
    profile_id: str | None = None
    profile_revision_id: str | None = None


# Owner of the app-level orchestrator. Every Job needs a Project (AD-5), so the global
# orchestrator belongs to this reserved Project, which project listings never return.
GLOBAL_PROJECT_ID = "codeplane-global"
GLOBAL_PROJECT_NAME = "CodePlane"


@dataclass
class Project:
    """Domain representation of a Project (AD-5) — the sole entity that owns
    repo-path membership. A single-repo Project is not a special case: it is
    a Project with one entry in ``repo_paths``.
    """

    id: str
    name: str
    repo_paths: list[str]
    created_at: datetime
    updated_at: datetime


@dataclass
class ProjectSummary:
    """Batch Overview summary for one Project (Story 2.2 / CAP-2).

    Sourced from a single batch query across all Projects' jobs — never N
    sequential per-Project fetches. Zero-job Projects still produce a summary
    with all-zero counts and ``last_activity_at=None``.
    """

    id: str
    name: str
    repo_paths: list[str]
    active_job_count: int = 0
    awaiting_input_count: int = 0
    failed_count: int = 0
    last_activity_at: datetime | None = None


@dataclass
class ProjectMembershipImpact:
    """Consequences of removing repositories from a Project."""

    active_job_count: int = 0
    historical_job_count: int = 0
    task_link_count: int = 0
    tracker_link_count: int = 0


@dataclass
class TaskLink:
    """Domain representation of a TaskLink (Story 4.2, AD-9).

    A thin, Project-scoped correlation row — never a parallel execution
    model competing with ``Job``. Exactly one of ``story_node_id`` /
    ``tracker_ticket_ref`` is guaranteed non-null at creation. ``depends_on``
    holds the IDs of predecessor TaskLinks in the same project, read from the
    ``task_link_dependencies`` table in declared order.
    """

    id: str
    project_id: str
    repo_path: str
    story_node_id: str | None
    depends_on: list[str]
    job_id: str | None
    tracker_ticket_ref: str | None
    prompt_override: str | None
    epic_id: str | None
    created_at: datetime
    updated_at: datetime
    state: TaskLinkState = TaskLinkState.waiting
    tracker_link_id: str | None = None
    chain_root_id: str = ""
    output_routes: list[str] = field(default_factory=list)


@dataclass
class MCPServerConfig:
    """A local (stdio) server launched by command, or a remote server reached over HTTP."""

    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    type: Literal["stdio", "http"] = "stdio"
    url: str | None = None
    headers: dict[str, str] | None = None


@dataclass
class Job:
    """Domain representation of a coding job.

    ``merge_status`` vs ``resolution`` — these track two distinct lifecycle phases:

    * **merge_status** — The outcome of the *git merge operation* performed
      automatically when the agent session completes.  Values are purely
      mechanical: ``not_merged`` | ``merged`` | ``conflict``.  Set once by
      ``MergeService`` and never changed by user action.

    * **resolution** — The *user-facing disposition* of the completed job,
      reflecting what the user (or auto-completion policy) decided to do with
      the agent's work.  Governed by the ``Resolution`` enum:
      ``unresolved`` | ``merged`` | ``pr_created`` | ``discarded`` | ``conflict``.
      Updated when the user explicitly resolves a job via the UI or API.
    """

    id: str
    repo: str | None
    project_id: str
    """The Project that owns this repo (AD-5) — never null; a Job cannot
    exist without an owning Project."""
    prompt: str
    state: JobState
    base_ref: str | None
    branch: str | None
    worktree_path: str | None
    session_id: str | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
    pr_url: str | None = None
    merge_status: GitMergeOutcome | None = None
    """Git merge operation outcome: ``not_merged`` | ``merged`` | ``conflict``."""
    resolution: Resolution | None = None
    """User-facing job disposition (see :class:`Resolution`)."""
    archived_at: datetime | None = None
    title: str | None = None
    description: str | None = None
    worktree_name: str | None = None
    preset: Preset = Preset.supervised
    session_count: int = 1
    sdk_session_id: str | None = None
    copilot_credential_id: str | None = None
    copilot_credential_label: str | None = None
    model: str | None = None
    sdk: str = "copilot"
    failure_reason: str | None = None
    verify: bool | None = None
    self_review: bool | None = None
    max_turns: int | None = None
    verify_prompt: str | None = None
    self_review_prompt: str | None = None
    enable_stall_detection: bool | None = None
    enable_plan_tracking: bool | None = None
    version: int = 1
    parent_job_id: str | None = None
    source: str = "managed"
    external_session_id: str | None = None
    integration_binding_id: str | None = None
    observation_only: bool = False
    tail_offset: int = 0
    mode: JobMode = JobMode.standard
    artifact_collection_status: str = "pending"
    artifact_collection_error: str | None = None
    artifact_collection_session_count: int = 0
    artifact_collection_updated_at: datetime | None = None
    role: str = "worker"
    agent: str | None = None
    profile_id: str | None = None
    profile_revision_id: str | None = None
    pr_state: PullRequestState | None = None
    pr_checks: PullRequestChecks | None = None
    pr_review_decision: PullRequestReview | None = None
    pr_checked_at: datetime | None = None
    operator_paused_at: datetime | None = None

    @property
    def execution_repo(self) -> str:
        if self.observation_only or not self.repo:
            raise StateConflictError("Observation history has no executable repository")
        return self.repo

    @property
    def execution_base_ref(self) -> str:
        if self.observation_only or not self.base_ref:
            raise StateConflictError("Observation history has no executable base reference")
        return self.base_ref

    @property
    def execution_workspace(self) -> str:
        repo = self.execution_repo
        return self.worktree_path or repo


@dataclass
class Decision:
    """Domain representation of an approval request."""

    id: str
    job_id: str
    description: str
    proposed_action: str | None
    requested_at: datetime
    resolved_at: datetime | None = None
    resolution: DecisionResolution | None = None
    # When True this approval was triggered by a hard-blocked operation (e.g.
    # git reset --hard) and MUST NOT be auto-resolved by a blanket trust grant.
    # The operator must explicitly click Approve for each occurrence.
    requires_explicit_approval: bool = False
    # Operator notes attached when resolving (e.g. rejection feedback for plan mode)
    notes: str | None = None
    kind: DecisionKind = field(default_factory=lambda: DecisionKind.tool_approval)
    project_id: str = ""
    category: DecisionCategory = field(default_factory=lambda: DecisionCategory.authorization)
    question: str | None = None
    why: str | None = None
    recommendation: str | None = None
    alternatives: list[str] = field(default_factory=list)
    binding: dict[str, Any] | None = None
    # Evidence the requester attaches: [{"label": ..., "url": ...}].
    links: list[dict[str, str]] = field(default_factory=list)
    spec_note: str | None = None
    # Plain-language summary the utility model writes after the request; None until written.
    summary: str | None = None
    stop_reason: str | None = None
    requested_by: str = "runtime"
    resolved_by: str | None = None
    resolution_channel: str | None = None
    applied_at: datetime | None = None


@dataclass
class Artifact:
    """Domain representation of an artifact record."""

    id: str
    job_id: str
    name: str
    type: ArtifactType
    mime_type: str
    size_bytes: int
    disk_path: str
    phase: ExecutionPhase
    created_at: datetime
    source: str | None = None
