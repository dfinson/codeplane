"""Shared test fixtures for unit tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from backend.models.domain import Job
from backend.services.auth import cf_access
from backend.services.auth import middleware as auth_middleware

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def _isolate_auth_state() -> Iterator[None]:
    """Keep process-global auth policy, password and CF Access state from leaking between tests.

    Under pytest-xdist a worker runs an arbitrary mix of modules, so a test that
    configures remote password auth would otherwise turn later localhost requests
    into 401s.
    """
    auth_middleware._reset_for_testing()
    cf_access.reset()
    yield
    auth_middleware._reset_for_testing()
    cf_access.reset()


def make_job(**overrides: Any) -> Job:
    """Create a Job domain object with reasonable defaults.

    Any field can be overridden via keyword arguments.
    """
    now = datetime.now(UTC)
    defaults: dict[str, Any] = {
        "id": "job-1",
        "project_id": "proj-1",
        "repo": "/repos/test",
        "prompt": "Fix the bug",
        "state": "running",
        "base_ref": "main",
        "branch": "fix/bug",
        "worktree_path": None,
        "session_id": None,
        "created_at": now,
        "updated_at": now,
    }
    defaults.update(overrides)
    return Job(**defaults)
