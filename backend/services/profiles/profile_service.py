"""Execution profile service: seeds built-ins, versions edits, resolves launches."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, TypedDict
from uuid import uuid4

from backend.models.domain import Job, JobMode, JobSpec, Preset, StateConflictError
from backend.models.schemas.profiles import CATALOG_REF_FIELDS, ExecutionProfileResponse, ExecutionProfileSpec
from backend.services.catalog.service import RefSpec
from backend.services.profiles.agents import agent_file

if TYPE_CHECKING:
    from collections.abc import Collection

    from backend.config import CPLConfig
    from backend.persistence.execution_profile_repo import ExecutionProfileRepository, StoredProfile
    from backend.services.catalog.service import CatalogService


class ProfileNotFoundError(LookupError):
    pass


class CoordinatorProfileError(StateConflictError):
    """A coordinator profile was used to start an ordinary job."""


DEFAULT_PROFILE_ID = "direct"

# Built-ins describe policy only. Methodology lives in the named agent
# (CohortEX or any other provider agent), never in CodePlane.
BUILTIN_PROFILES: tuple[tuple[str, str, ExecutionProfileSpec], ...] = (
    (
        "direct",
        "Direct",
        ExecutionProfileSpec(
            description="One coding agent with no methodology agent. You decide how it works.",
            outcome="The requested change, ready for you to review and merge.",
        ),
    ),
    (
        "factory",
        "Factory",
        ExecutionProfileSpec(
            description="A Factory agent owns one engineering change through delivery and verification.",
            agent="factory",
            outcome="A delivered change with its verification evidence.",
        ),
    ),
    (
        "foreman",
        "Foreman",
        ExecutionProfileSpec(
            description="The project coordinator. Starts and recovers sessions and surfaces decisions.",
            role="coordinator",
            agent="foreman",
            workspace_mode="none",
            capabilities=["read", "delegate"],
            outcome="Independent work coordinated, with decisions surfaced in the inbox.",
        ),
    ),
    (
        "review",
        "Review",
        ExecutionProfileSpec(
            description="An independent Sparring Partner review of a change. Reads and runs checks, never edits.",
            agent="sparring-partner",
            capabilities=["read", "shell"],
            outcome="Review findings anchored to evidence.",
        ),
    ),
    (
        "investigation",
        "Investigation",
        ExecutionProfileSpec(
            description="Read-only investigation of a question or failure.",
            capabilities=["read", "shell", "external_access"],
            preset="locked",
            outcome="An evidence-backed answer. No code changes.",
        ),
    ),
)
BUILTIN_IDS = frozenset(pid for pid, _, _ in BUILTIN_PROFILES)


def _canonical(spec: ExecutionProfileSpec) -> str:
    data = spec.model_dump(mode="json", by_alias=False)
    # Empty catalog lists are omitted so specs saved before catalog refs existed keep their checksum.
    for name in CATALOG_REF_FIELDS:
        if not data.get(name):
            data.pop(name, None)
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def catalog_refs(spec: ExecutionProfileSpec) -> list[RefSpec]:
    """The catalog items a profile delivers, in a stable order."""
    return [
        RefSpec(kind=kind, source=r.source, item=r.item, ref=r.ref)
        for name, kind in CATALOG_REF_FIELDS.items()
        for r in getattr(spec, name)
    ]


def _checksum(spec_json: str) -> str:
    return hashlib.sha256(spec_json.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ResolvedProfile:
    """What a job pins at launch."""

    profile_id: str
    revision_id: str
    name: str
    spec: ExecutionProfileSpec


def apply_profile(job: JobSpec, pin: ResolvedProfile, explicit: Collection[str]) -> JobSpec:
    """Pin a profile on a launch. Fields the caller set explicitly win over the profile."""
    p = pin.spec
    defaults: dict[str, Any] = {
        "preset": Preset(p.preset) if p.preset else None,
        "model": p.model,
        "sdk": p.sdk,
        "verify": p.verify,
        "self_review": p.self_review,
        "max_turns": p.max_turns,
        "mode": JobMode.plan if p.plan_review else JobMode.standard,
    }
    changes = {k: v for k, v in defaults.items() if k not in explicit and v is not None}
    return replace(
        job,
        **changes,
        role=p.role,
        agent=p.agent,
        profile_id=pin.profile_id,
        profile_revision_id=pin.revision_id,
    )


class InheritedProfile(TypedDict):
    agent: str | None
    profile_id: str | None
    profile_revision_id: str | None


def inherited_profile(original: Job) -> InheritedProfile:
    """The profile pin a rerun or follow-up keeps from its original job.

    The same revision is kept so the new job runs under the policy the original ran under.
    """
    if original.role == "coordinator":
        raise CoordinatorProfileError("A coordinator restarts from its project, not as a rerun or follow-up")
    return InheritedProfile(
        agent=original.agent,
        profile_id=original.profile_id,
        profile_revision_id=original.profile_revision_id,
    )


class ExecutionProfileService:
    def __init__(
        self,
        repo: ExecutionProfileRepository,
        config: CPLConfig,
        catalog: CatalogService | None = None,
    ) -> None:
        self._repo = repo
        self._config = config
        self._catalog = catalog

    async def _check_catalog(self, spec: ExecutionProfileSpec) -> None:
        refs = catalog_refs(spec)
        if not refs:
            return
        if self._catalog is None:
            raise StateConflictError("Catalog refs cannot be checked here")
        await self._catalog.check_refs(refs)

    async def ensure_builtins(self) -> None:
        """Seed or revise shipped profiles. Runs once at startup, never on request paths."""
        existing = {p.id: p for p in await self._repo.list()}
        now = datetime.now(UTC)
        for pid, name, spec in BUILTIN_PROFILES:
            spec_json = _canonical(spec)
            stored = existing.get(pid)
            if stored is None:
                await self._repo.create(
                    profile_id=pid,
                    name=name,
                    builtin=True,
                    is_default=pid == DEFAULT_PROFILE_ID and not any(p.is_default for p in existing.values()),
                    revision_id=f"{pid}-r1",
                    spec_json=spec_json,
                    checksum=_checksum(spec_json),
                    now=now,
                )
            elif stored.checksum != _checksum(spec_json):
                # Shipped built-in changed: new revision, older jobs stay pinned to theirs.
                await self._repo.add_revision(
                    pid,
                    name=name,
                    revision_id=f"{pid}-r{stored.revision + 1}",
                    spec_json=spec_json,
                    checksum=_checksum(spec_json),
                    now=now,
                )

    async def list(self) -> list[ExecutionProfileResponse]:
        return [self._response(p) for p in await self._repo.list()]

    async def get(self, profile_id: str) -> ExecutionProfileResponse:
        stored = await self._repo.get(profile_id)
        if stored is None:
            raise ProfileNotFoundError(profile_id)
        return self._response(stored)

    async def create(self, name: str, spec: ExecutionProfileSpec) -> ExecutionProfileResponse:
        if any(p.name.lower() == name.lower() for p in await self._repo.list()):
            raise StateConflictError(f"A profile named {name!r} already exists")
        await self._check_catalog(spec)
        profile_id = f"profile-{uuid4().hex[:12]}"
        spec_json = _canonical(spec)
        await self._repo.create(
            profile_id=profile_id,
            name=name,
            builtin=False,
            is_default=False,
            revision_id=f"{profile_id}-r1",
            spec_json=spec_json,
            checksum=_checksum(spec_json),
            now=datetime.now(UTC),
        )
        return await self.get(profile_id)

    async def update(self, profile_id: str, name: str | None, spec: ExecutionProfileSpec) -> ExecutionProfileResponse:
        stored = await self._stored(profile_id)
        if stored.builtin:
            raise StateConflictError("Built-in profiles are read-only. Create a profile to customize one.")
        new_name = name or stored.name
        if new_name.lower() != stored.name.lower() and any(
            p.name.lower() == new_name.lower() for p in await self._repo.list()
        ):
            raise StateConflictError(f"A profile named {new_name!r} already exists")
        spec_json = _canonical(spec)
        now = datetime.now(UTC)
        if _checksum(spec_json) == stored.checksum:
            if new_name != stored.name:
                await self._repo.rename(profile_id, new_name, now)
        else:
            await self._check_catalog(spec)
            await self._repo.add_revision(
                profile_id,
                name=new_name,
                revision_id=f"{profile_id}-r{stored.revision + 1}",
                spec_json=spec_json,
                checksum=_checksum(spec_json),
                now=now,
            )
        return await self.get(profile_id)

    async def delete(self, profile_id: str) -> None:
        stored = await self._stored(profile_id)
        if stored.builtin:
            raise StateConflictError("Built-in profiles cannot be deleted")
        if await self._repo.in_use(profile_id):
            raise StateConflictError("Jobs were launched with this profile. Its revisions are kept for their history.")
        await self._repo.delete(profile_id)

    async def resolve(self, profile_id: str | None) -> ResolvedProfile:
        """Pin the latest revision of a profile for a new job. Unavailable profiles are refused."""
        profiles = await self._repo.list()
        if profile_id is None:
            stored = next((p for p in profiles if p.is_default), None) or next(
                (p for p in profiles if p.id == DEFAULT_PROFILE_ID), None
            )
        else:
            stored = next((p for p in profiles if p.id == profile_id), None)
        if stored is None:
            raise ProfileNotFoundError(profile_id or DEFAULT_PROFILE_ID)
        response = self._response(stored)
        if not response.available:
            raise StateConflictError(response.unavailable_reason or f"Profile {stored.name} is unavailable")
        return ResolvedProfile(stored.id, stored.revision_id, stored.name, self._spec(stored))

    async def resolve_for_job(self, profile_id: str | None) -> ResolvedProfile:
        """Resolve a profile for an ordinary job. Coordinators start from their project instead."""
        pin = await self.resolve(profile_id)
        if pin.spec.role == "coordinator":
            raise CoordinatorProfileError(
                f"Profile {pin.name!r} is a coordinator. Start it from the project: "
                "POST /api/settings/projects/{id}/coordinator"
            )
        return pin

    async def pinned(self, revision_id: str) -> ExecutionProfileSpec | None:
        found = await self._repo.get_revision(revision_id)
        return ExecutionProfileSpec.model_validate_json(found[1]) if found else None

    async def _stored(self, profile_id: str) -> StoredProfile:
        stored = await self._repo.get(profile_id)
        if stored is None:
            raise ProfileNotFoundError(profile_id)
        return stored

    @staticmethod
    def _spec(stored: StoredProfile) -> ExecutionProfileSpec:
        return ExecutionProfileSpec.model_validate_json(stored.spec_json)

    def _response(self, stored: StoredProfile) -> ExecutionProfileResponse:
        spec = self._spec(stored)
        available, reason = True, None
        if spec.agent:
            runtime = self._config.runtime
            sdk = spec.sdk or ("copilot" if runtime.copilot_only else runtime.default_sdk)
            if agent_file(sdk, spec.agent) is None:
                available = False
                reason = f"Agent '{spec.agent}' is not installed for {sdk}"
        return ExecutionProfileResponse(
            **spec.model_dump(),
            id=stored.id,
            name=stored.name,
            builtin=stored.builtin,
            is_default=stored.is_default,
            available=available,
            unavailable_reason=reason,
            latest_revision_id=stored.revision_id,
            created_at=stored.created_at,
            updated_at=stored.updated_at,
        )
