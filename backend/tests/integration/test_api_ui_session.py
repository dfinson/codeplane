"""Human UI sessions start only from the launch token, never from request headers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend import app_factory
from backend.services.auth.principals import LAUNCH_TOKEN_PARAM, UI_COOKIE_NAME, ui_launch_token

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_BROWSER_HEADERS = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"}


async def test_csrf_refuses_forged_browser_headers(anonymous_client: AsyncClient) -> None:
    resp = await anonymous_client.get("/api/auth/csrf", headers=_BROWSER_HEADERS)

    assert resp.status_code == 403
    assert UI_COOKIE_NAME not in resp.cookies


async def test_csrf_refuses_a_wrong_launch_token(anonymous_client: AsyncClient) -> None:
    resp = await anonymous_client.get("/api/auth/csrf", params={LAUNCH_TOKEN_PARAM: "guess"})

    assert resp.status_code == 403


async def test_launch_token_starts_a_session_that_renews_without_it(anonymous_client: AsyncClient) -> None:
    started = await anonymous_client.get("/api/auth/csrf", params={LAUNCH_TOKEN_PARAM: ui_launch_token()})
    renewed = await anonymous_client.get("/api/auth/csrf")

    assert started.status_code == renewed.status_code == 200
    assert started.json()["csrfToken"] == renewed.json()["csrfToken"]


async def test_a_session_past_half_its_lifetime_is_reissued(
    anonymous_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from types import SimpleNamespace

    from backend.services.auth import principals

    started = await anonymous_client.get("/api/auth/csrf", params={LAUNCH_TOKEN_PARAM: ui_launch_token()})
    later = time.time() + principals.UI_SESSION_TTL * 0.75
    monkeypatch.setattr(principals, "time", SimpleNamespace(time=lambda: later))
    renewed = await anonymous_client.get("/api/auth/csrf")

    assert renewed.status_code == 200
    assert renewed.json()["csrfToken"] != started.json()["csrfToken"]


async def test_forged_headers_cannot_pass_a_human_decision_gate(anonymous_client: AsyncClient) -> None:
    resp = await anonymous_client.post("/api/jobs/missing/decisions/trust", headers=_BROWSER_HEADERS)

    assert resp.status_code == 403


async def test_spa_index_never_issues_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(app_factory, "_FRONTEND_DIR", tmp_path)
    app = FastAPI()
    app_factory._mount_spa_fallback(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        navigated = await client.get("/jobs", headers=_BROWSER_HEADERS)

    assert navigated.status_code == 200
    assert UI_COOKIE_NAME not in navigated.cookies
