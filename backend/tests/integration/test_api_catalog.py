"""Catalog endpoints through the real request session lifecycle."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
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


async def test_workflow_sync_paired_tool_and_board_hydration(app, client, session_factory, seed_job, tmp_path):
    from backend.lifespan import _init_event_infrastructure
    from backend.models.events import EventMetadata, new_event
    from backend.services.events.event_processor import EventProcessor
    from backend.services.events.factory_phases import FactoryObserver
    from backend.services.events.sse_manager import SSEConnection
    from backend.services.events.tool_pairing import ToolPairing

    app.include_router(catalog.router, prefix="/api")
    definition = tmp_path / "workflows/ship/workflow.yml"
    _write(definition, "workflow: {id: ship}\nsteps: [{id: plan}, {id: build, command: ship.build}]")
    response = await client.post("/api/catalog/sources", json={"kind": "local", "localPath": str(tmp_path)})
    assert response.status_code == 201, response.text
    source = response.json()
    assert source["factory"]["workflows"][0]["phases"] == ["plan", "build"]
    job_id = await seed_job(state="waiting_for_approval")
    ordinary = await seed_job()
    bus, sse, retry = _init_event_infrastructure(session_factory)
    connection = SSEConnection()
    sse.register(connection)
    host = SimpleNamespace(_session_factory=session_factory, _event_bus=bus, _agent_sessions={})
    observer = FactoryObserver(host, None)
    processor = EventProcessor(bus, enricher=ToolPairing())
    observer.start()
    try:
        meta = EventMetadata(run_id="active")
        start = new_event(
            job_id,
            "tool.call.started",
            {
                "tool_call_id": "tool",
                "tool_name": "command",
                "arguments": {"command": "/ship.build"},
            },
            metadata=meta,
        )
        await processor.process_event(job_id, start)
        await processor.process_event(
            job_id,
            new_event(
                job_id,
                "tool.call.completed",
                {
                    "tool_call_id": "tool",
                    "success": True,
                },
                metadata=meta,
            ),
        )
        async with asyncio.timeout(5):
            while True:
                frame = await connection.queue.get()
                if "event: factory.phase" in frame:
                    break
        event = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
        assert event["session_id"] == job_id and event["payload"]["factory"]["phase"] == "build"
        listing = {item["id"]: item for item in (await client.get("/api/jobs")).json()["items"]}
        assert not listing[ordinary].get("factory")
        detail = (await client.get(f"/api/jobs/{job_id}")).json()
        hydration = (await client.get(f"/api/jobs/{job_id}/snapshot")).json()["job"]
        for item in (listing[job_id], detail, hydration):
            assert item["factory"]["sourceId"] == source["id"]
            assert item["factory"]["phase"] == "build" and item["state"] == "waiting_for_approval"
        _write(definition, "workflow: {id: ship}\nsteps: [{id: plan}, {id: check}]")
        sync = await client.post(f"/api/catalog/sources/{source['id']}/sync")
        assert sync.json()["factory"]["revision"] != source["factory"]["revision"]
        await observer.refresh()
        async with asyncio.timeout(5):
            while "event: factory.phase" not in await connection.queue.get():
                pass
        updated = (await client.get(f"/api/jobs/{job_id}")).json()["factory"]
        assert updated["phase"] is None and updated["phases"] == ["plan", "check"]
    finally:
        await observer.close()
        retry.cancel()
        await asyncio.gather(retry, return_exceptions=True)
        sse.unregister(connection)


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
