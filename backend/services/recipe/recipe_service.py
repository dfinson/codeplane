"""Project-scoped task assignment and execution."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from backend.models.domain import RepoNotAllowedError, StateConflictError

if TYPE_CHECKING:
    from backend.models.domain import Job, TaskLink
    from backend.persistence.task_link_repo import TaskLinkRepository
    from backend.persistence.tracker_link_repo import TrackerLinkRepository
    from backend.services.project.project_service import ProjectService
    from backend.services.task_execution_service import TaskExecutionService


class RecipeService:
    """Project-scoped task assignment with application-scoped execution delegation."""

    def __init__(
        self,
        task_link_repo: TaskLinkRepository,
        project_service: ProjectService,
        *,
        tracker_link_repo: TrackerLinkRepository | None = None,
        execution_service: TaskExecutionService | None = None,
    ) -> None:
        self._task_link_repo = task_link_repo
        self._project_service = project_service
        self._tracker_link_repo = tracker_link_repo
        self._execution = execution_service

    async def create_manual_task_link(
        self,
        *,
        project_id: str,
        repo_path: str,
        tracker_link_id: str | None = None,
        tracker_ticket_ref: str,
        prompt_override: str,
        output_routes: list[str] | None = None,
    ) -> TaskLink:
        """Create a fresh TaskLink directly against an existing tracker ticket."""
        project = await self._project_service.get(project_id)
        resolved_repo_path = str(Path(repo_path).expanduser().resolve())
        if resolved_repo_path not in project.repo_paths:
            raise RepoNotAllowedError(f"Repo path '{resolved_repo_path}' does not belong to Project '{project_id}'.")
        if tracker_link_id is not None:
            if self._tracker_link_repo is None:
                raise StateConflictError("TrackerLink validation is unavailable.")
            tracker_link = await self._tracker_link_repo.get(tracker_link_id)
            if tracker_link is None or tracker_link["project_id"] != project_id:
                raise StateConflictError(f"TrackerLink '{tracker_link_id}' does not belong to Project '{project_id}'.")
        if tracker_link_id is None:
            return await self._task_link_repo.create_manual(
                project_id=project_id,
                repo_path=resolved_repo_path,
                tracker_ticket_ref=tracker_ticket_ref,
                prompt_override=prompt_override,
                output_routes=output_routes,
            )
        return await self._task_link_repo.create_manual(
            project_id=project_id,
            repo_path=resolved_repo_path,
            tracker_link_id=tracker_link_id,
            tracker_ticket_ref=tracker_ticket_ref,
            prompt_override=prompt_override,
            output_routes=output_routes,
        )

    async def list_task_links(self, project_id: str) -> list[TaskLink]:
        """List tasks; the coordinator owns state reconciliation."""
        return await self._require_execution().list_task_links(project_id)

    @staticmethod
    def _derive_prompt(task_link: TaskLink) -> str:
        """Use an explicit override or identify an existing historical task.

        Source-backed rows retain their IDs without a stored task body. Their
        agent must locate the existing definition or report missing requirements.
        """
        if task_link.prompt_override:
            return task_link.prompt_override
        return (
            f"Implement task '{task_link.story_node_id}' in this repo. Locate and follow "
            "its full task definition in the repository for complete requirements. "
            "If the definition is missing, report that rather than inventing requirements. "
            "This prompt only identifies which task to implement."
        )

    def _require_execution(self) -> TaskExecutionService:
        if self._execution is None:
            raise StateConflictError("Task execution requires the application's shared TaskExecutionService.")
        return self._execution

    async def start_task_link(self, project_id: str, task_link_id: str) -> tuple[TaskLink, Job]:
        """Start through the coordinator; callers must not hold a writer transaction."""
        return await self._require_execution().start_task_link(project_id, task_link_id)

    async def handle_job_completed(self, job_id: str, *, resolution: str | None) -> list[Job]:
        return await self._require_execution().handle_job_completed(job_id, resolution=resolution)

    async def spawn_approved_task_link(self, task_link_id: str, *, parent_job_id: str | None) -> Job | None:
        return await self._require_execution().spawn_approved_task_link(task_link_id, parent_job_id=parent_job_id)

    async def handle_job_failed(self, job_id: str) -> None:
        await self._require_execution().handle_job_failed(job_id)
