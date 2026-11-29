"""Make peer_messages attempt ids real foreign keys to recipe_attempts.

recipient_execution_token stays a plain string: it names either a recipe
attempt execution or a primary Job's in-memory agent session, which is never
persisted, so it has no single parent table.
"""

from alembic import op

revision = "0089"
down_revision = "0088"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Both columns are nullable and a receipt stays meaningful (it is delivery
    # evidence between two Jobs) after its attempt is gone, so orphans become NULL.
    for column in ("recipient_attempt_id", "sender_attempt_id"):
        op.execute(
            f"UPDATE peer_messages SET {column} = NULL "
            f"WHERE {column} IS NOT NULL AND {column} NOT IN (SELECT id FROM recipe_attempts)"
        )
    with op.batch_alter_table("peer_messages") as batch:
        for column in ("recipient_attempt_id", "sender_attempt_id"):
            batch.create_foreign_key(
                f"fk_peer_messages_{column}", "recipe_attempts", [column], ["id"], ondelete="SET NULL"
            )
            batch.create_index(f"ix_peer_messages_{column}", [column])


def downgrade() -> None:
    with op.batch_alter_table("peer_messages") as batch:
        for column in ("recipient_attempt_id", "sender_attempt_id"):
            batch.drop_index(f"ix_peer_messages_{column}")
            batch.drop_constraint(f"fk_peer_messages_{column}", type_="foreignkey")
