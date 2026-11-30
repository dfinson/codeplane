"""Persistence for inline review comments (``review_comments``)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from backend.models.db import ReviewCommentRow
from backend.models.domain import ReviewComment
from backend.persistence.repository import BaseRepository


class ReviewCommentRepository(BaseRepository):
    """Database access for review comments."""

    @staticmethod
    def _to_domain(row: ReviewCommentRow) -> ReviewComment:
        return ReviewComment(
            id=row.id,
            job_id=row.job_id,
            file_path=row.file_path,
            hunk_key=row.hunk_key,
            side=row.side,
            line=row.line,
            end_line=row.end_line,
            body=row.body,
            author=row.author,
            parent_comment_id=row.parent_comment_id,
            resolved=row.resolved,
            resolved_at=row.resolved_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    async def list_for_job(self, job_id: str, *, file_path: str | None = None) -> list[ReviewComment]:
        """Return a job's comments oldest first, optionally for one file."""
        stmt = select(ReviewCommentRow).where(ReviewCommentRow.job_id == job_id)
        if file_path is not None:
            stmt = stmt.where(ReviewCommentRow.file_path == file_path)
        stmt = stmt.order_by(ReviewCommentRow.created_at, ReviewCommentRow.id)
        return [self._to_domain(row) for row in (await self._session.execute(stmt)).scalars().all()]

    async def get(self, job_id: str, comment_id: str) -> ReviewComment | None:
        """Return one comment if it belongs to the job."""
        row = await self._get_row(job_id, comment_id)
        return self._to_domain(row) if row else None

    async def _get_row(self, job_id: str, comment_id: str) -> ReviewCommentRow | None:
        stmt = select(ReviewCommentRow).where(ReviewCommentRow.id == comment_id, ReviewCommentRow.job_id == job_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create(
        self,
        *,
        job_id: str,
        file_path: str,
        hunk_key: str | None,
        side: str,
        line: int | None,
        end_line: int | None,
        body: str,
        author: str,
        parent_comment_id: str | None,
    ) -> ReviewComment:
        now = datetime.now(UTC)
        row = ReviewCommentRow(
            id=str(uuid.uuid4()),
            job_id=job_id,
            file_path=file_path,
            hunk_key=hunk_key,
            side=side,
            line=line,
            end_line=end_line,
            body=body,
            author=author,
            parent_comment_id=parent_comment_id,
            resolved=False,
            resolved_at=None,
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        await self._session.flush()
        return self._to_domain(row)

    async def update(
        self, job_id: str, comment_id: str, *, body: str | None = None, resolved: bool | None = None
    ) -> ReviewComment | None:
        """Apply the given changes; returns None when the comment is not on the job."""
        row = await self._get_row(job_id, comment_id)
        if row is None:
            return None
        now = datetime.now(UTC)
        # updated_at tracks body edits only; resolved_at already records resolution.
        if body is not None and body != row.body:
            row.body = body
            row.updated_at = now
        if resolved is not None and resolved != row.resolved:
            row.resolved = resolved
            row.resolved_at = now if resolved else None
        await self._session.flush()
        return self._to_domain(row)

    async def delete(self, job_id: str, comment_id: str) -> bool:
        """Delete a comment; the database cascades to its replies."""
        row = await self._get_row(job_id, comment_id)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        return True

    async def commit(self) -> None:
        """Commit pending writes so SQLite's write lock is released now, not after the response."""
        await self._session.commit()
