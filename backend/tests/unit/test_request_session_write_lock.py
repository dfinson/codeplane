"""Request-scoped session commits must not invert serialized_write's lock order."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import String, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.di import RequestProvider
from backend.persistence import database

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path


class _Base(DeclarativeBase):
    pass


class _Item(_Base):
    __tablename__ = "lock_items"

    id: Mapped[str] = mapped_column(String, primary_key=True)


@pytest.fixture
async def factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    monkeypatch.setattr(database, "_write_lock", None)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lock.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _configure(connection, _record):  # type: ignore[no-untyped-def]
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=300")

    async with engine.begin() as connection:
        await connection.run_sync(_Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _ids(factory: async_sessionmaker[AsyncSession]) -> set[str]:
    async with factory() as session:
        return set((await session.execute(select(_Item.id))).scalars())


@pytest.mark.asyncio
async def test_flushed_request_session_commits_while_serialized_writer_waits(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    request_scope = asynccontextmanager(RequestProvider().session)

    async def serialized_insert() -> None:
        async with database.serialized_write(factory) as session:
            session.add(_Item(id="writer"))

    async with request_scope(factory) as request_session:
        request_session.add(_Item(id="request"))
        await request_session.flush()  # now holds SQLite's write lock
        writer = asyncio.create_task(serialized_insert())
        while not database.get_write_lock().locked():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(writer, timeout=5)
    assert await _ids(factory) == {"request", "writer"}


@pytest.mark.asyncio
async def test_writes_after_mid_request_commit_take_the_write_lock(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    acquisitions = 0
    real_lock = database.get_write_lock()

    @asynccontextmanager
    async def counting_lock() -> AsyncIterator[None]:
        nonlocal acquisitions
        async with real_lock:
            acquisitions += 1
            yield

    monkeypatch.setattr(database, "get_write_lock", counting_lock)
    request_scope = asynccontextmanager(RequestProvider().session)

    async with request_scope(factory) as request_session:
        request_session.add(_Item(id="first"))
        await request_session.flush()
        await request_session.commit()
        request_session.add(_Item(id="second"))

    assert acquisitions == 1
    assert await _ids(factory) == {"first", "second"}
