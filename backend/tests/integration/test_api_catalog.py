"""Catalog endpoints through the real request session lifecycle."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from backend.api import catalog
from backend.models.db import ProjectRow

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from httpx import AsyncClient


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _library(root: Path) -> Path:
    plugin = root / "plugins" / "tools"
    _write(plugin / ".claude-plugin" / "plugin.json", json.dumps({"name": "tools", "description": "d"}))
    _write(plugin / "skills" / "lint" / "SKILL.md", "---\nname: lint\ndescription: Lint it\n---\n")
    _write(
        plugin / "hooks" / "hooks.json",
        json.dumps(
            {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.sh"}]}]}}
        ),
    )
    _write(root / "skills" / "plan" / "SKILL.md", "---\nname: plan\ndescription: Plan work\n---\n")
    return root


async def test_local_source_review_and_enablement(
    app: FastAPI, client: AsyncClient, session_factory: object, tmp_path: Path
) -> None:
    app.include_router(catalog.router, prefix="/api")
    async with session_factory() as session:  # type: ignore[operator]
        now = datetime.now(UTC)
        session.add(ProjectRow(id="proj-1", name="Project", repo_paths="[]", created_at=now, updated_at=now))
        await session.commit()

    settings = await client.get("/api/catalog/settings")
    assert settings.status_code == 200
    assert settings.json() == {"enforceAllowlist": False}

    created = await client.post(
        "/api/catalog/sources",
        json={"kind": "local", "name": "team", "localPath": str(_library(tmp_path / "lib"))},
    )
    assert created.status_code == 201, created.text
    source = created.json()
    assert source["status"] == "ready"

    duplicate = await client.post(
        "/api/catalog/sources", json={"kind": "local", "name": "team", "localPath": str(tmp_path / "lib")}
    )
    assert duplicate.status_code == 409

    listed = await client.get("/api/catalog/items", params={"sourceId": source["id"]})
    assert listed.status_code == 200
    items = {item["name"]: item for item in listed.json()["items"]}
    assert set(items) == {"tools", "plan"}
    plugin = items["tools"]
    assert plugin["trust"] == "unapproved"
    assert plugin["capabilities"]["skills"] == ["lint"]
    [hook] = plugin["hooks"]
    assert (hook["event"], hook["matcher"], hook["command"], hook["decision"]) == (
        "PreToolUse",
        "Bash",
        "guard.sh",
        "pending",
    )

    stale = await client.post(f"/api/catalog/items/{plugin['id']}/approve", json={"contentSha": "stale"})
    assert stale.status_code == 409
    approved = await client.post(
        f"/api/catalog/items/{plugin['id']}/approve", json={"contentSha": plugin["contentSha"]}
    )
    assert approved.status_code == 200
    assert approved.json()["trust"] == "approved"

    hook_url = f"/api/catalog/items/{plugin['id']}/hooks/{hook['key']}"
    stale_hook = await client.put(hook_url, json={"allow": True, "contentSha": "stale"})
    assert stale_hook.status_code == 409
    decided = await client.put(hook_url, json={"allow": True, "contentSha": plugin["contentSha"]})
    assert decided.status_code == 200
    assert decided.json()["hooks"][0]["decision"] == "approved"

    enabled = await client.put(f"/api/catalog/projects/proj-1/items/{plugin['id']}", json={"enabled": True})
    assert enabled.status_code == 200
    assert enabled.json()["items"] == [{"itemId": plugin["id"], "enabled": True}]
    assert (await client.get("/api/catalog/projects/proj-1")).json() == enabled.json()

    missing_project = await client.put(f"/api/catalog/projects/nope/items/{plugin['id']}", json={"enabled": True})
    assert missing_project.status_code == 404

    toggled = await client.put("/api/catalog/settings", json={"enforceAllowlist": True})
    assert toggled.json() == {"enforceAllowlist": True}
    assert (await client.get("/api/catalog/settings")).json() == {"enforceAllowlist": True}

    revoked = await client.post(f"/api/catalog/items/{plugin['id']}/revoke")
    assert revoked.status_code == 200
    assert revoked.json()["trust"] == "unapproved"
    reread = (await client.get(f"/api/catalog/items/{plugin['id']}")).json()
    assert (reread["trust"], reread["hooks"][0]["decision"]) == ("unapproved", "pending")

    assert (await client.get("/api/catalog/items/missing")).status_code == 404

    removed = await client.delete(f"/api/catalog/sources/{source['id']}")
    assert removed.status_code == 204
    assert (await client.get("/api/catalog/sources")).json() == {"items": []}
