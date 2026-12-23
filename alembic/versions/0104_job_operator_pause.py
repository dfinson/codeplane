"""Persist the operator's pause on a job.

``jobs.operator_paused_at`` is set when the operator pauses a job and cleared when
the operator resumes it. A session that ends while the job is paused no longer
drops the pause, so answering a question cannot restart the agent with tools enabled.
"""

import sqlalchemy as sa

from alembic import op

revision = "0104"
down_revision = "0103"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("operator_paused_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("operator_paused_at")
