"""Inline review comments on a job's diff.

* New table review_comments, CASCADE with the job. A comment anchors to a
  file, optionally to a hunk (the stable ``hunk_key`` of DiffHunkModel) and a
  line range on one side of it. Replies point at their thread's root comment
  and are deleted with it; resolution is tracked on the root.
"""

import sqlalchemy as sa

from alembic import op

revision = "0095"
down_revision = "0094"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "review_comments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("file_path", sa.String(), nullable=False),
        sa.Column("hunk_key", sa.String(), nullable=True),
        sa.Column("side", sa.String(), nullable=False, server_default="new"),
        sa.Column("line", sa.Integer(), nullable=True),
        sa.Column("end_line", sa.Integer(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("author", sa.String(), nullable=False, server_default="operator"),
        sa.Column("parent_comment_id", sa.String(), nullable=True),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name="fk_review_comments_job_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["parent_comment_id"],
            ["review_comments.id"],
            name="fk_review_comments_parent_comment_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("side IN ('new', 'old')", name="ck_review_comments_side"),
        sa.CheckConstraint("line IS NULL OR line >= 1", name="ck_review_comments_line"),
        sa.CheckConstraint(
            "end_line IS NULL OR (line IS NOT NULL AND end_line >= line)",
            name="ck_review_comments_end_line",
        ),
        sa.CheckConstraint("length(body) > 0", name="ck_review_comments_body"),
    )
    op.create_index("ix_review_comments_job_id_file_path", "review_comments", ["job_id", "file_path"])
    op.create_index("ix_review_comments_parent_comment_id", "review_comments", ["parent_comment_id"])


def downgrade() -> None:
    op.drop_index("ix_review_comments_parent_comment_id", table_name="review_comments")
    op.drop_index("ix_review_comments_job_id_file_path", table_name="review_comments")
    op.drop_table("review_comments")
