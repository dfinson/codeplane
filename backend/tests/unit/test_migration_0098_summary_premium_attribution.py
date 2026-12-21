"""Exercise the summary premium attribution migration on an isolated database."""

from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command


def summary_columns(engine):
    return {column["name"] for column in inspect(engine).get_columns("job_telemetry_summary")}


def test_0098_marks_existing_premium_counters_unattributed_and_downgrades(tmp_path):
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0097")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    try:
        assert "premium_attributed" not in summary_columns(engine)
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            values = {"job_id": "job-1", "session_kind": "job", "sdk": "copilot", "premium_requests": 4}
            for _cid, name, col_type, notnull, default, _pk in conn.exec_driver_sql(
                "PRAGMA table_info(job_telemetry_summary)"
            ):
                if notnull and default is None and name not in values:
                    values[name] = "2025-01-01 00:00:00" if "DATE" in col_type.upper() else 0
            columns = ", ".join(values)
            placeholders = ", ".join(f":{name}" for name in values)
            conn.execute(text(f"INSERT INTO job_telemetry_summary ({columns}) VALUES ({placeholders})"), values)

        command.upgrade(config, "0098")
        assert "premium_attributed" in summary_columns(engine)
        with engine.connect() as conn:
            rows = conn.exec_driver_sql("SELECT premium_requests, premium_attributed FROM job_telemetry_summary").all()
        assert rows == [(4, 0)]

        command.downgrade(config, "0097")
        assert "premium_attributed" not in summary_columns(engine)
    finally:
        engine.dispose()
