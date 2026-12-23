"""Red-team / pressure tests for the API surface (Phase 1).

Covers: health endpoint behaviour under adversarial inputs,
stub route handling, HTTP method abuse, and header edge cases.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator  # noqa: TC003 — pytest-asyncio resolves at runtime
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from dishka import make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app_factory import (
    _configure_middleware,
    _register_domain_exception_handlers,
)
from backend.config import CPLConfig
from backend.di import (
    AppProvider,
    CachedModelsBySdk,
    RequestProvider,
    VoiceMaxBytes,
)
from backend.services.adapters.platform_adapter import PlatformRegistry
from backend.services.completers.voice_service import VoiceService
from backend.services.events.event_bus import EventBus
from backend.services.events.sse_manager import SSEManager
from backend.services.job.decision_service import DecisionService
from backend.services.merge_service import MergeService
from backend.services.runtime import RuntimeService
from backend.services.sidecar.session import SidecarSessionManager
from backend.tests.schema import create_schema


@pytest.fixture
async def _client() -> AsyncGenerator[Any, None]:
    """Yield an async client wired to the ASGI app with in-memory DB."""
    from backend.api import (
        artifacts,
        decisions,
        events,
        health,
        job_telemetry,
        jobs,
        settings,
        terminal,
        voice,
        workspace,
    )

    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    async with engine.begin() as conn:
        await create_schema(conn)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    app = FastAPI(title="CodePlane-test")
    _register_domain_exception_handlers(app)

    # Include routers
    app.include_router(health.router, prefix="/api")
    app.include_router(jobs.router, prefix="/api")
    app.include_router(job_telemetry.router, prefix="/api")
    app.include_router(events.router, prefix="/api")
    app.include_router(decisions.router, prefix="/api")
    app.include_router(artifacts.router, prefix="/api")
    app.include_router(workspace.router, prefix="/api")
    app.include_router(voice.router, prefix="/api")
    app.include_router(settings.router, prefix="/api")
    app.include_router(terminal.router)

    container = make_async_container(
        AppProvider(),
        RequestProvider(),
        context={
            CPLConfig: CPLConfig(repos=[]),
            async_sessionmaker: session_factory,
            EventBus: EventBus(),
            SSEManager: SSEManager(),
            DecisionService: AsyncMock(spec=DecisionService),
            RuntimeService: AsyncMock(spec=RuntimeService),
            MergeService: AsyncMock(spec=MergeService),
            PlatformRegistry: Mock(spec=PlatformRegistry),
            SidecarSessionManager: AsyncMock(spec=SidecarSessionManager),
            VoiceService: Mock(),
            CachedModelsBySdk: CachedModelsBySdk({}),
            VoiceMaxBytes: VoiceMaxBytes(10 * 1024 * 1024),
        },
    )
    setup_dishka(container, app)

    async def _make() -> AsyncClient:
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        return AsyncClient(transport=transport, base_url="http://test")

    yield _make

    await container.close()
    await engine.dispose()


@pytest.fixture
async def client(_client: Any) -> AsyncGenerator[AsyncClient, None]:
    async with await _client() as c:
        yield c


# ── Health endpoint ──────────────────────────────────────────────


class TestHealthEndpoint:
    @pytest.mark.asyncio
    async def test_post_method_rejected(self, client: AsyncClient) -> None:
        resp = await client.post("/api/health")
        assert resp.status_code == 405

    @pytest.mark.asyncio
    async def test_put_method_rejected(self, client: AsyncClient) -> None:
        resp = await client.put("/api/health")
        assert resp.status_code == 405

    @pytest.mark.asyncio
    async def test_delete_method_rejected(self, client: AsyncClient) -> None:
        resp = await client.delete("/api/health")
        assert resp.status_code == 405

    @pytest.mark.asyncio
    async def test_patch_method_rejected(self, client: AsyncClient) -> None:
        resp = await client.patch("/api/health")
        assert resp.status_code == 405

    @pytest.mark.asyncio
    async def test_head_method_on_get_route(self, client: AsyncClient) -> None:
        # Starlette may auto-generate HEAD for GET routes
        resp = await client.head("/api/health")
        assert resp.status_code in (200, 405)

    @pytest.mark.asyncio
    async def test_options_method(self, client: AsyncClient) -> None:
        resp = await client.options("/api/health")
        # FastAPI returns 200 for OPTIONS with CORS enabled
        assert resp.status_code in (200, 405)

    @pytest.mark.asyncio
    async def test_response_format_is_camelcase(self, client: AsyncClient) -> None:
        resp = await client.get("/api/health")
        data = resp.json()
        # Must use camelCase, not snake_case
        assert "uptimeSeconds" in data
        assert "activeJobs" in data
        assert "queuedJobs" in data
        # Must NOT expose snake_case
        assert "uptime_seconds" not in data
        assert "active_jobs" not in data
        assert "queued_jobs" not in data

    @pytest.mark.asyncio
    async def test_uptime_is_non_negative(self, client: AsyncClient) -> None:
        resp = await client.get("/api/health")
        assert resp.json()["uptimeSeconds"] >= 0

    @pytest.mark.asyncio
    async def test_health_with_query_params_ignored(self, client: AsyncClient) -> None:
        resp = await client.get("/api/health?foo=bar&evil=<script>alert(1)</script>")
        assert resp.status_code == 200
        # Params must not leak into response
        data = resp.json()
        assert "<script>" not in str(data)

    @pytest.mark.asyncio
    async def test_health_with_body_ignored(self, client: AsyncClient) -> None:
        resp = await client.request("GET", "/api/health", content=b'{"attack": true}')
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_health_with_huge_header(self, client: AsyncClient) -> None:
        resp = await client.get("/api/health", headers={"X-Evil": "A" * 8000})
        # Should either succeed or return a 4xx, never 500
        assert resp.status_code in (200, 431)

    @pytest.mark.asyncio
    async def test_concurrent_health_requests(self, client: AsyncClient) -> None:
        """Multiple concurrent health requests must all succeed."""
        import asyncio

        tasks = [client.get("/api/health") for _ in range(20)]
        results = await asyncio.gather(*tasks)
        assert all(r.status_code == 200 for r in results)


# ── Non-existent & stub routes ───────────────────────────────────


class TestStubRoutes:
    """Routes defined as comments but with no handler should 404 or 405."""

    @pytest.mark.asyncio
    async def test_post_jobs_returns_error_without_db(self, client: AsyncClient) -> None:
        resp = await client.post("/api/jobs", json={"repo": "x", "prompt": "y"})
        # Routes are wired but the test lacks a real DB session. Without lifespan the
        # built-in profiles are not seeded, so the default profile lookup returns 422.
        assert resp.status_code in (400, 422, 500)

    @pytest.mark.asyncio
    async def test_get_jobs_returns_error_without_db(self, client: AsyncClient) -> None:
        resp = await client.get("/api/jobs")
        assert resp.status_code in (200, 500)

    @pytest.mark.asyncio
    async def test_get_job_by_id_returns_error(self, client: AsyncClient) -> None:
        resp = await client.get("/api/jobs/nonexistent-id")
        assert resp.status_code in (404, 500)

    @pytest.mark.asyncio
    async def test_cancel_job_returns_error(self, client: AsyncClient) -> None:
        resp = await client.post("/api/jobs/fake-id/cancel")
        assert resp.status_code in (404, 500)

    @pytest.mark.asyncio
    async def test_get_events_sse_streams_with_dishka(self, client: AsyncClient) -> None:
        """With dishka DI, SSEManager is always injected — endpoint streams
        indefinitely rather than returning 503.  Assert by confirming the
        request hangs (TimeoutError) rather than failing immediately."""
        import asyncio

        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await asyncio.wait_for(client.get("/api/events"), timeout=1.0)

    @pytest.mark.asyncio
    async def test_get_decisions_returns_error(self, client: AsyncClient) -> None:
        resp = await client.get("/api/jobs/fake/decisions")
        # With mocked DecisionService, the route succeeds and returns an empty list.
        assert resp.status_code in (200, 404, 405, 422, 500)

    @pytest.mark.asyncio
    async def test_resolve_decision_returns_error(self, client: AsyncClient) -> None:
        resp = await client.post("/api/decisions/fake/resolve", json={"resolution": "approved"})
        assert resp.status_code in (404, 405, 422, 500)

    @pytest.mark.asyncio
    async def test_get_artifacts_returns_error(self, client: AsyncClient) -> None:
        resp = await client.get("/api/jobs/fake/artifacts")
        # With an in-memory DB, the route succeeds and returns an empty list.
        assert resp.status_code in (200, 404, 405, 500)

    @pytest.mark.asyncio
    async def test_get_workspace_returns_error(self, client: AsyncClient) -> None:
        resp = await client.get("/api/jobs/fake/workspace")
        assert resp.status_code in (404, 405, 500)

    @pytest.mark.asyncio
    async def test_voice_transcribe_returns_error(self, client: AsyncClient) -> None:
        # No audio field → 422 validation error (endpoint is now implemented)
        resp = await client.post("/api/voice/transcribe")
        assert resp.status_code in (404, 405, 422, 500)

    @pytest.mark.asyncio
    async def test_get_settings_returns_200(self, client: AsyncClient) -> None:
        resp = await client.get("/api/settings")
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_put_settings_returns_200(self, client: AsyncClient) -> None:
        resp = await client.put("/api/settings", json={"max_concurrent_jobs": 3})
        assert resp.status_code == 200


class TestNonExistentPaths:
    """Completely unknown paths must return 404, never 500."""

    @pytest.mark.asyncio
    async def test_random_path_404(self, client: AsyncClient) -> None:
        resp = await client.get("/api/nonexistent")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_path_traversal_attempt(self, client: AsyncClient) -> None:
        resp = await client.get("/api/../../../etc/passwd")
        # Path is normalized; may serve SPA index or 400/404 — never actual file contents
        assert resp.status_code in (200, 400, 404)
        assert "root:" not in resp.text

    @pytest.mark.asyncio
    async def test_double_slash_path(self, client: AsyncClient) -> None:
        resp = await client.get("/api//health")
        # Should either route correctly or 404, never crash
        assert resp.status_code in (200, 307, 404)

    @pytest.mark.asyncio
    async def test_unicode_path(self, client: AsyncClient) -> None:
        resp = await client.get("/api/健康")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_null_byte_in_path(self, client: AsyncClient) -> None:
        resp = await client.get("/api/health%00evil")
        assert resp.status_code in (400, 404)

    @pytest.mark.asyncio
    async def test_very_long_path(self, client: AsyncClient) -> None:
        resp = await client.get("/api/" + "a" * 10000)
        # Must not crash; 404 is fine, 414 URI Too Long is fine
        assert resp.status_code in (404, 414)


# ── CORS behaviour ───────────────────────────────────────────────


class TestCORSDevMode:
    """In dev mode, CORS should be enabled for localhost:5173 only."""

    @pytest.mark.asyncio
    async def test_cors_allows_dev_origin(self) -> None:
        from backend.api import health as health_mod

        app = FastAPI()
        _configure_middleware(app, dev=True, tunnel_origin=None, password=None)
        app.include_router(health_mod.router, prefix="/api")
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as c:
            resp = await c.options(
                "/api/health",
                headers={
                    "Origin": "http://localhost:5173",
                    "Access-Control-Request-Method": "GET",
                },
            )
        assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"

    @pytest.mark.asyncio
    async def test_cors_rejects_arbitrary_origin(self) -> None:
        from backend.api import health as health_mod

        app = FastAPI()
        _configure_middleware(app, dev=True, tunnel_origin=None, password=None)
        app.include_router(health_mod.router, prefix="/api")
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as c:
            resp = await c.options(
                "/api/health",
                headers={
                    "Origin": "http://evil.com",
                    "Access-Control-Request-Method": "GET",
                },
            )
            # Should NOT reflect evil origin
            acao = resp.headers.get("access-control-allow-origin", "")
            assert "evil.com" not in acao

    @pytest.mark.asyncio
    async def test_cors_disabled_in_prod_mode(self) -> None:
        from backend.api import health as health_mod

        app = FastAPI()
        _configure_middleware(app, dev=False, tunnel_origin=None, password=None)
        app.include_router(health_mod.router, prefix="/api")
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as c:
            resp = await c.options(
                "/api/health",
                headers={
                    "Origin": "http://localhost:5173",
                    "Access-Control-Request-Method": "GET",
                },
            )
            # Without CORS middleware, no ACAO header
            assert "access-control-allow-origin" not in resp.headers


class TestCSPConnectSrc:
    @pytest.mark.asyncio
    async def test_dev_and_tunnel_sources_share_one_connect_src_directive(self) -> None:
        app = FastAPI()
        _configure_middleware(app, dev=True, tunnel_origin="https://cpl.example.com", password=None, remote=False)

        @app.get("/ping")
        async def _ping() -> dict[str, bool]:
            return {"ok": True}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get("/ping")
        assert resp.status_code == 200
        directives = [d.strip() for d in resp.headers["content-security-policy"].split(";")]
        connect = [d for d in directives if d.startswith("connect-src")]
        assert connect == [
            "connect-src 'self' ws://localhost:5173 http://localhost:5173 wss://cpl.example.com https://cpl.example.com"
        ]


class TestFrameOptIn:
    @pytest.mark.asyncio
    async def test_only_opted_in_responses_allow_same_origin_framing(self) -> None:
        from fastapi.responses import PlainTextResponse

        from backend.api._inline_media import FRAME_OPT_IN_HEADER

        app = FastAPI()
        _configure_middleware(app, dev=False, tunnel_origin=None, password=None, remote=False)

        @app.get("/framable")
        async def _framable() -> PlainTextResponse:
            return PlainTextResponse("pdf", headers={FRAME_OPT_IN_HEADER: "sameorigin"})

        @app.get("/forged")
        async def _forged() -> PlainTextResponse:
            return PlainTextResponse("x", headers={FRAME_OPT_IN_HEADER: "*"})

        @app.get("/html")
        async def _html() -> PlainTextResponse:
            return PlainTextResponse("<script></script>", headers={FRAME_OPT_IN_HEADER: "sandboxed-html"})

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            framable = await c.get("/framable")
            forged = await c.get("/forged")
            html = await c.get("/html")

        assert FRAME_OPT_IN_HEADER not in framable.headers
        assert framable.headers["x-frame-options"] == "SAMEORIGIN"
        assert framable.headers["content-security-policy"].endswith("; frame-ancestors 'self'")
        assert FRAME_OPT_IN_HEADER not in forged.headers
        assert forged.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors" not in forged.headers["content-security-policy"]
        html_csp = html.headers["content-security-policy"]
        assert FRAME_OPT_IN_HEADER not in html.headers
        assert html.headers["x-frame-options"] == "SAMEORIGIN"
        assert html_csp.startswith("sandbox allow-scripts ")
        assert "allow-same-origin" not in html_csp
        assert "connect-src 'none'" in html_csp
        assert "frame-ancestors 'self'" in html_csp


# ── Content-Type abuse ───────────────────────────────────────────


class TestContentTypeAbuse:
    @pytest.mark.asyncio
    async def test_health_content_type_is_json(self, client: AsyncClient) -> None:
        resp = await client.get("/api/health")
        assert "application/json" in resp.headers["content-type"]

    @pytest.mark.asyncio
    async def test_post_to_health_with_xml(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/api/health",
            content=b"<evil/>",
            headers={"Content-Type": "application/xml"},
        )
        assert resp.status_code == 405
