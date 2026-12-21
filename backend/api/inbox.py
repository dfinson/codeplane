"""Inbox: what needs the operator, across every Project or one."""

from __future__ import annotations

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query

from backend.models.schemas.inbox import InboxResponse
from backend.persistence.inbox_repo import InboxRepository

router = APIRouter(tags=["inbox"], route_class=DishkaRoute)


@router.get("/inbox", response_model=InboxResponse)
async def get_inbox(
    repo: FromDishka[InboxRepository],
    project_id: str | None = Query(default=None, alias="projectId"),
) -> InboxResponse:
    return InboxResponse(items=await repo.items(project_id))
