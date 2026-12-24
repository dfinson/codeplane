"""Catalog persistence: sources, discovered items, approvals and project enablement."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.models.db import (
    CatalogApprovalRow,
    CatalogHookApprovalRow,
    CatalogItemRow,
    CatalogSettingsRow,
    CatalogSourceRow,
    ProjectCatalogItemRow,
)
from backend.models.domain import CatalogNotFoundError, StateConflictError
from backend.models.schemas.catalog import FactoryDefinition
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True)
class StoredSource:
    id: str
    name: str
    kind: str
    url: str | None
    pinned_ref: str | None
    resolved_ref: str | None
    local_path: str | None
    allowlisted: bool
    status: str
    last_error: str | None
    synced_at: datetime | None
    created_at: datetime
    updated_at: datetime
    factory: FactoryDefinition | None = None


@dataclass(frozen=True)
class StoredItem:
    id: str
    source_id: str
    kind: str
    name: str
    description: str
    version: str | None
    sdks: tuple[str, ...]
    path: str | None
    content_sha: str | None
    capabilities: dict[str, Any]
    files: dict[str, str]
    installed: bool
    install_log: str | None
    updated_at: datetime


@dataclass(frozen=True)
class StoredApproval:
    item_id: str
    content_sha: str
    capabilities: dict[str, Any]
    files: dict[str, str]
    approved_at: datetime


@dataclass(frozen=True)
class StoredHookDecision:
    item_id: str
    hook_key: str
    event: str
    matcher: str
    command: str
    content_sha: str
    decision: str
    decided_at: datetime


@dataclass
class ItemUpsert:
    id: str
    source_id: str
    kind: str
    name: str
    description: str = ""
    version: str | None = None
    sdks: list[str] = field(default_factory=list)
    path: str | None = None
    content_sha: str | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    installed: bool = False


class CatalogRepository(BaseRepository):
    async def commit(self) -> None:
        """Commit now, for work that must not be undone by a later failure.

        Catalog writes flush as they go, so SQLite's write lock is already held
        and the application write lock is not taken here (see ``di.session``).
        """
        await self._session.commit()

    # -- settings ---------------------------------------------------------

    async def enforce_allowlist(self) -> bool:
        row = await self._session.get(CatalogSettingsRow, 1)
        return bool(row and row.enforce_allowlist)

    async def set_enforce_allowlist(self, value: bool) -> None:
        row = await self._session.get(CatalogSettingsRow, 1)
        if row is None:
            self._session.add(CatalogSettingsRow(id=1, enforce_allowlist=value))
        else:
            row.enforce_allowlist = value
        await self._session.flush()

    # -- sources ----------------------------------------------------------

    async def list_sources(self) -> list[StoredSource]:
        rows = await self._session.execute(select(CatalogSourceRow).order_by(CatalogSourceRow.name))
        return [self._source(r) for r in rows.scalars().all()]

    async def has_ready_factory(self) -> bool:
        stmt = select(CatalogSourceRow.id).where(
            CatalogSourceRow.factory_json.is_not(None), CatalogSourceRow.status == "ready"
        )
        return await self._session.scalar(stmt.limit(1)) is not None

    async def get_source(self, source_id: str) -> StoredSource | None:
        row = await self._session.get(CatalogSourceRow, source_id)
        return self._source(row) if row else None

    async def create_source(
        self,
        *,
        source_id: str,
        name: str,
        kind: str,
        url: str | None,
        pinned_ref: str | None,
        local_path: str | None,
        allowlisted: bool,
        now: datetime,
    ) -> None:
        try:
            async with self._session.begin_nested():
                self._session.add(
                    CatalogSourceRow(
                        id=source_id,
                        name=name,
                        kind=kind,
                        url=url,
                        pinned_ref=pinned_ref,
                        local_path=local_path,
                        allowlisted=allowlisted,
                        status="new",
                        created_at=now,
                        updated_at=now,
                    )
                )
        except IntegrityError as exc:
            raise StateConflictError(f"A catalog source named {name!r} already exists") from exc
        await self._session.flush()

    async def update_source(self, source_id: str, now: datetime, **changes: Any) -> None:
        row = await self._session.get(CatalogSourceRow, source_id)
        if row is None:
            raise KeyError(source_id)
        for key, value in changes.items():
            setattr(row, key, value)
        row.updated_at = now
        await self._session.flush()

    # Deletes go through the ORM, not bulk DML: the request session commits
    # only after an ORM flush, so a bulk delete alone would be rolled back.
    async def delete_source(self, source_id: str) -> None:
        row = await self._session.get(CatalogSourceRow, source_id)
        if row is not None:
            await self._session.delete(row)
            await self._session.flush()

    # -- items ------------------------------------------------------------

    async def list_items(self, source_id: str | None = None) -> list[StoredItem]:
        query = select(CatalogItemRow).order_by(CatalogItemRow.kind, CatalogItemRow.name)
        if source_id is not None:
            query = query.where(CatalogItemRow.source_id == source_id)
        rows = await self._session.execute(query)
        return [self._item(r) for r in rows.scalars().all()]

    async def get_item(self, item_id: str) -> StoredItem | None:
        row = await self._session.get(CatalogItemRow, item_id)
        return self._item(row) if row else None

    async def replace_items(self, source_id: str, items: list[ItemUpsert], now: datetime) -> None:
        """Make the source's items exactly ``items``, keeping approvals of items that still exist."""
        existing = {
            r.id: r
            for r in (await self._session.execute(select(CatalogItemRow).where(CatalogItemRow.source_id == source_id)))
            .scalars()
            .all()
        }
        keep = {i.id for i in items}
        gone = [item_id for item_id in existing if item_id not in keep]
        for item_id in gone:
            await self._session.delete(existing.pop(item_id))
        for item in items:
            row = existing.get(item.id)
            if row is None:
                row = CatalogItemRow(id=item.id, source_id=source_id, kind=item.kind, name=item.name, updated_at=now)
                self._session.add(row)
            row.description = item.description
            row.version = item.version
            row.sdks_json = json.dumps(sorted(set(item.sdks)))
            row.path = item.path
            row.content_sha = item.content_sha
            row.capabilities_json = json.dumps(item.capabilities, sort_keys=True)
            row.files_json = json.dumps(item.files, sort_keys=True)
            row.installed = item.installed
            row.updated_at = now
        await self._session.flush()

    async def set_installed(self, item_id: str, *, installed: bool, log: str | None, now: datetime) -> None:
        row = await self._session.get(CatalogItemRow, item_id)
        if row is None:
            raise KeyError(item_id)
        row.installed = installed
        row.install_log = log
        row.updated_at = now
        await self._session.flush()

    # -- approvals --------------------------------------------------------

    async def get_approval(self, item_id: str) -> StoredApproval | None:
        row = await self._session.get(CatalogApprovalRow, item_id)
        if row is None:
            return None
        return StoredApproval(
            item_id=row.item_id,
            content_sha=row.content_sha,
            capabilities=json.loads(row.capabilities_json),
            files=json.loads(row.files_json),
            approved_at=row.approved_at,
        )

    async def approvals(self) -> dict[str, StoredApproval]:
        rows = (await self._session.execute(select(CatalogApprovalRow))).scalars().all()
        return {
            r.item_id: StoredApproval(
                item_id=r.item_id,
                content_sha=r.content_sha,
                capabilities=json.loads(r.capabilities_json),
                files=json.loads(r.files_json),
                approved_at=r.approved_at,
            )
            for r in rows
        }

    async def set_approval(
        self, item_id: str, *, content_sha: str, capabilities: dict[str, Any], files: dict[str, str], now: datetime
    ) -> None:
        row = await self._session.get(CatalogApprovalRow, item_id)
        if row is None:
            row = CatalogApprovalRow(item_id=item_id)
            self._session.add(row)
        row.content_sha = content_sha
        row.capabilities_json = json.dumps(capabilities, sort_keys=True)
        row.files_json = json.dumps(files, sort_keys=True)
        row.approved_at = now
        await self._session.flush()

    async def revoke_approval(self, item_id: str) -> None:
        approval = await self._session.get(CatalogApprovalRow, item_id)
        hooks = (
            (
                await self._session.execute(
                    select(CatalogHookApprovalRow).where(CatalogHookApprovalRow.item_id == item_id)
                )
            )
            .scalars()
            .all()
        )
        for row in [approval, *hooks]:
            if row is not None:
                await self._session.delete(row)
        await self._session.flush()

    async def hook_decisions(self, item_id: str | None = None) -> list[StoredHookDecision]:
        query = select(CatalogHookApprovalRow)
        if item_id is not None:
            query = query.where(CatalogHookApprovalRow.item_id == item_id)
        rows = (await self._session.execute(query)).scalars().all()
        return [
            StoredHookDecision(
                item_id=r.item_id,
                hook_key=r.hook_key,
                event=r.event,
                matcher=r.matcher,
                command=r.command,
                content_sha=r.content_sha,
                decision=r.decision,
                decided_at=r.decided_at,
            )
            for r in rows
        ]

    async def set_hook_decision(
        self,
        item_id: str,
        *,
        hook_key: str,
        event: str,
        matcher: str,
        command: str,
        content_sha: str,
        decision: str,
        now: datetime,
    ) -> None:
        row = await self._session.get(CatalogHookApprovalRow, (item_id, hook_key))
        if row is None:
            row = CatalogHookApprovalRow(item_id=item_id, hook_key=hook_key)
            self._session.add(row)
        row.event = event
        row.matcher = matcher
        row.command = command
        row.content_sha = content_sha
        row.decision = decision
        row.decided_at = now
        await self._session.flush()

    # -- project enablement -----------------------------------------------

    async def project_enablement(self, project_id: str) -> dict[str, bool]:
        rows = await self._session.execute(
            select(ProjectCatalogItemRow.item_id, ProjectCatalogItemRow.enabled).where(
                ProjectCatalogItemRow.project_id == project_id
            )
        )
        return dict(rows.tuples().all())

    async def set_project_enablement(self, project_id: str, item_id: str, *, enabled: bool, now: datetime) -> None:
        row = await self._session.get(ProjectCatalogItemRow, (project_id, item_id))
        if row is not None:
            row.enabled = enabled
            row.updated_at = now
            await self._session.flush()
            return
        try:
            async with self._session.begin_nested():
                self._session.add(
                    ProjectCatalogItemRow(project_id=project_id, item_id=item_id, enabled=enabled, updated_at=now)
                )
        except IntegrityError as exc:
            raise CatalogNotFoundError(f"Project {project_id} not found") from exc

    # -- mapping ----------------------------------------------------------

    @staticmethod
    def _source(row: CatalogSourceRow) -> StoredSource:
        return StoredSource(
            factory=FactoryDefinition.model_validate_json(row.factory_json) if row.factory_json else None,
            id=row.id,
            name=row.name,
            kind=row.kind,
            url=row.url,
            pinned_ref=row.pinned_ref,
            resolved_ref=row.resolved_ref,
            local_path=row.local_path,
            allowlisted=row.allowlisted,
            status=row.status,
            last_error=row.last_error,
            synced_at=row.synced_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _item(row: CatalogItemRow) -> StoredItem:
        return StoredItem(
            id=row.id,
            source_id=row.source_id,
            kind=row.kind,
            name=row.name,
            description=row.description,
            version=row.version,
            sdks=tuple(json.loads(row.sdks_json)),
            path=row.path,
            content_sha=row.content_sha,
            capabilities=json.loads(row.capabilities_json),
            files=json.loads(row.files_json),
            installed=row.installed,
            install_log=row.install_log,
            updated_at=row.updated_at,
        )
