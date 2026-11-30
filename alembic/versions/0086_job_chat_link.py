"""Record which chat launched a job (jobs.chat_id -> chats.id)."""

import sqlalchemy as sa

from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # New nullable column, so there are no orphans to migrate. Existing jobs
    # never recorded their launching chat; they stay NULL.
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("chat_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_jobs_chat_id", "chats", ["chat_id"], ["id"], ondelete="SET NULL")
        batch.create_index("ix_jobs_chat_id", ["chat_id"])


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_index("ix_jobs_chat_id")
        batch.drop_constraint("fk_jobs_chat_id", type_="foreignkey")
        batch.drop_column("chat_id")
