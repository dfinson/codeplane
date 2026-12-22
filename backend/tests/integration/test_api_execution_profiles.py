"""Execution profile endpoints through the real request session lifecycle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.api import execution_profiles

if TYPE_CHECKING:
    from fastapi import FastAPI
    from httpx import AsyncClient


async def test_name_only_update_persists_after_the_request(app: FastAPI, client: AsyncClient) -> None:
    app.include_router(execution_profiles.router, prefix="/api")
    created = await client.post("/api/execution-profiles", json={"name": "Mine", "description": "v1"})
    assert created.status_code == 201
    profile = created.json()

    renamed = await client.put(f"/api/execution-profiles/{profile['id']}", json={"name": "Mine 2", "description": "v1"})
    assert renamed.status_code == 200

    fetched = await client.get(f"/api/execution-profiles/{profile['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Mine 2"
    assert fetched.json()["latestRevisionId"] == profile["latestRevisionId"]
