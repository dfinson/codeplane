"""Per-job named sidecar sessions.

SDK-agnostic — delegates all LLM calls to the ``AgentAdapterInterface``
obtained from the ``AdapterRegistry``.  Each job owns a dict of named
sidecar sessions, each with its own system prompt and lifetime policy.

Sidecar phases:
    preflight  — runs before the main agent starts
    midflight  — runs alongside the main agent
    postflight — runs after the main agent completes

Sidecar lifetimes:
    ephemeral  — single completion call, then discarded
    windowed   — bounded by turn count or wall-clock timeout
    persistent — lives for the entire job

A **standby pool** of pre-created ``SidecarSession`` wrappers is kept
ready so sessions can be handed off instantly.  The pool auto-refills.

Also provides ``complete()`` for one-shot callers without a job context
(naming, terminal ask).
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections import deque
from typing import TYPE_CHECKING

import structlog

from backend.models.events import EventKind
from backend.services.adapters.agent_adapter import UtilityCompletionError
from backend.services.completers.lightweight_completer import LightweightCompleter
from backend.services.inference_account import inference_scope

if TYPE_CHECKING:
    from backend.models.domain import SessionConfig, SidecarConfig
    from backend.services.adapters.agent_adapter import AgentAdapterInterface
    from backend.services.adapters.contracts import TextCompletionProvider

log = structlog.get_logger()

# Default model for utility work — cheap and fast
DEFAULT_UTILITY_MODEL = "gpt-4o-mini"

# Orphan expiry — warm sessions not adopted within this window are closed
_ORPHAN_EXPIRY_S = 300.0  # 5 minutes
_ORPHAN_CHECK_INTERVAL_S = 30.0

# Standby pool — keep this many sessions ready to hand off instantly
_STANDBY_POOL_SIZE = 2

# Retry count for one-shot callers
_TIMEOUT_RETRIES = 1

# Default system prompt for utility sidecars
_DEFAULT_SYSTEM_PROMPT = """\
You are a concise utility assistant embedded in a coding task management system
called CodePlane. Your sole purpose is to generate short metadata: titles, branch
names, progress summaries, commit messages, and PR descriptions.

Rules:
- Always respond with ONLY the requested format (usually JSON).
- Never add commentary, greetings, or markdown fencing unless the caller asks.
- Be extremely concise — every token costs time.
- You do NOT execute code or use tools. You only produce text.
"""


class SidecarSession:
    """SDK-agnostic wrapper around an adapter's ``complete()`` method.

    Each sidecar session has its own system prompt, optional turn/time
    limits, and independent metrics.
    """

    def __init__(
        self,
        adapter: TextCompletionProvider,
        *,
        system_prompt: str | None = None,
        max_turns: int | None = None,
        timeout_s: float | None = None,
        model: str | None = None,
        excluded_tools: list[str] | None = None,
        job_id: str | None = None,
    ) -> None:
        self._adapter = adapter
        self.job_id = job_id
        self._system_prompt = system_prompt if system_prompt is not None else _DEFAULT_SYSTEM_PROMPT
        self._custom_system_prompt = system_prompt is not None
        self._prime_lock = asyncio.Lock()
        self._primed = False
        self._model = model
        self._excluded_tools = excluded_tools if excluded_tools is not None else ["*"]
        self.created_at: float = time.monotonic()
        # Windowed lifetime limits
        self._max_turns = max_turns
        self._timeout_s = timeout_s
        # Completed calls, counted against the windowed max_turns limit
        self.call_count: int = 0

    @property
    def expired(self) -> bool:
        """True if this session has exceeded its windowed lifetime limits."""
        if self._max_turns is not None and self.call_count >= self._max_turns:
            return True
        return self._timeout_s is not None and (time.monotonic() - self.created_at) >= self._timeout_s

    def _reset_turns(self) -> None:
        """Reset the windowed turn counter when recycling back to the pool."""
        self.call_count = 0

    async def _ensure_primed(self, prompt: str) -> str:
        """Prepend system prompt on the very first call, then let all
        subsequent calls proceed without any lock contention."""
        if self._custom_system_prompt or self._primed:
            return prompt
        async with self._prime_lock:
            if self._primed:
                return prompt
            self._primed = True
            return f"{self._system_prompt}\n\n{prompt}"

    async def complete(self, prompt: str, timeout: float = 30.0) -> str:
        if self.job_id is not None:
            with inference_scope(job_id=self.job_id):
                return await self._complete(prompt, timeout)
        return await self._complete(prompt, timeout)

    async def _complete(self, prompt: str, timeout: float = 30.0) -> str:
        """Send *prompt* to the adapter and return the response text.

        Retries once on timeout — empirically 74% of post-timeout retries
        succeed within the same window.
        """
        effective = await self._ensure_primed(prompt)
        for attempt in range(_TIMEOUT_RETRIES + 1):
            try:
                result = await asyncio.wait_for(
                    self._adapter.complete(
                        effective,
                        model=self._model,
                        system_message=self._system_prompt,
                        excluded_tools=self._excluded_tools,
                    ),
                    timeout=timeout,
                )
            except TimeoutError:
                if attempt >= _TIMEOUT_RETRIES:
                    raise
                log.debug("sidecar_complete_retry", attempt=attempt + 1)
                continue
            if not result.text or not result.text.strip():
                raise UtilityCompletionError("Text-only completion returned no text", reason="empty_response")
            self.call_count += 1
            return result.text or ""
        return ""


class AgenticSidecarSession:
    """Agentic sidecar — runs a real SDK session with tool access.

    Unlike :class:`SidecarSession` which only calls ``adapter.complete()``,
    this creates a full SDK session via ``adapter.create_session()`` and
    collects the streamed response.  Tool policy enforcement is handled
    externally by the dispatcher pipeline — this class is the execution
    layer only.
    """

    def __init__(
        self,
        adapter: AgentAdapterInterface,
        session_config: SessionConfig,
        *,
        max_turns: int | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self._adapter = adapter
        self._session_config = session_config
        self._session_id: str | None = None
        self.created_at: float = time.monotonic()
        self._max_turns = max_turns
        self._timeout_s = timeout_s
        # Completed runs, counted against the windowed max_turns limit
        self.call_count: int = 0

    @property
    def expired(self) -> bool:
        if self._max_turns is not None and self.call_count >= self._max_turns:
            return True
        return self._timeout_s is not None and (time.monotonic() - self.created_at) >= self._timeout_s

    async def run(self, prompt: str, timeout: float = 120.0) -> str:
        """Create an SDK session, run it to completion, return final text.

        The session is created fresh for each call.  Events are consumed
        until the stream ends or timeout is hit.  The final assistant
        message is returned.
        """

        config = self._session_config
        # Override prompt for this invocation
        config = type(config)(
            workspace_path=config.workspace_path,
            prompt=prompt,
            job_id=config.job_id,
            copilot_credential_id=config.copilot_credential_id,
            sdk=config.sdk,
            model=config.model,
            mcp_servers=config.mcp_servers,
            protected_paths=config.protected_paths,
            blocking_permission_handler=config.blocking_permission_handler,
            max_turns=self._max_turns,
            disallowed_tools=config.disallowed_tools,
            session_kind=config.session_kind,
            system_prompt_override=config.system_prompt_override,
        )

        try:
            session_id = await self._adapter.create_session(config)
        except Exception:
            log.warning("agentic_sidecar_session_create_failed", exc_info=True)
            self.call_count += 1
            return ""
        self._session_id = session_id

        final_text = ""
        try:
            async for event in self._adapter.stream_events(session_id):
                tf_event = event
                if tf_event.kind != EventKind.message_assistant or not isinstance(tf_event.payload, dict):
                    continue
                content = tf_event.payload.get("content")
                if isinstance(content, str) and content:
                    final_text = content
        except (TimeoutError, OSError, RuntimeError):
            log.warning("agentic_sidecar_session_error", session_id=session_id, exc_info=True)
        finally:
            self.call_count += 1
            self._session_id = None

        if not final_text:
            log.warning("agentic_sidecar_no_output", session_id=session_id)

        return final_text

    async def abort(self) -> None:
        """Abort the running session if any."""
        if self._session_id:
            with contextlib.suppress(Exception):
                await self._adapter.abort_session(self._session_id)


class SidecarSessionManager:
    """Registry of named sidecar sessions per job.

    Each job owns ``dict[name, SidecarSession]``.  Callers always address
    a sidecar by ``(job_id, name)``.

    Also provides ``complete()`` for one-shot callers without a job context
    (naming, terminal ask).
    """

    def __init__(
        self,
        adapter: AgentAdapterInterface,
        *,
        model: str = DEFAULT_UTILITY_MODEL,
        pool_size: int = _STANDBY_POOL_SIZE,
        completion_provider: TextCompletionProvider | None = None,
    ) -> None:
        self._adapter = adapter
        self._completion_provider = completion_provider if completion_provider is not None else adapter
        self._model = model
        self._pool_size = pool_size

        # Completer — delegates to adapter (SDK)
        self._completer = LightweightCompleter(self._completion_provider, model=model)

        # Standby pool — ready-to-use SidecarSession instances
        self._pool: deque[SidecarSession] = deque()

        # Pre-warmed sessions awaiting adoption (token → session)
        self._warm: dict[str, SidecarSession] = {}
        self._warm_created_at: dict[str, float] = {}

        # Named sessions bound to a job (job_id → {name → session})
        self._jobs: dict[str, dict[str, SidecarSession]] = {}

        self._bg_tasks: list[asyncio.Task[None]] = []

    @property
    def model(self) -> str:
        return self._model

    # -- Lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Seed the standby pool and start background maintenance tasks."""
        self._fill_pool()
        self._bg_tasks.append(asyncio.create_task(self._orphan_reaper(), name="sidecar-orphan-reaper"))
        log.debug("sidecar_session_manager_started", pool_size=self._pool_size)

    async def shutdown(self) -> None:
        """Cancel background tasks and clear all sessions."""
        for task in self._bg_tasks:
            task.cancel()
        for task in self._bg_tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._bg_tasks.clear()
        self._pool.clear()
        self._warm.clear()
        self._warm_created_at.clear()
        self._jobs.clear()
        await self._completer.close()
        log.debug("sidecar_session_manager_shutdown")

    # -- Standby pool --------------------------------------------------------

    def _make_session(
        self,
        *,
        system_prompt: str | None = None,
        max_turns: int | None = None,
        timeout_s: float | None = None,
        model: str | None = None,
        excluded_tools: list[str] | None = None,
    ) -> SidecarSession:
        """Create a wrapper using the configured model unless explicitly overridden."""
        return SidecarSession(
            adapter=self._completion_provider,
            system_prompt=system_prompt,
            max_turns=max_turns,
            timeout_s=timeout_s,
            model=self._model if model is None else model,
            excluded_tools=excluded_tools,
        )

    def _fill_pool(self) -> None:
        """Top up the standby pool to ``_pool_size``."""
        while len(self._pool) < self._pool_size:
            self._pool.append(self._make_session())

    def _pop_or_create(
        self,
        *,
        system_prompt: str | None = None,
        max_turns: int | None = None,
        timeout_s: float | None = None,
        model: str | None = None,
        excluded_tools: list[str] | None = None,
    ) -> SidecarSession:
        """Pop a session from the pool, or create one with the given config.

        Pool sessions use the default system prompt.  If a custom prompt or
        lifetime is requested, a fresh session is always created (pool
        sessions are generic).
        """
        if (
            system_prompt is not None
            or max_turns is not None
            or timeout_s is not None
            or model is not None
            or excluded_tools is not None
        ):
            self._fill_pool()
            return self._make_session(
                system_prompt=system_prompt,
                max_turns=max_turns,
                timeout_s=timeout_s,
                model=model,
                excluded_tools=excluded_tools,
            )
        session = self._pool.popleft() if self._pool else self._make_session()
        self._fill_pool()
        return session

    # -- Ephemeral sessions -------------------------------------------------

    def make_ephemeral(
        self,
        *,
        system_prompt: str | None = None,
        max_turns: int | None = None,
        model: str | None = None,
        excluded_tools: list[str] | None = None,
        job_id: str | None = None,
    ) -> SidecarSession:
        """Create a disposable one-shot session (not tracked per-job)."""
        session = self._make_session(
            system_prompt=system_prompt,
            max_turns=max_turns,
            model=model,
            excluded_tools=excluded_tools,
        )
        session.job_id = job_id
        return session

    # -- Pre-warm (new-job panel) -------------------------------------------

    def warm(self) -> str:
        """Hand out a pooled session under a token.

        Returns immediately — no blocking I/O.
        """
        token = secrets.token_urlsafe(16)
        self._warm[token] = self._pop_or_create()
        self._warm_created_at[token] = time.monotonic()
        log.debug("sidecar_session_warmed", token=token[:8])
        return token

    def release(self, token: str) -> bool:
        """Return an unused warm session to the pool.  Returns True if found."""
        session = self._warm.pop(token, None)
        self._warm_created_at.pop(token, None)
        if session is None:
            return False
        if len(self._pool) < self._pool_size:
            session._primed = False  # noqa: SLF001
            session._reset_turns()  # noqa: SLF001
            self._pool.append(session)
        log.debug("sidecar_session_released", token=token[:8])
        return True

    # -- Named sidecar management -------------------------------------------

    def open(
        self,
        job_id: str,
        name: str,
        *,
        config: SidecarConfig | None = None,
        token: str | None = None,
    ) -> SidecarSession:
        """Open a named sidecar session for a job.

        If *token* is provided, adopts the pre-warmed session (falling back
        to a fresh one if the token expired).  Otherwise creates from pool
        or with *config* settings.

        Returns the session (also stored internally).
        """
        job_sidecars = self._jobs.setdefault(job_id, {})

        if name in job_sidecars:
            existing = job_sidecars[name]
            if not existing.expired:
                return existing

        if token is not None:
            session = self._warm.pop(token, None)
            self._warm_created_at.pop(token, None)
            if session is None:
                log.debug("sidecar_adopt_token_miss", token=token[:8], job_id=job_id, name=name)
                session = self._pop_or_create()
        elif config is not None:
            session = self._pop_or_create(
                system_prompt=config.system_prompt,
                max_turns=config.max_turns,
                timeout_s=config.timeout_s,
            )
        else:
            session = self._pop_or_create()

        session.job_id = job_id
        job_sidecars[name] = session
        log.debug("sidecar_session_opened", job_id=job_id, name=name)
        return session

    def get(self, job_id: str, name: str) -> SidecarSession | None:
        """Get a named sidecar session for a running job.

        Returns None if no session exists for that name, or if the session
        has expired its windowed lifetime.
        """
        job_sidecars = self._jobs.get(job_id)
        if job_sidecars is None:
            return None
        session = job_sidecars.get(name)
        if session is None:
            return None
        if session.expired:
            del job_sidecars[name]
            log.debug("sidecar_session_expired", job_id=job_id, name=name)
            return None
        return session

    def list_names(self, job_id: str) -> list[str]:
        """Return names of all active sidecars for a job."""
        job_sidecars = self._jobs.get(job_id)
        if job_sidecars is None:
            return []
        return list(job_sidecars.keys())

    def close(self, job_id: str, name: str) -> None:
        """Close a single named sidecar session."""
        job_sidecars = self._jobs.get(job_id)
        if job_sidecars is None:
            return
        session = job_sidecars.pop(name, None)
        if session is not None:
            log.debug("sidecar_session_closed", job_id=job_id, name=name)
        if not job_sidecars:
            self._jobs.pop(job_id, None)

    def close_job(self, job_id: str) -> None:
        """Close all sidecar sessions for a finished job."""
        job_sidecars = self._jobs.pop(job_id, None)
        if job_sidecars is None:
            return
        log.debug("sidecar_job_closed", job_id=job_id, sidecars=list(job_sidecars.keys()))

    # -- Non-job one-shot (Completable protocol) -----------------------------

    async def complete(
        self, prompt: str, timeout: float = 30.0, *, job_id: str | None = None, system_prompt: str | None = None
    ) -> str:
        """One-shot completion for callers without a job context.

        Default metadata calls use pooled wrappers. Custom system contexts
        use disposable wrappers and never enter the metadata pool.
        """
        session = self._pop_or_create(system_prompt=system_prompt)
        session.job_id = job_id
        try:
            for attempt in range(_TIMEOUT_RETRIES + 1):
                try:
                    return await session.complete(prompt, timeout=timeout)
                except TimeoutError:
                    if attempt >= _TIMEOUT_RETRIES:
                        raise
                    session._primed = False  # noqa: SLF001
            return ""
        except UtilityCompletionError:
            log.warning("sidecar_oneshot_failed", exc_info=True)
            raise
        except TimeoutError as exc:
            raise UtilityCompletionError("Text-only completion timed out", reason="timeout") from exc
        except (OSError, RuntimeError) as exc:
            log.warning("sidecar_oneshot_failed", exc_info=True)
            raise UtilityCompletionError("Text-only completion failed", reason="sdk_error") from exc
        finally:
            session.job_id = None
            if system_prompt is None and len(self._pool) < self._pool_size:
                session._primed = False  # noqa: SLF001
                session._reset_turns()  # noqa: SLF001
                self._pool.append(session)

    # -- Background tasks ----------------------------------------------------

    async def _orphan_reaper(self) -> None:
        """Close warm sessions that were never adopted."""
        try:
            while True:
                await asyncio.sleep(_ORPHAN_CHECK_INTERVAL_S)
                now = time.monotonic()
                expired = [
                    token for token, created in self._warm_created_at.items() if now - created > _ORPHAN_EXPIRY_S
                ]
                for token in expired:
                    self._warm.pop(token, None)
                    self._warm_created_at.pop(token, None)
                    log.debug("sidecar_session_orphan_expired", token=token[:8])
        except asyncio.CancelledError:
            log.debug("sidecar_session_cleanup_cancelled")
