"""Execution profiles, coordinator sessions and PR status; chats are removed.

Jobs gain ``role`` (worker or coordinator), ``agent`` (the provider agent the
session runs as), the profile revision they launched with, and PR status read
back from the hosting platform. A project has at most one active coordinator.

Chats are deleted outright: ``chats``, ``chat_messages`` and ``jobs.chat_id``.
Jobs launched from a chat keep running; only the back-reference goes.
Downgrading recreates the chat schema empty; deleted chat rows are not restored.
"""

import sqlalchemy as sa

from alembic import op

revision = "0100"
down_revision = "0099"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_profiles",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        sa.Column("builtin", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("latest_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ux_execution_profiles_default",
        "execution_profiles",
        ["is_default"],
        unique=True,
        sqlite_where=sa.text("is_default = 1"),
    )
    op.create_table(
        "execution_profile_revisions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "profile_id",
            sa.String(),
            sa.ForeignKey("execution_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("spec_json", sa.Text(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("profile_id", "revision", name="uq_execution_profile_revision"),
    )

    op.drop_index("ix_jobs_chat_id", table_name="jobs")
    with op.batch_alter_table("jobs", recreate="always") as batch:
        batch.drop_constraint("fk_jobs_chat_id", type_="foreignkey")
        batch.drop_column("chat_id")
        batch.add_column(sa.Column("role", sa.String(), nullable=False, server_default="worker"))
        batch.add_column(sa.Column("agent", sa.String(), nullable=True))
        batch.add_column(sa.Column("profile_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("profile_revision_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_jobs_profile_id", "execution_profiles", ["profile_id"], ["id"])
        batch.create_foreign_key(
            "fk_jobs_profile_revision_id", "execution_profile_revisions", ["profile_revision_id"], ["id"]
        )
        batch.add_column(sa.Column("pr_state", sa.String(), nullable=True))
        batch.add_column(sa.Column("pr_checks", sa.String(), nullable=True))
        batch.add_column(sa.Column("pr_review_decision", sa.String(), nullable=True))
        batch.add_column(sa.Column("pr_checked_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_check_constraint("ck_jobs_role", "role IN ('worker','coordinator')")
    op.create_index(
        "ux_jobs_active_coordinator",
        "jobs",
        ["project_id"],
        unique=True,
        sqlite_where=sa.text("role = 'coordinator' AND state NOT IN ('completed','failed','canceled')"),
    )

    op.drop_index("ix_chat_messages_chat_id", table_name="chat_messages")
    op.drop_table("chat_messages")
    op.drop_index("ix_chats_task_link_id", table_name="chats")
    op.drop_index("ix_chats_project_id", table_name="chats")
    op.drop_table("chats")


def downgrade() -> None:
    # Chat rows are not restored: 0100 deleted them. The schema returns empty.
    op.create_table(
        "chats",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", name="fk_chats_project_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),
        sa.Column(
            "task_link_id",
            sa.String(),
            sa.ForeignKey("task_links.id", name="fk_chats_task_link_id_task_links"),
            nullable=True,
        ),
    )
    op.create_index("ix_chats_project_id", "chats", ["project_id"])
    op.create_index("ix_chats_task_link_id", "chats", ["task_link_id"])
    op.create_table(
        "chat_messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("chat_id", sa.String(36), sa.ForeignKey("chats.id"), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_chat_messages_chat_id", "chat_messages", ["chat_id"])

    op.drop_index("ux_jobs_active_coordinator", table_name="jobs")
    with op.batch_alter_table("jobs", recreate="always") as batch:
        batch.drop_constraint("ck_jobs_role", type_="check")
        batch.drop_constraint("fk_jobs_profile_revision_id", type_="foreignkey")
        batch.drop_constraint("fk_jobs_profile_id", type_="foreignkey")
        for column in (
            "pr_checked_at",
            "pr_review_decision",
            "pr_checks",
            "pr_state",
            "profile_revision_id",
            "profile_id",
            "agent",
            "role",
        ):
            batch.drop_column(column)
        batch.add_column(sa.Column("chat_id", sa.String(), nullable=True))
        batch.create_foreign_key("fk_jobs_chat_id", "chats", ["chat_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_jobs_chat_id", "jobs", ["chat_id"])

    op.drop_table("execution_profile_revisions")
    op.drop_index("ux_execution_profiles_default", table_name="execution_profiles")
    op.drop_table("execution_profiles")
