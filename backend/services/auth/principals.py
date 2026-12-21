"""Caller principals for decision authority.

Three kinds of caller can reach decision endpoints:

- a human using the served UI, proved by an HttpOnly ``cpl_ui`` cookie plus a
  matching ``X-CSRF-Token`` header derived from it;
- the operator's MCP client, proved by the operator token stored in
  ``CODEPLANE_HOME/operator-token``;
- a hosted agent session, identified by a session-scoped ``cpa_`` bearer token.

Only the first two may resolve ``authorization`` decisions. Transport
authentication (``middleware.is_request_authenticated``) trusts any localhost
caller when remote access is off, so it is not proof of a human.

This is a boundary against agent tools calling the API, not a sandbox: a
process running as the same OS user can still read the browser cookie store or
the operator token file.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from starlette.requests import Request
    from starlette.responses import Response

log = structlog.get_logger()

UI_COOKIE_NAME = "cpl_ui"
CSRF_COOKIE_NAME = "cpl_csrf"
CSRF_HEADER = "x-csrf-token"
OPERATOR_TOKEN_HEADER = "x-codeplane-operator-token"
AGENT_TOKEN_PREFIX = "cpa_"
UI_SESSION_TTL: float = 30 * 86400

_ui_secret: bytes | None = None
_operator_token: str | None = None


@dataclass(frozen=True, slots=True)
class AgentPrincipal:
    job_id: str
    project_id: str

    @property
    def name(self) -> str:
        return f"agent:{self.job_id}"


_agent_tokens: dict[str, AgentPrincipal] = {}


# --- human UI session -------------------------------------------------------


def _ui_key() -> bytes:
    """Signing key for UI session tokens, persisted so sessions survive restarts."""
    global _ui_secret  # noqa: PLW0603
    if _ui_secret is None:
        _ui_secret = bytes.fromhex(_read_or_create_secret("ui-session-key", lambda: secrets.token_hex(32)))
    return _ui_secret


def _sign(value: str) -> str:
    return hmac.new(_ui_key(), value.encode(), hashlib.sha256).hexdigest()


def _csrf_for(token: str) -> str:
    return _sign("csrf:" + token)


def _new_ui_token() -> str:
    body = f"{int(time.time())}.{secrets.token_hex(16)}"
    return f"{body}.{_sign('ui:' + body)}"


def _valid_ui_token(token: str | None) -> bool:
    if not token or token.count(".") != 2:
        return False
    body, _, signature = token.rpartition(".")
    if not hmac.compare_digest(signature.encode(), _sign("ui:" + body).encode()):
        return False
    try:
        issued = int(body.split(".", 1)[0])
    except ValueError:
        return False
    return 0 <= time.time() - issued <= UI_SESSION_TTL


def is_browser_document_request(request: Request) -> bool:
    """True for a top-level browser navigation (fetch metadata set by the browser)."""
    headers = request.headers
    return headers.get("sec-fetch-dest") == "document" and headers.get("sec-fetch-mode") == "navigate"


def is_same_origin_browser_fetch(request: Request) -> bool:
    """True when the browser reports a same-origin script fetch.

    Scripts cannot set ``Sec-Fetch-*`` headers, so this marks a request made by
    the served SPA rather than by a cross-site page.
    """
    return request.headers.get("sec-fetch-site") == "same-origin"


def issue_ui_session(request: Request, response: Response, *, secure: bool) -> None:
    """Attach the human session cookie and its readable CSRF companion."""
    token = request.cookies.get(UI_COOKIE_NAME)
    if token is None or not _valid_ui_token(token):
        token = _new_ui_token()
    max_age = int(UI_SESSION_TTL)
    response.set_cookie(
        key=UI_COOKIE_NAME, value=token, httponly=True, samesite="strict", secure=secure, max_age=max_age, path="/"
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=_csrf_for(token),
        httponly=False,
        samesite="strict",
        secure=secure,
        max_age=max_age,
        path="/",
    )


def csrf_token_for_response(response: Response) -> str:
    """Return the CSRF value just set on ``response`` by :func:`issue_ui_session`."""
    for name, value in response.raw_headers:
        if name.lower() == b"set-cookie" and value.startswith(CSRF_COOKIE_NAME.encode() + b"="):
            return value.split(b";", 1)[0].split(b"=", 1)[1].decode()
    raise RuntimeError("UI session was not issued on this response")


def has_human_session(request: Request) -> bool:
    """Positive proof that a human using the served UI made this request."""
    if agent_principal(request) is not None:
        return False
    token = request.cookies.get(UI_COOKIE_NAME)
    header = request.headers.get(CSRF_HEADER)
    if not _valid_ui_token(token) or not header:
        return False
    assert token is not None
    return hmac.compare_digest(header.encode(), _csrf_for(token).encode())


def human_principal(request: Request) -> str:  # noqa: ARG001 - single-operator deployment today
    """Resolver identity recorded for a human UI decision."""
    return "user:operator"


# --- operator MCP token ------------------------------------------------------


def _read_or_create_secret(name: str, factory: Callable[[], str]) -> str:
    from backend.config import get_codeplane_dir

    path: Path = get_codeplane_dir() / name
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        value = ""
    if not value:
        value = factory()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value)
        log.info("auth_secret_created", path=str(path))
    return value


def operator_token() -> str:
    """Return the operator token, creating ``CODEPLANE_HOME/operator-token`` on first use."""
    global _operator_token  # noqa: PLW0603
    if _operator_token is None:
        _operator_token = _read_or_create_secret("operator-token", lambda: secrets.token_urlsafe(32))
    return _operator_token


def has_operator_token(request: Request | None) -> bool:
    if request is None or agent_principal(request) is not None:
        return False
    presented = request.headers.get(OPERATOR_TOKEN_HEADER)
    if not presented:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer ") and not auth[7:].startswith(AGENT_TOKEN_PREFIX):
            presented = auth[7:].strip()
    if not presented:
        return False
    return hmac.compare_digest(presented.encode(), operator_token().encode())


# --- agent session tokens ----------------------------------------------------


def issue_agent_token(job_id: str, project_id: str) -> str:
    """Issue a token for a hosted session, replacing any earlier one for the job."""
    revoke_agent_tokens(job_id)
    token = AGENT_TOKEN_PREFIX + secrets.token_urlsafe(32)
    _agent_tokens[token] = AgentPrincipal(job_id=job_id, project_id=project_id)
    return token


def revoke_agent_tokens(job_id: str) -> int:
    stale = [token for token, principal in _agent_tokens.items() if principal.job_id == job_id]
    for token in stale:
        del _agent_tokens[token]
    return len(stale)


def presented_agent_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if token.startswith(AGENT_TOKEN_PREFIX):
            return token
    return None


def agent_principal(request: Request | None) -> AgentPrincipal | None:
    """Return the agent principal for a request carrying an agent token.

    A request that presents an unknown or revoked agent token is still treated
    as an agent (``AgentPrincipal`` with empty ids) so it can never pass as a
    human or operator.
    """
    if request is None:
        return None
    token = presented_agent_token(request)
    if token is None:
        return None
    return _agent_tokens.get(token) or AgentPrincipal(job_id="", project_id="")


def _reset_for_testing() -> None:
    global _operator_token, _ui_secret  # noqa: PLW0603
    _ui_secret = None
    _agent_tokens.clear()
    _operator_token = None
