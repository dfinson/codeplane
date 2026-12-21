"""Remove storage that only served backward compatibility.

* Drop the governance import and merge tables (``cp_legacy_*``,
  ``cp_governance_merge``, ``cp_governance_orphans``, ``cp_retained_*``) and the
  superseded ``cp_reason_grants`` table. No code reads them any more: the
  TraceForge ledger import and the one-time ``governance.db`` merge were
  removed, and reason grants live in ``cp_reason_grant_issuances``. The source
  ``governance.db`` file is left untouched.
* Drop ``integration_source_checkpoints.legacy_checkpoint_json``; the retired
  checkpoint conversion that read it is gone.
* Retype stored artifacts to the current vocabulary: ``session_snapshot``
  becomes ``custom`` and ``document`` agent logs become ``agent_log``.
* Move execution admission events from the ``["control", "legacy-admission"]``
  namespace to ``["control", "admission"]`` and recompute their deterministic
  event identities with the current seed.

Downgrade restores the schema and admission identities. Dropped table rows and
the original artifact types are not recoverable.
"""

import json
import uuid

import sqlalchemy as sa

from alembic import op

revision = "0101"
down_revision = "0100"
branch_labels = None
depends_on = None

_DROPPED_TABLES = (
    "cp_governance_orphans",
    "cp_governance_merge",
    "cp_legacy_grants",
    "cp_legacy_budget",
    "cp_legacy_rows",
    "cp_legacy_import",
    "cp_retained_head",
    "cp_retained_forward",
    "cp_reason_grants",
)
_ADMISSION_KINDS = (
    "execution.admission.declared",
    "execution.admission.abandoned",
    "execution.admission.start_reserved",
)
_OLD_NAMESPACE = ["control", "legacy-admission"]
_NEW_NAMESPACE = ["control", "admission"]
_OLD_SEED = "codeplane-legacy-admission-v1"
_NEW_SEED = "codeplane-admission-v1"


def _identity(seed: str, job_id: str, admission_id: str, kind: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([seed, job_id, admission_id, kind], separators=(",", ":"))))


def _rewrite_admissions(old_namespace: list[str], new_namespace: list[str], new_seed: str) -> None:
    bind = op.get_bind()
    kinds = sa.bindparam("kinds", expanding=True)
    rows = bind.execute(
        sa.text("SELECT id, job_id, kind, payload, event_metadata FROM events WHERE kind IN :kinds").bindparams(kinds),
        {"kinds": list(_ADMISSION_KINDS)},
    ).fetchall()
    for row_id, job_id, kind, payload_json, metadata_json in rows:
        metadata = json.loads(metadata_json or "{}")
        if metadata.get("namespace") != old_namespace:
            continue
        payload = json.loads(payload_json)
        admission_id = payload["id"] if kind == "execution.admission.declared" else payload["admission_id"]
        metadata["namespace"] = new_namespace
        bind.execute(
            sa.text("UPDATE events SET event_id = :event_id, event_metadata = :metadata WHERE id = :id"),
            {
                "event_id": _identity(new_seed, job_id, admission_id, kind),
                "metadata": json.dumps(metadata),
                "id": row_id,
            },
        )


def _job_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name=f"fk_{table}_job_id")


def _singleton(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint("singleton = 1", name=f"ck_{table}_singleton")


def upgrade() -> None:
    for table in _DROPPED_TABLES:
        op.drop_table(table)
    with op.batch_alter_table("integration_source_checkpoints") as batch:
        batch.drop_column("legacy_checkpoint_json")
    op.execute("UPDATE artifacts SET type = 'custom' WHERE type = 'session_snapshot'")
    op.execute("UPDATE artifacts SET type = 'agent_log' WHERE type = 'document' AND name LIKE '%agent.log'")
    _rewrite_admissions(_OLD_NAMESPACE, _NEW_NAMESPACE, _NEW_SEED)


def downgrade() -> None:
    _rewrite_admissions(_NEW_NAMESPACE, _OLD_NAMESPACE, _OLD_SEED)
    with op.batch_alter_table("integration_source_checkpoints") as batch:
        batch.add_column(sa.Column("legacy_checkpoint_json", sa.Text(), nullable=True))
    op.create_table(
        "cp_reason_grants",
        sa.Column("job_id", sa.String(), primary_key=True),
        sa.Column("policy_scope", sa.String(), primary_key=True),
        sa.Column("reason_code", sa.String(), primary_key=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("expires_at", sa.String(), nullable=False),
        sa.Column("execution_epoch", sa.String(), nullable=False),
        sa.Column("source_id", sa.String(), nullable=False),
        _job_fk("cp_reason_grants"),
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
