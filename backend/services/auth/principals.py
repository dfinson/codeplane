"""Caller principals for decision authority.

Two kinds of caller may resolve ``authorization`` decisions:

- a human using the served UI, proved by an HttpOnly ``cpl_ui`` cookie plus a
  matching ``X-CSRF-Token`` header derived from it. The cookie is issued only
  in exchange for the launch token in ``CODEPLANE_HOME/ui-launch-token``,
  which reaches the browser through the URL ``cpl up`` prints. Request headers
  are never trusted, because any local process can set them;
- the operator's MCP client, proved by the operator token stored in
  ``CODEPLANE_HOME/operator-token``.

Any other caller, including a hosted agent session, cannot. Transport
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
UI_SESSION_TTL: float = 30 * 86400

_ui_secret: bytes | None = None
_operator_token: str | None = None
_launch_token: str | None = None
LAUNCH_TOKEN_PARAM = "ui_token"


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


def _ui_token_age(token: str | None) -> float | None:
    """Seconds since a validly signed, unexpired token was issued, else ``None``."""
    if not token or token.count(".") != 2:
        return None
    body, _, signature = token.rpartition(".")
    if not hmac.compare_digest(signature.encode(), _sign("ui:" + body).encode()):
        return None
    try:
        issued = int(body.split(".", 1)[0])
    except ValueError:
        return None
    age = time.time() - issued
    return age if 0 <= age <= UI_SESSION_TTL else None


def _valid_ui_token(token: str | None) -> bool:
    return _ui_token_age(token) is not None


def issue_ui_session(request: Request, response: Response, *, secure: bool) -> None:
    """Attach the human session cookie and its readable CSRF companion.

    A valid token is reused until it passes half its lifetime, then replaced, so a
    session in regular use never reaches expiry.
    """
    token = request.cookies.get(UI_COOKIE_NAME)
    age = _ui_token_age(token)
    if token is None or age is None or age > UI_SESSION_TTL / 2:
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


def ui_launch_token() -> str:
    """Return the UI launch token, creating ``CODEPLANE_HOME/ui-launch-token`` on first use."""
    global _launch_token  # noqa: PLW0603
    if _launch_token is None:
        _launch_token = _read_or_create_secret("ui-launch-token", lambda: secrets.token_urlsafe(32))
    return _launch_token


def ui_launch_url(base_url: str) -> str:
    """The URL that bootstraps a human UI session in the browser that opens it."""
    return f"{base_url.rstrip('/')}/?{LAUNCH_TOKEN_PARAM}={ui_launch_token()}"


def has_launch_token(presented: str | None) -> bool:
    if not presented:
        return False
    return hmac.compare_digest(presented.encode(), ui_launch_token().encode())


def has_ui_session_cookie(request: Request) -> bool:
    return _valid_ui_token(request.cookies.get(UI_COOKIE_NAME))


def has_human_session(request: Request) -> bool:
    """Positive proof that a human using the served UI made this request."""
    token = request.cookies.get(UI_COOKIE_NAME)
    header = request.headers.get(CSRF_HEADER)
    if not _valid_ui_token(token) or not header:
        return False
    assert token is not None
    return hmac.compare_digest(header.encode(), _csrf_for(token).encode())


def human_principal(request: Request) -> str:  # noqa: ARG001 - single-operator deployment today
    """Resolver identity recorded for a human UI decision."""
    return "user:operator"


LOCAL_API_PRINCIPAL = "local:api"
"""Resolver identity recorded when a non-authorization decision is resolved without a human UI session."""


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
    if request is None:
        return False
    presented = request.headers.get(OPERATOR_TOKEN_HEADER)
    if not presented:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            presented = auth[7:].strip()
    if not presented:
        return False
    return hmac.compare_digest(presented.encode(), operator_token().encode())


def _reset_for_testing() -> None:
    global _operator_token, _ui_secret, _launch_token  # noqa: PLW0603
    _ui_secret = None
    _operator_token = None
    _launch_token = None
