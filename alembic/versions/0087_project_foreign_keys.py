"""Make chats.project_id and tracker_links.project_id real foreign keys to projects."""

from alembic import op

revision = "0087"
down_revision = "0086"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # chats.project_id is nullable and a Chat stays useful without a Project
    # (it is settled again on the next launch/attach), so orphans become NULL.
    op.execute(
        "UPDATE chats SET project_id = NULL "
        "WHERE project_id IS NOT NULL AND project_id NOT IN (SELECT id FROM projects)"
    )

    # tracker_links.project_id is NOT NULL and a link only exists to attach a
    # Credential to a Project, so a link whose Project is gone is meaningless
    # and is deleted. Migrations run with foreign_keys=OFF, so the dependents'
    # declared actions (SET NULL / CASCADE) are applied by hand first.
    orphan_links = "SELECT id FROM tracker_links WHERE project_id NOT IN (SELECT id FROM projects)"
    op.execute(f"UPDATE task_links SET tracker_link_id = NULL WHERE tracker_link_id IN ({orphan_links})")
    op.execute(f"UPDATE tracker_operations SET tracker_link_id = NULL WHERE tracker_link_id IN ({orphan_links})")
    op.execute(f"DELETE FROM tracker_summaries WHERE tracker_link_id IN ({orphan_links})")
    op.execute(f"DELETE FROM tracker_links WHERE id IN ({orphan_links})")

    with op.batch_alter_table("chats") as batch:
        batch.create_foreign_key("fk_chats_project_id", "projects", ["project_id"], ["id"], ondelete="SET NULL")
    with op.batch_alter_table("tracker_links") as batch:
        batch.create_foreign_key("fk_tracker_links_project_id", "projects", ["project_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_tracker_links_project_id", ["project_id"])


def downgrade() -> None:
    with op.batch_alter_table("tracker_links") as batch:
        batch.drop_index("ix_tracker_links_project_id")
        batch.drop_constraint("fk_tracker_links_project_id", type_="foreignkey")
    with op.batch_alter_table("chats") as batch:
        batch.drop_constraint("fk_chats_project_id", type_="foreignkey")
