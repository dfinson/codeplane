"""Catalog persistence: source uniqueness, item replacement and dependant cleanup."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
from backend.models.db import ProjectRow
from backend.models.domain import StateConflictError
from backend.persistence.catalog_repo import CatalogRepository, ItemUpsert
from backend.persistence.database import _set_sqlite_pragmas
from backend.tests.schema import create_schema

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await create_schema(conn)
    async with async_sessionmaker(engine, expire_on_commit=False)() as sess:
        sess.add(ProjectRow(id="proj-1", name="p", created_at=NOW, updated_at=NOW))
        await sess.flush()
        yield sess
    await engine.dispose()


async def _source(repo: CatalogRepository, source_id: str = "src-1", name: str = "lib") -> None:
    await repo.create_source(
        source_id=source_id,
        name=name,
        kind="git_library",
        url="https://example.com/lib.git",
        pinned_ref="main",
        local_path=None,
        allowlisted=False,
        now=NOW,
    )


@pytest.mark.asyncio
async def test_duplicate_source_name_conflicts(session: AsyncSession) -> None:
    repo = CatalogRepository(session)
    await _source(repo)
    with pytest.raises(StateConflictError):
        await _source(repo, source_id="src-2")
    assert [s.id for s in await repo.list_sources()] == ["src-1"]


@pytest.mark.asyncio
async def test_replace_items_keeps_survivors_and_drops_dependants_of_removed(session: AsyncSession) -> None:
    repo = CatalogRepository(session)
    await _source(repo)
    await repo.replace_items(
        "src-1",
        [
            ItemUpsert(id="a", source_id="src-1", kind="skill", name="a", content_sha="s1", sdks=["claude", "copilot"]),
            ItemUpsert(id="b", source_id="src-1", kind="plugin", name="b", content_sha="s2"),
        ],
        NOW,
    )
    for item_id in ("a", "b"):
        await repo.set_approval(item_id, content_sha="s", capabilities={}, files={}, now=NOW)
        await repo.set_project_enablement("proj-1", item_id, enabled=True, now=NOW)
    await repo.set_hook_decision(
        "b",
        hook_key="k",
        event="PreToolUse",
        matcher="Bash",
        command="x",
        content_sha="s2",
        decision="approved",
        now=NOW,
    )

    await repo.replace_items(
        "src-1", [ItemUpsert(id="a", source_id="src-1", kind="skill", name="a", content_sha="s3")], NOW
    )

    items = await repo.list_items()
    assert [(i.id, i.content_sha, i.sdks) for i in items] == [("a", "s3", ())]
    assert set(await repo.approvals()) == {"a"}
    assert await repo.project_enablement("proj-1") == {"a": True}
    assert await repo.hook_decisions() == []


@pytest.mark.asyncio
async def test_delete_source_cascades_and_revoke_clears_hooks(session: AsyncSession) -> None:
    repo = CatalogRepository(session)
    await _source(repo)
    await repo.replace_items("src-1", [ItemUpsert(id="a", source_id="src-1", kind="plugin", name="a")], NOW)
    await repo.set_approval("a", content_sha="s", capabilities={"hooks": 1}, files={"f": "h"}, now=NOW)
    await repo.set_hook_decision(
        "a", hook_key="k", event="Stop", matcher="", command="x", content_sha="s", decision="denied", now=NOW
    )

    await repo.revoke_approval("a")
    assert await repo.get_approval("a") is None
    assert await repo.hook_decisions("a") == []

    await repo.set_project_enablement("proj-1", "a", enabled=False, now=NOW)
    await repo.delete_source("src-1")
    session.expire_all()
    assert await repo.list_items() == []
    assert await repo.project_enablement("proj-1") == {}


@pytest.mark.asyncio
async def test_allowlist_setting_defaults_off(session: AsyncSession) -> None:
    repo = CatalogRepository(session)
    assert await repo.enforce_allowlist() is False
    await repo.set_enforce_allowlist(True)
    assert await repo.enforce_allowlist() is True


def test_migration_0105_upgrade_and_downgrade(tmp_path) -> None:
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'migration.db'}")
    command.upgrade(config, "0105")
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    catalog = {
        "catalog_settings",
        "catalog_sources",
        "catalog_items",
        "catalog_approvals",
        "catalog_hook_approvals",
        "project_catalog_items",
    }
    try:
        assert catalog <= set(inspect(engine).get_table_names())
        command.downgrade(config, "0104")
        assert not catalog & set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
