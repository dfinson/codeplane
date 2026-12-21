"""Locate provider agent definitions installed for the current user.

CodePlane does not ship or interpret agent methodology. It only checks that a
named agent is installed for a provider and, for providers without native
agent selection, reads its instructions so they can be appended to the
session's system prompt.
"""

from __future__ import annotations

import re
from pathlib import Path

_FRONTMATTER = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.DOTALL)


def _home() -> Path:
    return Path.home()


def agent_file(sdk: str, name: str) -> Path | None:
    """Return the installed agent definition for ``sdk``, or None."""
    if sdk == "copilot":
        root = _home() / ".copilot" / "agents"
        candidates = [root / f"{name}.agent.md", root / f"{name}.md"]
    elif sdk == "claude":
        candidates = [_home() / ".claude" / "agents" / f"{name}.md"]
    else:
        return None
    return next((path for path in candidates if path.is_file()), None)


def agent_instructions(sdk: str, name: str) -> str | None:
    """The agent body without its YAML frontmatter, for prompt injection."""
    path = agent_file(sdk, name)
    if path is None:
        return None
    return _FRONTMATTER.sub("", path.read_text(encoding="utf-8"), count=1).strip() or None
