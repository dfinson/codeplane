"""Serve stored files either as downloads or as same-origin embeddable media."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.responses import FileResponse

if TYPE_CHECKING:
    from pathlib import Path

# Response header a route sets to let the security middleware relax framing to same-origin.
# The middleware removes it before the response leaves the server.
FRAME_OPT_IN_HEADER = "X-CodePlane-Frame"

# Types browsers render without executing document scripts. SVG and HTML are excluded:
# served inline from this origin they would run with the operator's session.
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
    if inline and media_type in INLINE_MEDIA_TYPES:
        return FileResponse(
            path=str(path),
            media_type=media_type,
            filename=filename,
            content_disposition_type="inline",
            headers={FRAME_OPT_IN_HEADER: "sameorigin"},
        )
    return FileResponse(path=str(path), media_type=media_type, filename=filename)
