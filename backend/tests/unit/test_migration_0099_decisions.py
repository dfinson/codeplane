"""Exercise the approvals-to-decisions migration on an isolated database."""

from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command


def _insert(conn, table, values):
    values = dict(values)
    for _cid, name, col_type, notnull, default, _pk in conn.exec_driver_sql(f"PRAGMA table_info({table})"):
        if notnull and default is None and name not in values:
            upper = col_type.upper()
            values[name] = "2025-01-01 00:00:00" if "DATE" in upper else 0 if "INT" in upper or "BOOL" in upper else "x"
    columns = ", ".join(values)
    placeholders = ", ".join(f":{name}" for name in values)
    conn.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"), values)


def test_0099_drops_approvals_whose_job_is_gone(tmp_path):
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0098")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            _insert(conn, "projects", {"id": "proj-1"})
            _insert(
                conn,
                "jobs",
                {"id": "job-1", "project_id": "proj-1", "state": "running", "repo": "r", "base_ref": "main"},
            )
            base = {"description": "d", "requested_at": "2025-01-01 00:00:00"}
            _insert(conn, "approvals", {**base, "id": "kept", "job_id": "job-1"})
            _insert(conn, "approvals", {**base, "id": "orphan", "job_id": "job-gone", "resolution": "approved"})
            _insert(conn, "recipe_gate_bindings", {"attempt_id": "att-1", "approval_id": "orphan"})
            _insert(
                conn,
                "tracker_operations",
                {
                    "id": "op-1",
                    "source_key": "k",
                    "approval_id": "orphan",
                    "approval_ref": "orphan",
                    "state": "applied",
                    "action": "comment",
                    "target_kind": "comment",
                },
            )

        command.upgrade(config, "0099")
        with engine.connect() as conn:
            assert [row[0] for row in conn.exec_driver_sql("SELECT id FROM decisions")] == ["kept"]
            assert conn.exec_driver_sql("SELECT COUNT(*) FROM recipe_gate_bindings").scalar_one() == 0
            op_ref = conn.exec_driver_sql("SELECT decision_id, decision_ref FROM tracker_operations").one()
        assert tuple(op_ref) == (None, "orphan")
    finally:
        engine.dispose()


def test_0099_renames_approvals_backfills_actors_and_downgrades(tmp_path):
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0098")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            _insert(conn, "projects", {"id": "proj-1"})
            _insert(
                conn,
                "jobs",
                {"id": "job-1", "project_id": "proj-1", "state": "running", "repo": "r", "base_ref": "main"},
            )
            base = {"job_id": "job-1", "description": "d", "requested_at": "2025-01-01 00:00:00"}
            _insert(conn, "approvals", {**base, "id": "open-tool", "proposed_action": "rm -rf"})
            _insert(conn, "approvals", {**base, "id": "done-tool", "resolution": "approved"})
            _insert(conn, "approvals", {**base, "id": "plan", "proposed_action": "execute_plan"})
            _insert(conn, "approvals", {**base, "id": "gate", "resolution": "rejected"})
            _insert(conn, "recipe_gate_bindings", {"attempt_id": "att-1", "approval_id": "gate"})
            _insert(
                conn,
                "tracker_operations",
                {
                    "id": "op-1",
                    "source_key": "k",
                    "approval_id": "done-tool",
                    "approval_ref": "done-tool",
                    "state": "applied",
                    "action": "comment",
                    "target_kind": "comment",
                },
            )

        command.upgrade(config, "0099")
        tables = set(inspect(engine).get_table_names())
        assert "approvals" not in tables
        assert "decisions" in tables
        with engine.connect() as conn:
            rows = {
                row[0]: tuple(row[1:])
                for row in conn.exec_driver_sql(
                    "SELECT id, kind, category, project_id, requested_by, resolved_by, alternatives FROM decisions"
                )
            }
            gate_ref = conn.exec_driver_sql("SELECT decision_id FROM recipe_gate_bindings").scalar_one()
            op_ref = conn.exec_driver_sql("SELECT decision_id, decision_ref FROM tracker_operations").one()
            fk_targets = {
                fk[2]
                for table in ("recipe_gate_bindings", "tracker_operations")
                for fk in conn.exec_driver_sql(f"PRAGMA foreign_key_list({table})")
            }
        assert rows == {
            "open-tool": ("tool_approval", "authorization", "proj-1", "legacy:unknown", None, "[]"),
            "done-tool": ("tool_approval", "authorization", "proj-1", "legacy:unknown", "legacy:unknown", "[]"),
            "plan": ("plan_review", "judgment", "proj-1", "legacy:unknown", None, "[]"),
            "gate": ("workflow_gate", "authorization", "proj-1", "legacy:unknown", "legacy:unknown", "[]"),
        }
        assert gate_ref == "gate"
        assert tuple(op_ref) == ("done-tool", "done-tool")
        assert "decisions" in fk_targets
        assert "approvals" not in fk_targets

        command.downgrade(config, "0098")
        tables = set(inspect(engine).get_table_names())
        assert "approvals" in tables
        assert "decisions" not in tables
        with engine.connect() as conn:
            assert {row[0] for row in conn.exec_driver_sql("SELECT id FROM approvals")} == {
                "open-tool",
                "done-tool",
                "plan",
                "gate",
            }
            assert conn.exec_driver_sql("SELECT approval_id FROM recipe_gate_bindings").scalar_one() == "gate"
    finally:
        engine.dispose()
