"""Store policies the user writes in plain English.

* ``user_policies``: one row per policy at global, project or job scope. The
  sidecar compiles the English into Agent Governance Toolkit rules
  (``rules_json``) and a plain-English readback the user approved.
"""

import sqlalchemy as sa

from alembic import op

revision = "0108"
down_revision = "0107"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_policies",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("scope_id", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("readback", sa.Text(), nullable=False),
        sa.Column("rules_json", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_policies_scope", "user_policies", ["scope", "scope_id"])


def downgrade() -> None:
    op.drop_index("ix_user_policies_scope", table_name="user_policies")
    op.drop_table("user_policies")
