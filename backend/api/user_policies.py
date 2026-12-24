"""Plain-English user policies at global, project and job scope."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic resolves annotations at runtime
from typing import Annotated, Literal

import structlog
from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, HTTPException, Query
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.policy_settings import _notify_policy_changed
from backend.models.schemas.base import CamelModel
from backend.persistence.user_policy_repo import UserPolicyRecord
from backend.services.action_policy.user_policy_service import UserPolicyService
from backend.services.adapters.agent_adapter import UtilityCompletionError
from backend.services.events.event_bus import EventBus

log = structlog.get_logger()

router = APIRouter(prefix="/policies", tags=["user-policies"], route_class=DishkaRoute)

PolicyScope = Literal["global", "project", "job"]
RuleAction = Literal["allow", "warn", "require_approval", "deny"]


class UserPolicyRule(CamelModel):
    name: str
    description: str
    condition: str
    action: RuleAction


class UserPolicyResponse(CamelModel):
    id: str
    scope: PolicyScope
    scope_id: str | None = None
    title: str
    description: str
    readback: str
    cedar: str
    rules: list[UserPolicyRule]
    enabled: bool
    created_at: datetime
    updated_at: datetime


class UserPolicyListResponse(CamelModel):
    items: list[UserPolicyResponse]


class UserPolicyDraft(CamelModel):
    title: str
    readback: str
    cedar: str
    # Derived from the Cedar annotations on the server, for display only.
    rules: list[UserPolicyRule] = Field(default_factory=list)


class GenerateUserPolicyRequest(CamelModel):
    description: str = Field(min_length=1, max_length=4000)
    current: UserPolicyDraft | None = None


class CreateUserPolicyRequest(CamelModel):
    scope: PolicyScope
    scope_id: str | None = None
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=4000)
    readback: str = Field(min_length=1, max_length=2000)
    cedar: str = Field(min_length=1, max_length=20000)
    enabled: bool = True


class UpdateUserPolicyRequest(CamelModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=4000)
    readback: str | None = Field(default=None, min_length=1, max_length=2000)
    cedar: str | None = Field(default=None, min_length=1, max_length=20000)
    enabled: bool | None = None


def _response(record: UserPolicyRecord) -> UserPolicyResponse:
    return UserPolicyResponse(
        id=record.id,
        scope=record.scope,
        scope_id=record.scope_id,
        title=record.title,
        description=record.description,
        readback=record.readback,
        cedar=record.cedar,
        rules=[UserPolicyRule(**rule) for rule in record.rules],
        enabled=record.enabled,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


@router.get("", response_model=UserPolicyListResponse)
async def list_user_policies(
    service: FromDishka[UserPolicyService],
    scope: Annotated[PolicyScope, Query()] = "global",
    scope_id: Annotated[str | None, Query(alias="scopeId")] = None,
) -> UserPolicyListResponse:
    try:
        records = await service.list(scope, scope_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return UserPolicyListResponse(items=[_response(record) for record in records])


@router.get("/inherited", response_model=UserPolicyListResponse)
async def list_inherited_user_policies(
    service: FromDishka[UserPolicyService],
    scope: Annotated[PolicyScope, Query()],
    scope_id: Annotated[str | None, Query(alias="scopeId")] = None,
) -> UserPolicyListResponse:
    """Enabled global (and, for a job, project) policies that also apply at this scope."""
    try:
        records = await service.inherited(scope, scope_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return UserPolicyListResponse(items=[_response(record) for record in records])


@router.post("/generate", response_model=UserPolicyDraft)
async def generate_user_policy(
    body: GenerateUserPolicyRequest,
    service: FromDishka[UserPolicyService],
) -> UserPolicyDraft:
    """Compile a plain-English description into a reviewable policy draft."""
    current = body.current.model_dump() if body.current else None
    try:
        draft = await service.generate(body.description, current)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc) or "The sidecar took too long") from exc
    except (ConnectionError, OSError, UtilityCompletionError) as exc:
        log.warning("user_policy_generate_failed", exc_info=exc)
        raise HTTPException(status_code=503, detail="The sidecar is not available right now") from exc
    return UserPolicyDraft(**draft)


@router.post("", response_model=UserPolicyResponse, status_code=201)
async def create_user_policy(
    body: CreateUserPolicyRequest,
    service: FromDishka[UserPolicyService],
    session: FromDishka[AsyncSession],
    event_bus: FromDishka[EventBus],
) -> UserPolicyResponse:
    try:
        record = await service.create(
            scope=body.scope,
            scope_id=body.scope_id,
            title=body.title,
            description=body.description,
            readback=body.readback,
            cedar=body.cedar,
            enabled=body.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await session.commit()
    await _notify_policy_changed(event_bus)
    return _response(record)


@router.put("/{policy_id}", response_model=UserPolicyResponse)
async def update_user_policy(
    policy_id: str,
    body: UpdateUserPolicyRequest,
    service: FromDishka[UserPolicyService],
    session: FromDishka[AsyncSession],
    event_bus: FromDishka[EventBus],
) -> UserPolicyResponse:
    try:
        record = await service.update(
            policy_id,
            title=body.title,
            description=body.description,
            readback=body.readback,
            cedar=body.cedar,
            enabled=body.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="Policy not found")
    await session.commit()
    await _notify_policy_changed(event_bus)
    return _response(record)


@router.delete("/{policy_id}", status_code=204)
async def delete_user_policy(
    policy_id: str,
    service: FromDishka[UserPolicyService],
    session: FromDishka[AsyncSession],
    event_bus: FromDishka[EventBus],
) -> None:
    if not await service.delete(policy_id):
        raise HTTPException(status_code=404, detail="Policy not found")
    await session.commit()
    await _notify_policy_changed(event_bus)
