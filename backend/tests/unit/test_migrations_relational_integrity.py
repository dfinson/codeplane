"""Migrations 0086-0094 migrate existing rows onto the relational model and round-trip."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, MetaData, Table, create_engine, inspect

from alembic import command
from backend.models.db import Base

if TYPE_CHECKING:
    from pathlib import Path

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_STORY = json.dumps({"blocks": [{"kind": "paragraph", "text": "Done"}], "beat_count": 1})


def _filler(column: Any) -> object:
    try:
        python_type = column.type.python_type
    except NotImplementedError:
        return "x"
    if python_type is bool:
        return False
    if python_type in (int, float):
        return python_type(0)
    if python_type is datetime:
        return _NOW
    return "x"


def _insert(connection: Connection, table_name: str, **values: object) -> None:
    """Insert a row, filling required columns the test does not care about."""
    table = Table(table_name, MetaData(), autoload_with=connection)
    for column in table.columns:
        if column.name not in values and not column.nullable and column.server_default is None:
            values[column.name] = _filler(column)
    connection.execute(table.insert().values(**values))


def _rows(connection: Connection, sql: str) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in connection.exec_driver_sql(sql).all()]


def _seed_0085(connection: Connection) -> None:
    _insert(connection, "projects", id="p1", name="Project", repo_paths='["/repo"]', created_at=_NOW, updated_at=_NOW)
    _insert(connection, "chats", id="chat-ok", project_id="p1", title="Kept", created_at=_NOW, last_message_at=_NOW)
    _insert(connection, "chats", id="chat-orphan", project_id="gone", title="Orphan")
    _insert(connection, "tracker_links", id="tracker-orphan", project_id="gone", credential_id="cred")
    _insert(connection, "task_links", id="task-a", project_id="p1", repo_path="/repo", story_node_id="a")
    _insert(
        connection,
        "task_links",
        id="task-b",
        project_id="p1",
        repo_path="/repo",
        story_node_id="b",
        state="bogus",
        epic_id="  ",
        output_routes='["tracker_write", "unknown"]',
        depends_on='["/repo::a", "/repo::missing", "/repo::b", "/repo::a"]',
    )
    for job_id, story in (("job-story", _STORY), ("job-bad-story", "not json")):
        _insert(
            connection,
            "jobs",
            id=job_id,
            project_id="p1",
            repo="/repo",
            prompt="Prompt",
            state="completed",
            base_ref="main",
            permission_mode="full_auto",
            session_count=1,
            sdk="copilot",
            story_text=story,
            created_at=_NOW,
            updated_at=_NOW,
        )
    _insert(connection, "diff_snapshots", id="diff-old", job_id="job-story", snapshot_at=_NOW, diff_json="[]")
    _insert(
        connection,
        "diff_snapshots",
        id="diff-new",
        job_id="job-story",
        snapshot_at=_NOW + timedelta(minutes=1),
        diff_json='[{"path": "a.py"}]',
    )
    _insert(connection, "diff_snapshots", id="diff-orphan", job_id="gone", snapshot_at=_NOW, diff_json="[]")
    _insert(connection, "artifacts", id="artifact", job_id="job-story", step_id="gone", created_at=_NOW)
    _insert(connection, "trail_nodes", id="trail", job_id="job-story", parent_id="gone", step_id="gone")


_TOUCHED_TABLES = {
    "artifacts",
    "diff_snapshots",
    "job_story_versions",
    "jobs",
    "peer_messages",
    "recipe_attempts",
    "recipe_reviews",
    "recipe_step_instances",
    "secondary_sessions",
    "task_link_dependencies",
    "task_links",
    "tracker_links",
    "trail_nodes",
}
# Model/migration drift that predates revision 0086 and is outside this change.
_PREEXISTING_DRIFT = {
    ("add_fk", "jobs", "parent_job_id"),
    ("add_fk", "task_links", "tracker_link_id"),
    ("remove_index", "jobs", "idx_jobs_state"),
}


def _diff_key(diff: Any) -> tuple[str, str, str]:
    if isinstance(diff, list):
        op, _schema, table, column = diff[0][:4]
        return op, table, column
    op, target = diff[0], diff[-1]
    if op in ("add_column", "remove_column"):
        return op, diff[2], target.name
    if op in ("add_table", "remove_table"):
        return op, target.name, ""
    if op in ("add_fk", "remove_fk"):
        return op, target.parent.name, ",".join(column.name for column in target.columns)
    return op, target.table.name, str(target.name)


def _assert_head(connection: Connection) -> None:
    diffs = [
        key
        for key in map(_diff_key, compare_metadata(MigrationContext.configure(connection), Base.metadata))
        if key[1] in _TOUCHED_TABLES and key not in _PREEXISTING_DRIFT
    ]
    assert diffs == []
    assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []


def test_relational_integrity_migrations_migrate_rows_and_round_trip(tmp_path: Path) -> None:
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0085")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as connection:
            _seed_0085(connection)

        command.upgrade(config, "0099")
        with engine.connect() as connection:
            # 0087: nullable project ids are nulled, NOT NULL tracker links are deleted.
            assert _rows(connection, "SELECT id, project_id FROM chats ORDER BY id") == [
                ("chat-ok", "p1"),
                ("chat-orphan", None),
            ]

        command.upgrade(config, "head")
        with engine.connect() as connection:
            _assert_head(connection)
            # 0100: chats are deleted outright.
            assert "chats" not in set(inspect(connection).get_table_names())
            assert _rows(connection, "SELECT id FROM tracker_links") == []
            # 0089: dangling step and trail references become NULL.
            assert _rows(connection, "SELECT step_id FROM artifacts") == [(None,)]
            assert _rows(connection, "SELECT parent_id, step_id FROM trail_nodes") == [(None, None)]
            # 0092: JSON keys become edges; unresolved, self and duplicate keys are dropped.
            assert _rows(
                connection,
                "SELECT task_link_id, depends_on_task_link_id, project_id, position FROM task_link_dependencies",
            ) == [("task-b", "task-a", "p1", 0)]
            assert _rows(connection, "SELECT state, epic_id, output_routes FROM task_links WHERE id = 'task-b'") == [
                ("waiting", None, '["tracker_write"]')
            ]
            # 0093: a valid cached story becomes version 1; malformed JSON is not carried over.
            assert _rows(connection, "SELECT job_id, version, story_json, model FROM job_story_versions") == [
                ("job-story", 1, _STORY, None)
            ]
            assert "story_text" not in {column["name"] for column in inspect(connection).get_columns("jobs")}
            # 0094: only the newest snapshot of an existing job survives.
            assert _rows(connection, "SELECT id FROM diff_snapshots") == [("diff-new",)]

        command.downgrade(config, "0085")
        with engine.connect() as connection:
            table_names = set(inspect(connection).get_table_names())
            assert {"task_link_dependencies", "job_story_versions"}.isdisjoint(table_names)
            assert "recipe_reviews" in table_names
            assert _rows(connection, "SELECT id, depends_on FROM task_links ORDER BY id") == [
                ("task-a", "[]"),
                ("task-b", '["/repo::a"]'),
            ]
            assert _rows(connection, "SELECT id, story_text FROM jobs ORDER BY id") == [
                ("job-bad-story", None),
                ("job-story", _STORY),
            ]
            assert "chat_id" not in {column["name"] for column in inspect(connection).get_columns("jobs")}
            assert _rows(connection, "SELECT id FROM diff_snapshots") == [("diff-new",)]

        command.upgrade(config, "head")
        with engine.connect() as connection:
            _assert_head(connection)
            assert _rows(connection, "SELECT task_link_id, depends_on_task_link_id FROM task_link_dependencies") == [
                ("task-b", "task-a")
            ]
            assert _rows(connection, "SELECT job_id, version FROM job_story_versions") == [("job-story", 1)]
    finally:
        engine.dispose()
