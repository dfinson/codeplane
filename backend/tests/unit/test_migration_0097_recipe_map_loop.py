"""Exercise the map and loop iteration identity migration on an isolated database."""

from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command

ITERATION_COLUMNS = {"iteration_index", "iteration_key"}


def step_instance_columns(engine):
    return {column["name"]: column for column in inspect(engine).get_columns("recipe_step_instances")}


def test_0097_adds_nullable_iteration_identity_and_downgrades(tmp_path):
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0096")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        before = step_instance_columns(engine)
        assert "parent_step_instance_id" in before
        assert not ITERATION_COLUMNS & before.keys()

        command.upgrade(config, "0097")
        after = step_instance_columns(engine)
        assert after.keys() >= ITERATION_COLUMNS
        assert all(after[name]["nullable"] for name in ITERATION_COLUMNS)
        parents = [
            fk
            for fk in inspect(engine).get_foreign_keys("recipe_step_instances")
            if fk["constrained_columns"] == ["parent_step_instance_id"]
        ]
        assert parents and parents[0]["referred_table"] == "recipe_step_instances"
        assert parents[0]["options"].get("ondelete") == "SET NULL"
        indexed = {tuple(index["column_names"]) for index in inspect(engine).get_indexes("recipe_step_instances")}
        assert ("parent_step_instance_id",) in indexed
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []

        command.downgrade(config, "0096")
        assert not ITERATION_COLUMNS & step_instance_columns(engine).keys()
        assert "parent_step_instance_id" in step_instance_columns(engine)
    finally:
        engine.dispose()
