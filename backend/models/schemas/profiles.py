"""Execution profiles: the launch policy a session runs under.

A profile says which agent runs, in what workspace, with which capabilities,
review and verification, and what outcome is expected. It never prescribes the
order of reasoning or implementation steps; step sequences are Workflows.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Literal

from pydantic import Field

from backend.models.schemas.base import CamelModel

ProfileRole = Literal["worker", "coordinator"]
ProfileWorkspace = Literal["worktree", "none"]
ProfileCapability = Literal["read", "write", "shell", "delegate", "external_access"]
ProfilePreset = Literal["autonomous", "supervised", "locked"]
ProfileRecovery = Literal["resume", "manual"]


class CatalogRef(CamelModel):
    """A catalog item a profile delivers to its sessions, named by source and item."""

    source: str = Field(min_length=1, max_length=200)
    item: str = Field(min_length=1, max_length=200)
    # Optional content hash prefix. Launch is refused if the approved content differs.
    ref: str | None = Field(default=None, min_length=7, max_length=64, pattern=r"^[0-9a-f]+$")


# Spec fields that carry catalog refs, mapped to the catalog item kind they name.
CATALOG_REF_FIELDS: dict[str, str] = {
    "skills": "skill",
    "plugins": "plugin",
    "mcp_servers": "mcp_server",
    "agents": "agent",
}


class ExecutionProfileSpec(CamelModel):
    """The enforceable part of a profile. Stored as one immutable revision."""

    description: str = Field(default="", max_length=2_000)
    role: ProfileRole = "worker"
    agent: str | None = Field(default=None, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    sdk: str | None = Field(default=None, max_length=50)
    model: str | None = Field(default=None, max_length=200)
    workspace_mode: ProfileWorkspace = "worktree"
    capabilities: list[ProfileCapability] | None = None
    # None keeps the configured permission policy; set it only to constrain a profile.
    preset: ProfilePreset | None = None
    plan_review: bool = False
    verify: bool | None = None
    self_review: bool | None = None
    max_turns: int | None = Field(default=None, ge=1, le=10)
    outcome: str = Field(default="", max_length=2_000)
    recovery: ProfileRecovery = "resume"
    skills: list[CatalogRef] = Field(default_factory=list, max_length=50)
    plugins: list[CatalogRef] = Field(default_factory=list, max_length=50)
    mcp_servers: list[CatalogRef] = Field(default_factory=list, max_length=50)
    agents: list[CatalogRef] = Field(default_factory=list, max_length=50)


class ExecutionProfileResponse(ExecutionProfileSpec):
    id: str
    name: str
    builtin: bool
    is_default: bool
    available: bool
    unavailable_reason: str | None = None
    latest_revision_id: str
    created_at: datetime
    updated_at: datetime


class ExecutionProfileListResponse(CamelModel):
    items: list[ExecutionProfileResponse]


class CreateExecutionProfileRequest(ExecutionProfileSpec):
    name: str = Field(min_length=1, max_length=80)


class UpdateExecutionProfileRequest(ExecutionProfileSpec):
    name: str | None = Field(default=None, min_length=1, max_length=80)
