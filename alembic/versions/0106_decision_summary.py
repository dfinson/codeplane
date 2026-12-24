"""Store the sidecar's plain-language summary of an approval request.

* ``decisions.summary``: one or two sentences the utility model writes after the
  request is raised. Null until written, and null when every attempt failed.
"""

import sqlalchemy as sa

from alembic import op

revision = "0106"
down_revision = "0105"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("decisions", sa.Column("summary", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("decisions") as batch:
        batch.drop_column("summary")
