"""Human UI session bootstrap for decision authority."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from backend.models.api_schemas import UiSessionResponse
from backend.services.auth.middleware import _is_https_request
from backend.services.auth.principals import csrf_token_for_response, is_same_origin_browser_fetch, issue_ui_session

router = APIRouter(tags=["auth"])


@router.get("/auth/csrf", response_model=UiSessionResponse)
async def get_ui_session(request: Request, response: Response) -> UiSessionResponse:
    """Issue (or refresh) the human UI session cookie and return its CSRF token.

    The served SPA also receives these cookies with ``index.html``; this
    endpoint covers dev servers and expired cookies. Only a same-origin browser
    fetch qualifies, so a plain HTTP client (an agent's shell tool) is refused.
    """
    if not is_same_origin_browser_fetch(request):
        raise HTTPException(status_code=403, detail="UI sessions are issued only to the CodePlane web UI")
    issue_ui_session(request, response, secure=_is_https_request(request))
    return UiSessionResponse(csrf_token=csrf_token_for_response(response))
