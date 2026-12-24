"""Store each plain-English policy as the Cedar policy set the sidecar wrote.

* ``user_policies.cedar``: the validated Cedar text that is evaluated at runtime.
  ``rules_json`` stays as the per-rule summary derived from its annotations.
"""

import sqlalchemy as sa

from alembic import op

revision = "0109"
down_revision = "0108"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("user_policies") as batch:
        batch.add_column(sa.Column("cedar", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("user_policies") as batch:
        batch.drop_column("cedar")
