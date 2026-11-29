"""Make recipe, trail and artifact references real foreign keys, and persist
the sidecar template a secondary session was launched from.

* recipe_step_instances.current_attempt_id -> recipe_attempts.id. It cycles
  with recipe_attempts.step_instance_id (the claim stamps the new attempt id
  before inserting the attempt), so the constraint is DEFERRABLE INITIALLY
  DEFERRED and SQLite checks it at commit.
* artifacts.step_id, trail_nodes.step_id -> steps.id.
* trail_nodes.parent_id and trail_nodes.supersedes -> trail_nodes.id.
* secondary_sessions.sidecar_template_id -> sidecar_templates.id (new column).
"""

import sqlalchemy as sa

from alembic import op

revision = "0090"
down_revision = "0089"
branch_labels = None
depends_on = None

_TRAIL_FKS = (
    ("parent_id", "trail_nodes"),
    ("step_id", "steps"),
    ("supersedes", "trail_nodes"),
)


def _null_orphans(table: str, column: str, parent: str) -> None:
    op.execute(
        f"UPDATE {table} SET {column} = NULL WHERE {column} IS NOT NULL AND {column} NOT IN (SELECT id FROM {parent})"
    )


def upgrade() -> None:
    # Every column is nullable and each row stays meaningful without the
    # referenced row: a step instance without a live attempt is simply not
    # running, artifacts and trail nodes still belong to their job, and a
    # dangling parent/supersedes edge carries no information. So orphans
    # become NULL rather than deleting rows.
    _null_orphans("recipe_step_instances", "current_attempt_id", "recipe_attempts")
    _null_orphans("artifacts", "step_id", "steps")
    for column, parent in _TRAIL_FKS:
        _null_orphans("trail_nodes", column, parent)

    with op.batch_alter_table("recipe_step_instances") as batch:
        batch.create_foreign_key(
            "fk_recipe_step_instances_current_attempt_id",
            "recipe_attempts",
            ["current_attempt_id"],
            ["id"],
            ondelete="SET NULL",
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_index("ix_recipe_step_instances_current_attempt_id", ["current_attempt_id"])

    with op.batch_alter_table("artifacts") as batch:
        batch.create_foreign_key("fk_artifacts_step_id", "steps", ["step_id"], ["id"], ondelete="SET NULL")
        batch.create_index("ix_artifacts_step_id", ["step_id"])

    with op.batch_alter_table("trail_nodes") as batch:
        for column, parent in _TRAIL_FKS:
            batch.create_foreign_key(f"fk_trail_nodes_{column}", parent, [column], ["id"], ondelete="SET NULL")
        # parent_id is already covered by ix_trail_nodes_parent.
        batch.create_index("ix_trail_nodes_step_id", ["step_id"])
        batch.create_index("ix_trail_nodes_supersedes", ["supersedes"])

    # Existing sessions predate template tracking; they stay NULL.
    with op.batch_alter_table("secondary_sessions") as batch:
        batch.add_column(sa.Column("sidecar_template_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key(
            "fk_secondary_sessions_sidecar_template_id",
            "sidecar_templates",
            ["sidecar_template_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index("ix_secondary_sessions_sidecar_template_id", ["sidecar_template_id"])


def downgrade() -> None:
    with op.batch_alter_table("secondary_sessions") as batch:
        batch.drop_index("ix_secondary_sessions_sidecar_template_id")
        batch.drop_constraint("fk_secondary_sessions_sidecar_template_id", type_="foreignkey")
        batch.drop_column("sidecar_template_id")

    with op.batch_alter_table("trail_nodes") as batch:
        batch.drop_index("ix_trail_nodes_supersedes")
        batch.drop_index("ix_trail_nodes_step_id")
        for column, _parent in _TRAIL_FKS:
            batch.drop_constraint(f"fk_trail_nodes_{column}", type_="foreignkey")

    with op.batch_alter_table("artifacts") as batch:
        batch.drop_index("ix_artifacts_step_id")
        batch.drop_constraint("fk_artifacts_step_id", type_="foreignkey")

    with op.batch_alter_table("recipe_step_instances") as batch:
        batch.drop_index("ix_recipe_step_instances_current_attempt_id")
        batch.drop_constraint("fk_recipe_step_instances_current_attempt_id", type_="foreignkey")
