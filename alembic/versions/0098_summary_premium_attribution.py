"""Mark summary premium counters recorded against the session that consumed them.

Older Copilot shutdown writes added every session's premium requests to the
primary Job row, including scout sessions. Those historical counters stay as
they are but remain unattributed, so role-specific usage can exclude them.
"""

import sqlalchemy as sa

from alembic import op

revision = "0098"
down_revision = "0097"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "job_telemetry_summary",
        sa.Column("premium_attributed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("job_telemetry_summary", "premium_attributed")
