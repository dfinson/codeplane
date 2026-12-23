"""Trail plan manager — plan inference, classification, and native plan ingestion."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

from backend.models.events import EventKind, new_event
from backend.services.trail.models import (
    CONTEXT_WINDOW_SIZE,
    MESSAGE_SIGNAL_BUFFER_SIZE,
    SIDECAR_FAILURE_THRESHOLD,
    TOOL_NAME_VOCAB_CAP,
    PlanStep,
    TrailJobState,
    make_plan_step_id,
)
from backend.services.trail.prompts import (
    CLASSIFY_EDIT_RULES,
    CLASSIFY_NO_EDIT_RULES,
    CLASSIFY_PROMPT,
    INFER_PLAN_PROMPT,
    strip_code_fences,
)

if TYPE_CHECKING:
    from backend.services.events.event_bus import EventBus
    from backend.services.sidecar.session import SidecarSession, SidecarSessionManager

from backend.models.domain import SIDECAR_PLANNER

log = structlog.get_logger()

_MAX_PLAN_ITEMS = 30
# Structural edits to an inferred plan are allowed at most once per this many
# classified turns, so the table of contents settles instead of churning.
_MIN_BEATS_BETWEEN_PLAN_EDITS = 3


class PlanManager:
    """Plan state machine — inference, classification, native plan, finalization."""

    def __init__(
        self,
        event_bus: EventBus,
        job_state: dict[str, TrailJobState],
        sidecar_sessions: SidecarSessionManager | None = None,
    ) -> None:
        self._event_bus = event_bus
        self._job_state = job_state
        self._sidecar_sessions = sidecar_sessions

    # ------------------------------------------------------------------
    # Transcript ingestion
    # ------------------------------------------------------------------

    async def feed_transcript(
        self,
        job_id: str,
        role: str,
        content: str,
        tool_intent: str = "",
    ) -> None:
        """Buffer transcript data for plan inference and title generation."""
        state = self._job_state.get(job_id)
        if not state:
            return

        if role == "agent" and content:
            state.recent_messages.append(content)
            if len(state.recent_messages) > MESSAGE_SIGNAL_BUFFER_SIZE:
                state.recent_messages = state.recent_messages[-MESSAGE_SIGNAL_BUFFER_SIZE:]

            if len(state.recent_messages) == 1 and not state.plan_established:
                await self._try_early_plan(job_id)

        if role == "tool_call" and tool_intent:
            state.recent_tool_intents.append(tool_intent)
            if len(state.recent_tool_intents) > CONTEXT_WINDOW_SIZE:
                state.recent_tool_intents = state.recent_tool_intents[-CONTEXT_WINDOW_SIZE:]

    async def feed_tool_name(self, job_id: str, tool_name: str) -> None:
        """Track tool usage for summary context and early plan trigger."""
        state = self._job_state.get(job_id)
        if not state:
            return

        if tool_name not in state.recent_tool_names and len(state.recent_tool_names) < TOOL_NAME_VOCAB_CAP:
            state.recent_tool_names.append(tool_name)

        state.tool_call_count += 1
        if state.tool_call_count == 3 and not state.plan_established:
            await self._try_early_plan(job_id)

    async def _try_early_plan(self, job_id: str) -> None:
        """Infer plan from the first agent message."""
        if not self._sidecar_sessions:
            return
        sidecar = self._sidecar_sessions.get(job_id, SIDECAR_PLANNER)
        if sidecar is None:
            return
        try:
            await self.infer_plan(job_id, sidecar)
        except (OSError, ValueError, KeyError):
            log.warning("early_plan_inference_failed", job_id=job_id, exc_info=True)

    # ------------------------------------------------------------------
    # Plan inference (no native plan)
    # ------------------------------------------------------------------

    async def infer_plan(self, job_id: str, sidecar: SidecarSession) -> None:
        """Infer plan steps from the job prompt and first agent message.

        At most one inference runs per job. The first agent message and the
        third tool call can both trigger it before the first result returns,
        and two results would publish two competing plans.
        """
        state = self._job_state.get(job_id)
        if not state or state.plan_established or state._inferring_plan:
            return

        task = state.job_prompt
        first_msg = state.recent_messages[0] if state.recent_messages else ""

        if not task and not first_msg:
            return

        prompt = INFER_PLAN_PROMPT.format(task=task, first_msg=first_msg)

        state._inferring_plan = True
        try:
            raw = await sidecar.complete(prompt)
            if state.plan_established:
                # The agent published its own plan while the guess was in flight.
                return
            raw = strip_code_fences(raw)
            parsed = json.loads(raw)
            labels = parsed.get("items", [])
            if not isinstance(labels, list) or not labels:
                return

            now = datetime.now(UTC)
            steps: list[PlanStep] = []
            for i, label in enumerate(labels[:20]):
                if not isinstance(label, str) or not label.strip():
                    continue
                steps.append(
                    PlanStep(
                        plan_step_id=make_plan_step_id(),
                        label=label.strip(),
                        status="active" if i == 0 else "pending",
                        order=i,
                        started_at=now if i == 0 else None,
                    )
                )

            if steps:
                state.plan_steps = steps
                state.active_idx = 0
                state.plan_established = True
                for ps in steps:
                    await self._emit_plan_step(job_id, ps)
        except (OSError, ValueError, KeyError):
            log.warning("plan_inference_failed", job_id=job_id, exc_info=True)
        finally:
            state._inferring_plan = False

    # ------------------------------------------------------------------
    # Turn classification
    # ------------------------------------------------------------------

    async def classify_and_update_plan(
        self,
        job_id: str,
        sidecar: SidecarSession,
        steps: list[PlanStep],
        *,
        agent_msg: str,
        tool_count: int,
        files_written: list[str],
        duration_ms: int,
        start_sha: str | None,
        end_sha: str | None,
        turn_id: str | None = None,
    ) -> str | None:
        """Classify a turn to a plan item and accumulate metrics."""
        state = self._job_state.get(job_id)
        if not state:
            return None

        active_idx = max(0, min(state.active_idx, len(steps) - 1))
        # The turn's transcript entries were stamped with the active step when
        # they streamed, so any other final home needs a reassignment event.
        stamped_step_id = steps[active_idx].plan_step_id

        plan_block = "\n".join(
            f"  {i + 1}. [{s.status}] {s.label}" + (f" -- {s.summary}" if s.summary else "")
            for i, s in enumerate(steps)
        )
        tools = ", ".join(state.recent_tool_names)
        intents = "; ".join(state.recent_tool_intents)

        prompt = CLASSIFY_PROMPT.format(
            plan_block=plan_block,
            agent_msg=agent_msg or "(no message)",
            tools=tools or "(none)",
            intents=intents or "(none)",
            edit_rules=CLASSIFY_NO_EDIT_RULES if state.native_plan_active else CLASSIFY_EDIT_RULES,
        )

        summary = ""
        new_status = "active"
        updated_label: str | None = None
        edit: Any = None
        target_idx = active_idx
        try:
            raw = await sidecar.complete(prompt)
            raw = strip_code_fences(raw)
            parsed = json.loads(raw)
            summary = str(parsed.get("summary", ""))
            new_status = str(parsed.get("status", "active"))
            if new_status not in ("active", "done"):
                new_status = "active"
            ul = parsed.get("updated_label")
            # The agent's own plan wins: its labels and structure are never rewritten.
            if isinstance(ul, str) and ul.strip() and not state.native_plan_active:
                updated_label = ul.strip()
            if not state.native_plan_active:
                edit = parsed.get("edit")

            raw_assign = parsed.get("assign_to")
            if isinstance(raw_assign, int) and 1 <= raw_assign <= len(steps):
                candidate = raw_assign - 1
                if steps[candidate].status != "skipped" or candidate == active_idx:
                    target_idx = candidate
            state.sidecar_consecutive_failures = 0
            state.plan_classified = True
        except (OSError, ValueError, KeyError):
            state.sidecar_consecutive_failures += 1
            log.warning("turn_classification_failed", job_id=job_id, exc_info=True)

        now = datetime.now(UTC)
        state.beats_since_plan_edit += 1
        if isinstance(edit, dict) and state.beats_since_plan_edit >= _MIN_BEATS_BETWEEN_PLAN_EDITS:
            edited_target = await self._apply_plan_edit(job_id, state, steps, edit, target_idx)
            if edited_target is not None:
                target_idx = edited_target
                state.beats_since_plan_edit = 0
                active_idx = max(0, min(state.active_idx, len(steps) - 1))
        ps = steps[target_idx]

        # Emit reassignment if classifier moved turn to different plan item
        if turn_id and ps.plan_step_id != stamped_step_id:
            await self._event_bus.publish(
                new_event(
                    session_id=job_id,
                    timestamp=now,
                    kind=EventKind.step_entries_reassigned,
                    payload={
                        "turn_id": turn_id,
                        "old_step_id": stamped_step_id,
                        "new_step_id": ps.plan_step_id,
                    },
                )
            )
        if turn_id and turn_id not in ps.turn_ids:
            ps.turn_ids.append(turn_id)

        # Accumulate metrics
        ps.tool_count += tool_count
        ps.duration_ms += duration_ms
        for f in files_written:
            if f not in ps.files_written:
                ps.files_written.append(f)
        if start_sha and ps.start_sha is None:
            ps.start_sha = start_sha
        if end_sha:
            ps.end_sha = end_sha
        if summary:
            ps.summary = summary
        if updated_label:
            ps.label = updated_label

        if ps.status == "pending":
            ps.status = "active"
            ps.started_at = now
        elif ps.status == "done":
            ps.status = "active"
            ps.completed_at = None

        # If target is ahead of active, mark intermediate steps done
        if target_idx > active_idx:
            for i in range(active_idx, target_idx):
                if steps[i].status == "active":
                    steps[i].status = "done"
                    steps[i].completed_at = now
                    await self._emit_plan_step(job_id, steps[i])
            state.active_idx = target_idx

        if new_status == "done" and ps.status == "active":
            ps.status = "done"
            ps.completed_at = now
            next_idx = next(
                (i for i in range(target_idx + 1, len(steps)) if steps[i].status == "pending"),
                -1,
            )
            if next_idx >= 0:
                steps[next_idx].status = "active"
                steps[next_idx].started_at = now
                state.active_idx = next_idx
                await self._emit_plan_step(job_id, steps[next_idx])

        await self._emit_plan_step(job_id, ps)
        await self._emit_card_headline(job_id, ps)

        return ps.plan_step_id

    async def _apply_plan_edit(
        self,
        job_id: str,
        state: TrailJobState,
        steps: list[PlanStep],
        edit: dict[str, Any],
        target_idx: int,
    ) -> int | None:
        """Apply one sidecar-proposed structural edit to an inferred plan.

        Returns the index this beat's work belongs to afterwards, or ``None``
        when the edit is invalid and nothing changed.  Step ids never change,
        so the frontend keeps every section's identity across edits.
        """
        op = edit.get("op")

        def _idx(key: str) -> int | None:
            raw = edit.get(key)
            if isinstance(raw, int) and 1 <= raw <= len(steps) and steps[raw - 1].status != "skipped":
                return raw - 1
            return None

        def _label() -> str | None:
            raw = edit.get("label")
            return raw.strip()[:120] if isinstance(raw, str) and raw.strip() else None

        result: int | None = None
        if op in ("insert", "split"):
            label = _label()
            anchor = target_idx if op == "insert" else _idx("index")
            live = sum(1 for s in steps if s.status != "skipped")
            if label is None or anchor is None or live >= _MAX_PLAN_ITEMS:
                return None
            pos = anchor + 1
            steps.insert(pos, PlanStep(plan_step_id=make_plan_step_id(), label=label, status="pending", order=pos))
            if state.active_idx >= pos:
                state.active_idx += 1
            await self._renumber(job_id, steps)
            result = pos
        elif op == "drop":
            idx = _idx("index")
            if idx is None or idx == target_idx or steps[idx].status != "pending" or steps[idx].turn_ids:
                return None
            steps[idx].status = "skipped"
            await self._emit_plan_step(job_id, steps[idx])
            result = target_idx
        elif op == "merge":
            src, dst = _idx("index"), _idx("into")
            if src is None or dst is None or src == dst or steps[src].status == "done":
                return None
            source, dest = steps[src], steps[dst]
            now = datetime.now(UTC)
            for moved in source.turn_ids:
                await self._event_bus.publish(
                    new_event(
                        session_id=job_id,
                        timestamp=now,
                        kind=EventKind.step_entries_reassigned,
                        payload={
                            "turn_id": moved,
                            "old_step_id": source.plan_step_id,
                            "new_step_id": dest.plan_step_id,
                        },
                    )
                )
                if moved not in dest.turn_ids:
                    dest.turn_ids.append(moved)
            dest.tool_count += source.tool_count
            dest.duration_ms += source.duration_ms
            dest.files_written.extend(f for f in source.files_written if f not in dest.files_written)
            if source.status == "active" and dest.status != "active":
                dest.status = "active"
                dest.completed_at = None
                dest.started_at = dest.started_at or source.started_at
            source.turn_ids = []
            source.status = "skipped"
            await self._emit_plan_step(job_id, source)
            await self._emit_plan_step(job_id, dest)
            if state.active_idx == src:
                state.active_idx = dst
            result = dst if target_idx == src else target_idx
        else:
            return None

        log.info("plan_toc_edit", job_id=job_id, op=op, edit=edit)
        return result

    async def _renumber(self, job_id: str, steps: list[PlanStep]) -> None:
        for i, s in enumerate(steps):
            if s.order != i:
                s.order = i
                await self._emit_plan_step(job_id, s)

    # ------------------------------------------------------------------
    # Native plan (manage_todo_list)
    # ------------------------------------------------------------------

    async def feed_native_plan(self, job_id: str, items: list[dict[str, str]]) -> None:
        """Create/update plan steps from the agent's native todo tool."""
        state = self._job_state.get(job_id)
        if not state:
            return

        status_map = {
            "not-started": "pending",
            "not_started": "pending",
            "in-progress": "active",
            "in_progress": "active",
            "in progress": "active",
            "completed": "done",
            "complete": "done",
            "done": "done",
            "pending": "pending",
            "active": "active",
            "skipped": "skipped",
            "failed": "failed",
            "blocked": "active",
        }

        parsed: list[tuple[str | None, str, str]] = []  # (native_id, label, status)
        for item in items[:_MAX_PLAN_ITEMS]:
            label = str(item.get("title") or item.get("content") or item.get("label") or "").strip()
            if not label:
                continue
            raw_status = str(item.get("status", "pending")).strip().lower()
            status = status_map.get(raw_status, "pending")
            # The agent's stable item id (e.g. 1, 2, 3) — survives label rewording
            raw_id = item.get("id")
            native_id = str(raw_id) if raw_id is not None else None
            parsed.append((native_id, label, status))

        if not parsed:
            return

        state.native_plan_active = True

        # Build lookup indexes — native_id is the primary key, label is fallback
        existing_by_native_id: dict[str, PlanStep] = {}
        existing_by_label: dict[str, PlanStep] = {}
        for s in state.plan_steps:
            if s.native_id is not None:
                existing_by_native_id[s.native_id] = s
            existing_by_label[s.label] = s

        updated: list[PlanStep] = []
        now = datetime.now(UTC)

        for i, (native_id, label, status) in enumerate(parsed):
            # Match by native_id first (stable across label rewording),
            # then fall back to exact label match
            ps = None
            if native_id is not None:
                ps = existing_by_native_id.get(native_id)
            if ps is None:
                ps = existing_by_label.get(label)

            if ps:
                ps.order = i
                ps.label = label  # update label in case agent reworded it
                if native_id is not None:
                    ps.native_id = native_id
                if ps.status != status:
                    ps.status = status
                    if status == "active" and ps.started_at is None:
                        ps.started_at = now
                    elif status == "done" and ps.completed_at is None:
                        ps.completed_at = now
                updated.append(ps)
            else:
                ps = PlanStep(
                    plan_step_id=make_plan_step_id(),
                    label=label,
                    status=status,
                    order=i,
                    started_at=now if status == "active" else None,
                    completed_at=now if status == "done" else None,
                    native_id=native_id,
                )
                updated.append(ps)

        # Invalidate last_classified_plan_item if the old ID was evicted
        surviving_ids = {s.plan_step_id for s in updated}
        if state.last_classified_plan_item and state.last_classified_plan_item not in surviving_ids:
            log.warning(
                "plan_step_id_evicted",
                job_id=job_id,
                evicted_id=state.last_classified_plan_item,
            )
            state.last_classified_plan_item = ""

        state.plan_steps = updated
        state.plan_established = True
        state.active_idx = next((i for i, s in enumerate(updated) if s.status == "active"), -1)

        for ps in updated:
            await self._emit_plan_step(job_id, ps)

        active_ps = next((s for s in updated if s.status == "active"), None)
        if active_ps:
            await self._emit_card_headline(job_id, active_ps)

    # ------------------------------------------------------------------
    # Finalization
    # ------------------------------------------------------------------

    async def finalize(self, job_id: str, succeeded: bool) -> None:
        """Finalize plan steps on job completion."""
        state = self._job_state.get(job_id)
        if not state:
            return

        steps = state.plan_steps
        if not steps:
            return

        now = datetime.now(UTC)
        # Without a single classified turn there is no evidence of which
        # sections ran, so a pending section is not proof that it was skipped.
        evidence = state.plan_classified or state.native_plan_active
        for ps in steps:
            if ps.status == "active" or (ps.status == "pending" and succeeded and not evidence):
                ps.status = "done" if succeeded else "failed"
                if ps.status == "done":
                    ps.completed_at = now
                await self._emit_plan_step(job_id, ps)
            elif ps.status == "pending" and evidence:
                # Sections that never started did not happen; they drop out of
                # the table of contents instead of being reported as finished.
                ps.status = "skipped"
                await self._emit_plan_step(job_id, ps)

        if state.activities and state.activities[-1].status == "active":
            state.activities[-1].status = "done"

    def get_plan_steps(self, job_id: str) -> list[dict[str, str]]:
        state = self._job_state.get(job_id)
        if not state:
            return []
        return [{"label": s.label, "status": s.status} for s in state.plan_steps]

    def get_active_plan_step(self, job_id: str) -> tuple[str, str] | None:
        """Return ``(plan_step_id, label)`` for the step the agent is working on.

        The label is empty unless the agent authored the plan itself. An inferred
        plan's progress is a guess that can stall on one step for the whole job,
        so it may group turns but must not name the work.
        """
        state = self._job_state.get(job_id)
        if not state:
            return None
        steps = state.plan_steps
        idx = state.active_idx
        step = None
        if 0 <= idx < len(steps):
            step = steps[idx]
        else:
            step = next((s for s in reversed(steps) if s.status != "pending"), steps[0] if steps else None)
        if step is None:
            return None
        return (step.plan_step_id, step.label if state.native_plan_active else "")

    # ------------------------------------------------------------------
    # Orchestration helpers (used by node_builder fire-and-forget)
    # ------------------------------------------------------------------

    async def classify_turn(
        self,
        job_id: str,
        payload: dict[str, Any],
    ) -> str | None:
        """Full classify-and-update cycle for a step_completed payload.

        Infers plan if needed, classifies turn, accumulates on fallback.
        Returns the assigned plan_step_id or None.
        """
        state = self._job_state.get(job_id)
        if not state:
            return None

        sidecar = self._sidecar_sessions.get(job_id, SIDECAR_PLANNER) if self._sidecar_sessions else None

        if sidecar and state.sidecar_consecutive_failures >= SIDECAR_FAILURE_THRESHOLD:
            sidecar = None

        # Infer plan if needed
        if sidecar and not state.plan_established and not state._inferring_plan:
            try:
                await self.infer_plan(job_id, sidecar)
                state.sidecar_consecutive_failures = 0
            except (OSError, ValueError, KeyError):
                state.sidecar_consecutive_failures += 1
                log.warning("plan_inference_failed_circuit", job_id=job_id, failures=state.sidecar_consecutive_failures)

        agent_msg = payload.get("agent_message", "") or ""
        files_written = payload.get("files_written") or []
        tool_count = payload.get("tool_count", 0)
        duration_ms = payload.get("duration_ms", 0) or 0
        start_sha = payload.get("start_sha")
        end_sha = payload.get("end_sha")
        turn_id = payload.get("turn_id")

        steps = state.plan_steps
        assigned_plan_step_id: str | None = None

        if sidecar and steps:
            assigned_plan_step_id = await self.classify_and_update_plan(
                job_id,
                sidecar,
                steps,
                agent_msg=agent_msg,
                tool_count=tool_count,
                files_written=files_written,
                duration_ms=duration_ms,
                start_sha=start_sha,
                end_sha=end_sha,
                turn_id=turn_id,
            )
        elif steps:
            active_idx = max(0, min(state.active_idx, len(steps) - 1))
            if 0 <= active_idx < len(steps):
                ps = steps[active_idx]
                ps.tool_count += tool_count
                ps.duration_ms += duration_ms
                for f in files_written:
                    if f not in ps.files_written:
                        ps.files_written.append(f)
                if start_sha and ps.start_sha is None:
                    ps.start_sha = start_sha
                if end_sha:
                    ps.end_sha = end_sha
                await self._emit_plan_step(job_id, ps)
                await self._emit_card_headline(job_id, ps)
                assigned_plan_step_id = ps.plan_step_id

        return assigned_plan_step_id

    def get_sidecar(self, job_id: str) -> SidecarSession | None:
        """Get the sidecar session for a job (with circuit breaker)."""
        state = self._job_state.get(job_id)
        if not state:
            return None
        sidecar = self._sidecar_sessions.get(job_id, SIDECAR_PLANNER) if self._sidecar_sessions else None
        if sidecar and state.sidecar_consecutive_failures >= SIDECAR_FAILURE_THRESHOLD:
            return None
        return sidecar

    # ------------------------------------------------------------------
    # SSE emission helpers
    # ------------------------------------------------------------------

    async def _emit_plan_step(self, job_id: str, ps: PlanStep) -> None:
        await self._event_bus.publish(
            new_event(
                session_id=job_id,
                timestamp=datetime.now(UTC),
                kind=EventKind.plan_step_updated,
                payload=ps.to_event_payload(),
            )
        )

    async def _emit_card_headline(self, job_id: str, ps: PlanStep) -> None:
        # Same rule as get_active_plan_step: an inferred step label is a guess
        # and must not be shown as what the agent is doing.
        state = self._job_state.get(job_id)
        if state is None or not state.native_plan_active:
            return
        await self._event_bus.publish(
            new_event(
                session_id=job_id,
                timestamp=datetime.now(UTC),
                kind=EventKind.progress_headline,
                payload={
                    "headline": ps.label,
                    "headline_past": ps.label,
                    "summary": ps.summary or "",
                },
            )
        )
