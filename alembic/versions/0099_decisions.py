"""Rename approvals to decisions and record who asked, who answered and how.

Every historic row gets ``requested_by = 'legacy:unknown'``; only resolved rows
get ``resolved_by = 'legacy:unknown'`` so open rows are never shown as answered.
``project_id`` is copied from the owning Job. Rows bound to a recipe gate become
``workflow_gate`` decisions and plan-mode rows become ``plan_review`` judgment
decisions. Gate bindings and tracker operations rename their references to
``decision_id`` (and ``decision_ref`` / ``decision_snapshot``).
"""

import sqlalchemy as sa

from alembic import op

revision = "0099"
down_revision = "0098"
branch_labels = None
depends_on = None


_KIND_CHECK = "kind IN ('tool_approval', 'workflow_gate', 'plan_review', 'question')"
_CATEGORY_CHECK = "category IN ('authorization', 'judgment', 'outside')"


def upgrade() -> None:
    # project_id comes from the owning Job and becomes NOT NULL, so approvals
    # whose Job is gone are deleted. Migrations run with foreign_keys=OFF, so
    # their dependents are handled by hand first: a gate binding exists only
    # for its approval (deleted), a tracker operation keeps its history (SET NULL).
    orphans = "SELECT id FROM approvals WHERE job_id NOT IN (SELECT id FROM jobs)"
    op.execute(f"DELETE FROM recipe_gate_bindings WHERE approval_id IN ({orphans})")
    op.execute(f"UPDATE tracker_operations SET approval_id = NULL WHERE approval_id IN ({orphans})")
    op.execute(f"DELETE FROM approvals WHERE id IN ({orphans})")

    op.drop_index("idx_approvals_job_resolved", table_name="approvals")
    op.drop_index("ix_approvals_job_id", table_name="approvals")
    op.rename_table("approvals", "decisions")

    op.add_column("decisions", sa.Column("kind", sa.String(), nullable=False, server_default="tool_approval"))
    op.add_column("decisions", sa.Column("project_id", sa.String(), nullable=True))
    op.add_column("decisions", sa.Column("category", sa.String(), nullable=False, server_default="authorization"))
    op.add_column("decisions", sa.Column("question", sa.Text(), nullable=True))
    op.add_column("decisions", sa.Column("why", sa.Text(), nullable=True))
    op.add_column("decisions", sa.Column("recommendation", sa.Text(), nullable=True))
    op.add_column("decisions", sa.Column("alternatives", sa.Text(), nullable=False, server_default="[]"))
    op.add_column("decisions", sa.Column("binding", sa.Text(), nullable=True))
    op.add_column("decisions", sa.Column("requested_by", sa.String(), nullable=True))
    op.add_column("decisions", sa.Column("resolved_by", sa.String(), nullable=True))
    op.add_column("decisions", sa.Column("resolution_channel", sa.String(), nullable=True))
    op.add_column("decisions", sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True))

    op.execute("UPDATE decisions SET project_id = (SELECT jobs.project_id FROM jobs WHERE jobs.id = decisions.job_id)")
    op.execute("UPDATE decisions SET requested_by = 'legacy:unknown'")
    op.execute("UPDATE decisions SET resolved_by = 'legacy:unknown' WHERE resolution IS NOT NULL")
    op.execute("UPDATE decisions SET kind = 'workflow_gate' WHERE id IN (SELECT approval_id FROM recipe_gate_bindings)")
    op.execute(
        "UPDATE decisions SET kind = 'plan_review', category = 'judgment' WHERE proposed_action = 'execute_plan'"
    )

    with op.batch_alter_table("decisions", recreate="always") as batch:
        batch.alter_column("project_id", existing_type=sa.String(), nullable=False)
        batch.alter_column("requested_by", existing_type=sa.String(), nullable=False)
        batch.create_check_constraint("ck_decisions_kind", _KIND_CHECK)
        batch.create_check_constraint("ck_decisions_category", _CATEGORY_CHECK)

    op.create_index("ix_decisions_job_id", "decisions", ["job_id"])
    op.create_index("idx_decisions_job_resolved", "decisions", ["job_id", "resolved_at"])
    op.create_index("ix_decisions_project_id", "decisions", ["project_id"])

    op.execute("ALTER TABLE recipe_gate_bindings RENAME COLUMN approval_id TO decision_id")

    op.drop_index("ix_tracker_operations_approval_id", table_name="tracker_operations")
    op.execute("ALTER TABLE tracker_operations RENAME COLUMN approval_id TO decision_id")
    op.execute("ALTER TABLE tracker_operations RENAME COLUMN approval_ref TO decision_ref")
    op.execute("ALTER TABLE tracker_operations RENAME COLUMN approval_snapshot TO decision_snapshot")
    op.create_index("ix_tracker_operations_decision_id", "tracker_operations", ["decision_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_tracker_operations_decision_id", table_name="tracker_operations")
    op.execute("ALTER TABLE tracker_operations RENAME COLUMN decision_snapshot TO approval_snapshot")
    op.execute("ALTER TABLE tracker_operations RENAME COLUMN decision_ref TO approval_ref")
    op.execute("ALTER TABLE tracker_operations RENAME COLUMN decision_id TO approval_id")
    op.create_index("ix_tracker_operations_approval_id", "tracker_operations", ["approval_id"], unique=True)

    op.execute("ALTER TABLE recipe_gate_bindings RENAME COLUMN decision_id TO approval_id")

    op.drop_index("ix_decisions_project_id", table_name="decisions")
    op.drop_index("idx_decisions_job_resolved", table_name="decisions")
    op.drop_index("ix_decisions_job_id", table_name="decisions")

    with op.batch_alter_table("decisions", recreate="always") as batch:
        batch.drop_constraint("ck_decisions_category", type_="check")
        batch.drop_constraint("ck_decisions_kind", type_="check")
        for column in (
            "applied_at",
            "resolution_channel",
            "resolved_by",
            "requested_by",
            "binding",
            "alternatives",
            "recommendation",
            "why",
            "question",
            "category",
            "project_id",
            "kind",
        ):
            batch.drop_column(column)

    op.rename_table("decisions", "approvals")
    op.create_index("ix_approvals_job_id", "approvals", ["job_id"])
    op.create_index("idx_approvals_job_resolved", "approvals", ["job_id", "resolved_at"])
