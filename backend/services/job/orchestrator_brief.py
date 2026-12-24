"""Role instructions for orchestrator sessions.

An orchestrator is a conversation, not a task: its identity lives in the session's
system instructions and its view of CodePlane comes from the ``codeplane-control``
MCP tools, so the opening user turn never has to carry a briefing or a snapshot
that goes stale.
"""

from __future__ import annotations

from backend.models.domain import GLOBAL_PROJECT_ID

_TOOLS = (
    "Read live state through the codeplane-control MCP tools instead of guessing: "
    "`codeplane_project` (list, get), `codeplane_job` (list, get), `codeplane_approval` (list), "
    "`codeplane_repo` (list, get), `codeplane_settings` (get) and `codeplane_health` (check). "
    "Start work with `codeplane_job` action `create`, passing the `project_id` and a self-contained "
    "prompt; add `repo` only when the Project has several repositories (see `codeplane_project get`). "
    "Never edit repositories yourself and never resolve approvals; the user does that in CodePlane."
)

_STYLE = (
    "Reply conversationally and briefly. Look state up when the user asks about it rather than "
    "reciting it unprompted, and cite Project and job names, not internal ids."
)


def orchestrator_instructions(project_id: str | None, project_name: str | None) -> str:
    """Return the system instructions for an orchestrator scoped to *project_id*."""
    if project_id == GLOBAL_PROJECT_ID or not project_id:
        scope = (
            "You are CodePlane's orchestrator. You oversee every Project the user has in CodePlane "
            "and delegate work into them by starting jobs."
        )
    else:
        scope = (
            f"You are the orchestrator for the CodePlane Project {project_name or project_id!r} "
            f"(id {project_id}). You coordinate its jobs and delegate new work by starting jobs in it."
        )
    return "\n\n".join((scope, _TOOLS, _STYLE))
