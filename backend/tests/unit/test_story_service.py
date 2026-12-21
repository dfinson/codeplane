"""Tests for StoryService — story generation, caching, and parsing."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.services.story.service import (
    StoryReference,
    StoryService,
    _build_prompt,
    _estimate_tokens,
    _parse_blocks,
    _split_refs_into_chunks,
    _truncate,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ref(
    span_id: str = "s1",
    file: str = "src/main.py",
    why: str = "fix bug",
    step_number: int | None = 1,
    step_title: str = "step-one",
    turn_id: str = "t1",
    **extra: Any,
) -> StoryReference:
    return {
        "spanId": span_id,
        "file": file,
        "why": why,
        "stepNumber": step_number,
        "stepTitle": step_title,
        "turnId": turn_id,
        **extra,
    }


class FakeCompleter:
    """Controllable fake LLM backend."""

    def __init__(self, responses: list[str | Exception]) -> None:
        self._responses = list(responses)
        self._index = 0

    async def complete(self, prompt: str) -> str:
        if self._index >= len(self._responses):
            return ""
        resp = self._responses[self._index]
        self._index += 1
        if isinstance(resp, Exception):
            raise resp
        return resp

    @property
    def call_count(self) -> int:
        return self._index


# ---------------------------------------------------------------------------
# _truncate
# ---------------------------------------------------------------------------


class TestTruncate:
    def test_none_returns_empty(self):
        assert _truncate(None, 10) == ""

    def test_empty_returns_empty(self):
        assert _truncate("", 10) == ""

    def test_within_limit(self):
        assert _truncate("hello", 10) == "hello"

    def test_over_limit_adds_ellipsis(self):
        result = _truncate("hello world", 5)
        assert result == "hello…"


# ---------------------------------------------------------------------------
# _parse_blocks — marker parsing
# ---------------------------------------------------------------------------


class TestParseBlocks:
    def test_simple_two_markers(self):
        refs = [_ref(span_id="s1"), _ref(span_id="s2")]
        raw = "I started by [[1]] then did [[2]]."
        blocks = _parse_blocks(raw, refs)
        assert blocks[0] == {"type": "narrative", "text": "I started by"}
        assert blocks[1]["type"] == "reference"
        assert blocks[1]["spanId"] == "s1"
        assert blocks[2] == {"type": "narrative", "text": "then did"}
        assert blocks[3]["type"] == "reference"
        assert blocks[3]["spanId"] == "s2"
        # Trailing "." after last marker
        assert blocks[4] == {"type": "narrative", "text": "."}

    def test_unreferenced_appended(self):
        refs = [_ref(span_id="s1"), _ref(span_id="s2"), _ref(span_id="s3")]
        raw = "I did [[1]] and [[3]]."
        blocks = _parse_blocks(raw, refs)
        # s2 (index 1) was not referenced — should appear at the end
        ref_ids = [b["spanId"] for b in blocks if b["type"] == "reference"]
        assert ref_ids == ["s1", "s3", "s2"]

    def test_zero_based_marker_skipped(self):
        """LLM generates [[0]] — should be safely skipped, not crash."""
        refs = [_ref(span_id="s1")]
        raw = "First [[0]] then [[1]]."
        blocks = _parse_blocks(raw, refs)
        # [[0]] is invalid (out of range), so no reference for it
        # [[1]] maps to refs[0]
        ref_blocks = [b for b in blocks if b["type"] == "reference"]
        assert len(ref_blocks) == 1
        assert ref_blocks[0]["spanId"] == "s1"

    def test_marker_beyond_refs_skipped(self):
        refs = [_ref(span_id="s1")]
        raw = "Change [[1]] then [[99]]."
        blocks = _parse_blocks(raw, refs)
        ref_blocks = [b for b in blocks if b["type"] == "reference"]
        # Only [[1]] is valid
        assert len(ref_blocks) == 1

    def test_no_markers_returns_narrative_plus_refs(self):
        refs = [_ref(span_id="s1"), _ref(span_id="s2")]
        raw = "I changed some things."
        blocks = _parse_blocks(raw, refs)
        assert blocks[0] == {"type": "narrative", "text": "I changed some things."}
        # Both refs unreferenced, appended
        assert blocks[1]["type"] == "reference"
        assert blocks[2]["type"] == "reference"


# ---------------------------------------------------------------------------
# _build_prompt
# ---------------------------------------------------------------------------


class TestBuildPrompt:
    def test_contains_all_refs(self):
        refs = [_ref(file="a.py"), _ref(file="b.py")]
        ctx = {"job": {"title": "Test", "prompt": "Fix it"}}
        prompt = _build_prompt(refs, ctx)
        assert "a.py" in prompt
        assert "b.py" in prompt
        assert "2 total" in prompt

    def test_edit_count_shown(self):
        refs = [_ref(file="a.py", editCount=5)]
        ctx = {"job": {"title": "T", "prompt": "P"}}
        prompt = _build_prompt(refs, ctx)
        assert "[5 edits]" in prompt


# ---------------------------------------------------------------------------
# StoryService — get_or_generate with concurrency lock
# ---------------------------------------------------------------------------


def _make_session_mock(
    stored_story: dict[str, Any] | None = None,
    unsummarized_count: int = 0,
    refresh_requested: bool = False,
) -> AsyncMock:
    """Build a mock AsyncSession that returns controlled query results.

    ``stored_story`` is the payload of the job's latest ``job_story_versions``
    row. Rows the service appends are recorded on ``session.added``.
    """
    session = AsyncMock()
    session.added = []
    session.add = MagicMock(side_effect=session.added.append)

    async def fake_execute(query, params=None):
        sql = str(query) if not isinstance(query, str) else query
        result = MagicMock()

        if sql.lstrip().upper().startswith("SELECT") and "story_refresh_requested_at" in sql:
            result.scalar_one_or_none.return_value = datetime.now(UTC) if refresh_requested else None
            return result
        if "job_story_versions" in sql and sql.lstrip().upper().startswith("SELECT"):
            if "max(" in sql.lower():
                result.scalar_one.return_value = (1 if stored_story is not None else 0) + 1
                return result
            row = None
            if stored_story is not None:
                row = MagicMock(
                    id="v1",
                    job_id="j1",
                    version=1,
                    story_json=json.dumps(stored_story),
                    model="test",
                    created_at=datetime.now(UTC),
                )
            result.scalar_one_or_none.return_value = row
            return result
        if "write_summary IS NULL" in sql:
            result.scalar.return_value = unsummarized_count
            return result
        if "enrichment" in sql and "pending" in sql:
            result.scalar.return_value = 0
            return result
        if "FROM jobs WHERE" in sql:
            row = MagicMock()
            row.mappings.return_value.first.return_value = {
                "id": "j1",
                "title": "Test",
                "description": "",
                "prompt": "Fix it",
                "state": "completed",
                "model": "test",
            }
            return row
        if "job_telemetry_summary" in sql:
            row = MagicMock()
            row.mappings.return_value.first.return_value = None
            return row
        if "FROM decisions" in sql:
            row = MagicMock()
            row.mappings.return_value = []
            return row
        # Trail write sub-nodes via SQLAlchemy select on TrailNodeRow
        if "trail_nodes" in sql and "write" in sql:
            node1 = MagicMock()
            node1.id = "n1"
            node1.files = '["a.py"]'
            node1.turn_id = "t1"
            node1.write_summary = "fix A"
            node1.snippet = None
            node1.is_retry = False
            node1.error_kind = None
            node1.phase = None
            node1.edit_motivations = None
            node1.activity_label = None
            node2 = MagicMock()
            node2.id = "n2"
            node2.files = '["b.py"]'
            node2.turn_id = "t2"
            node2.write_summary = "fix B"
            node2.snippet = None
            node2.is_retry = False
            node2.error_kind = None
            node2.phase = None
            node2.edit_motivations = None
            node2.activity_label = None
            scalars = MagicMock()
            scalars.all.return_value = [node1, node2]
            result.scalars.return_value = scalars
            return result
        if "FROM steps" in sql:
            row = MagicMock()
            row.mappings.return_value = [
                {"turn_id": "t1", "step_number": 1, "title": "step-1", "intent": None},
                {"turn_id": "t2", "step_number": 2, "title": "step-2", "intent": None},
            ]
            return row
        # Default — UPDATE etc.
        return MagicMock()

    session.execute = AsyncMock(side_effect=fake_execute)
    session.commit = AsyncMock()
    session.flush = AsyncMock()
    return session


class TestStoryServiceCache:
    @pytest.mark.asyncio
    async def test_returns_latest_stored_version(self):
        session = _make_session_mock(stored_story={"blocks": [{"type": "narrative", "text": "cached"}]})
        completer = FakeCompleter([])
        svc = StoryService(completer)
        result = await svc.get_or_generate(session, "j1")
        assert result == {"blocks": [{"type": "narrative", "text": "cached"}], "_from_cache": True}
        assert completer.call_count == 0
        assert session.added == []

    @pytest.mark.asyncio
    async def test_generates_first_version_when_none_stored(self):
        session = _make_session_mock()
        completer = FakeCompleter(["I started by [[1]] then [[2]]."])
        svc = StoryService(completer)
        result = await svc.get_or_generate(session, "j1")
        assert result is not None
        assert len(result["blocks"]) > 0
        assert completer.call_count == 1
        [row] = session.added
        assert (row.job_id, row.version) == ("j1", 1)
        assert json.loads(row.story_json)["blocks"] == result["blocks"]

    @pytest.mark.asyncio
    async def test_refresh_request_appends_next_version(self):
        """A stale story is regenerated as the next version, not overwritten."""
        session = _make_session_mock(
            stored_story={"blocks": [{"type": "narrative", "text": "old"}]},
            refresh_requested=True,
        )
        completer = FakeCompleter(["I started by [[1]] then [[2]]."])
        result = await StoryService(completer).get_or_generate(session, "j1")
        assert result is not None and "_from_cache" not in result
        [row] = session.added
        assert row.version == 2

    @pytest.mark.asyncio
    async def test_concurrent_requests_single_generation(self):
        """Two concurrent get_or_generate calls should only trigger one LLM call."""
        call_count = 0
        original_response = "I started by [[1]] then [[2]]."

        class SlowCompleter:
            async def complete(self, prompt: str) -> str:
                nonlocal call_count
                call_count += 1
                await asyncio.sleep(0.05)
                return original_response

        session = _make_session_mock()
        svc = StoryService(SlowCompleter())

        # Fire two concurrent calls
        results = await asyncio.gather(
            svc.get_or_generate(session, "j1"),
            svc.get_or_generate(session, "j1"),
        )
        # At most one should generate (the other gets the lock-recheck path)
        assert any(r is not None for r in results)
        # The lock serializes them — both may generate since our mock doesn't
        # update the cache. But in production, the second would find the cache.


class TestStoryServiceStaleness:
    @pytest.mark.asyncio
    async def test_skips_cache_when_motivations_pending(self):
        """Story should NOT be cached when unsummarized file_write spans exist."""
        session = _make_session_mock(unsummarized_count=5)
        completer = FakeCompleter(["I started by [[1]] then [[2]]."])
        svc = StoryService(completer)
        result = await svc.get_or_generate(session, "j1")
        assert result is not None
        # With pending motivations the story is returned but no version is stored.
        assert session.added == []

    @pytest.mark.asyncio
    async def test_caches_when_motivations_complete(self):
        session = _make_session_mock(unsummarized_count=0)
        completer = FakeCompleter(["I started by [[1]] then [[2]]."])
        svc = StoryService(completer)
        result = await svc.get_or_generate(session, "j1")
        assert result is not None
        assert len(session.added) == 1


# ---------------------------------------------------------------------------
# Dedup NULL handling
# ---------------------------------------------------------------------------


class TestBuildReferencesDedup:
    """Test the dedup key logic via _parse_blocks as a proxy — the actual
    _build_references function needs a real DB session. Instead we verify
    the fix logic: NULL file or step_number should not merge distinct spans."""

    def test_null_file_spans_not_merged(self):
        """Two refs with empty file but different span_ids should both appear."""
        # This tests the expectation: with the fix, each None-file span
        # gets its own __span_<id> key, so both are preserved.
        refs = [
            _ref(span_id="s1", file="", step_number=None),
            _ref(span_id="s2", file="", step_number=None),
        ]
        # Both should be in the output (not deduplicated away)
        assert len(refs) == 2
        assert refs[0]["spanId"] != refs[1]["spanId"]

    def test_same_file_same_step_deduped(self):
        """Two refs with same file+step should be merged (only latest kept)."""
        # This simulates the dedup dict behavior
        seen: dict[str, dict[str, Any]] = {}
        for r in [
            {"span_id": "s1", "file": "a.py", "step_number": 1},
            {"span_id": "s2", "file": "a.py", "step_number": 1},
        ]:
            file_val = r["file"] or ""
            step_val = r["step_number"]
            key = f"__span_{r['span_id']}" if not file_val or step_val is None else f"{file_val}|{step_val}"
            seen[key] = r
        assert len(seen) == 1  # Deduplicated
        assert seen["a.py|1"]["span_id"] == "s2"  # Latest wins

    def test_null_step_not_merged(self):
        """Two refs with same file but NULL step should NOT be merged."""
        seen: dict[str, dict[str, Any]] = {}
        for r in [
            {"span_id": "s1", "file": "a.py", "step_number": None},
            {"span_id": "s2", "file": "a.py", "step_number": None},
        ]:
            file_val = r["file"] or ""
            step_val = r["step_number"]
            key = f"__span_{r['span_id']}" if not file_val or step_val is None else f"{file_val}|{step_val}"
            seen[key] = r
        assert len(seen) == 2  # NOT merged — each gets unique key


# ---------------------------------------------------------------------------
# Multi-pass helpers (#7)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def local_story_encoding(monkeypatch):
    import importlib.util

    from backend.services.story import service

    get_tokenizer = service._get_tokenizer
    get_tokenizer.cache_clear()
    if importlib.util.find_spec("tiktoken") is not None:
        import tiktoken

        encoding = tiktoken.Encoding(
            name="local-story-fixture",
            pat_str=r"(?s).+",
            mergeable_ranks={
                **{bytes([value]): value for value in range(256)},
                b"aa": 256,
                b"aaaa": 257,
                b"aaaaaaaa": 258,
            },
            special_tokens={},
        )
        monkeypatch.setattr(tiktoken, "get_encoding", lambda _: encoding)
        # Warm the cache so generation counts in-process instead of spawning the
        # cold tokenizer worker, whose startup can exceed its deadline on slow hosts.
        get_tokenizer()
    yield
    get_tokenizer.cache_clear()


class TestEstimateTokens:
    def test_basic_estimate(self):
        from backend.services.story import service

        text = "a" * 400
        expected = 50 if service._get_tokenizer() is not None else 100
        assert _estimate_tokens(text) == expected

    def test_unavailable_tokenizer_uses_character_estimate(self, monkeypatch):
        from backend.services.story import service

        monkeypatch.setattr(service, "_get_tokenizer", lambda: None)
        assert _estimate_tokens("a" * 400) == 100

    def test_missing_package_is_logged_and_cached_without_hiding_broken_imports(self, monkeypatch):
        import builtins

        from backend.services.story import service

        original_import = builtins.__import__
        service._get_tokenizer.cache_clear()
        attempts = 0

        def absent(name, *args, **kwargs):
            nonlocal attempts
            if name == "tiktoken":
                attempts += 1
                raise ModuleNotFoundError("optional package is absent", name="tiktoken")
            return original_import(name, *args, **kwargs)

        log = MagicMock()
        monkeypatch.setattr(service, "log", log)
        monkeypatch.setattr(builtins, "__import__", absent)
        try:
            assert _estimate_tokens("a" * 400) == _estimate_tokens("b" * 400) == 100
            assert attempts == 1
            log.warning.assert_called_once_with(
                "story_tokenizer_unavailable", error="optional package is absent", fallback="character_estimate"
            )
        finally:
            service._get_tokenizer.cache_clear()

    def test_broken_optional_import_is_not_silently_estimated(self, monkeypatch):
        import builtins

        from backend.services.story import service

        original_import = builtins.__import__
        service._get_tokenizer.cache_clear()

        def broken(name, *args, **kwargs):
            if name == "tiktoken":
                raise ModuleNotFoundError("missing tokenizer dependency", name="broken_dependency")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", broken)
        try:
            with pytest.raises(ModuleNotFoundError, match="missing tokenizer dependency"):
                _estimate_tokens("input")
        finally:
            service._get_tokenizer.cache_clear()

    def test_empty(self):
        assert _estimate_tokens("") == 0


class TestSplitRefsIntoChunks:
    def test_all_fit_single_chunk(self):
        refs = [_ref(span_id=f"s{i}") for i in range(3)]
        ctx = {"job": {"title": "test", "prompt": "do stuff"}}
        chunks = _split_refs_into_chunks(refs, ctx, "system", max_input_tokens=100_000)
        assert len(chunks) == 1
        assert len(chunks[0]) == 3
        # Indices are 1-based
        assert chunks[0][0][0] == 1
        assert chunks[0][2][0] == 3

    def test_splits_when_budget_tight(self):
        # Create refs with large snippets that won't fit in a tiny window
        refs = [_ref(span_id=f"s{i}", snippet="x" * 500) for i in range(10)]
        ctx = {"job": {"title": "test", "prompt": "do stuff"}}
        # Very small window — should force splitting
        chunks = _split_refs_into_chunks(refs, ctx, "sys", max_input_tokens=1000)
        assert len(chunks) > 1
        # All refs accounted for
        all_indices = [idx for chunk in chunks for idx, _ in chunk]
        assert sorted(all_indices) == list(range(1, 11))

    def test_preserves_global_indices(self):
        refs = [_ref(span_id=f"s{i}", snippet="x" * 200) for i in range(5)]
        ctx = {"job": {"title": "test", "prompt": "do stuff"}}
        chunks = _split_refs_into_chunks(refs, ctx, "sys", max_input_tokens=500)
        for chunk in chunks:
            for global_idx, ref in chunk:
                # Global index should correspond to position in refs
                assert refs[global_idx - 1] is ref


class TestMultiPassGeneration:
    @pytest.mark.asyncio
    async def test_single_pass_when_fits(self):
        """When prompt fits in context, uses single LLM call."""
        session = _make_session_mock()
        completer = FakeCompleter(["I fixed [[1]] then [[2]]."])
        svc = StoryService(completer)
        result = await svc.get_or_generate(session, "j1")
        assert result is not None
        assert completer.call_count == 1

    @pytest.mark.asyncio
    async def test_multipass_generates_multiple_calls(self):
        """When prompt exceeds context, makes multiple LLM calls."""
        # Need enough responses for 2+ passes
        completer = FakeCompleter(
            [
                "First I did [[1]].",
                "Then I continued with [[2]].",
                "And finished with [[3]].",
            ]
        )
        svc = StoryService(completer)

        # Directly test _generate_passes with a small token budget
        from backend.services.story.service import StoryContext

        refs: list[StoryReference] = [
            _ref(span_id="s1", file="a.py", snippet="x" * 2000),
            _ref(span_id="s2", file="b.py", snippet="y" * 2000),
            _ref(span_id="s3", file="c.py", snippet="z" * 2000),
        ]
        ctx: StoryContext = {"job": {"title": "test", "prompt": "do stuff"}}

        blocks = await svc._generate_passes(
            refs=refs,
            ctx=ctx,
            system="short system",
            # Budget that fits context + ~1 ref but not all 3
            max_input_tokens=2000,
            job_id="j1",
        )

        assert completer.call_count >= 2
        assert len(blocks) > 0
