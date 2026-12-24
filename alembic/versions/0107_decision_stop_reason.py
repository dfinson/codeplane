"""Store the sidecar's plain-language explanation of why policy stopped an action.

* ``decisions.stop_reason``: written by the utility model from the structured policy
  trigger (the rule and the conditions that fired). Null when the request carries no
  policy trigger or every attempt failed.
"""

import sqlalchemy as sa

from alembic import op

revision = "0107"
down_revision = "0106"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("decisions", sa.Column("stop_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("decisions") as batch:
        batch.drop_column("stop_reason")
