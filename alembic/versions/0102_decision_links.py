"""Let a decision carry supporting links and a rendered note.

* ``decisions.links``: JSON list of ``{"label", "url"}`` the requester attaches so
  the person deciding can open the evidence (an artifact, a PR, a spec render).
* ``decisions.spec_note``: Markdown the requester wants shown with the question,
  such as the relevant excerpt of a specification.
"""

import sqlalchemy as sa

from alembic import op

revision = "0102"
down_revision = "0101"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("decisions", sa.Column("links", sa.Text(), nullable=False, server_default="[]"))
    op.add_column("decisions", sa.Column("spec_note", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("decisions") as batch:
        batch.drop_column("spec_note")
        batch.drop_column("links")
