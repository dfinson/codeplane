"""Human UI session bootstrap for decision authority."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request, Response

from backend.models.api_schemas import UiSessionResponse
from backend.services.auth.middleware import _is_https_request
from backend.services.auth.principals import (
    LAUNCH_TOKEN_PARAM,
    csrf_token_for_response,
    has_launch_token,
    has_ui_session_cookie,
    issue_ui_session,
)

router = APIRouter(tags=["auth"])


@router.get("/auth/csrf", response_model=UiSessionResponse)
async def get_ui_session(
    request: Request,
    response: Response,
    ui_token: str | None = Query(default=None, alias=LAUNCH_TOKEN_PARAM),
) -> UiSessionResponse:
    """Renew the human UI session, or start one in exchange for the launch token.

    A caller with neither a valid session cookie nor the launch token printed
    by ``cpl up`` is refused, whatever headers it sends.
    """
    if not has_ui_session_cookie(request) and not has_launch_token(ui_token):
        raise HTTPException(status_code=403, detail="Open CodePlane from the URL printed by `cpl up`")
    issue_ui_session(request, response, secure=_is_https_request(request))
    return UiSessionResponse(csrf_token=csrf_token_for_response(response))
