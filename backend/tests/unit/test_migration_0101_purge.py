"""Migration 0101 drops imported governance state only once no runnable job depends on it."""

import json

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command
from backend.tests.unit.test_migration_0099_decisions import _insert

_JOB = {"project_id": "proj-1", "repo": "r", "base_ref": "main"}


@pytest.mark.parametrize(
    ("table", "row", "terminal_row"),
    [
        ("cp_legacy_budget", {"job_id": "job-live"}, {"job_id": "job-done"}),
        ("cp_legacy_grants", {"job_id": "job-live", "ordinal": 1}, {"job_id": "job-done", "ordinal": 1}),
        (
            "cp_reason_grants",
            {"job_id": "job-live", "policy_scope": "p", "reason_code": "c"},
            {"job_id": "job-done", "policy_scope": "p", "reason_code": "c"},
        ),
        (
            "cp_legacy_rows",
            {
                "table_name": "processed_events",
                "source_key": '["exec:t1"]',
                "row_json": json.dumps({"session_id": "job-live"}),
            },
            {
                "table_name": "processed_events",
                "source_key": "k2",
                "row_json": json.dumps({"session_id": "job-live"}),
            },
        ),
        (
            "cp_executed_tools",
            {"job_id": "job-live", "epoch": "e", "tool_call_id": "t1"},
            {"job_id": "job-done", "epoch": "e", "tool_call_id": "t1"},
        ),
        (
            "cp_retained_forward",
            {"receipt_id": "r1", "job_id": "job-live", "source_key": "k1", "status": "prepared"},
            {"receipt_id": "r2", "job_id": "job-done", "source_key": "k2", "status": "committed"},
        ),
    ],
)
def test_0101_refuses_while_dropped_state_governs_a_runnable_job(tmp_path, table, row, terminal_row):
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0100")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            _insert(conn, "projects", {"id": "proj-1"})
            _insert(conn, "jobs", {**_JOB, "id": "job-live", "state": "review"})
            _insert(conn, "jobs", {**_JOB, "id": "job-done", "state": "failed"})
            _insert(conn, table, row)
            _insert(conn, table, terminal_row)

        with pytest.raises(RuntimeError, match=f"{table}:job-live"):
            command.upgrade(config, "0101")
        assert "cp_legacy_budget" in set(inspect(engine).get_table_names())

        with engine.begin() as conn:
            conn.exec_driver_sql("UPDATE jobs SET state='canceled' WHERE id='job-live'")
        command.upgrade(config, "0101")
        assert "cp_legacy_budget" not in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_0101_ignores_qualified_tool_identities_of_runnable_jobs(tmp_path):
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0100")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            _insert(conn, "projects", {"id": "proj-1"})
            _insert(conn, "jobs", {**_JOB, "id": "job-live", "state": "running"})
            _insert(
                conn,
                "cp_executed_tools",
                {"job_id": "job-live", "epoch": "e", "tool_call_id": json.dumps(["cp-tool-v1", "s", "t1"])},
            )
        command.upgrade(config, "0101")
        assert "cp_legacy_rows" not in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
