"""Human UI sessions are issued only to the browser UI, never to a plain HTTP client."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend import app_factory
from backend.services.auth.principals import UI_COOKIE_NAME

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


async def test_csrf_refuses_a_plain_http_client(anonymous_client: AsyncClient) -> None:
    resp = await anonymous_client.get("/api/auth/csrf")

    assert resp.status_code == 403
    assert UI_COOKIE_NAME not in resp.cookies


async def test_csrf_issues_a_session_to_a_same_origin_browser_fetch(anonymous_client: AsyncClient) -> None:
    resp = await anonymous_client.get("/api/auth/csrf", headers={"Sec-Fetch-Site": "same-origin"})

    assert resp.status_code == 200
    assert resp.json()["csrfToken"]
    assert UI_COOKIE_NAME in resp.cookies


async def test_spa_index_issues_a_session_only_for_document_navigation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(app_factory, "_FRONTEND_DIR", tmp_path)
    app = FastAPI()
    app_factory._mount_spa_fallback(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        scripted = await client.get("/jobs")
        navigated = await client.get("/jobs", headers={"Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"})

    assert scripted.status_code == navigated.status_code == 200
    assert UI_COOKIE_NAME not in scripted.cookies
    assert UI_COOKIE_NAME in navigated.cookies
