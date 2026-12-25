"""SQLAlchemy ORM models."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - SQLAlchemy needs this at runtime for annotation eval

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.engine import Connection  # noqa: TC002 - event listener signature
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# All DateTime columns use timezone=True so timestamps are stored
# and retrieved as timezone-aware UTC values, never naive.
TZDateTime = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class ShareTokenRow(Base):
    __tablename__ = "share_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False, index=True)


class RecipeDefinitionRow(Base):
    __tablename__ = "recipe_definitions"

    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    latest_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (CheckConstraint("version >= 1 AND latest_revision >= 0", name="ck_recipe_definition_version"),)


class RecipeRevisionRow(Base):
    __tablename__ = "recipe_revisions"

    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    definition_id: Mapped[str] = mapped_column(String, ForeignKey("recipe_definitions.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    blocks_json: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("definition_id", "revision", name="uq_recipe_revision_number"),
        CheckConstraint("revision >= 1", name="ck_recipe_revision_number"),
    )


class ExecutionProfileRow(Base):
    """A named launch policy: which agent runs, in what workspace, with what outcome.

    Profiles never describe step order. Revisions are immutable and jobs pin
    the revision they launched with through ``jobs.profile_revision_id``.
    """

    __tablename__ = "execution_profiles"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    latest_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        Index("ux_execution_profiles_default", "is_default", unique=True, sqlite_where=text("is_default = 1")),
    )


class ExecutionProfileRevisionRow(Base):
    __tablename__ = "execution_profile_revisions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    profile_id: Mapped[str] = mapped_column(
        String, ForeignKey("execution_profiles.id", ondelete="CASCADE"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    spec_json: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (UniqueConstraint("profile_id", "revision", name="uq_execution_profile_revision"),)


class RecipeRunRow(Base):
    __tablename__ = "recipe_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False)
    run_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    start_request_key: Mapped[str] = mapped_column(String, nullable=False)
    continuation_of_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("recipe_runs.id", name="fk_recipe_run_continuation")
    )
    instruction: Mapped[str | None] = mapped_column(Text)
    code_ref_json: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    revision_id: Mapped[str] = mapped_column(String, ForeignKey("recipe_revisions.id"), nullable=False)
    snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    inputs_json: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(TZDateTime)

    __table_args__ = (
        UniqueConstraint("job_id", "run_number", name="uq_recipe_job_run_number"),
        UniqueConstraint("start_request_key", name="uq_recipe_runs_start_request_key"),
        CheckConstraint("run_number >= 1", name="ck_recipe_run_number"),
        Index(
            "uq_recipe_job_unresolved_run",
            "job_id",
            unique=True,
            sqlite_where=text("resolved_at IS NULL"),
        ),
        CheckConstraint(
            "state IN ('blocked','ready','running','needs_decision','succeeded',"
            "'failed','skipped','canceled','interrupted')",
            name="ck_recipe_run_state",
        ),
    )


class RecipeStepInstanceRow(Base):
    __tablename__ = "recipe_step_instances"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(String, ForeignKey("recipe_runs.id", ondelete="CASCADE"), nullable=False)
    # Block-invoking step instance that expanded this child; NULL at top level.
    parent_step_instance_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey(
            "recipe_step_instances.id",
            ondelete="SET NULL",
            name="fk_recipe_step_instances_parent_step_instance_id",
        ),
        index=True,
    )
    # Map/loop iteration identity of a child instance; NULL outside iterations.
    iteration_index: Mapped[int | None] = mapped_column(Integer)
    iteration_key: Mapped[str | None] = mapped_column(String)
    step_path: Mapped[str] = mapped_column(String, nullable=False)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    # Cycles with recipe_attempts.step_instance_id: the claim stamps the new
    # attempt id before inserting the attempt row, so the check is deferred
    # to commit and the constraint is emitted after both tables exist.
    current_attempt_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey(
            "recipe_attempts.id",
            ondelete="SET NULL",
            name="fk_recipe_step_instances_current_attempt_id",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("run_id", "step_path", name="uq_recipe_step_path"),
        CheckConstraint(
            "state IN ('blocked','ready','running','needs_decision','succeeded',"
            "'failed','skipped','canceled','interrupted')",
            name="ck_recipe_step_state",
        ),
    )


class RecipeAttemptRow(Base):
    """Dispatch identity and exact inputs are never overwritten by retry."""

    __tablename__ = "recipe_attempts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    step_instance_id: Mapped[str] = mapped_column(
        String, ForeignKey("recipe_step_instances.id", ondelete="CASCADE"), nullable=False
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    inputs_json: Mapped[str] = mapped_column(Text, nullable=False)
    runner_json: Mapped[str] = mapped_column(Text, nullable=False)
    capabilities_json: Mapped[str] = mapped_column(Text, nullable=False)
    workspace_json: Mapped[str] = mapped_column(Text, nullable=False)
    dispatch_intent_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("step_instance_id", "number", name="uq_recipe_attempt_number"),
        CheckConstraint("number >= 1", name="ck_recipe_attempt_number"),
    )


class RecipeAttemptResultRow(Base):
    __tablename__ = "recipe_attempt_results"

    attempt_id: Mapped[str] = mapped_column(
        String, ForeignKey("recipe_attempts.id", ondelete="CASCADE"), primary_key=True
    )
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class RecipeAttemptExecutionRow(Base):
    """One attempt may retain several real agent executions, never fictional ones."""

    __tablename__ = "recipe_attempt_executions"

    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    attempt_id: Mapped[str] = mapped_column(
        String, ForeignKey("recipe_attempts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    execution_token: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    session_id: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str | None] = mapped_column(String)
    started_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class RecipeOutputReceiptRow(Base):
    __tablename__ = "recipe_output_receipts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    attempt_id: Mapped[str] = mapped_column(
        String, ForeignKey("recipe_attempts.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    value_type: Mapped[str] = mapped_column(String, nullable=False)
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (UniqueConstraint("attempt_id", "name", name="uq_recipe_attempt_output"),)


class RecipeGateBindingRow(Base):
    __tablename__ = "recipe_gate_bindings"

    attempt_id: Mapped[str] = mapped_column(
        String, ForeignKey("recipe_attempts.id", ondelete="CASCADE"), primary_key=True
    )
    decision_id: Mapped[str] = mapped_column(String, ForeignKey("decisions.id"), nullable=False, unique=True)
    input_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    proposed_action: Mapped[str] = mapped_column(Text, nullable=False)
    next_steps_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class RecipeWorkspaceLeaseRow(Base):
    __tablename__ = "recipe_workspace_leases"

    workspace: Mapped[str] = mapped_column(String, primary_key=True)
    attempt_id: Mapped[str] = mapped_column(
        String, ForeignKey("recipe_attempts.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    acquired_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class JobRow(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    repo: Mapped[str | None] = mapped_column(String, nullable=True)
    # A Job never exists without an owning Project — the atomic unit is a
    # Project (AD-5); repos and jobs do not exist independently of one.
    project_id: Mapped[str] = mapped_column(String, ForeignKey("projects.id"), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    base_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    branch: Mapped[str | None] = mapped_column(String, nullable=True)
    worktree_path: Mapped[str | None] = mapped_column(String, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String, nullable=True)
    merge_status: Mapped[str | None] = mapped_column(String, nullable=True)
    resolution: Mapped[str | None] = mapped_column(String, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    worktree_name: Mapped[str | None] = mapped_column(String, nullable=True)
    permission_mode: Mapped[str] = mapped_column(String, nullable=False, default="full_auto")
    preset: Mapped[str] = mapped_column(String, nullable=False, server_default="supervised")
    session_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    sdk_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    copilot_credential_id: Mapped[str | None] = mapped_column(String, nullable=True)
    copilot_credential_label: Mapped[str | None] = mapped_column(String, nullable=True)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    sdk: Mapped[str] = mapped_column(String, nullable=False, default="copilot")
    verify: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    self_review: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    max_turns: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verify_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    self_review_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    enable_stall_detection: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    enable_plan_tracking: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    parent_job_id: Mapped[str | None] = mapped_column(String, ForeignKey("jobs.id"), nullable=True)
    source: Mapped[str] = mapped_column(String, nullable=False, default="managed", server_default="managed")
    external_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    integration_binding_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("integration_bindings.id", name="fk_jobs_integration_binding"), nullable=True
    )
    observation_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    tail_offset: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    ingest_checkpoint: Mapped[str | None] = mapped_column(Text, nullable=True)
    mode: Mapped[str] = mapped_column(String, nullable=False, default="standard", server_default="standard")
    # Set when the current story is stale (trail data changed or a regenerate
    # was requested); the story drain loop appends a new version and clears it.
    # Story content itself lives only in job_story_versions.
    story_refresh_requested_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    # Set while the operator has paused the job's tools. It outlives the agent session, so a
    # restarted session starts paused until the operator resumes the job.
    operator_paused_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    trail_state_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    artifact_collection_status: Mapped[str] = mapped_column(
        String, nullable=False, default="pending", server_default="pending"
    )
    artifact_collection_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    artifact_collection_session_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    artifact_collection_updated_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    # A coordinator is a project's long-lived orchestrating session (Foreman).
    role: Mapped[str] = mapped_column(String, nullable=False, default="worker", server_default="worker")
    # Provider agent the session runs as (for example a CohortEX agent name).
    agent: Mapped[str | None] = mapped_column(String, nullable=True)
    profile_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("execution_profiles.id", name="fk_jobs_profile_id"), nullable=True
    )
    profile_revision_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("execution_profile_revisions.id", name="fk_jobs_profile_revision_id"),
        nullable=True,
    )
    # Read back from the hosting platform by the PR status poller.
    pr_state: Mapped[str | None] = mapped_column(String, nullable=True)
    pr_checks: Mapped[str | None] = mapped_column(String, nullable=True)
    pr_review_decision: Mapped[str | None] = mapped_column(String, nullable=True)
    pr_checked_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)

    __table_args__ = (
        CheckConstraint("role IN ('worker','coordinator')", name="ck_jobs_role"),
        Index(
            "ux_jobs_active_coordinator",
            "project_id",
            unique=True,
            sqlite_where=text("role = 'coordinator' AND state NOT IN ('completed','failed','canceled')"),
        ),
        CheckConstraint("observation_only = 0 OR source = 'integration'", name="ck_jobs_observation_source"),
        CheckConstraint(
            "(source = 'integration' AND observation_only = 1) OR (repo IS NOT NULL AND base_ref IS NOT NULL)",
            name="ck_jobs_workspace_identity",
        ),
    )


class IntegrationBindingRow(Base):
    __tablename__ = "integration_bindings"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, ForeignKey("projects.id"), nullable=False)
    job_id: Mapped[str | None] = mapped_column(String, ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    adapter_id: Mapped[str] = mapped_column(String, nullable=False)
    mode: Mapped[str] = mapped_column(String, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    credential_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("mode IN ('observation','execution')", name="ck_integration_binding_mode"),
        CheckConstraint("version >= 1", name="ck_integration_binding_version"),
        Index("ix_integration_bindings_project", "project_id"),
        Index("ix_integration_bindings_job", "job_id"),
    )


class IntegrationSourceCheckpointRow(Base):
    __tablename__ = "integration_source_checkpoints"

    binding_id: Mapped[str] = mapped_column(String, ForeignKey("integration_bindings.id"), primary_key=True)
    source_key: Mapped[str] = mapped_column(String, primary_key=True)
    parser_revision: Mapped[str] = mapped_column(String, primary_key=True)
    record_count: Mapped[int] = mapped_column(Integer, nullable=False)
    prefix_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    parser_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    buffer_json: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("record_count >= 0 AND version >= 1", name="ck_integration_checkpoint_progress"),
        CheckConstraint("state IN ('accepted','reconciliation_required')", name="ck_integration_checkpoint_state"),
    )


class IntegrationProjectionCheckpointRow(Base):
    __tablename__ = "integration_projection_checkpoints"

    binding_id: Mapped[str] = mapped_column(String, ForeignKey("integration_bindings.id"), primary_key=True)
    parser_revision: Mapped[str] = mapped_column(String, nullable=False)
    parser_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    buffer_json: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_integration_projection_version"),
        CheckConstraint("state IN ('accepted','reconciliation_required')", name="ck_integration_projection_state"),
        CheckConstraint("length(CAST(buffer_json AS BLOB)) <= 8388608", name="ck_integration_projection_bound"),
    )


class IntegrationIdentityRow(Base):
    __tablename__ = "integration_identities"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, ForeignKey("projects.id"), nullable=False)
    adapter_id: Mapped[str] = mapped_column(String, nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    pinned_key_fingerprint: Mapped[str] = mapped_column(String, nullable=False)
    endpoint: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class PeerMessageRow(Base):
    """A durable peer delivery receipt.

    Attempt ids are real foreign keys to ``recipe_attempts``. The
    ``recipient_execution_token`` stays a plain string on purpose: it names
    either a recipe attempt execution or a primary Job's in-memory agent
    session, which is never persisted, and rejected receipts keep the stale
    token the sender actually selected as evidence.
    """

    __tablename__ = "peer_messages"

    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sender_job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    recipient_job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    sender_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    recipient_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    recipient_attempt_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("recipe_attempts.id", ondelete="SET NULL", name="fk_peer_messages_recipient_attempt_id"),
        nullable=True,
        index=True,
    )
    recipient_execution_token: Mapped[str | None] = mapped_column(String, nullable=True)
    sender_attempt_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("recipe_attempts.id", ondelete="SET NULL", name="fk_peer_messages_sender_attempt_id"),
        nullable=True,
        index=True,
    )
    origin: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    reply_to: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class ProjectRow(Base):
    """A Project — the sole persistence entity for repo membership (AD-5).

    ``repo_paths`` is stored as a JSON-encoded list of strings rather than a
    separate join table, matching the additive/thin scope of Story 2.1. A
    single-repo Project is not a special case — it is a row with one entry.
    """

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    repo_paths: Mapped[str] = mapped_column(Text, nullable=False, default="[]", server_default="[]")  # JSON list
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class EventRow(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)  # JSON
    # Serialized traceforge EventMetadata (turn/tool_display/motivation/duration_ms/
    # visibility/…). Persisted so DB-replay consumers (REST transcript, snapshot,
    # search) reconstruct the full TF event, since enrichment lives on metadata.
    event_metadata: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")  # JSON
    raw_event: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON when supplied by the producer

    __table_args__ = (Index("idx_events_job_id", "job_id"),)


class DecisionRow(Base):
    __tablename__ = "decisions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    resolution: Mapped[str | None] = mapped_column(String, nullable=True)
    # Hard-blocked operations (e.g. git reset --hard) set this to True so that
    # blanket trust grants cannot auto-resolve them.
    requires_explicit_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    # Operator notes attached when resolving (e.g. rejection feedback for plan mode)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Action policy metadata (populated by action classifier)
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    tier: Mapped[str | None] = mapped_column(String(12), nullable=True)
    reversible: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    contained: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    checkpoint_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    kind: Mapped[str] = mapped_column(String, nullable=False, server_default="tool_approval")
    project_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    category: Mapped[str] = mapped_column(String, nullable=False, server_default="authorization")
    question: Mapped[str | None] = mapped_column(Text, nullable=True)
    why: Mapped[str | None] = mapped_column(Text, nullable=True)
    recommendation: Mapped[str | None] = mapped_column(Text, nullable=True)
    alternatives: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")  # JSON list
    binding: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON object
    links: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")  # JSON list of {label, url}
    spec_note: Mapped[str | None] = mapped_column(Text, nullable=True)  # Markdown shown with the question
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # Sidecar-written plain-language summary
    stop_reason: Mapped[str | None] = mapped_column(Text, nullable=True)  # Sidecar-written policy trigger explanation
    requested_by: Mapped[str] = mapped_column(String, nullable=False)
    resolved_by: Mapped[str | None] = mapped_column(String, nullable=True)
    resolution_channel: Mapped[str | None] = mapped_column(String, nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)

    __table_args__ = (
        Index("idx_decisions_job_resolved", "job_id", "resolved_at"),
        CheckConstraint(
            "kind IN ('tool_approval', 'workflow_gate', 'plan_review', 'question')", name="ck_decisions_kind"
        ),
        CheckConstraint("category IN ('authorization', 'judgment', 'outside')", name="ck_decisions_category"),
    )


@event.listens_for(DecisionRow, "before_insert")
def _derive_decision_owner(mapper: object, connection: Connection, target: DecisionRow) -> None:
    """A decision always belongs to its job's project; derive it when the caller omits it."""
    if target.project_id is None:
        target.project_id = connection.execute(
            text("SELECT project_id FROM jobs WHERE id = :id"), {"id": target.job_id}
        ).scalar()
    if target.requested_by is None:
        target.requested_by = "runtime"


class ArtifactRow(Base):
    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False)
    mime_type: Mapped[str] = mapped_column(String, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    disk_path: Mapped[str] = mapped_column(String, nullable=False)
    phase: Mapped[str] = mapped_column(String, nullable=False)
    step_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("steps.id", ondelete="SET NULL", name="fk_artifacts_step_id"),
        nullable=True,
        index=True,
    )
    # Which collector produced the row ("workspace" or "session"), so each upserts only its own files.
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class DiffSnapshotRow(Base):
    """Final diff of a job: one row per job, replaced each time a session ends.

    It outlives the worktree, so it is the source for a job's diff after
    cleanup; diff_updated events remain the live, in-progress stream.
    """

    __tablename__ = "diff_snapshots"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String, ForeignKey("jobs.id", ondelete="CASCADE", name="fk_diff_snapshots_job_id"), nullable=False
    )
    snapshot_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    diff_json: Mapped[str] = mapped_column(Text, nullable=False)  # JSON

    __table_args__ = (UniqueConstraint("job_id", name="uq_diff_snapshots_job_id"),)


class JobStoryVersionRow(Base):
    """One generated code-review story for a job.

    Versions are append-only and numbered from 1 per job; the highest version
    is the current story. Regeneration appends instead of overwriting.
    """

    __tablename__ = "job_story_versions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String, ForeignKey("jobs.id", ondelete="CASCADE", name="fk_job_story_versions_job_id"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    story_json: Mapped[str] = mapped_column(Text, nullable=False)
    # Narrator model that produced the story, when known.
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("job_id", "version", name="uq_job_story_versions_job_id_version"),
        CheckConstraint("version >= 1", name="ck_job_story_versions_version"),
        CheckConstraint("json_valid(story_json)", name="ck_job_story_versions_story_json"),
    )


class ReviewCommentRow(Base):
    """An inline review comment on a job's diff.

    Anchored to a file, optionally to a hunk by its stable ``hunk_key`` and a
    line range on one side. Replies reference their thread's root comment and
    are deleted with it; ``resolved`` is tracked on the root.
    """

    __tablename__ = "review_comments"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String, ForeignKey("jobs.id", ondelete="CASCADE", name="fk_review_comments_job_id"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(String, nullable=False)
    hunk_key: Mapped[str | None] = mapped_column(String, nullable=True)
    side: Mapped[str] = mapped_column(String, nullable=False, server_default="new")
    line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str] = mapped_column(String, nullable=False, server_default="operator")
    parent_comment_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("review_comments.id", ondelete="CASCADE", name="fk_review_comments_parent_comment_id"),
        nullable=True,
    )
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    resolved_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("side IN ('new', 'old')", name="ck_review_comments_side"),
        CheckConstraint("line IS NULL OR line >= 1", name="ck_review_comments_line"),
        CheckConstraint(
            "end_line IS NULL OR (line IS NOT NULL AND end_line >= line)",
            name="ck_review_comments_end_line",
        ),
        CheckConstraint("length(body) > 0", name="ck_review_comments_body"),
        Index("ix_review_comments_job_id_file_path", "job_id", "file_path"),
        Index("ix_review_comments_parent_comment_id", "parent_comment_id"),
    )


class StepRow(Base):
    __tablename__ = "steps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False
    )
    step_number: Mapped[int] = mapped_column(Integer, nullable=False)
    turn_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    intent: Mapped[str] = mapped_column(Text, nullable=False, default="")
    title: Mapped[str | None] = mapped_column(String(60), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="running")
    trigger: Mapped[str] = mapped_column(String(30), nullable=False)
    tool_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    agent_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timing_source: Mapped[str] = mapped_column(
        String, nullable=False, default="legacy_unrecorded", server_default="legacy_unrecorded"
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    end_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    files_read: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    files_written: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    # Transcript context at step close (migration 0020)
    preceding_context: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array

    __table_args__ = (
        Index("ix_steps_job_number", "job_id", "step_number"),
        CheckConstraint("timing_source IN ('legacy_unrecorded','live','source')", name="ck_steps_timing_source"),
        CheckConstraint("timing_source != 'live' OR started_at IS NOT NULL", name="ck_steps_live_start"),
    )


class JobTelemetrySummaryRow(Base):
    """Denormalized per-job telemetry — upserted on every telemetry event.

    The composite PK ``(job_id, session_kind)`` allows a single job to have
    multiple telemetry rows — one per session kind (job, preflight, etc.).
    """

    __tablename__ = "job_telemetry_summary"

    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), primary_key=True)
    session_kind: Mapped[str] = mapped_column(
        String, nullable=False, default="job", server_default="job", primary_key=True
    )
    sdk: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str] = mapped_column(String, nullable=False, default="")
    repo: Mapped[str] = mapped_column(String, nullable=False, default="")
    branch: Mapped[str] = mapped_column(String, nullable=False, default="")
    status: Mapped[str] = mapped_column(String, nullable=False, default="running")
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    premium_requests: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    llm_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_llm_duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tool_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tool_failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tool_duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    compactions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_compacted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    approval_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    approval_wait_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    agent_messages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    operator_messages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    context_window_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_context_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quota_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    # Cost analytics columns (migration 0009)
    total_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    retry_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    file_read_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    file_write_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    unique_files_read: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    file_reread_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    peak_turn_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    avg_turn_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    cost_first_half_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    cost_second_half_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    diff_lines_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    diff_lines_removed: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    agent_error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    subagent_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    derived_currency_qualified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # Set only when premium_requests was recorded against this row's own session kind.
    premium_attributed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")


class JobTelemetrySpanRow(Base):
    """Individual LLM or tool call — append-only."""

    __tablename__ = "job_telemetry_spans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False)
    span_type: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    started_at: Mapped[str] = mapped_column(Text, nullable=False)  # float stored as text
    duration_ms: Mapped[str] = mapped_column(Text, nullable=False)
    attrs_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    # Cost analytics columns (migration 0008)
    tool_category: Mapped[str | None] = mapped_column(String, nullable=True)
    tool_target: Mapped[str | None] = mapped_column(String, nullable=True)
    turn_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    execution_phase: Mapped[str | None] = mapped_column(String, nullable=True)
    is_retry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    retries_span_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    tool_args_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String, nullable=True)
    # Transcript linkage (migration 0018)
    turn_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Motivation tracking (migration 0019)
    preceding_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    motivation_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Per-edit motivations with edit keys (migration 0021)
    edit_motivations: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    session_kind: Mapped[str] = mapped_column(String, nullable=False, default="job", server_default="job")

    __table_args__ = (
        Index("idx_spans_job", "job_id"),
        Index("idx_spans_category", "tool_category"),
        Index("idx_spans_turn", "job_id", "turn_number"),
        Index("idx_spans_phase", "execution_phase"),
        Index("idx_spans_turn_id", "job_id", "turn_id"),
    )


class JobFileCostRow(Base):
    """Per-job file cost attribution (Item 14)."""

    __tablename__ = "job_file_cost"
    currency_qualified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False)
    file_path: Mapped[str] = mapped_column(String, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    read_cost: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    write_cost: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        Index("idx_file_cost_job", "job_id"),
        Index("idx_file_cost_path", "file_path"),
    )


class JobFileAccessRow(Base):
    """Per-file read/write access log for cost analytics."""

    __tablename__ = "job_file_access_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False)
    file_path: Mapped[str] = mapped_column(String, nullable=False)
    access_type: Mapped[str] = mapped_column(String, nullable=False)  # read / write
    turn_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    span_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    byte_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        Index("idx_file_access_job", "job_id"),
        Index("idx_file_access_path", "file_path"),
    )


class CostAttributionRow(Base):
    """Per-job cost breakdown by dimension (phase, tool category, turn)."""

    __tablename__ = "job_cost_attribution"
    currency_qualified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False)
    dimension: Mapped[str] = mapped_column(String, nullable=False)
    bucket: Mapped[str] = mapped_column(String, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    cache_read_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        Index("idx_attr_job", "job_id"),
        Index("idx_attr_dimension", "dimension", "bucket"),
        Index("ix_cost_attribution_model", "model"),
    )


class LatencyAttributionRow(Base):
    """Per-job latency breakdown by dimension (category, activity, phase, turn)."""

    __tablename__ = "job_latency_attribution"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("jobs.id"), nullable=False)
    dimension: Mapped[str] = mapped_column(String, nullable=False)
    bucket: Mapped[str] = mapped_column(String, nullable=False)
    wall_clock_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    sum_duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    span_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    p50_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    p95_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    pct_of_total: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        Index("idx_latency_attr_job", "job_id"),
        Index("idx_latency_attr_dimension", "dimension", "bucket"),
    )


class CostObservationRow(Base):
    """Cross-job cost observation or anomaly."""

    __tablename__ = "cost_observations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String, nullable=False)
    severity: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    job_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    total_waste_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    first_seen_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    dismissed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    __table_args__ = (
        Index("idx_obs_category", "category"),
        Index("idx_obs_severity", "severity"),
    )


class TrailNodeRow(Base):
    """Agent audit trail node — structured intent graph."""

    __tablename__ = "trail_nodes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    anchor_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("trail_nodes.id", ondelete="SET NULL", name="fk_trail_nodes_parent_id"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    deterministic_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)
    phase: Mapped[str | None] = mapped_column(String(30), nullable=True)
    timestamp: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    enrichment: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    # Intent (populated by enrichment, nullable)
    intent: Mapped[str | None] = mapped_column(Text, nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Anchors (populated deterministically)
    step_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("steps.id", ondelete="SET NULL", name="fk_trail_nodes_step_id"), nullable=True
    )
    span_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    turn_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    files: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    start_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    end_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Transcript context (pass-through from step_completed)
    preceding_context: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON snapshot
    agent_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_names: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    tool_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diff_additions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diff_deletions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Plan/activity (populated by enrichment or native plan)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    plan_item_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_item_status: Mapped[str | None] = mapped_column(String(10), nullable=True)
    activity_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    activity_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Action policy classification (TraceForge governance verdict — surfaced
    # natively; the retired CodePlane tier / reversible / contained fields are gone)
    recommended_action: Mapped[str | None] = mapped_column(String(12), nullable=True)
    reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    risk_band: Mapped[str | None] = mapped_column(String(12), nullable=True)
    effect: Mapped[str | None] = mapped_column(String(12), nullable=True)
    checkpoint_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    rollback_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Edges
    supersedes: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("trail_nodes.id", ondelete="SET NULL", name="fk_trail_nodes_supersedes"), nullable=True
    )
    tags: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    # Write sub-node columns (kind="write", children of modify nodes)
    tool_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_retry: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String(50), nullable=True)
    write_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    edit_motivations: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    tool_display: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tool_intent: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_success: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Purpose classification (populated by enrichment or backfill)
    purpose: Mapped[str | None] = mapped_column(String(20), nullable=True)
    purpose_source: Mapped[str | None] = mapped_column(String(10), nullable=True)

    __table_args__ = (
        Index("ix_trail_nodes_job_id", "job_id"),
        Index("ix_trail_nodes_job_seq", "job_id", "seq"),
        Index("ix_trail_nodes_display_order", "job_id", "anchor_seq", "seq"),
        Index("ix_trail_nodes_parent", "parent_id"),
        Index("ix_trail_nodes_step_id", "step_id"),
        Index("ix_trail_nodes_supersedes", "supersedes"),
        Index("ix_trail_nodes_kind", "job_id", "kind"),
        Index("ix_trail_nodes_enrichment", "job_id", "enrichment"),
    )


# ---------------------------------------------------------------------------
# Action Policy tables
# ---------------------------------------------------------------------------


class PolicyConfigRow(Base):
    __tablename__ = "policy_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    preset: Mapped[str] = mapped_column(String(20), nullable=False, server_default="supervised")
    batch_window_seconds: Mapped[float] = mapped_column(Float, nullable=False, server_default="5.0")
    # Per-preset USD ceiling overrides (JSON: {preset: {warn_usd, ceiling_usd}}).
    # NULL/absent → the governance profile's baked default ceiling applies. The
    # ceiling is enforced natively by JobSpendCeilingAssessor, not by CP tiers.
    usd_ceilings_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class MCPServerConfigRow(Base):
    __tablename__ = "mcp_server_configs"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    command: Mapped[str] = mapped_column(Text, nullable=False)
    args_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    env_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    contained: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    reversible: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    trusted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    tool_overrides_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


# ---------------------------------------------------------------------------
# Catalog: marketplaces, libraries and the plugins, skills, agents and MCP
# servers they provide. Installs live in the vendors' own directories; these
# rows record what CodePlane discovered and what the user approved.
# ---------------------------------------------------------------------------


class CatalogSettingsRow(Base):
    __tablename__ = "catalog_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    # When on, only allowlisted sources can be installed from or used by jobs.
    enforce_allowlist: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")


class CatalogSourceRow(Base):
    __tablename__ = "catalog_sources"

    factory_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    pinned_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    resolved_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    local_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    allowlisted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    status: Mapped[str] = mapped_column(String, nullable=False, default="new", server_default="new")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    synced_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('copilot_marketplace','claude_marketplace','git_library','local')",
            name="ck_catalog_sources_kind",
        ),
    )


class CatalogItemRow(Base):
    __tablename__ = "catalog_items"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    source_id: Mapped[str] = mapped_column(
        String, ForeignKey("catalog_sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    version: Mapped[str | None] = mapped_column(String, nullable=True)
    sdks_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]", server_default="[]")
    path: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    capabilities_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    files_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    installed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    install_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("source_id", "kind", "name", name="uq_catalog_item_name"),
        CheckConstraint("kind IN ('plugin','skill','agent','mcp_server')", name="ck_catalog_items_kind"),
    )


class CatalogApprovalRow(Base):
    """The user's approval of one exact item content. A new content sha needs a new approval."""

    __tablename__ = "catalog_approvals"

    item_id: Mapped[str] = mapped_column(String, ForeignKey("catalog_items.id", ondelete="CASCADE"), primary_key=True)
    content_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    capabilities_json: Mapped[str] = mapped_column(Text, nullable=False)
    files_json: Mapped[str] = mapped_column(Text, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class CatalogHookApprovalRow(Base):
    """One decision about one hook command of one item content."""

    __tablename__ = "catalog_hook_approvals"

    item_id: Mapped[str] = mapped_column(String, ForeignKey("catalog_items.id", ondelete="CASCADE"), primary_key=True)
    hook_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    event: Mapped[str] = mapped_column(String, nullable=False)
    matcher: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    command: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)

    __table_args__ = (CheckConstraint("decision IN ('approved','denied')", name="ck_catalog_hook_decision"),)


class ProjectCatalogItemRow(Base):
    """Per-project enablement. Installed is not enabled: jobs see only enabled, approved items."""

    __tablename__ = "project_catalog_items"

    project_id: Mapped[str] = mapped_column(String, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    item_id: Mapped[str] = mapped_column(String, ForeignKey("catalog_items.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


# ---------------------------------------------------------------------------
# Tracker integration tables (CAP-6/CAP-7, AD-6)
# ---------------------------------------------------------------------------


class CredentialRow(Base):
    """A global, Project-independent integration credential (Story 3.1, AD-6).

    Registered once in Settings > Integrations and referenced by any number of
    ``TrackerLinkRow``s. ``encrypted_secret`` holds the PAT encrypted at rest
    via ``backend.services.credentials.encryption`` — never plaintext, never
    returned by any API response, never logged.
    """

    __tablename__ = "credentials"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String, nullable=False)
    base_url: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str | None] = mapped_column(String, nullable=True)
    encrypted_secret: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class TrackerLinkRow(Base):
    """Many-to-many join between a Project and a Credential (AD-6).

    ``project_id`` is a foreign key to ``projects.id``; a link has no meaning
    without its Project, so deleting the Project cascades to its links.
    ``credential_id`` is a plain (non-cascading) foreign key so a Credential
    cannot be deleted while a link still references it.
    """

    __tablename__ = "tracker_links"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("projects.id", ondelete="CASCADE", name="fk_tracker_links_project_id"),
        nullable=False,
        index=True,
    )
    credential_id: Mapped[str] = mapped_column(String, ForeignKey("credentials.id"), nullable=False, index=True)
    external_ref: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class TaskLinkRow(Base):
    """Project-scoped correlation for saved task nodes and tracker assignments.

    Historical source-backed nodes retain their story identifiers. New manual
    assignments identify an existing tracker ticket and carry a prompt
    override, with story_node_id left null. Dependency edges live in
    ``task_link_dependencies``; ``(project_id, id)`` is unique so those edges
    can reference both endpoints within one project. Retirement of source
    discovery does not rewrite these identities, chain roots, or historical
    job links.
    """

    __tablename__ = "task_links"
    __table_args__ = (
        Index(
            "ix_task_links_project_repo_node",
            "project_id",
            "repo_path",
            "story_node_id",
            unique=True,
        ),
        UniqueConstraint("project_id", "id", name="uq_task_links_project_id_id"),
        CheckConstraint(
            "state IN ('waiting','ready','starting','running','completed','failed')",
            name="ck_task_links_state",
        ),
        CheckConstraint(
            "story_node_id IS NULL OR length(trim(story_node_id)) > 0",
            name="ck_task_links_story_node_id",
        ),
        CheckConstraint("epic_id IS NULL OR length(trim(epic_id)) > 0", name="ck_task_links_epic_id"),
        CheckConstraint(
            "json_valid(output_routes) AND json_type(output_routes) = 'array'",
            name="ck_task_links_output_routes",
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, ForeignKey("projects.id"), nullable=False, index=True)
    repo_path: Mapped[str] = mapped_column(String, nullable=False)
    story_node_id: Mapped[str | None] = mapped_column(String, nullable=True)
    chain_root_id: Mapped[str] = mapped_column(String, nullable=False, default="", server_default="")
    state: Mapped[str] = mapped_column(String, nullable=False, default="waiting", server_default="waiting")
    job_id: Mapped[str | None] = mapped_column(String, ForeignKey("jobs.id"), nullable=True)
    tracker_link_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("tracker_links.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tracker_ticket_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    prompt_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    epic_id: Mapped[str | None] = mapped_column(String, nullable=True)
    output_routes: Mapped[str] = mapped_column(Text, nullable=False, default="[]", server_default="[]")
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


class TaskLinkDependencyRow(Base):
    """One predecessor edge between two TaskLinks of the same project.

    Both endpoints are composite FKs over ``(project_id, id)``, so an edge can
    never cross projects, and deleting either TaskLink removes the edge.
    ``position`` preserves the declared order for display.
    """

    __tablename__ = "task_link_dependencies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "task_link_id"],
            ["task_links.project_id", "task_links.id"],
            ondelete="CASCADE",
            name="fk_task_link_dependencies_task_link",
        ),
        ForeignKeyConstraint(
            ["project_id", "depends_on_task_link_id"],
            ["task_links.project_id", "task_links.id"],
            ondelete="CASCADE",
            name="fk_task_link_dependencies_depends_on",
        ),
        CheckConstraint("task_link_id != depends_on_task_link_id", name="ck_task_link_dependencies_no_self_edge"),
        CheckConstraint("position >= 0", name="ck_task_link_dependencies_position"),
        Index("ix_task_link_dependencies_depends_on", "depends_on_task_link_id"),
    )

    task_link_id: Mapped[str] = mapped_column(String, primary_key=True)
    depends_on_task_link_id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class TrackerOperationRow(Base):
    """One explicit, at-most-once dispatch attempt with retained delivery evidence."""

    __tablename__ = "tracker_operations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('awaiting_approval','approved','dispatching','applied',"
            "'rejected','failed','uncertain','not_applied')",
            name="ck_tracker_operations_state",
        ),
        CheckConstraint("action IN ('comment','transition')", name="ck_tracker_operations_action"),
        CheckConstraint(
            "target_kind IN ('comment','github_issue_state','jira_workflow_transition','azure_devops_work_item_state')",
            name="ck_tracker_operations_target_kind",
        ),
        CheckConstraint("version >= 0", name="ck_tracker_operations_version"),
        Index("ix_tracker_operations_project_created", "project_ref", "created_at"),
        Index("ix_tracker_operations_job_created", "job_ref", "created_at"),
        Index("ix_tracker_operations_state_claim", "state", "claim_expires_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    source_key: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    project_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    task_link_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("task_links.id", ondelete="SET NULL"), nullable=True, index=True
    )
    project_ref: Mapped[str] = mapped_column(String, nullable=False)
    job_ref: Mapped[str] = mapped_column(String, nullable=False)
    task_link_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    tracker_link_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("tracker_links.id", ondelete="SET NULL"), nullable=True, index=True
    )
    tracker_link_ref: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    base_url: Mapped[str] = mapped_column(String, nullable=False)
    external_ref: Mapped[str] = mapped_column(String, nullable=False)
    credential_id_ref: Mapped[str] = mapped_column(String, nullable=False)
    ticket_ref: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    target_kind: Mapped[str] = mapped_column(String, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("decisions.id", ondelete="SET NULL"), nullable=True, unique=True, index=True
    )
    decision_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    decision_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False)
    claim_token: Mapped[str | None] = mapped_column(String, nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    retry_of_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("tracker_operations.id"), nullable=True, index=True
    )
    provider_receipt: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    reconciliation: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    dispatch_started_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)


class TrackerSummaryRow(Base):
    """Latest normalized external ticket state for one TrackerLink (AD-7)."""

    __tablename__ = "tracker_summaries"

    tracker_link_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("tracker_links.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tickets_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]", server_default="[]")
    last_synced_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class SidecarTemplateRow(Base):
    __tablename__ = "sidecar_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)  # JSON
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="1")


class UserPolicyRow(Base):
    """A policy the user wrote in plain English, compiled to a Cedar policy set.

    ``scope`` is global, project or job; ``scope_id`` is the project or job id
    (null for global). ``description`` keeps the user's own words and
    ``readback`` the sidecar's plain-English restatement of the compiled rules.
    ``cedar`` is the validated policy set evaluated at runtime and ``rules_json``
    the per-rule summary derived from its annotations.
    """

    __tablename__ = "user_policies"
    __table_args__ = (Index("ix_user_policies_scope", "scope", "scope_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    scope: Mapped[str] = mapped_column(String, nullable=False)
    scope_id: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    readback: Mapped[str] = mapped_column(Text, nullable=False)
    cedar: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    rules_json: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


# ---------------------------------------------------------------------------
# Secondary Sessions (preflight, sidecars, monitors)
# ---------------------------------------------------------------------------


class SecondarySessionRow(Base):
    __tablename__ = "secondary_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("jobs.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # preflight, sidecar, monitor
    # Template the sidecar was hydrated from; NULL for built-in sidecars,
    # preflight/monitor sessions, and after the template is deleted.
    sidecar_template_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("sidecar_templates.id", ondelete="SET NULL", name="fk_secondary_sessions_sidecar_template_id"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    icon: Mapped[str] = mapped_column(String, nullable=False, server_default="bot")
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="running")
    started_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(TZDateTime, nullable=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.0")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")

    __table_args__ = (Index("ix_secondary_sessions_job_id", "job_id"),)


class SecondarySessionEntryRow(Base):
    __tablename__ = "secondary_session_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("secondary_sessions.id"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # reasoning, tool_call, output, error
    content: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    tool_name: Mapped[str | None] = mapped_column(String, nullable=True)
    tool_args: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    tool_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_display: Mapped[str | None] = mapped_column(String, nullable=True)
    tool_display_full: Mapped[str | None] = mapped_column(String, nullable=True)
    tool_success: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    tool_issue: Mapped[str | None] = mapped_column(String, nullable=True)
    tool_visibility: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (Index("ix_ss_entries_session", "session_id"),)


class PushSubscriptionRow(Base):
    """Persisted Web Push subscription endpoint."""

    __tablename__ = "push_subscriptions"

    endpoint: Mapped[str] = mapped_column(String, primary_key=True)
    p256dh: Mapped[str] = mapped_column(String, nullable=False)
    auth_key: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, nullable=False)


# ---------------------------------------------------------------------------
# Governance ledger (migration 0096). The ledger and provider repositories
# write these through raw sqlite3 so they keep their BEGIN IMMEDIATE fencing;
# the models pin the schema to Alembic. Column order matters: the repositories
# insert positionally. Rows scoped to a Job carry a real foreign key.
# ---------------------------------------------------------------------------


def _job_fk(table: str) -> ForeignKey:
    return ForeignKey("jobs.id", name=f"fk_{table}_job_id")


class GovernanceRevisionRow(Base):
    __tablename__ = "cp_governance_revision"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)

    __table_args__ = (CheckConstraint("revision = 1", name="ck_cp_governance_revision_revision"),)


class GovernanceExecutedToolRow(Base):
    __tablename__ = "cp_executed_tools"

    job_id: Mapped[str] = mapped_column(String, _job_fk("cp_executed_tools"), primary_key=True)
    epoch: Mapped[str] = mapped_column(String, primary_key=True)
    tool_call_id: Mapped[str] = mapped_column(String, primary_key=True)
    action_digest: Mapped[str] = mapped_column(String, nullable=False)
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    destructive: Mapped[int] = mapped_column(Integer, nullable=False)


class GovernanceTotalsRow(Base):
    __tablename__ = "cp_governance_totals"

    job_id: Mapped[str] = mapped_column(String, _job_fk("cp_governance_totals"), primary_key=True)
    epoch: Mapped[str] = mapped_column(String, primary_key=True)
    executed_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    destructive_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


class GovernanceUnaccountedToolRow(Base):
    __tablename__ = "cp_unaccounted_tools"

    job_id: Mapped[str] = mapped_column(String, _job_fk("cp_unaccounted_tools"), primary_key=True)
    epoch: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(String, primary_key=True)
    reason: Mapped[str] = mapped_column(String, nullable=False)


class GovernanceUsageRow(Base):
    __tablename__ = "cp_usage"

    job_id: Mapped[str] = mapped_column(String, _job_fk("cp_usage"), primary_key=True)
    epoch: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(String, primary_key=True)
    unit: Mapped[str] = mapped_column(String, primary_key=True)
    role: Mapped[str] = mapped_column(String, primary_key=True)
    producer: Mapped[str] = mapped_column(String, primary_key=True)
    source: Mapped[str] = mapped_column(String, primary_key=True)
    model: Mapped[str] = mapped_column(String, primary_key=True)
    amount: Mapped[str] = mapped_column(String, nullable=False)
    verified: Mapped[int] = mapped_column(Integer, nullable=False)


class GovernanceDecisionOutboxRow(Base):
    __tablename__ = "cp_decision_outbox"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(String, _job_fk("cp_decision_outbox"), nullable=False)
    epoch: Mapped[str] = mapped_column(String, nullable=False)
    action_digest: Mapped[str] = mapped_column(String, nullable=False)
    decision: Mapped[str] = mapped_column(String, nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False)
    delivered: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    __table_args__ = (Index("cp_decision_job", "job_id"),)


class GovernanceReasonGrantIssuanceRow(Base):
    __tablename__ = "cp_reason_grant_issuances"

    job_id: Mapped[str] = mapped_column(String, _job_fk("cp_reason_grant_issuances"), primary_key=True)
    policy_scope: Mapped[str] = mapped_column(String, primary_key=True)
    reason_code: Mapped[str] = mapped_column(String, primary_key=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[str] = mapped_column(String, nullable=False)
    execution_epoch: Mapped[str] = mapped_column(String, nullable=False)
    source_id: Mapped[str] = mapped_column(String, nullable=False)
    issuance_id: Mapped[str] = mapped_column(String, primary_key=True)


class GovernanceAuditHeadRow(Base):
    __tablename__ = "cp_audit_head"

    singleton: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    segment: Mapped[int] = mapped_column(Integer, nullable=False)
    key_id: Mapped[str] = mapped_column(String, nullable=False)
    content_hash: Mapped[str] = mapped_column(String, nullable=False)

    __table_args__ = (CheckConstraint("singleton = 1", name="ck_cp_audit_head_singleton"),)


class GovernanceEventCursorRow(Base):
    __tablename__ = "cp_event_cursor"

    singleton: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    storage_cursor: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (CheckConstraint("singleton = 1", name="ck_cp_event_cursor_singleton"),)


class GovernanceAdmissionControlRow(Base):
    __tablename__ = "cp_admission_control"

    singleton: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    blocked: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String, nullable=False)

    __table_args__ = (
        CheckConstraint("singleton = 1", name="ck_cp_admission_control_singleton"),
        CheckConstraint("generation >= 0", name="ck_cp_admission_control_generation"),
        CheckConstraint("blocked IN (0, 1)", name="ck_cp_admission_control_blocked"),
    )


class GovernanceProviderSelectionRow(Base):
    __tablename__ = "cp_provider_selection"

    singleton: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    contract_json: Mapped[str] = mapped_column(Text, nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    selected_at: Mapped[str] = mapped_column(String, nullable=False)

    __table_args__ = (CheckConstraint("singleton = 1", name="ck_cp_provider_selection_singleton"),)


class GovernanceProviderJobRow(Base):
    __tablename__ = "cp_provider_jobs"

    job_id: Mapped[str] = mapped_column(String, _job_fk("cp_provider_jobs"), primary_key=True)
    contract_json: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[str] = mapped_column(String, nullable=False)
