"""Drop the never-written recipe_reviews table.

Recipe reviews are recorded only as ``review.recorded`` domain events
(backend/services/recipe/review_service.py, backend/persistence/review_repo.py).
The table created in 0076 was never written or read, so keeping it would
suggest a second, always-empty source of truth.
"""

import sqlalchemy as sa

from alembic import op

revision = "0090"
down_revision = "0089"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("recipe_reviews")


def downgrade() -> None:
    op.create_table(
        "recipe_reviews",
        sa.Column("sequence", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("id", sa.String(), nullable=False, unique=True),
        sa.Column("run_id", sa.String(), sa.ForeignKey("recipe_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("code_ref_json", sa.Text(), nullable=False),
        sa.Column("evidence_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("run_id", "idempotency_key", name="uq_recipe_review_request"),
    )
