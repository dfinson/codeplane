"""Inbox contract: everything in scope that needs the operator."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic resolves field types at runtime
from typing import Any, Literal

from backend.models.schemas.base import CamelModel

InboxKind = Literal[
    "decision", "failed", "interrupted", "pr_attention", "checks_failed", "review_finding", "tracker_delivery"
]


class DecisionLink(CamelModel):
    """Evidence a decision requester attaches. Only web and CodePlane artifact URLs survive."""

    label: str
    url: str

    @classmethod
    def parse_list(cls, value: Any) -> list[DecisionLink]:
        if not isinstance(value, list):
            return []
        links: list[DecisionLink] = []
        for entry in value:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "").strip()
            if not url.startswith(("https://", "http://", "/api/artifacts/")):
                continue
            label = str(entry.get("label") or "").strip() or url
            links.append(cls(label=label[:120], url=url))
        return links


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
    links: list[DecisionLink] = []
    spec_note: str | None = None
    pr_url: str | None = None
    resumable: bool = False
    from_coordinator: bool = False
    created_at: datetime


class InboxResponse(CamelModel):
    items: list[InboxItem]
