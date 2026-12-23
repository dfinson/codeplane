"""Catalog endpoints. Thin routes over ``CatalogService``."""

from __future__ import annotations

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Query

from backend.models.schemas.catalog import (
    ApproveCatalogItemRequest,
    AvailableMarketplace,
    AvailableMarketplaceListResponse,
    CatalogCapabilities,
    CatalogFileDiff,
    CatalogHook,
    CatalogHookDecisionRequest,
    CatalogItemListResponse,
    CatalogItemResponse,
    CatalogMarketplaceKind,
    CatalogSettingsResponse,
    CatalogSourceListResponse,
    CatalogSourceResponse,
    CreateCatalogSourceRequest,
    ProjectCatalogItem,
    ProjectCatalogResponse,
    SetProjectCatalogItemRequest,
    UpdateCatalogSettingsRequest,
    UpdateCatalogSourceRequest,
)
from backend.persistence.catalog_repo import StoredSource
from backend.services.catalog import CatalogService, ItemView

router = APIRouter(prefix="/catalog", tags=["catalog"], route_class=DishkaRoute)


def _source(source: StoredSource) -> CatalogSourceResponse:
    return CatalogSourceResponse(
        id=source.id,
        name=source.name,
        kind=source.kind,  # type: ignore[arg-type]
        url=source.url,
        pinned_ref=source.pinned_ref,
        resolved_ref=source.resolved_ref,
        local_path=source.local_path,
        allowlisted=source.allowlisted,
        status=source.status,
        last_error=source.last_error,
        synced_at=source.synced_at,
        created_at=source.created_at,
        updated_at=source.updated_at,
    )


def _item(view: ItemView) -> CatalogItemResponse:
    item, caps = view.item, view.item.capabilities
    return CatalogItemResponse(
        id=item.id,
        source_id=item.source_id,
        source_name=view.source.name,
        source_kind=view.source.kind,  # type: ignore[arg-type]
        source_allowlisted=view.source.allowlisted,
        kind=item.kind,  # type: ignore[arg-type]
        name=item.name,
        description=item.description,
        version=item.version,
        sdks=list(item.sdks),
        installed=item.installed,
        install_log=item.install_log,
        content_sha=item.content_sha,
        capabilities=CatalogCapabilities(
            skills=list(caps.get("skills") or []),
            agents=list(caps.get("agents") or []),
            mcp_servers=dict(caps.get("mcp_servers") or {}),
        ),
        hooks=[
            CatalogHook(
                key=h.key,
                event=h.event,
                matcher=h.matcher,
                command=h.command,
                impact=h.impact,
                decision=h.decision,  # type: ignore[arg-type]
                previous_decision=h.previous_decision,  # type: ignore[arg-type]
            )
            for h in view.hooks
        ],
        files=sorted(item.files),
        trust=view.trust,  # type: ignore[arg-type]
        approved_sha=view.approval.content_sha if view.approval else None,
        approved_at=view.approval.approved_at if view.approval else None,
        diff=CatalogFileDiff(added=view.diff.added, removed=view.diff.removed, changed=view.diff.changed)
        if view.diff
        else None,
        updated_at=item.updated_at,
    )


# -- settings --------------------------------------------------------------


@router.get("/settings", response_model=CatalogSettingsResponse)
async def get_settings(service: FromDishka[CatalogService]) -> CatalogSettingsResponse:
    return CatalogSettingsResponse(enforce_allowlist=await service.enforce_allowlist())


@router.put("/settings", response_model=CatalogSettingsResponse)
async def update_settings(
    body: UpdateCatalogSettingsRequest, service: FromDishka[CatalogService]
) -> CatalogSettingsResponse:
    await service.set_enforce_allowlist(body.enforce_allowlist)
    return CatalogSettingsResponse(enforce_allowlist=await service.enforce_allowlist())


# -- sources ---------------------------------------------------------------


@router.get("/sources", response_model=CatalogSourceListResponse)
async def list_sources(service: FromDishka[CatalogService]) -> CatalogSourceListResponse:
    return CatalogSourceListResponse(items=[_source(s) for s in await service.list_sources()])


@router.post("/sources", response_model=CatalogSourceResponse, status_code=201)
async def add_source(body: CreateCatalogSourceRequest, service: FromDishka[CatalogService]) -> CatalogSourceResponse:
    source = await service.add_source(
        kind=body.kind,
        name=body.name,
        url=body.url,
        ref=body.ref,
        local_path=body.local_path,
        allowlisted=body.allowlisted,
    )
    return _source(await service.sync_source(source.id))


@router.patch("/sources/{source_id}", response_model=CatalogSourceResponse)
async def update_source(
    source_id: str, body: UpdateCatalogSourceRequest, service: FromDishka[CatalogService]
) -> CatalogSourceResponse:
    await service.update_source(source_id, allowlisted=body.allowlisted, ref=body.ref)
    return _source(await service.get_source(source_id))


@router.delete("/sources/{source_id}", status_code=204)
async def remove_source(source_id: str, service: FromDishka[CatalogService]) -> None:
    await service.remove_source(source_id)


@router.post("/sources/{source_id}/sync", response_model=CatalogSourceResponse)
async def sync_source(source_id: str, service: FromDishka[CatalogService]) -> CatalogSourceResponse:
    return _source(await service.sync_source(source_id))


@router.get("/marketplaces", response_model=AvailableMarketplaceListResponse)
async def available_marketplaces(
    service: FromDishka[CatalogService], kind: CatalogMarketplaceKind
) -> AvailableMarketplaceListResponse:
    found = await service.available_marketplaces(kind)
    return AvailableMarketplaceListResponse(items=[AvailableMarketplace(**m) for m in found])


# -- items -----------------------------------------------------------------


@router.get("/items", response_model=CatalogItemListResponse)
async def list_items(
    service: FromDishka[CatalogService], source_id: str | None = Query(default=None, alias="sourceId")
) -> CatalogItemListResponse:
    return CatalogItemListResponse(items=[_item(v) for v in await service.list_items(source_id)])


@router.get("/items/{item_id}", response_model=CatalogItemResponse)
async def get_item(item_id: str, service: FromDishka[CatalogService]) -> CatalogItemResponse:
    return _item(await service.item_view(item_id))


@router.post("/items/{item_id}/install", response_model=CatalogItemResponse)
async def install_item(item_id: str, service: FromDishka[CatalogService]) -> CatalogItemResponse:
    return _item(await service.install(item_id))


@router.post("/items/{item_id}/uninstall", response_model=CatalogItemResponse)
async def uninstall_item(item_id: str, service: FromDishka[CatalogService]) -> CatalogItemResponse:
    return _item(await service.uninstall(item_id))


@router.post("/items/{item_id}/approve", response_model=CatalogItemResponse)
async def approve_item(
    item_id: str, body: ApproveCatalogItemRequest, service: FromDishka[CatalogService]
) -> CatalogItemResponse:
    return _item(await service.approve(item_id, content_sha=body.content_sha))


@router.post("/items/{item_id}/revoke", response_model=CatalogItemResponse)
async def revoke_item(item_id: str, service: FromDishka[CatalogService]) -> CatalogItemResponse:
    return _item(await service.revoke(item_id))


@router.put("/items/{item_id}/hooks/{hook_key}", response_model=CatalogItemResponse)
async def decide_hook(
    item_id: str, hook_key: str, body: CatalogHookDecisionRequest, service: FromDishka[CatalogService]
) -> CatalogItemResponse:
    return _item(await service.decide_hook(item_id, hook_key, allow=body.allow))


# -- projects --------------------------------------------------------------


async def _enablement(service: CatalogService, project_id: str) -> ProjectCatalogResponse:
    enabled = await service.project_enablement(project_id)
    return ProjectCatalogResponse(items=[ProjectCatalogItem(item_id=k, enabled=v) for k, v in sorted(enabled.items())])


@router.get("/projects/{project_id}", response_model=ProjectCatalogResponse)
async def project_enablement(project_id: str, service: FromDishka[CatalogService]) -> ProjectCatalogResponse:
    return await _enablement(service, project_id)


@router.put("/projects/{project_id}/items/{item_id}", response_model=ProjectCatalogResponse)
async def set_project_enablement(
    project_id: str, item_id: str, body: SetProjectCatalogItemRequest, service: FromDishka[CatalogService]
) -> ProjectCatalogResponse:
    await service.set_project_enablement(project_id, item_id, enabled=body.enabled)
    return await _enablement(service, project_id)
