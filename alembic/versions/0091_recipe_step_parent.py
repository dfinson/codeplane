"""Record block nesting as a real self-reference on recipe step instances.

Child step instances that a block invocation materializes now carry
recipe_step_instances.parent_step_instance_id, pointing at the step instance
whose block attempt expanded them. step_path ("{caller}@{attempt}/{child}")
stays the display and uniqueness key.

Existing child rows are backfilled by parsing step_path: the parent is the
instance in the same run whose path is the scope prefix without its
"@{attempt}" suffix.
"""

import sqlalchemy as sa

from alembic import op

revision = "0091"
down_revision = "0090"
branch_labels = None
depends_on = None


def _parent_path(step_path: str) -> str | None:
    scope, separator, _child = step_path.rpartition("/")
    if not separator:
        return None
    caller, at, _number = scope.rpartition("@")
    return caller if at else None


def upgrade() -> None:
    with op.batch_alter_table("recipe_step_instances") as batch:
        batch.add_column(sa.Column("parent_step_instance_id", sa.String(), nullable=True))
        batch.create_foreign_key(
            "fk_recipe_step_instances_parent_step_instance_id",
            "recipe_step_instances",
            ["parent_step_instance_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index("ix_recipe_step_instances_parent_step_instance_id", ["parent_step_instance_id"])

    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT id, run_id, step_path FROM recipe_step_instances")).all()
    by_path = {(run_id, step_path): row_id for row_id, run_id, step_path in rows}
    for row_id, run_id, step_path in rows:
        parent_path = _parent_path(step_path)
        # A child whose caller row is missing keeps NULL: the link is
        # informational and step_path still records the scope.
        parent_id = by_path.get((run_id, parent_path)) if parent_path else None
        if parent_id is not None:
            connection.execute(
                sa.text("UPDATE recipe_step_instances SET parent_step_instance_id = :parent WHERE id = :id"),
                {"parent": parent_id, "id": row_id},
            )


def downgrade() -> None:
    with op.batch_alter_table("recipe_step_instances") as batch:
        batch.drop_index("ix_recipe_step_instances_parent_step_instance_id")
        batch.drop_constraint("fk_recipe_step_instances_parent_step_instance_id", type_="foreignkey")
        batch.drop_column("parent_step_instance_id")
