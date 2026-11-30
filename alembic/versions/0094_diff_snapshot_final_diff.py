"""Store one final diff per job in diff_snapshots, removed with its job.

Final job diffs are now written to diff_snapshots whenever a job session ends
or merge resolution is about to remove the worktree. Each write replaces the
previous one, so job_id becomes unique and its foreign key cascades on job
deletion. The original 0001 constraint is unnamed, so the table is rebuilt
from an explicit definition instead of dropping the constraint by name.
"""

import sqlalchemy as sa

from alembic import op

revision = "0094"
down_revision = "0093"
branch_labels = None
depends_on = None


def _table(*constraints: sa.schema.SchemaItem) -> sa.Table:
    return sa.Table(
        "diff_snapshots",
        sa.MetaData(),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("diff_json", sa.Text(), nullable=False),
        *constraints,
    )


def upgrade() -> None:
    # job_id is NOT NULL and a diff snapshot is meaningless without its job,
    # so orphaned snapshots are deleted rather than kept.
    op.execute("DELETE FROM diff_snapshots WHERE job_id NOT IN (SELECT id FROM jobs)")
    # Only the newest snapshot of a job is its final diff; older ones are superseded.
    op.execute(
        """
        DELETE FROM diff_snapshots WHERE id NOT IN (
            SELECT id FROM (
                SELECT id, ROW_NUMBER() OVER (
                    PARTITION BY job_id ORDER BY snapshot_at DESC, id DESC
                ) AS rn
                FROM diff_snapshots
            ) WHERE rn = 1
        )
        """
    )
    new_table = _table(
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name="fk_diff_snapshots_job_id", ondelete="CASCADE"),
        sa.UniqueConstraint("job_id", name="uq_diff_snapshots_job_id"),
    )
    with op.batch_alter_table("diff_snapshots", copy_from=new_table, recreate="always"):
        pass


def downgrade() -> None:
    old_table = _table(
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"]),
        sa.Index("idx_diff_snapshots_job_id", "job_id"),
    )
    with op.batch_alter_table("diff_snapshots", copy_from=old_table, recreate="always"):
        pass
