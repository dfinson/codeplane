"""Catalog API contract: sources, the content they offer, and its approval."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from backend.models.schemas.base import CamelModel

CatalogSourceKind = Literal["copilot_marketplace", "claude_marketplace", "git_library", "local"]
CatalogMarketplaceKind = Literal["copilot_marketplace", "claude_marketplace"]
CatalogItemKind = Literal["plugin", "skill", "agent", "mcp_server"]
CatalogTrust = Literal["unavailable", "unapproved", "approved", "changed"]
CatalogHookDecision = Literal["pending", "approved", "denied"]


Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\p{Cc}]+$")]


class FactoryWorkflow(CamelModel):
    key: Label
    name: Label
    phases: list[Label] = Field(min_length=2, max_length=100)
    signals: dict[Label, list[Label]] = Field(default_factory=dict)
    agent: Label | None = None
    run_record: bool = False
    reports: dict[Label, Label] = Field(default_factory=dict)

    @model_validator(mode="after")
    def distinct_phases(self) -> FactoryWorkflow:
        if len(set(self.phases)) != len(self.phases) or not self.signals.keys() <= set(self.phases):
            raise ValueError("Ambiguous workflow")
        return self


class FactoryDefinition(CamelModel):
    revision: str
    workflows: list[FactoryWorkflow]


class FactoryPosition(CamelModel):
    source_id: str
    source_name: str
    revision: str
    workflow_id: str
    workflow_name: str
    phases: list[str]
    phase: str | None
    inferred: bool


class CatalogSourceResponse(CamelModel):
    factory: FactoryDefinition | None = None
    id: str
    name: str
    kind: CatalogSourceKind
    url: str | None = None
    pinned_ref: str | None = None
    resolved_ref: str | None = None
    local_path: str | None = None
    allowlisted: bool
    status: str
    last_error: str | None = None
    synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class CatalogSourceListResponse(CamelModel):
    items: list[CatalogSourceResponse]


class CreateCatalogSourceRequest(CamelModel):
    kind: CatalogSourceKind
    name: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=2_000)
    ref: str | None = Field(default=None, max_length=200)
    local_path: str | None = Field(default=None, max_length=2_000)
    allowlisted: bool = False


class UpdateCatalogSourceRequest(CamelModel):
    allowlisted: bool | None = None
    # An empty string clears the pin.
    ref: str | None = Field(default=None, max_length=200)


class AvailableMarketplace(CamelModel):
    name: str
    source: str | None = None
    is_default: bool = False
    tracked: bool = False


class AvailableMarketplaceListResponse(CamelModel):
    items: list[AvailableMarketplace]


class CatalogHook(CamelModel):
    key: str
    event: str
    matcher: str
    command: str
    impact: str
    decision: CatalogHookDecision
    previous_decision: CatalogHookDecision | None = None


class CatalogCapabilities(CamelModel):
    skills: list[str] = Field(default_factory=list)
    agents: list[str] = Field(default_factory=list)
    mcp_servers: dict[str, str] = Field(default_factory=dict)


class CatalogFileDiff(CamelModel):
    added: list[str]
    removed: list[str]
    changed: list[str]


class CatalogItemResponse(CamelModel):
    id: str
    source_id: str
    source_name: str
    source_kind: CatalogSourceKind
    source_allowlisted: bool
    kind: CatalogItemKind
    name: str
    description: str
    version: str | None = None
    sdks: list[str]
    installed: bool
    install_log: str | None = None
    content_sha: str | None = None
    capabilities: CatalogCapabilities
    hooks: list[CatalogHook]
    files: list[str]
    trust: CatalogTrust
    approved_sha: str | None = None
    approved_at: datetime | None = None
    diff: CatalogFileDiff | None = None
    updated_at: datetime


class CatalogItemListResponse(CamelModel):
    items: list[CatalogItemResponse]


class ApproveCatalogItemRequest(CamelModel):
    # The content hash the user reviewed. Approval fails if the content moved on.
    content_sha: str = Field(min_length=1, max_length=128)


class CatalogHookDecisionRequest(CamelModel):
    allow: bool
    # The content hash the user reviewed. The decision fails if the content moved on.
    content_sha: str = Field(min_length=1, max_length=128)


class CatalogSettingsResponse(CamelModel):
    enforce_allowlist: bool


class UpdateCatalogSettingsRequest(CamelModel):
    enforce_allowlist: bool


class ProjectCatalogItem(CamelModel):
    item_id: str
    enabled: bool


class ProjectCatalogResponse(CamelModel):
    items: list[ProjectCatalogItem]


class SetProjectCatalogItemRequest(CamelModel):
    enabled: bool
