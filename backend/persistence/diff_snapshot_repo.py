"""Persistence for final job diffs (``diff_snapshots``).

Each job keeps at most one row: the diff of its worktree against the base ref,
captured when its last session ended or before merge resolution removed the
worktree. It stays readable after the worktree is gone.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select

from backend.models.api_schemas import DiffFileModel
from backend.models.db import DiffSnapshotRow
from backend.persistence.repository import BaseRepository


class DiffSnapshotRepository(BaseRepository):
    """Database access for stored job diffs."""

    async def save(self, job_id: str, files: list[DiffFileModel]) -> str:
        """Store the final diff of a job, replacing any earlier one, and return its id."""
        await self._session.execute(delete(DiffSnapshotRow).where(DiffSnapshotRow.job_id == job_id))
        snapshot_id = str(uuid.uuid4())
        self._session.add(
            DiffSnapshotRow(
                id=snapshot_id,
                job_id=job_id,
                snapshot_at=datetime.now(UTC),
                diff_json=json.dumps([f.model_dump(mode="json") for f in files]),
            )
        )
        await self._session.flush()
        return snapshot_id

    async def get(self, job_id: str) -> list[DiffFileModel] | None:
        """Return the stored final diff for a job, or ``None`` if none was stored."""
        stmt = select(DiffSnapshotRow.diff_json).where(DiffSnapshotRow.job_id == job_id)
        raw = (await self._session.execute(stmt)).scalar_one_or_none()
        if raw is None:
            return None
        return [DiffFileModel.model_validate(f) for f in json.loads(raw)]
