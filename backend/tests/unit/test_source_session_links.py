from datetime import UTC, datetime

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy import event as sa_event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from backend.models.db import Base
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.source_session_link_repo import SourceSessionLink, SourceSessionLinkRepository


async def test_0086_ledger_matches_orm_round_trips_and_rolls_back(tmp_path):
    path = tmp_path / "ledger.db"
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
    command.upgrade(config, "0086")
    engine = create_engine(f"sqlite:///{path}")
    now = datetime.now(UTC)
    try:
        with engine.begin() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "include_object": lambda obj, name, kind, reflected, compare_to: (
                        kind != "table" or name == "source_session_links"
                    )
                },
            )
            assert compare_metadata(context, Base.metadata) == []
            connection.exec_driver_sql(
                "INSERT INTO projects (id,name,repo_paths,created_at,updated_at) VALUES('p','P','[]',?,?)", (now, now)
            )
            connection.exec_driver_sql(
                """INSERT INTO jobs
                   (id,project_id,repo,prompt,state,base_ref,permission_mode,session_count,sdk,created_at,updated_at)
                   VALUES('job','p','/repo','Imported','completed','main','full_auto',2,'copilot',?,?)""",
                (now, now),
            )

        async_engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        sa_event.listen(async_engine.sync_engine, "connect", _set_sqlite_pragmas)
        factory = async_sessionmaker(async_engine, expire_on_commit=False)
        link = SourceSessionLink(
            source_system="copilot-app",
            source_id="app-1",
            target_kind="job",
            target_id="job",
            run_id="run-1",
            job_id="job",
            source_updated_at=now,
            transcript_records=10,
            transcript_prefix_sha256="a" * 64,
        )
        try:
            async with factory() as session:
                repo = SourceSessionLinkRepository(session)
                await repo.add(link)
                await repo.add(
                    SourceSessionLink(
                        "copilot-app", "app-2", "lost_parent", "chat-9", "run-1", detail="parent is a chat"
                    )
                )
                await session.commit()
            async with factory() as session:
                repo = SourceSessionLinkRepository(session)
                assert await repo.get("copilot-app", "app-1", "job") == link
                assert await repo.get("copilot-app", "app-1", "chat") is None
                assert [item.source_id for item in await repo.list_for_system("copilot-app")] == ["app-1", "app-2"]
                with pytest.raises(IntegrityError):
                    await repo.add(link)
                await session.rollback()
            async with factory() as session:
                await session.execute(Base.metadata.tables["jobs"].delete())
                await session.commit()
            async with factory() as session:
                remaining = await SourceSessionLinkRepository(session).list_for_system("copilot-app")
                assert [item.source_id for item in remaining] == ["app-2"]
        finally:
            await async_engine.dispose()

        command.downgrade(config, "0085")
        assert "source_session_links" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
