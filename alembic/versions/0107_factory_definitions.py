"""Cache observational workflow definitions with their Catalog source."""

import sqlalchemy as sa

from alembic import op

revision = "0107"
down_revision = "0106"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("catalog_sources", sa.Column("factory_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("catalog_sources", "factory_json")
