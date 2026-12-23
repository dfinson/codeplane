"""Execution profile persistence. Revisions are append-only."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.models.db import ExecutionProfileRevisionRow, ExecutionProfileRow
from backend.models.domain import StateConflictError
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    from collections.abc import Collection
    from datetime import datetime


@dataclass(frozen=True)
class StoredProfile:
    id: str
    name: str
    builtin: bool
    is_default: bool
    created_at: datetime
    updated_at: datetime
    revision_id: str
    revision: int
    spec_json: str
    checksum: str


class ExecutionProfileRepository(BaseRepository):
    async def list(self) -> list[StoredProfile]:
        rows = await self._session.execute(
            select(ExecutionProfileRow, ExecutionProfileRevisionRow)
            .join(
                ExecutionProfileRevisionRow,
                (ExecutionProfileRevisionRow.profile_id == ExecutionProfileRow.id)
                & (ExecutionProfileRevisionRow.revision == ExecutionProfileRow.latest_revision),
            )
            .order_by(ExecutionProfileRow.builtin.desc(), ExecutionProfileRow.created_at, ExecutionProfileRow.id)
        )
        return [self._stored(profile, revision) for profile, revision in rows.all()]

    async def get(self, profile_id: str) -> StoredProfile | None:
        return next((p for p in await self.list() if p.id == profile_id), None)

    async def names(self, profile_ids: Collection[str]) -> dict[str, str]:
        if not profile_ids:
            return {}
        rows = await self._session.execute(
            select(ExecutionProfileRow.id, ExecutionProfileRow.name).where(ExecutionProfileRow.id.in_(set(profile_ids)))
        )
        return dict(rows.tuples().all())

    async def get_revision(self, revision_id: str) -> tuple[str, str] | None:
        """Return ``(profile_id, spec_json)`` for a pinned revision."""
        row = await self._session.get(ExecutionProfileRevisionRow, revision_id)
        return (row.profile_id, row.spec_json) if row else None

    async def create(
        self,
        *,
        profile_id: str,
        name: str,
        builtin: bool,
        is_default: bool,
        revision_id: str,
        spec_json: str,
        checksum: str,
        now: datetime,
    ) -> None:
        try:
            # A savepoint keeps the request session usable when a concurrent create took the name.
            async with self._session.begin_nested():
                self._session.add(
                    ExecutionProfileRow(
                        id=profile_id,
                        name=name,
                        builtin=builtin,
                        is_default=is_default,
                        latest_revision=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
        except IntegrityError as exc:
            raise StateConflictError(f"A profile named {name!r} already exists") from exc
        self._session.add(
            ExecutionProfileRevisionRow(
                id=revision_id,
                profile_id=profile_id,
                revision=1,
                spec_json=spec_json,
                checksum=checksum,
                created_at=now,
            )
        )
        await self._session.flush()

    async def add_revision(
        self, profile_id: str, *, name: str, revision_id: str, spec_json: str, checksum: str, now: datetime
    ) -> None:
        row = await self._session.get(ExecutionProfileRow, profile_id)
        if row is None:
            raise KeyError(profile_id)
        row.latest_revision += 1
        row.name = name
        row.updated_at = now
        self._session.add(
            ExecutionProfileRevisionRow(
                id=revision_id,
                profile_id=profile_id,
                revision=row.latest_revision,
                spec_json=spec_json,
                checksum=checksum,
                created_at=now,
            )
        )
        await self._session.flush()

    async def rename(self, profile_id: str, name: str, now: datetime) -> None:
        # A tracked mutation, not a bulk UPDATE: the request session commits only after an ORM flush.
        row = await self._session.get(ExecutionProfileRow, profile_id)
        if row is None:
            raise KeyError(profile_id)
        row.name = name
        row.updated_at = now
        await self._session.flush()

    async def in_use(self, profile_id: str) -> bool:
        from backend.models.db import JobRow

        found = await self._session.execute(select(JobRow.id).where(JobRow.profile_id == profile_id).limit(1))
        return found.first() is not None

    async def delete(self, profile_id: str) -> None:
        row = await self._session.get(ExecutionProfileRow, profile_id)
        if row is not None:
            await self._session.delete(row)
            await self._session.flush()

    @staticmethod
    def _stored(profile: ExecutionProfileRow, revision: ExecutionProfileRevisionRow) -> StoredProfile:
        return StoredProfile(
            id=profile.id,
            name=profile.name,
            builtin=profile.builtin,
            is_default=profile.is_default,
            created_at=profile.created_at,
            updated_at=profile.updated_at,
            revision_id=revision.id,
            revision=revision.revision,
            spec_json=revision.spec_json,
            checksum=revision.checksum,
        )
