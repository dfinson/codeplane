"""Persistence for plain-English user policies."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, or_, select

from backend.models.db import UserPolicyRow
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True)
class UserPolicyRecord:
    id: str
    scope: str
    scope_id: str | None
    title: str
    description: str
    readback: str
    cedar: str
    rules: list[dict[str, str]]
    enabled: bool
    created_at: datetime
    updated_at: datetime

    def as_layer(self) -> dict[str, Any]:
        """The shape ``UserPolicyLayer`` evaluates; JSON-serializable for the policy scope hash."""
        return {
            "id": self.id,
            "scope": self.scope,
            "title": self.title,
            "enabled": self.enabled,
            "cedar": self.cedar,
        }


class UserPolicyRepository(BaseRepository):
    @staticmethod
    def _to_record(row: UserPolicyRow) -> UserPolicyRecord:
        return UserPolicyRecord(
            id=row.id,
            scope=row.scope,
            scope_id=row.scope_id,
            title=row.title,
            description=row.description,
            readback=row.readback,
            cedar=row.cedar,
            rules=json.loads(row.rules_json),
            enabled=row.enabled,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    async def get(self, policy_id: str) -> UserPolicyRecord | None:
        row = await self._session.get(UserPolicyRow, policy_id)
        return self._to_record(row) if row else None

    async def list_scope(self, scope: str, scope_id: str | None) -> list[UserPolicyRecord]:
        stmt = select(UserPolicyRow).where(UserPolicyRow.scope == scope)
        stmt = stmt.where(UserPolicyRow.scope_id.is_(None) if scope_id is None else UserPolicyRow.scope_id == scope_id)
        result = await self._session.execute(stmt.order_by(UserPolicyRow.created_at))
        return [self._to_record(row) for row in result.scalars().all()]

    async def applicable(self, project_id: str | None, job_id: str | None) -> list[UserPolicyRecord]:
        """Enabled policies that govern a job: global, its project and the job itself."""
        clauses = [UserPolicyRow.scope == "global"]
        if project_id:
            clauses.append(and_(UserPolicyRow.scope == "project", UserPolicyRow.scope_id == project_id))
        if job_id:
            clauses.append(and_(UserPolicyRow.scope == "job", UserPolicyRow.scope_id == job_id))
        stmt = (
            select(UserPolicyRow)
            .where(UserPolicyRow.enabled == True, or_(*clauses))  # noqa: E712
            .order_by(UserPolicyRow.created_at, UserPolicyRow.id)
        )
        result = await self._session.execute(stmt)
        return [self._to_record(row) for row in result.scalars().all()]

    async def layer_for_job(self, job_id: str) -> tuple[dict[str, Any], ...]:
        """The ``RepoPolicy.user_policies`` value for a job, resolving its project."""
        project_id = await self.project_for_job(job_id)
        return tuple(record.as_layer() for record in await self.applicable(project_id, job_id))

    async def project_for_job(self, job_id: str) -> str | None:
        from backend.models.db import JobRow

        return (await self._session.execute(select(JobRow.project_id).where(JobRow.id == job_id))).scalar()

    async def create(self, record: UserPolicyRecord) -> UserPolicyRecord:
        self._session.add(
            UserPolicyRow(
                id=record.id,
                scope=record.scope,
                scope_id=record.scope_id,
                title=record.title,
                description=record.description,
                readback=record.readback,
                cedar=record.cedar,
                rules_json=json.dumps(record.rules),
                enabled=record.enabled,
                created_at=record.created_at,
                updated_at=record.updated_at,
            )
        )
        await self._session.flush()
        return record

    async def update(
        self,
        policy_id: str,
        *,
        updated_at: datetime,
        title: str | None = None,
        description: str | None = None,
        readback: str | None = None,
        cedar: str | None = None,
        rules: list[dict[str, str]] | None = None,
        enabled: bool | None = None,
    ) -> UserPolicyRecord | None:
        row = await self._session.get(UserPolicyRow, policy_id)
        if row is None:
            return None
        if title is not None:
            row.title = title
        if description is not None:
            row.description = description
        if readback is not None:
            row.readback = readback
        if cedar is not None:
            row.cedar = cedar
        if rules is not None:
            row.rules_json = json.dumps(rules)
        if enabled is not None:
            row.enabled = enabled
        row.updated_at = updated_at
        await self._session.flush()
        return self._to_record(row)

    async def delete(self, policy_id: str) -> bool:
        result = await self._session.execute(delete(UserPolicyRow).where(UserPolicyRow.id == policy_id))
        await self._session.flush()
        return bool(getattr(result, "rowcount", 0))
