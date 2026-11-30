"""Governance ledger moves from governance.db into the application database.

* The cp_* ledger, provider and legacy-import tables that the governance
  repositories used to create with raw DDL inside ``governance.db`` become
  Alembic-owned tables in ``data.db``. Rows scoped to a Job get a real foreign
  key to ``jobs``. Legacy and retained evidence stays keyed by the imported
  TraceForge session identity and has none.
* ``cp_governance_merge`` records the one-time copy of a pre-0096
  ``governance.db`` ledger. ``cp_governance_orphans`` keeps merged rows whose
  Job no longer exists, verbatim, instead of dropping them.
* No data moves here. The ledger performs the copy at startup, because the
  source file lives beside, not inside, this database. ``governance.db`` then
  only holds the read-only TraceForge source tables.
* The Job foreign keys deliberately have no ``ON DELETE`` action. The ledger
  is audit evidence, so deleting a Job that still owns ledger rows must fail
  rather than cascade or orphan them. No production path hard-deletes Jobs.
* Downgrade drops every ledger table and loses the governance history
  recorded since the merge. The pre-0096 ``governance.db`` is not restored.
"""

import sqlalchemy as sa

from alembic import op

revision = "0096"
down_revision = "0095"
branch_labels = None
depends_on = None

_TABLES = (
    "cp_governance_orphans",
    "cp_governance_merge",
    "cp_legacy_grants",
    "cp_legacy_budget",
    "cp_legacy_rows",
    "cp_legacy_import",
    "cp_retained_head",
    "cp_retained_forward",
    "cp_provider_jobs",
    "cp_provider_selection",
    "cp_admission_control",
    "cp_event_cursor",
    "cp_audit_head",
    "cp_reason_grant_issuances",
    "cp_reason_grants",
    "cp_decision_outbox",
    "cp_usage",
    "cp_unaccounted_tools",
    "cp_governance_totals",
    "cp_executed_tools",
    "cp_governance_revision",
)


def _job_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name=f"fk_{table}_job_id")


def _singleton(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint("singleton = 1", name=f"ck_{table}_singleton")


def upgrade() -> None:
    op.create_table(
        "cp_governance_revision",
        sa.Column("revision", sa.Integer(), primary_key=True, autoincrement=False),
        sa.CheckConstraint("revision = 1", name="ck_cp_governance_revision_revision"),
    )
    op.create_table(
        "cp_executed_tools",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("epoch", sa.String(), primary_key=True),
        sa.Column("tool_call_id", sa.String(), primary_key=True),
        sa.Column("action_digest", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("destructive", sa.Integer(), nullable=False),
        _job_fk("cp_executed_tools"),
    )
    op.create_table(
        "cp_governance_totals",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("epoch", sa.String(), primary_key=True),
        sa.Column("executed_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("destructive_calls", sa.Integer(), nullable=False, server_default="0"),
        _job_fk("cp_governance_totals"),
    )
    op.create_table(
        "cp_unaccounted_tools",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("epoch", sa.String(), primary_key=True),
        sa.Column("event_id", sa.String(), primary_key=True),
        sa.Column("reason", sa.String(), nullable=False),
        _job_fk("cp_unaccounted_tools"),
    )
    op.create_table(
        "cp_usage",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("epoch", sa.String(), primary_key=True),
        sa.Column("event_id", sa.String(), primary_key=True),
        sa.Column("unit", sa.String(), primary_key=True),
        sa.Column("role", sa.String(), primary_key=True),
        sa.Column("producer", sa.String(), primary_key=True),
        sa.Column("source", sa.String(), primary_key=True),
        sa.Column("model", sa.String(), primary_key=True),
        sa.Column("amount", sa.String(), nullable=False),
        sa.Column("verified", sa.Integer(), nullable=False),
        _job_fk("cp_usage"),
    )
    op.create_table(
        "cp_decision_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("epoch", sa.String(), nullable=False),
        sa.Column("action_digest", sa.String(), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("delivered", sa.Integer(), nullable=False, server_default="0"),
        _job_fk("cp_decision_outbox"),
    )
    op.create_index("cp_decision_job", "cp_decision_outbox", ["job_id"])
    for table in ("cp_reason_grants", "cp_reason_grant_issuances"):
        issuance = (
            [sa.Column("issuance_id", sa.String(), primary_key=True)] if table == "cp_reason_grant_issuances" else []
        )
        op.create_table(
            table,
            sa.Column("job_id", sa.String(), primary_key=True),
            sa.Column("policy_scope", sa.String(), primary_key=True),
            sa.Column("reason_code", sa.String(), primary_key=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("expires_at", sa.String(), nullable=False),
            sa.Column("execution_epoch", sa.String(), nullable=False),
            sa.Column("source_id", sa.String(), nullable=False),
            *issuance,
            _job_fk(table),
        )
    op.create_table(
        "cp_audit_head",
        sa.Column("singleton", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("segment", sa.Integer(), nullable=False),
        sa.Column("key_id", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        _singleton("cp_audit_head"),
    )
    op.create_table(
        "cp_event_cursor",
        sa.Column("singleton", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("storage_cursor", sa.Integer(), nullable=False),
        _singleton("cp_event_cursor"),
    )
    op.create_table(
        "cp_admission_control",
        sa.Column("singleton", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("blocked", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        _singleton("cp_admission_control"),
        sa.CheckConstraint("generation >= 0", name="ck_cp_admission_control_generation"),
        sa.CheckConstraint("blocked IN (0, 1)", name="ck_cp_admission_control_blocked"),
    )
    op.create_table(
        "cp_provider_selection",
        sa.Column("singleton", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("contract_json", sa.Text(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("selected_at", sa.String(), nullable=False),
        _singleton("cp_provider_selection"),
    )
    op.create_table(
        "cp_provider_jobs",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("contract_json", sa.Text(), nullable=False),
        sa.Column("registered_at", sa.String(), nullable=False),
        _job_fk("cp_provider_jobs"),
    )
    op.create_table(
        "cp_retained_forward",
        sa.Column("receipt_id", sa.String(), primary_key=True),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("source_sha256", sa.String(), nullable=False),
        sa.Column("source_key", sa.String(), nullable=False, unique=True),
        sa.Column("input_json", sa.Text(), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=False),
        sa.Column("receipt_sha256", sa.String(), nullable=False),
        sa.Column("after_json", sa.Text(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.CheckConstraint("status IN ('prepared', 'committed')", name="ck_cp_retained_forward_status"),
    )
    op.create_table(
        "cp_retained_head",
        sa.Column("singleton", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("rows_sha256", sa.String(), nullable=False),
        _singleton("cp_retained_head"),
    )
    op.create_table(
        "cp_legacy_import",
        sa.Column("singleton", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("source_digest", sa.String(), nullable=False),
        sa.Column("backup_path", sa.String(), nullable=False),
        sa.Column("backup_sha256", sa.String(), nullable=False),
        sa.Column("imported_at", sa.String(), nullable=False),
        sa.Column("producer", sa.String(), nullable=False),
        sa.Column("comparison_json", sa.Text(), nullable=False),
        _singleton("cp_legacy_import"),
    )
    op.create_table(
        "cp_legacy_rows",
        sa.Column("table_name", sa.String(), primary_key=True),
        sa.Column("source_key", sa.String(), primary_key=True),
        sa.Column("source_digest", sa.String(), nullable=False),
        sa.Column("row_sha256", sa.String(), nullable=False),
        sa.Column("row_json", sa.Text(), nullable=False),
    )
    op.create_table(
        "cp_legacy_budget",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("source_digest", sa.String(), nullable=False),
        sa.Column("executed_calls", sa.Integer(), nullable=False),
        sa.Column("destructive_calls", sa.Integer(), nullable=False),
        sa.Column("estimated_usd", sa.String(), nullable=True),
        sa.Column("spend_provenance", sa.String(), nullable=False),
    )
    op.create_table(
        "cp_legacy_grants",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("policy_id", sa.String(), nullable=False),
        sa.Column("reason_key", sa.String(), nullable=False),
        sa.Column("granted_at", sa.String(), nullable=False),
        sa.Column("expires_at", sa.String(), nullable=False),
        sa.Column("source_digest", sa.String(), nullable=False),
    )
    op.create_table(
        "cp_governance_merge",
        sa.Column("singleton", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("source_path", sa.String(), nullable=False),
        sa.Column("source_digest", sa.String(), nullable=False),
        sa.Column("merged_rows", sa.Integer(), nullable=False),
        sa.Column("orphaned_rows", sa.Integer(), nullable=False),
        sa.Column("merged_at", sa.String(), nullable=False),
        _singleton("cp_governance_merge"),
    )
    op.create_table(
        "cp_governance_orphans",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("row_json", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    # Lossy: ledger rows written after the merge are dropped with their tables.
    op.drop_index("cp_decision_job", table_name="cp_decision_outbox")
    for table in _TABLES:
        op.drop_table(table)
