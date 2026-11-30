"""Inline review comments anchored to a job's diff (file, hunk and line)."""

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query, Response

from backend.models.api_schemas import (
    CreateReviewCommentRequest,
    ReviewCommentResponse,
    UpdateReviewCommentRequest,
)
from backend.services.artifacts.review_comment_service import ReviewCommentService

router = APIRouter(prefix="/jobs/{job_id}/review-comments", tags=["reviews"], route_class=DishkaRoute)


@router.get("", response_model=list[ReviewCommentResponse])
async def list_review_comments(
    job_id: str,
    service: FromDishka[ReviewCommentService],
    file_path: str | None = Query(None, alias="filePath"),
) -> list[ReviewCommentResponse]:
    return await service.list_comments(job_id, file_path=file_path)


@router.post("", response_model=ReviewCommentResponse, status_code=201)
async def create_review_comment(
    job_id: str, body: CreateReviewCommentRequest, service: FromDishka[ReviewCommentService]
) -> ReviewCommentResponse:
    return await service.create(job_id, body)


@router.patch("/{comment_id}", response_model=ReviewCommentResponse)
async def update_review_comment(
    job_id: str, comment_id: str, body: UpdateReviewCommentRequest, service: FromDishka[ReviewCommentService]
) -> ReviewCommentResponse:
    return await service.update(job_id, comment_id, body)


@router.delete("/{comment_id}", status_code=204)
async def delete_review_comment(job_id: str, comment_id: str, service: FromDishka[ReviewCommentService]) -> Response:
    await service.delete(job_id, comment_id)
    return Response(status_code=204)
