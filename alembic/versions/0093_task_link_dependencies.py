"""Normalize TaskLink dependencies into task_link_dependencies and enforce
the remaining free-form task_links fields.

* task_links.depends_on (a JSON list of "{repo_path}::{story_node_id}" keys)
  becomes task_link_dependencies rows: composite FKs over
  (project_id, task_link_id) and (project_id, depends_on_task_link_id) to
  task_links(project_id, id), ON DELETE CASCADE, no self-edges, declared
  order kept in ``position``.
* task_links gets UNIQUE (project_id, id) as the composite FK target, plus
  CHECKs on state, non-blank story_node_id/epic_id and output_routes being a
  JSON array. Route values are validated by TaskLinkRepository because SQLite
  CHECK constraints cannot run the json_each subquery needed to inspect them.
"""

import json

import sqlalchemy as sa

from alembic import op

revision = "0093"
down_revision = "0092"
branch_labels = None
depends_on = None

_STATES = ("waiting", "ready", "starting", "running", "completed", "failed")
_ROUTES = ("tracker_write",)


def _normalize_task_links() -> None:
    states = ", ".join(f"'{state}'" for state in _STATES)
    # Unknown states cannot be mapped to a lifecycle step; the coordinator
    # reconciles waiting/running rows from dependency and job state on read.
    op.execute(
        f"UPDATE task_links SET state = CASE WHEN job_id IS NULL THEN 'waiting' ELSE 'running' END "
        f"WHERE state NOT IN ({states})"
    )
    # A blank identifier carries no identity; NULL is the defined "absent" value.
    op.execute("UPDATE task_links SET story_node_id = NULL WHERE trim(story_node_id) = ''")
    op.execute("UPDATE task_links SET epic_id = NULL WHERE trim(epic_id) = ''")

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, output_routes FROM task_links")).all()
    for task_link_id, raw in rows:
        try:
            parsed = json.loads(raw) if raw else []
        except ValueError:
            parsed = []
        # Only known route names have an effect; anything else was inert.
        routes = [route for route in _ROUTES if isinstance(parsed, list) and route in parsed]
        normalized = json.dumps(routes)
        if normalized != raw:
            bind.execute(
                sa.text("UPDATE task_links SET output_routes = :routes WHERE id = :id"),
                {"routes": normalized, "id": task_link_id},
            )


def _collect_edges() -> list[dict[str, object]]:
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, project_id, repo_path, story_node_id, depends_on FROM task_links")).all()
    by_key = {
        (project_id, f"{repo_path}::{story_node_id}"): task_link_id
        for task_link_id, project_id, repo_path, story_node_id, _ in rows
        if story_node_id is not None
    }
    edges: list[dict[str, object]] = []
    for task_link_id, project_id, _repo_path, _story_node_id, raw in rows:
        try:
            keys = json.loads(raw) if raw else []
        except ValueError:
            keys = []
        if not isinstance(keys, list):
            keys = []
        resolved: list[str] = []
        for key in keys:
            target = by_key.get((project_id, str(key)))
            # A key that names no TaskLink in the same project, or the row
            # itself, never gated anything reachable: the coordinator treated
            # it as permanently unsatisfied. Dropping it is the only way to
            # store the edge set under real FKs; affected rows re-evaluate as
            # ready on the next refresh.
            if target is None or target == task_link_id or target in resolved:
                continue
            resolved.append(target)
        edges.extend(
            {
                "task_link_id": task_link_id,
                "depends_on_task_link_id": target,
                "project_id": project_id,
                "position": position,
            }
            for position, target in enumerate(resolved)
        )
    return edges


def upgrade() -> None:
    _normalize_task_links()
    edges = _collect_edges()

    with op.batch_alter_table("task_links", recreate="always") as batch:
        batch.create_unique_constraint("uq_task_links_project_id_id", ["project_id", "id"])
        batch.create_check_constraint(
            "ck_task_links_state",
            "state IN ('waiting','ready','starting','running','completed','failed')",
        )
        batch.create_check_constraint(
            "ck_task_links_story_node_id",
            "story_node_id IS NULL OR length(trim(story_node_id)) > 0",
        )
        batch.create_check_constraint("ck_task_links_epic_id", "epic_id IS NULL OR length(trim(epic_id)) > 0")
        batch.create_check_constraint(
            "ck_task_links_output_routes",
            "json_valid(output_routes) AND json_type(output_routes) = 'array'",
        )
        batch.drop_column("depends_on")

    dependencies = op.create_table(
        "task_link_dependencies",
        sa.Column("task_link_id", sa.String(), primary_key=True),
        sa.Column("depends_on_task_link_id", sa.String(), primary_key=True),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(
            ["project_id", "task_link_id"],
            ["task_links.project_id", "task_links.id"],
            ondelete="CASCADE",
            name="fk_task_link_dependencies_task_link",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "depends_on_task_link_id"],
            ["task_links.project_id", "task_links.id"],
            ondelete="CASCADE",
            name="fk_task_link_dependencies_depends_on",
        ),
        sa.CheckConstraint("task_link_id != depends_on_task_link_id", name="ck_task_link_dependencies_no_self_edge"),
        sa.CheckConstraint("position >= 0", name="ck_task_link_dependencies_position"),
    )
    op.create_index("ix_task_link_dependencies_depends_on", "task_link_dependencies", ["depends_on_task_link_id"])
    if edges:
        op.bulk_insert(dependencies, edges)


def downgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT d.task_link_id, t.repo_path, t.story_node_id FROM task_link_dependencies d "
            "JOIN task_links t ON t.id = d.depends_on_task_link_id "
            "ORDER BY d.task_link_id, d.position"
        )
    ).all()
    keys: dict[str, list[str]] = {}
    for task_link_id, repo_path, story_node_id in rows:
        # The key format cannot address a predecessor without a story_node_id.
        if story_node_id is not None:
            keys.setdefault(task_link_id, []).append(f"{repo_path}::{story_node_id}")

    op.drop_index("ix_task_link_dependencies_depends_on", table_name="task_link_dependencies")
    op.drop_table("task_link_dependencies")

    with op.batch_alter_table("task_links", recreate="always") as batch:
        batch.add_column(sa.Column("depends_on", sa.Text(), nullable=False, server_default="[]"))
        batch.drop_constraint("ck_task_links_output_routes", type_="check")
        batch.drop_constraint("ck_task_links_epic_id", type_="check")
        batch.drop_constraint("ck_task_links_story_node_id", type_="check")
        batch.drop_constraint("ck_task_links_state", type_="check")
        batch.drop_constraint("uq_task_links_project_id_id", type_="unique")

    for task_link_id, values in keys.items():
        bind.execute(
            sa.text("UPDATE task_links SET depends_on = :depends_on WHERE id = :id"),
            {"depends_on": json.dumps(values), "id": task_link_id},
        )
