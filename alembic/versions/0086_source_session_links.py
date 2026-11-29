"""Record which external source sessions created which CodePlane jobs and chats."""

import sqlalchemy as sa

from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "source_session_links",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("source_system", sa.String(), nullable=False),
        sa.Column("source_id", sa.String(), nullable=False),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=True),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("source_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("transcript_records", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("transcript_prefix_sha256", sa.String(64), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source_system", "source_id", "target_kind", name="uq_source_session_links_source"),
    )
    op.create_index("ix_source_session_links_job_id", "source_session_links", ["job_id"])
    op.create_index("ix_source_session_links_run_id", "source_session_links", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_source_session_links_run_id", table_name="source_session_links")
    op.drop_index("ix_source_session_links_job_id", table_name="source_session_links")
    op.drop_table("source_session_links")
