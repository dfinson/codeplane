"""Service layer for fleet analytics queries.

Wraps the individual analytics repositories behind a single injectable
service, consistent with the project convention that route handlers delegate
to services rather than constructing persistence objects directly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from backend.models.currency import divide_known, sum_known

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.models.domain import (
        AggregateStats,
        CostAttributionRow,
        CostByDayRow,
        CostByModelRow,
        CostByRepoRow,
        CostDimensionRow,
        FileAccessRow,
        FileAccessStatsRow,
        FleetCostRow,
        ModelComparisonRow,
        RetryCostSummary,
        ShellCommandRow,
        TelemetrySummaryRow,
        ToolStatsRow,
    )
    from backend.models.usage import UsageAmount


def _aggregate_usage(items: Iterable[UsageAmount]) -> list[UsageAmount]:
    """Sum usage records into one total per unit and attribution, dropping per-job identity."""
    totals: dict[tuple[object, ...], UsageAmount] = {}
    for item in items:
        key = (item.unit, item.currency, item.verified, item.producer, item.role)
        current = totals.get(key)
        if current is None:
            totals[key] = item.model_copy(
                update={"model": None, "job_id": None, "execution_epoch": None, "source": "aggregate"}
            )
        else:
            totals[key] = current.model_copy(update={"amount": current.amount + item.amount})
    return list(totals.values())


class AnalyticsService:
    """Facade over the analytics persistence layer.

    Constructed per-request with a live ``AsyncSession`` (provided by
    the DI container).  Methods mirror the repository APIs that route
    handlers need.
    """

    _log = structlog.get_logger()

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # -- Telemetry summary ---------------------------------------------------

    async def aggregate(self, *, period_days: int) -> AggregateStats:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).aggregate(period_days=period_days)

    async def cost_usage(
        self, *, period_days: int, repo: str | None = None, named_models_only: bool = False
    ) -> list[UsageAmount]:
        from backend.persistence.currency_projection import currency_query
        from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository

        params = {"offset": f"-{int(period_days)} days", "repo": repo}
        if named_models_only:
            # Same job set as model_comparison, so per-job figures share their denominator.
            query = (
                "SELECT DISTINCT t.job_id FROM job_telemetry_summary t JOIN jobs j ON j.id = t.job_id"
                " WHERE t.created_at >= datetime('now', :offset) AND t.model != '' AND t.session_kind = 'job'"
                + (" AND j.repo = :repo" if repo else "")
            )
        else:
            query = "SELECT DISTINCT job_id FROM job_telemetry_summary WHERE created_at >= datetime('now', :offset)" + (
                " AND repo = :repo" if repo else ""
            )
        ids = await self._session.scalars(currency_query(query), params)
        by_job = await TelemetrySummaryRepository(self._session).batch_cost_usage(list(ids), all_roles=True)
        return _aggregate_usage(usage for values in by_job.values() for usage in values)

    async def grouped_cost_usage(self, groups: dict[str, list[str]]) -> dict[str, list[UsageAmount]]:
        """Total all-role usage for each named group of jobs, by unit and attribution."""
        from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository

        by_job = await TelemetrySummaryRepository(self._session).batch_cost_usage(
            sorted({job_id for ids in groups.values() for job_id in ids}), all_roles=True
        )
        return {
            name: _aggregate_usage(usage for job_id in ids for usage in by_job.get(job_id, []))
            for name, ids in groups.items()
        }

    async def cost_by_day(self, *, period_days: int) -> list[CostByDayRow]:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).cost_by_day(period_days=period_days)

    async def cost_by_model(self, *, period_days: int) -> list[CostByModelRow]:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).cost_by_model(period_days=period_days)

    async def cost_by_repo(self, *, period_days: int) -> list[CostByRepoRow]:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).cost_by_repo(period_days=period_days)

    async def repo_cost_usage(self, *, period_days: int) -> dict[str, list[UsageAmount]]:
        """All-role native usage for each ``cost_by_repo`` row, keyed by repo."""
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        groups = await TelemetryAnalyticsRepository(self._session).repo_job_ids(period_days=period_days)
        return await self.grouped_cost_usage(groups)

    async def yield_cost_usage(self, *, period_days: int, repo: str | None = None) -> dict[str, list[UsageAmount]]:
        """All-role native usage for each ``yield_summary`` category, keyed by category."""
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        groups = await TelemetryAnalyticsRepository(self._session).yield_job_ids(period_days=period_days, repo=repo)
        return await self.grouped_cost_usage(groups)

    async def query_jobs(
        self,
        *,
        period_days: int,
        sdk: str | None = None,
        model: str | None = None,
        status: str | None = None,
        repo: str | None = None,
        sort: str = "completed_at",
        desc: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return telemetry rows, each with its primary-role native ``cost_usage``."""
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository
        from backend.persistence.telemetry_summary_repo import TelemetrySummaryRepository

        rows = await TelemetryAnalyticsRepository(self._session).query(
            period_days=period_days,
            sdk=sdk,
            model=model,
            status=status,
            repo=repo,
            sort=sort,
            desc=desc,
            limit=limit,
            offset=offset,
        )
        job_ids = [str(row["job_id"]) for row in rows]
        usage_by_job = await TelemetrySummaryRepository(self._session).batch_cost_usage(job_ids) if job_ids else {}
        return [
            {
                **row,
                "cost_usage": [u.model_dump(mode="json") for u in usage_by_job.get(str(row["job_id"]), [])],
            }
            for row in rows
        ]

    async def scorecard(self, *, period_days: int) -> dict[str, Any]:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).scorecard(period_days=period_days)

    async def model_comparison(
        self,
        *,
        period_days: int,
        repo: str | None = None,
        include_usage: bool = False,
    ) -> list[ModelComparisonRow]:
        """Compare models, optionally with each row's all-role usage from its own owning jobs."""
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        analytics = TelemetryAnalyticsRepository(self._session)
        rows = await analytics.model_comparison(period_days=period_days, repo=repo)
        if not include_usage:
            return rows
        groups = await analytics.model_comparison_job_ids(period_days=period_days, repo=repo)
        usage = await self.grouped_cost_usage({f"{model}\x00{sdk}": ids for (model, sdk), ids in groups.items()})
        for row in rows:
            row["cost_usage"] = usage.get(f"{row['model']}\x00{row['sdk']}", [])
        return rows

    async def job_context(self, job_id: str) -> dict[str, Any] | None:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).job_context(job_id)

    async def get_summary(self, job_id: str) -> TelemetrySummaryRow | None:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).get(job_id)

    # -- Telemetry spans -----------------------------------------------------

    async def tool_stats(self, *, period_days: int) -> list[ToolStatsRow]:
        from backend.persistence.telemetry_spans_repo import TelemetrySpansRepository

        return await TelemetrySpansRepository(self._session).tool_stats(period_days=period_days)

    async def shell_command_breakdown(self, *, period_days: int) -> list[ShellCommandRow]:
        from backend.persistence.telemetry_spans_repo import TelemetrySpansRepository

        return await TelemetrySpansRepository(self._session).shell_command_breakdown(
            period_days=period_days,
        )

    async def retry_cost_summary(self, *, period_days: int) -> RetryCostSummary:
        from backend.persistence.telemetry_spans_repo import TelemetrySpansRepository

        return await TelemetrySpansRepository(self._session).retry_cost_summary(
            period_days=period_days,
        )

    # -- Cost attribution ----------------------------------------------------

    async def cost_drivers_for_job(self, job_id: str) -> list[CostAttributionRow]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        return await CostAttributionRepository(self._session).for_job(job_id)

    async def cost_by_dimension(
        self,
        dimension: str,
        *,
        period_days: int,
    ) -> list[CostDimensionRow]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        return await CostAttributionRepository(self._session).by_dimension(
            dimension,
            period_days=period_days,
        )

    async def fleet_cost_summary(self, *, period_days: int) -> list[FleetCostRow]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        return await CostAttributionRepository(self._session).fleet_summary(
            period_days=period_days,
        )

    # -- Latency attribution -------------------------------------------------

    async def fleet_latency_summary(self, *, period_days: int, dimension: str | None = None) -> list[dict[str, Any]]:
        from backend.persistence.latency_attribution_repo import LatencyAttributionRepository

        rows = await LatencyAttributionRepository(self._session).fleet_summary(
            period_days=period_days,
            dimension=dimension,
        )
        return [dict(r) for r in rows]

    async def job_duration_percentiles(self, *, period_days: int) -> dict[str, Any]:
        from backend.persistence.latency_attribution_repo import LatencyAttributionRepository

        return await LatencyAttributionRepository(self._session).job_duration_percentiles(
            period_days=period_days,
        )

    # -- File access ---------------------------------------------------------

    async def reread_stats(self, job_id: str) -> FileAccessStatsRow:
        from backend.persistence.file_access_repo import FileAccessRepository

        return await FileAccessRepository(self._session).reread_stats(job_id)

    async def most_accessed_files(
        self,
        *,
        job_id: str | None = None,
        period_days: int | None = None,
    ) -> list[FileAccessRow]:
        from backend.persistence.file_access_repo import FileAccessRepository

        repo = FileAccessRepository(self._session)
        if job_id is not None:
            return await repo.most_accessed_files(job_id=job_id)
        return await repo.most_accessed_files(period_days=period_days or 30)

    # -- Observations --------------------------------------------------------

    async def list_observations(
        self,
        *,
        category: str | None = None,
        severity: str | None = None,
    ) -> list[dict[str, Any]]:  # ObservationsRepository schema varies
        from backend.persistence.observations_repo import ObservationsRepository

        return await ObservationsRepository(self._session).list_active(
            category=category,
            severity=severity,
        )

    async def dismiss_observation(self, observation_id: int) -> None:
        from backend.persistence.observations_repo import ObservationsRepository

        await ObservationsRepository(self._session).dismiss(observation_id)

    # -- Yield / ROI (Item 2) -----------------------------------------------

    async def yield_summary(
        self,
        *,
        period_days: int,
        repo: str | None = None,
    ) -> dict[str, Any]:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).yield_summary(
            period_days=period_days,
            repo=repo,
        )

    # -- Model efficiency (Item 6) ------------------------------------------

    async def model_efficiency(self, *, period_days: int) -> list[dict[str, Any]]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        return await CostAttributionRepository(self._session).edit_efficiency_by_model(period_days)

    # -- Cache efficiency (Item 7) ------------------------------------------

    async def cache_efficiency(
        self,
        *,
        period_days: int,
        dimension: str = "phase",
    ) -> list[dict[str, Any]]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        repo = CostAttributionRepository(self._session)
        if dimension == "activity":
            return await repo.cache_efficiency_by_activity(period_days)
        return await repo.cache_efficiency_by_phase(period_days)

    # -- Per-repo activity breakdown (Item 4) --------------------------------

    async def cost_by_repo_activity(
        self,
        *,
        period_days: int,
        dimension: str = "activity",
    ) -> list[dict[str, Any]]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        return await CostAttributionRepository(self._session).by_dimension_per_repo(
            dimension,
            period_days,
        )

    # -- Monthly budget tracking (Item 5) ------------------------------------

    async def monthly_burn(self) -> dict[str, Any]:
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).monthly_burn()

    async def enriched_scorecard(self, *, period_days: int) -> dict[str, Any]:
        """Scorecard with monthly budget, cost-per-line, and config enrichments."""
        from backend.config import load_config

        scorecard = await self.scorecard(period_days=period_days)
        scorecard["cost_usage"] = await self.cost_usage(period_days=period_days)
        scorecard["estimated_cost_usd"] = (await self.aggregate(period_days=period_days)).get("estimated_cost_usd")
        cfg = load_config()
        scorecard["period"] = period_days
        scorecard["dailySpendLimitUsd"] = cfg.telemetry.daily_spend_limit_usd

        # Monthly budget data (Item 5)
        monthly = await self.monthly_burn()
        monthly_budget = cfg.telemetry.claude_monthly_budget_usd
        scorecard["monthly_budget_usd"] = monthly_budget
        scorecard["month_spend_usd"] = monthly["month_spend_usd"]
        scorecard["projected_month_end_usd"] = monthly["projected_month_end_usd"]
        scorecard["days_elapsed"] = monthly["days_elapsed"]
        scorecard["days_in_month"] = monthly["days_in_month"]
        scorecard["daily_avg_usd"] = monthly["daily_avg_usd"]
        scorecard["pct_monthly_budget_used"] = divide_known(monthly["month_spend_usd"], monthly_budget)

        # Cost-per-diff-line (Item 9)
        budget_rows = scorecard.get("budget", [])
        period_total_cost = (
            sum_known(b.get("total_cost_usd") for b in budget_rows) if isinstance(budget_rows, list) else None
        )
        total_lines = await self.total_diff_lines(period_days=period_days)
        scorecard["cost_per_diff_line"] = divide_known(period_total_cost, total_lines)
        scorecard["total_diff_lines"] = total_lines

        # Compaction cost estimate (Item 13)
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        ta_repo = TelemetryAnalyticsRepository(self._session)
        compaction_tokens = await ta_repo.sum_compacted_tokens(period_days)
        # Use fleet avg input cost if available, else conservative estimate
        avg_input_rate = 0.000003  # ~$3/1M tokens
        scorecard["compaction_cost_usd"] = None
        scorecard["estimated_compaction_cost_usd"] = compaction_tokens * avg_input_rate
        scorecard["compaction_tokens"] = compaction_tokens

        # Average cost per MTok + top model mix
        model_rows = await ta_repo.cost_by_model(period_days=period_days)
        grand_total_tokens = sum(r.get("total_tokens", 0) for r in model_rows)
        grand_total_cost = sum_known(r.get("total_cost_usd") for r in model_rows)
        scorecard["avg_cost_per_mtok"] = divide_known(grand_total_cost, grand_total_tokens / 1_000_000)
        scorecard["model_cost_mix"] = [
            {
                "model": r.get("model", ""),
                "cost_per_mtok": r.get("cost_per_mtok", 0),
                "total_tokens": r.get("total_tokens", 0),
                "total_cost_usd": r.get("total_cost_usd", 0),
                "pct_of_tokens": (
                    r.get("total_tokens", 0) / grand_total_tokens * 100 if grand_total_tokens > 0 else 0.0
                ),
            }
            for r in model_rows[:3]
        ]

        return scorecard

    async def total_diff_lines(self, *, period_days: int) -> int:
        """Total diff lines (added + removed) across all jobs in the period."""
        from sqlalchemy import text as sa_text

        result = await self._session.execute(
            sa_text(
                "SELECT COALESCE(SUM(diff_lines_added + diff_lines_removed), 0) AS total_lines "
                "FROM job_telemetry_summary "
                "WHERE created_at >= datetime('now', '-' || :days || ' days')"
            ),
            {"days": int(period_days)},
        )
        row = result.mappings().first()
        return int(row["total_lines"]) if row else 0

    # -- File cost (Item 14) -------------------------------------------------

    async def file_cost_fleet(
        self,
        *,
        period_days: int = 30,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        from backend.persistence.file_cost_repo import FileCostRepository

        return await FileCostRepository(self._session).fleet_top_files(
            period_days=period_days,
            limit=limit,
        )

    async def file_cost_for_job(self, job_id: str) -> list[dict[str, Any]]:
        from backend.persistence.file_cost_repo import FileCostRepository

        return await FileCostRepository(self._session).for_job(job_id)

    # -- Outcome matrix (Item 15) --------------------------------------------

    async def outcome_cost_matrix(
        self,
        *,
        period_days: int = 30,
    ) -> list[dict[str, Any]]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        return await CostAttributionRepository(self._session).cost_by_activity_and_resolution(
            period_days=period_days,
        )

    # -- Activity × phase matrix (Item 16) -----------------------------------

    async def activity_phase_matrix(
        self,
        *,
        period_days: int = 30,
    ) -> list[dict[str, Any]]:
        from backend.persistence.cost_attribution_repo import CostAttributionRepository

        return await CostAttributionRepository(self._session).fleet_activity_phase_matrix(
            period_days=period_days,
        )

    # -- Executive summary (Item 18) -----------------------------------------

    async def executive_summary(self, *, period_days: int = 30) -> dict[str, Any]:
        """3-bucket executive summary: building / thinking / wasted.

        Uses the activity dimension (100% per-job coverage) for the
        building/thinking split, and fleet_waste_metrics for the wasted
        portion.  Wasted cost is SUBTRACTED from activity totals (not added)
        because failed/discarded job costs are already included in activity.
        """
        from backend.persistence.cost_attribution_repo import CostAttributionRepository
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        attr_repo = CostAttributionRepository(self._session)
        summary_repo = TelemetryAnalyticsRepository(self._session)

        # Activity dimension has 100% coverage per job
        activity_rows = await attr_repo.by_dimension("activity", period_days=period_days, limit=50)
        total_activity = sum_known(r["cost_usd"] for r in activity_rows)

        # Waste: cost of failed/discarded jobs (already included in activity total)
        waste = await summary_repo.fleet_waste_metrics(period_days=period_days)
        wasted = sum_known((waste["failed_discarded_cost_usd"], waste["total_retry_cost_usd"]))
        if total_activity is None or wasted is None:
            return {
                "building_usd": None,
                "thinking_usd": None,
                "wasted_usd": wasted,
                "total_usd": total_activity,
                "building_pct": 0,
                "thinking_pct": 0,
                "wasted_pct": 0,
                "waste_breakdown": {
                    "retry_usd": waste["total_retry_cost_usd"],
                    "failed_jobs_usd": waste["failed_discarded_cost_usd"],
                    "compaction_usd": None,
                    "rereads_usd": None,
                    "estimated_compaction_usd": waste["compaction_cost_estimate_usd"],
                    "estimated_rereads_usd": waste["reread_cost_estimate_usd"],
                },
                "period_days": period_days,
            }
        # Clamp waste to not exceed total
        wasted = min(wasted, total_activity)

        # Classify activity buckets into building vs thinking
        building_acts = {"implementation", "verification", "git_ops"}
        thinking_acts = {"investigation", "communication", "setup", "overhead"}

        raw_building = sum_known(r["cost_usd"] for r in activity_rows if r["bucket"] in building_acts) or 0
        raw_thinking = sum_known(r["cost_usd"] for r in activity_rows if r["bucket"] in thinking_acts) or 0
        raw_total = raw_building + raw_thinking

        # Distribute the productive portion (total - waste) between building/thinking
        productive = total_activity - wasted
        if raw_total > 0 and productive > 0:
            building = productive * (raw_building / raw_total)
            thinking = productive * (raw_thinking / raw_total)
        else:
            building = 0.0
            thinking = 0.0

        total = building + thinking + wasted

        return {
            "building_usd": building,
            "thinking_usd": thinking,
            "wasted_usd": wasted,
            "total_usd": total,
            "building_pct": round(building / total * 100, 1) if total > 0 else 0,
            "thinking_pct": round(thinking / total * 100, 1) if total > 0 else 0,
            "wasted_pct": round(wasted / total * 100, 1) if total > 0 else 0,
            "waste_breakdown": {
                "retry_usd": waste["total_retry_cost_usd"],
                "failed_jobs_usd": waste["failed_discarded_cost_usd"],
                "compaction_usd": None,
                "rereads_usd": None,
                "estimated_compaction_usd": waste["compaction_cost_estimate_usd"],
                "estimated_rereads_usd": waste["reread_cost_estimate_usd"],
            },
            "period_days": period_days,
        }

    async def sidecar_cost_breakdown(self, *, period_days: int = 30) -> list[dict[str, Any]]:
        """Cost breakdown by session_kind for sidecar sessions."""
        from backend.persistence.telemetry_analytics_repo import TelemetryAnalyticsRepository

        return await TelemetryAnalyticsRepository(self._session).sidecar_cost_breakdown(
            period_days=period_days,
        )
