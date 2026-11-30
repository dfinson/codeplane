"""Inline review comments anchored to a job's diff."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from backend.models.api_schemas import ReviewCommentResponse
from backend.models.domain import ReviewCommentNotFoundError, StateConflictError
from backend.persistence.database import get_write_lock

if TYPE_CHECKING:
    from backend.models.api_schemas import (
        CreateReviewCommentRequest,
        DiffFileModel,
        UpdateReviewCommentRequest,
    )
    from backend.models.domain import ReviewComment
    from backend.persistence.review_comment_repo import ReviewCommentRepository
    from backend.services.artifacts.diff_service import DiffService
    from backend.services.job.job_service import JobService


class ReviewCommentService:
    """Create, thread, resolve and list review comments for a job's diff."""

    def __init__(self, repo: ReviewCommentRepository, job_service: JobService, diff_service: DiffService) -> None:
        self._repo = repo
        self._jobs = job_service
        self._diffs = diff_service

    async def _current_diff(self, job_id: str) -> dict[str, DiffFileModel]:
        job = await self._jobs.get_job(job_id)
        return {f.path: f for f in await self._diffs.job_diff(job, self._jobs)}

    @staticmethod
    def _is_outdated(comment: ReviewComment, files: dict[str, DiffFileModel]) -> bool:
        diff_file = files.get(comment.file_path)
        if diff_file is None:
            return True
        if comment.hunk_key is None:
            return False
        return all(h.hunk_key != comment.hunk_key for h in diff_file.hunks)

    @classmethod
    def _to_response(cls, comment: ReviewComment, files: dict[str, DiffFileModel]) -> ReviewCommentResponse:
        return ReviewCommentResponse(
            id=comment.id,
            job_id=comment.job_id,
            file_path=comment.file_path,
            hunk_key=comment.hunk_key,
            side="old" if comment.side == "old" else "new",
            line=comment.line,
            end_line=comment.end_line,
            body=comment.body,
            author=comment.author,
            parent_comment_id=comment.parent_comment_id,
            resolved=comment.resolved,
            resolved_at=comment.resolved_at,
            created_at=comment.created_at,
            updated_at=comment.updated_at,
            outdated=cls._is_outdated(comment, files),
        )

    async def _insert(self, **fields: Any) -> ReviewComment:
        # Hold the app write lock from flush to commit. A flush left for the
        # request finalizer keeps SQLite's write lock until the response is sent.
        async with get_write_lock():
            comment = await self._repo.create(**fields)
            await self._repo.commit()
        return comment

    async def _require(self, job_id: str, comment_id: str) -> ReviewComment:
        comment = await self._repo.get(job_id, comment_id)
        if comment is None:
            raise ReviewCommentNotFoundError(f"Review comment {comment_id} not found on job {job_id}")
        return comment

    async def list_comments(self, job_id: str, *, file_path: str | None = None) -> list[ReviewCommentResponse]:
        files = await self._current_diff(job_id)
        return [self._to_response(c, files) for c in await self._repo.list_for_job(job_id, file_path=file_path)]

    async def create(self, job_id: str, body: CreateReviewCommentRequest) -> ReviewCommentResponse:
        files = await self._current_diff(job_id)
        if body.parent_comment_id is not None:
            parent = await self._require(job_id, body.parent_comment_id)
            if parent.parent_comment_id is not None:
                raise StateConflictError("Reply to the thread's root comment, not to a reply")
            comment = await self._insert(
                job_id=job_id,
                file_path=parent.file_path,
                hunk_key=parent.hunk_key,
                side=parent.side,
                line=parent.line,
                end_line=parent.end_line,
                body=body.body,
                author=body.author,
                parent_comment_id=parent.id,
            )
            return self._to_response(comment, files)

        if body.file_path is None:
            raise StateConflictError("filePath is required for a root comment")
        diff_file = files.get(body.file_path)
        if diff_file is None:
            raise StateConflictError(f"{body.file_path} is not in job {job_id}'s current diff")
        if body.hunk_key is not None and all(h.hunk_key != body.hunk_key for h in diff_file.hunks):
            raise StateConflictError(f"Hunk {body.hunk_key} is not in {body.file_path}'s current diff")
        comment = await self._insert(
            job_id=job_id,
            file_path=body.file_path,
            hunk_key=body.hunk_key,
            side=body.side,
            line=body.line,
            end_line=body.end_line,
            body=body.body,
            author=body.author,
            parent_comment_id=None,
        )
        return self._to_response(comment, files)

    async def update(self, job_id: str, comment_id: str, body: UpdateReviewCommentRequest) -> ReviewCommentResponse:
        files = await self._current_diff(job_id)
        comment = await self._require(job_id, comment_id)
        if body.resolved is not None and comment.parent_comment_id is not None:
            raise StateConflictError("Resolve the thread's root comment, not a reply")
        async with get_write_lock():
            updated = await self._repo.update(job_id, comment_id, body=body.body, resolved=body.resolved)
            await self._repo.commit()
        if updated is None:
            raise ReviewCommentNotFoundError(f"Review comment {comment_id} not found on job {job_id}")
        return self._to_response(updated, files)

    async def delete(self, job_id: str, comment_id: str) -> None:
        await self._jobs.get_job(job_id)
        async with get_write_lock():
            deleted = await self._repo.delete(job_id, comment_id)
            await self._repo.commit()
        if not deleted:
            raise ReviewCommentNotFoundError(f"Review comment {comment_id} not found on job {job_id}")
