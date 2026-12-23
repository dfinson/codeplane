"""Exercise the profiles, coordinators and chat-removal migration on an isolated database."""

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from backend.tests.unit.test_migration_0099_decisions import _insert


def test_0100_removes_chats_adds_profile_pins_and_downgrades(tmp_path):
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0099")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            _insert(conn, "projects", {"id": "proj-1"})
            _insert(conn, "chats", {"id": "chat-1", "project_id": "proj-1", "title": "t"})
            _insert(conn, "chat_messages", {"id": "m-1", "chat_id": "chat-1", "role": "user", "content": "c"})
            _insert(
                conn,
                "jobs",
                {
                    "id": "job-1",
                    "project_id": "proj-1",
                    "state": "running",
                    "repo": "r",
                    "base_ref": "main",
                    "chat_id": "chat-1",
                },
            )

        command.upgrade(config, "0100")
        tables = set(inspect(engine).get_table_names())
        assert not {"chats", "chat_messages"} & tables
        assert {"execution_profiles", "execution_profile_revisions"} <= tables
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            job = conn.exec_driver_sql("SELECT state, role, agent, profile_id FROM jobs WHERE id='job-1'").one()
            assert tuple(job) == ("running", "worker", None, None)
            fk_targets = {fk[2] for fk in conn.exec_driver_sql("PRAGMA foreign_key_list(jobs)")}
            assert {"execution_profiles", "execution_profile_revisions"} <= fk_targets
            assert "chats" not in fk_targets

        coordinator = {"project_id": "proj-1", "state": "running", "repo": "r", "base_ref": "main"}
        with engine.begin() as conn:
            _insert(conn, "jobs", {**coordinator, "id": "coord-1", "role": "coordinator"})
        with pytest.raises(IntegrityError), engine.begin() as conn:
            _insert(conn, "jobs", {**coordinator, "id": "coord-2", "role": "coordinator"})
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.execute(text("UPDATE jobs SET profile_revision_id='missing' WHERE id='job-1'"))

        command.downgrade(config, "0099")
        tables = set(inspect(engine).get_table_names())
        assert {"chats", "chat_messages"} <= tables
        assert "execution_profiles" not in tables
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT COUNT(*) FROM chats").scalar_one() == 0
            columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(jobs)")}
        assert "chat_id" in columns
        assert not {"role", "agent", "profile_id", "profile_revision_id"} & columns
    finally:
        engine.dispose()
