"""Version job stories instead of caching one overwritable string.

* New table job_story_versions (append-only, numbered per job, unique
  (job_id, version), CASCADE with the job). The highest version is the
  current story; regeneration appends a new version.
* Existing jobs.story_text values become version 1 of their job's story.
* jobs.story_text is dropped; jobs.story_refresh_requested_at replaces the
  old "NULL it to regenerate" protocol and marks a story stale.
"""

import uuid

import sqlalchemy as sa

from alembic import op

revision = "0093"
down_revision = "0092"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job_story_versions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("story_json", sa.Text(), nullable=False),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name="fk_job_story_versions_job_id", ondelete="CASCADE"),
        sa.UniqueConstraint("job_id", "version", name="uq_job_story_versions_job_id_version"),
        sa.CheckConstraint("version >= 1", name="ck_job_story_versions_version"),
        sa.CheckConstraint("json_valid(story_json)", name="ck_job_story_versions_story_json"),
    )

    # Carry every cached story over as version 1. Malformed cached JSON would
    # never have rendered (the reader discarded it and regenerated), so it is
    # dropped rather than copied; the drain loop regenerates those jobs.
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, story_text, COALESCE(completed_at, updated_at, created_at) "
            "FROM jobs WHERE story_text IS NOT NULL AND json_valid(story_text)"
        )
    ).fetchall()
    for job_id, story_text, created_at in rows:
        conn.execute(
            sa.text(
                "INSERT INTO job_story_versions (id, job_id, version, story_json, model, created_at) "
                "VALUES (:id, :job_id, 1, :story, NULL, :created_at)"
            ),
            {"id": str(uuid.uuid4()), "job_id": job_id, "story": story_text, "created_at": created_at},
        )

    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("story_refresh_requested_at", sa.DateTime(timezone=True), nullable=True))
        batch.drop_column("story_text")


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("story_text", sa.Text(), nullable=True))

    # Keep only the current story. A pending refresh request becomes the old
    # NULL-to-regenerate signal.
    op.execute(
        "UPDATE jobs SET story_text = ("
        "SELECT v.story_json FROM job_story_versions v WHERE v.job_id = jobs.id "
        "ORDER BY v.version DESC LIMIT 1"
        ") WHERE story_refresh_requested_at IS NULL"
    )

    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("story_refresh_requested_at")

    op.drop_table("job_story_versions")
