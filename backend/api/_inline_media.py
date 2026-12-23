"""Serve stored files either as downloads or as same-origin embeddable media."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.responses import FileResponse

if TYPE_CHECKING:
    from pathlib import Path

# Response header a route sets to let the security middleware relax framing to same-origin.
# The middleware removes it before the response leaves the server.
FRAME_OPT_IN_HEADER = "X-CodePlane-Frame"
FRAME_SAME_ORIGIN = "sameorigin"
FRAME_SANDBOXED_HTML = "sandboxed-html"

# HTML documents (rendered specs, reports) run their own scripts, but only inside a CSP
# sandbox: the document gets an opaque origin even when opened directly, so it never sees
# the operator's cookies or same-origin API. Fetches, subresource loads and form posts are
# blocked, but a script can still navigate its own browsing context, so this is not network
# isolation: treat anything the document can read as something it could send elsewhere.
# Inline and eval'd scripts are allowed because self-contained renders bundle everything.
# Popups stay disabled so an artifact cannot open unsandboxed windows of its own.
SANDBOXED_HTML_CSP = "; ".join(
    [
        "sandbox allow-scripts",
        "default-src 'none'",
        "script-src 'unsafe-inline' 'unsafe-eval' data: blob:",
        "style-src 'unsafe-inline' data: blob:",
        "img-src data: blob:",
        "font-src data:",
        "media-src data: blob:",
        "connect-src 'none'",
        "form-action 'none'",
        "base-uri 'none'",
        "frame-ancestors 'self'",
    ]
)

HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})

# Types browsers render without executing document scripts. SVG is excluded: served
# inline from this origin it would run with the operator's session.
INLINE_MEDIA_TYPES = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/avif",
        "image/bmp",
        "video/mp4",
        "video/webm",
        "video/ogg",
    }
)


def media_file_response(path: Path, media_type: str, filename: str, *, inline: bool) -> FileResponse:
    if inline:
        base_type = media_type.split(";")[0].strip().lower()
        frame = (
            FRAME_SAME_ORIGIN
            if base_type in INLINE_MEDIA_TYPES
            else FRAME_SANDBOXED_HTML
            if base_type in HTML_TYPES
            else None
        )
        if frame is not None:
            return FileResponse(
                path=str(path),
                media_type=media_type,
                filename=filename,
                content_disposition_type="inline",
                headers={FRAME_OPT_IN_HEADER: frame},
            )
    return FileResponse(path=str(path), media_type=media_type, filename=filename)
