"""Dishka dependency-injection providers for CodePlane.

Defines the DI container wiring that replaces the previous hand-rolled
``app.state`` approach.  APP-scoped services are created once at startup
(via ``from_context``); REQUEST-scoped services are created per HTTP request.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, NewType

import httpx
from dishka import Provider, Scope, from_context, provide
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import CPLConfig
from backend.persistence.catalog_repo import CatalogRepository
from backend.persistence.cost_attribution_repo import CostAttributionRepository
from backend.persistence.decision_repo import DecisionRepository
from backend.persistence.event_repo import EventRepository
from backend.persistence.execution_profile_repo import ExecutionProfileRepository
from backend.persistence.file_access_repo import FileAccessRepository
from backend.persistence.inbox_repo import InboxRepository
from backend.persistence.integration_repo import IntegrationRepository
from backend.persistence.job_repo import JobRepository
from backend.persistence.latency_attribution_repo import LatencyAttributionRepository
from backend.persistence.project_repo import ProjectRepository
from backend.persistence.recipe_repo import RecipeRepository
from backend.persistence.recipe_run_repo import RecipeRunRepository
from backend.persistence.review_comment_repo import ReviewCommentRepository
from backend.persistence.sidecar_template_repo import SidecarTemplateRepository
from backend.persistence.step_repo import StepRepository
from backend.persistence.story_version_repo import StoryVersionRepository
from backend.persistence.task_link_repo import TaskLinkRepository
from backend.persistence.telemetry_spans_repo import TelemetrySpansRepository
from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository
from backend.persistence.tracker_link_repo import TrackerLinkRepository
from backend.persistence.user_policy_repo import UserPolicyRepository
from backend.services.action_policy.user_policy_service import UserPolicyService
from backend.services.adapters.platform_adapter import PlatformRegistry
from backend.services.analytics.analytics_service import AnalyticsService
from backend.services.analytics.model_pricing import ModelPricingService
from backend.services.analytics.telemetry_query_service import TelemetryQueryService
from backend.services.artifacts.artifact_service import ArtifactService
from backend.services.artifacts.diff_service import DiffService
from backend.services.artifacts.review_comment_service import ReviewCommentService
from backend.services.catalog import CatalogService
from backend.services.completers.naming_service import NamingService
from backend.services.completers.narrator_completer import NarratorCompleter
from backend.services.completers.voice_service import VoiceService
from backend.services.events.event_bus import EventBus
from backend.services.events.ingest_service import IngestService
from backend.services.events.sse_manager import SSEManager
from backend.services.git.git_service import GitService
from backend.services.ingest.claude_source import ClaudeSessionStateWatcher
from backend.services.ingest.history_registration import HistoryRegistration
from backend.services.ingest.mapping_registry import MappingRegistry
from backend.services.ingest.record_service import ObservationRecords
from backend.services.job.decision_service import DecisionService
from backend.services.job.job_service import JobService
from backend.services.merge_service import MergeService
from backend.services.profiles.profile_service import ExecutionProfileService
from backend.services.project.project_service import ProjectService
from backend.services.recipe.control import RecipeControlService
from backend.services.recipe.definition_service import RecipeDefinitionService
from backend.services.recipe.inspection import RecipeInspectionService
from backend.services.recipe.recipe_service import RecipeService
from backend.services.recipe.review_service import ReviewService
from backend.services.runtime import RuntimeService
from backend.services.sharing.push_service import PushService
from backend.services.sharing.share_service import ShareService
from backend.services.sidecar.dispatcher import SidecarDispatcher
from backend.services.sidecar.session import SidecarSessionManager
from backend.services.sidecar.template_service import SidecarTemplateService
from backend.services.steps.diff_service import StepDiffService
from backend.services.story.service import StoryService
from backend.services.task_execution_service import TaskExecutionService
from backend.services.terminal.terminal_service import TerminalService
from backend.services.tracker_sync_service import TrackerSyncService
from backend.services.tracker_write_service import TrackerWriteService
from backend.services.trail import TrailService

# NewType wrappers for plain values that need unique DI keys
CachedModelsBySdk = NewType("CachedModelsBySdk", dict[str, Any])
VoiceMaxBytes = NewType("VoiceMaxBytes", int)
PreviewHttpClient = NewType("PreviewHttpClient", httpx.AsyncClient)


class _RejectPreviewCookies(DefaultCookiePolicy):
    def set_ok(self, cookie: Any, request: Any) -> bool:
        return False

    def return_ok(self, cookie: Any, request: Any) -> bool:
        return False


class AppProvider(Provider):
    """APP-scoped services — created once during startup, live for the
    duration of the process.  Values are injected via the container's
    ``context`` dict at creation time."""

    scope = Scope.APP

    config = from_context(provides=CPLConfig)
    session_factory = from_context(provides=async_sessionmaker)
    event_bus = from_context(provides=EventBus)
    sse_manager = from_context(provides=SSEManager)
    decision_service = from_context(provides=DecisionService)
    runtime_service = from_context(provides=RuntimeService)
    merge_service = from_context(provides=MergeService)
    platform_registry = from_context(provides=PlatformRegistry)
    sidecar_sessions = from_context(provides=SidecarSessionManager)
    sidecar_dispatcher = from_context(provides=SidecarDispatcher)
    voice_service = from_context(provides=VoiceService)
    cached_models = from_context(provides=CachedModelsBySdk)
    voice_max_bytes = from_context(provides=VoiceMaxBytes)
    push_service = from_context(provides=PushService)
    share_service = from_context(provides=ShareService)
    trail_service = from_context(provides=TrailService)
    terminal_service = from_context(provides=TerminalService)
    narrator_completer = from_context(provides=NarratorCompleter)
    ingest_service = from_context(provides=IngestService)
    model_pricing = from_context(provides=ModelPricingService)
    claude_session_watcher = from_context(provides=ClaudeSessionStateWatcher)
    tracker_sync_service = from_context(provides=TrackerSyncService)

    @provide
    def git_service(self, config: CPLConfig) -> GitService:
        return GitService(config)

    tracker_write_service = from_context(provides=TrackerWriteService)
    task_execution_service = from_context(provides=TaskExecutionService)

    @provide
    def diff_service(
        self,
        git_service: GitService,
        event_bus: EventBus,
        sf: async_sessionmaker[AsyncSession],
    ) -> DiffService:
        return DiffService(git_service=git_service, event_bus=event_bus, session_factory=sf)

    @provide
    def story_service(
        self,
        narrator: NarratorCompleter,
        sf: async_sessionmaker[AsyncSession],
        model_pricing: ModelPricingService,
        git_service: GitService,
    ) -> StoryService:
        return StoryService(
            completer=narrator,
            session_factory=sf,
            model_pricing=model_pricing,
            git_service=git_service,
        )

    @provide
    def step_repo(self, sf: async_sessionmaker[AsyncSession]) -> StepRepository:
        return StepRepository(sf)

    @provide
    async def preview_http_client(self) -> AsyncIterator[PreviewHttpClient]:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0),
            cookies=CookieJar(policy=_RejectPreviewCookies()),
            follow_redirects=False,
            trust_env=False,
        )
        try:
            yield PreviewHttpClient(client)
        finally:
            await client.aclose()


class RequestProvider(Provider):
    """REQUEST-scoped dependencies — created fresh per HTTP request."""

    scope = Scope.REQUEST

    @provide
    def integration_repo(self, session: AsyncSession) -> IntegrationRepository:
        return IntegrationRepository(session)

    @provide
    def history_registration(
        self,
        bindings: IntegrationRepository,
        jobs: JobRepository,
        projects: ProjectRepository,
        config: CPLConfig,
    ) -> HistoryRegistration:
        return HistoryRegistration(bindings, jobs, projects, mapping_registry=MappingRegistry(config.native_mappings))

    @provide
    def observation_records(
        self,
        bindings: IntegrationRepository,
        jobs: JobRepository,
        event_bus: EventBus,
        config: CPLConfig,
    ) -> ObservationRecords:
        return ObservationRecords(bindings, jobs, event_bus, mapping_registry=MappingRegistry(config.native_mappings))

    @provide
    async def session(
        self,
        sf: async_sessionmaker[AsyncSession],
    ) -> AsyncIterator[AsyncSession]:
        from sqlalchemy import event as sa_event

        from backend.persistence.database import get_write_lock

        async with sf() as session:
            # Track whether any DML was flushed during this session.
            # flush() clears session.dirty, so the dirty/new/deleted check
            # alone misses writes that were flushed but not yet committed.
            _flushed = False

            @sa_event.listens_for(session.sync_session, "after_flush")
            def _mark_flushed(sync_session: Any, flush_context: Any) -> None:
                nonlocal _flushed
                _flushed = True

            @sa_event.listens_for(session.sync_session, "after_commit")
            @sa_event.listens_for(session.sync_session, "after_rollback")
            def _clear_flushed(sync_session: Any) -> None:
                nonlocal _flushed
                _flushed = False

            try:
                yield session
                if _flushed:
                    # A flush already holds SQLite's write lock. Waiting on the
                    # application lock now would invert serialized_write's lock
                    # order and stall its holder on busy_timeout.
                    await session.commit()
                elif session.dirty or session.new or session.deleted:
                    async with get_write_lock():
                        await session.commit()
            except Exception:
                await session.rollback()
                raise

    @provide
    def naming_service(self, sidecar_sessions: SidecarSessionManager) -> NamingService:
        return NamingService(sidecar_sessions)

    @provide
    def sidecar_template_repo(self, session: AsyncSession) -> SidecarTemplateRepository:
        return SidecarTemplateRepository(session)

    @provide
    def recipe_repo(self, session: AsyncSession) -> RecipeRepository:
        return RecipeRepository(session)

    @provide
    def recipe_definition_service(self, repo: RecipeRepository) -> RecipeDefinitionService:
        return RecipeDefinitionService(repo)

    @provide
    def recipe_run_repo(self, session: AsyncSession) -> RecipeRunRepository:
        return RecipeRunRepository(session)

    @provide
    def recipe_inspection_service(
        self, runs: RecipeRunRepository, jobs: JobRepository, approvals: DecisionRepository
    ) -> RecipeInspectionService:
        return RecipeInspectionService(runs, jobs, approvals)

    @provide
    def recipe_control_service(
        self, inspection: RecipeInspectionService, runtime: RuntimeService
    ) -> RecipeControlService:
        return RecipeControlService(inspection, runtime)

    @provide
    def review_service(self, runtime: RuntimeService) -> ReviewService:
        return ReviewService(runtime)

    @provide
    def sidecar_template_service(
        self,
        repo: SidecarTemplateRepository,
        sidecar_sessions: SidecarSessionManager,
    ) -> SidecarTemplateService:
        return SidecarTemplateService(repo=repo, sidecar_sessions=sidecar_sessions)

    @provide
    def user_policy_repo(self, session: AsyncSession) -> UserPolicyRepository:
        return UserPolicyRepository(session)

    @provide
    def user_policy_service(
        self,
        repo: UserPolicyRepository,
        sidecar_sessions: SidecarSessionManager,
    ) -> UserPolicyService:
        return UserPolicyService(repo, sidecar_sessions)

    @provide
    def job_service(
        self,
        session: AsyncSession,
        config: CPLConfig,
        naming_service: NamingService,
        git_service: GitService,
    ) -> JobService:
        return JobService.from_session(
            session,
            config,
            git_service=git_service,
            naming_service=naming_service,
        )

    @provide
    def analytics_service(self, session: AsyncSession) -> AnalyticsService:
        return AnalyticsService(session)

    @provide
    def artifact_service(self, session: AsyncSession) -> ArtifactService:
        return ArtifactService.from_session(session)

    @provide
    def decision_repo(self, session: AsyncSession) -> DecisionRepository:
        return DecisionRepository(session)

    @provide
    def cost_attribution_repo(self, session: AsyncSession) -> CostAttributionRepository:
        return CostAttributionRepository(session)

    @provide
    def latency_attribution_repo(self, session: AsyncSession) -> LatencyAttributionRepository:
        return LatencyAttributionRepository(session)

    @provide
    def event_repo(self, session: AsyncSession) -> EventRepository:
        return EventRepository(session)

    @provide
    def file_access_repo(self, session: AsyncSession) -> FileAccessRepository:
        return FileAccessRepository(session)

    @provide
    def job_repo(self, session: AsyncSession) -> JobRepository:
        return JobRepository(session)

    @provide
    def project_repo(self, session: AsyncSession) -> ProjectRepository:
        return ProjectRepository(session)

    @provide
    def inbox_repo(self, session: AsyncSession) -> InboxRepository:
        return InboxRepository(session)

    @provide
    def execution_profile_repo(self, session: AsyncSession) -> ExecutionProfileRepository:
        return ExecutionProfileRepository(session)

    @provide
    def execution_profile_service(
        self, repo: ExecutionProfileRepository, config: CPLConfig, catalog: CatalogService
    ) -> ExecutionProfileService:
        return ExecutionProfileService(repo, config, catalog)

    @provide
    def catalog_repo(self, session: AsyncSession) -> CatalogRepository:
        return CatalogRepository(session)

    @provide
    def catalog_service(self, repo: CatalogRepository, runtime: RuntimeService) -> CatalogService:
        return CatalogService(repo, runtime=runtime)

    @provide
    def project_service(
        self,
        project_repo: ProjectRepository,
        config: CPLConfig,
        git_service: GitService,
    ) -> ProjectService:
        return ProjectService(project_repo, config, git_service)

    @provide
    def story_version_repo(self, session: AsyncSession) -> StoryVersionRepository:
        return StoryVersionRepository(session)

    @provide
    def review_comment_repo(self, session: AsyncSession) -> ReviewCommentRepository:
        return ReviewCommentRepository(session)

    @provide
    def review_comment_service(
        self, repo: ReviewCommentRepository, job_service: JobService, diff_service: DiffService
    ) -> ReviewCommentService:
        return ReviewCommentService(repo, job_service, diff_service)

    @provide
    def task_link_repo(self, session: AsyncSession) -> TaskLinkRepository:
        return TaskLinkRepository(session)

    @provide
    def tracker_link_repo(self, session: AsyncSession) -> TrackerLinkRepository:
        return TrackerLinkRepository(session)

    @provide
    def recipe_service(
        self,
        task_link_repo: TaskLinkRepository,
        project_service: ProjectService,
        tracker_link_repo: TrackerLinkRepository,
        execution_service: TaskExecutionService,
    ) -> RecipeService:
        return RecipeService(
            task_link_repo,
            project_service,
            tracker_link_repo=tracker_link_repo,
            execution_service=execution_service,
        )

    @provide
    def telemetry_spans_repo(self, session: AsyncSession) -> TelemetrySpansRepository:
        return TelemetrySpansRepository(session)

    @provide
    def telemetry_summary_repo(self, session: AsyncSession) -> TelemetrySummaryRepository:
        return TelemetrySummaryRepository(session)

    @provide
    def telemetry_query_service(
        self,
        cost_repo: CostAttributionRepository,
        file_repo: FileAccessRepository,
        job_repo: JobRepository,
        latency_repo: LatencyAttributionRepository,
        spans_repo: TelemetrySpansRepository,
        summary_repo: TelemetrySummaryRepository,
    ) -> TelemetryQueryService:
        return TelemetryQueryService(cost_repo, file_repo, job_repo, latency_repo, spans_repo, summary_repo)

    @provide
    def step_diff_service(
        self,
        job_svc: JobService,
        step_repo: StepRepository,
        git_service: GitService,
        spans_repo: TelemetrySpansRepository,
    ) -> StepDiffService:
        return StepDiffService(job_svc, step_repo, git_service, spans_repo)
