"""Execution profile endpoints. Thin routes over ``ExecutionProfileService``."""

from __future__ import annotations

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, HTTPException

from backend.models.schemas.profiles import (
    CreateExecutionProfileRequest,
    ExecutionProfileListResponse,
    ExecutionProfileResponse,
    ExecutionProfileSpec,
    UpdateExecutionProfileRequest,
)
from backend.services.profiles.profile_service import ExecutionProfileService, ProfileNotFoundError

router = APIRouter(prefix="/execution-profiles", tags=["execution-profiles"], route_class=DishkaRoute)

_SPEC_FIELDS = frozenset(ExecutionProfileSpec.model_fields)


def _spec(body: ExecutionProfileSpec) -> ExecutionProfileSpec:
    return ExecutionProfileSpec(**body.model_dump(include=_SPEC_FIELDS))


@router.get("", response_model=ExecutionProfileListResponse)
async def list_profiles(service: FromDishka[ExecutionProfileService]) -> ExecutionProfileListResponse:
    return ExecutionProfileListResponse(items=await service.list())


@router.get("/{profile_id}", response_model=ExecutionProfileResponse)
async def get_profile(profile_id: str, service: FromDishka[ExecutionProfileService]) -> ExecutionProfileResponse:
    try:
        return await service.get(profile_id)
    except ProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Profile not found") from exc


@router.post("", response_model=ExecutionProfileResponse, status_code=201)
async def create_profile(
    body: CreateExecutionProfileRequest, service: FromDishka[ExecutionProfileService]
) -> ExecutionProfileResponse:
    return await service.create(body.name, _spec(body))


@router.put("/{profile_id}", response_model=ExecutionProfileResponse)
async def update_profile(
    profile_id: str, body: UpdateExecutionProfileRequest, service: FromDishka[ExecutionProfileService]
) -> ExecutionProfileResponse:
    try:
        return await service.update(profile_id, body.name, _spec(body))
    except ProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Profile not found") from exc


@router.delete("/{profile_id}", status_code=204)
async def delete_profile(profile_id: str, service: FromDishka[ExecutionProfileService]) -> None:
    try:
        await service.delete(profile_id)
    except ProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Profile not found") from exc
