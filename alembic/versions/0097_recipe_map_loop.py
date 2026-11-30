"""Record map and loop iteration identity on recipe step instances.

Map and loop steps materialize one child step instance per iteration. Each
child links to the expanding instance through the existing
parent_step_instance_id self-reference (added in 0091) and now also records
iteration_index (zero-based position) and iteration_key (the map item key,
or the string form of the index). Both stay NULL outside iterations.
"""

import sqlalchemy as sa

from alembic import op

revision = "0097"
down_revision = "0096"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("recipe_step_instances") as batch:
        batch.add_column(sa.Column("iteration_index", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("iteration_key", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("recipe_step_instances") as batch:
        batch.drop_column("iteration_key")
        batch.drop_column("iteration_index")
