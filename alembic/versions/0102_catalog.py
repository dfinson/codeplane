"""Catalog of marketplaces and libraries, their items, approvals and project enablement.

Installs stay in the vendors' own directories. These tables hold what
CodePlane discovered, the content each approval covers, per-hook decisions and
which items each project enables. Allowlist enforcement starts off.
"""

import sqlalchemy as sa

from alembic import op

revision = "0102"
down_revision = "0101"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enforce_allowlist", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.create_table(
        "catalog_sources",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("pinned_ref", sa.String(), nullable=True),
        sa.Column("resolved_ref", sa.String(), nullable=True),
        sa.Column("local_path", sa.Text(), nullable=True),
        sa.Column("allowlisted", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(), nullable=False, server_default="new"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('copilot_marketplace','claude_marketplace','git_library','local')",
            name="ck_catalog_sources_kind",
        ),
    )
    op.create_table(
        "catalog_items",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "source_id",
            sa.String(),
            sa.ForeignKey("catalog_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("version", sa.String(), nullable=True),
        sa.Column("sdks_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("path", sa.Text(), nullable=True),
        sa.Column("content_sha", sa.String(64), nullable=True),
        sa.Column("capabilities_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("files_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("installed", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("install_log", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source_id", "kind", "name", name="uq_catalog_item_name"),
        sa.CheckConstraint("kind IN ('plugin','skill','agent','mcp_server')", name="ck_catalog_items_kind"),
    )
    op.create_index("ix_catalog_items_source_id", "catalog_items", ["source_id"])
    op.create_table(
        "catalog_approvals",
        sa.Column(
            "item_id",
            sa.String(),
            sa.ForeignKey("catalog_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("content_sha", sa.String(64), nullable=False),
        sa.Column("capabilities_json", sa.Text(), nullable=False),
        sa.Column("files_json", sa.Text(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "catalog_hook_approvals",
        sa.Column(
            "item_id",
            sa.String(),
            sa.ForeignKey("catalog_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("hook_key", sa.String(64), primary_key=True),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("matcher", sa.Text(), nullable=False, server_default=""),
        sa.Column("command", sa.Text(), nullable=False),
        sa.Column("content_sha", sa.String(64), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("decision IN ('approved','denied')", name="ck_catalog_hook_decision"),
    )
    op.create_table(
        "project_catalog_items",
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "item_id",
            sa.String(),
            sa.ForeignKey("catalog_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("project_catalog_items")
    op.drop_table("catalog_hook_approvals")
    op.drop_table("catalog_approvals")
    op.drop_index("ix_catalog_items_source_id", table_name="catalog_items")
    op.drop_table("catalog_items")
    op.drop_table("catalog_sources")
    op.drop_table("catalog_settings")
