"""Inbox contract: everything in scope that needs the operator."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic resolves field types at runtime
from typing import Literal

from backend.models.schemas.base import CamelModel

InboxKind = Literal[
    "decision", "failed", "interrupted", "pr_attention", "checks_failed", "review_finding", "tracker_delivery"
]


class InboxItem(CamelModel):
    id: str
    kind: InboxKind
    decision_kind: str | None = None
    category: str | None = None
    decision_id: str | None = None
    job_id: str | None = None
    job_title: str | None = None
    # Lets the client show workspace-relative paths without loading the job.
    worktree_path: str | None = None
    project_id: str | None = None
    project_name: str | None = None
    title: str
    detail: str | None = None
    why: str | None = None
    recommendation: str | None = None
    alternatives: list[str] = []
    pr_url: str | None = None
    resumable: bool = False
    from_coordinator: bool = False
    created_at: datetime


class InboxResponse(CamelModel):
    items: list[InboxItem]
