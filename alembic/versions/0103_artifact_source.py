"""Record which collector produced an artifact.

``artifacts.source`` is ``"workspace"`` for files copied from
``.codeplane/artifacts/`` and ``"session"`` for files from the agent's
session-state folder. Each collector upserts only its own rows, so a session
``report.pdf`` no longer overwrites a workspace ``report.pdf``. Older rows stay
NULL and are matched by the kind each collector used to produce.
"""

import sqlalchemy as sa

from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("source", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("artifacts") as batch:
        batch.drop_column("source")
