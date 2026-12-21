import subprocess
import sys

import pytest

from backend.models.domain import StateConflictError
from backend.persistence.governance_ownership import GovernanceRuntimeLease


def test_maintenance_and_runtime_ownership_exclude_each_other_without_deleting_lock(tmp_path):
    with (
        GovernanceRuntimeLease(tmp_path),
        GovernanceRuntimeLease(tmp_path),
        pytest.raises(StateConflictError, match="still active"),
    ):
        GovernanceRuntimeLease(tmp_path, exclusive=True).acquire()
    with GovernanceRuntimeLease(tmp_path, exclusive=True), pytest.raises(StateConflictError, match="still active"):
        GovernanceRuntimeLease(tmp_path).acquire()
    assert (tmp_path / ".governance-runtime.lock").is_file()
    with GovernanceRuntimeLease(tmp_path):
        pass


def test_runtime_ownership_is_real_across_processes(tmp_path):
    child = (
        "import sys; from pathlib import Path; "
        "from backend.persistence.governance_ownership import GovernanceRuntimeLease; "
        "lease=GovernanceRuntimeLease(Path(sys.argv[1]),exclusive=sys.argv[2]=='exclusive'); "
        "lease.acquire(); lease.close()"
    )
    with GovernanceRuntimeLease(tmp_path):
        shared = subprocess.run([sys.executable, "-c", child, str(tmp_path), "shared"], capture_output=True, timeout=10)
        assert shared.returncode == 0, shared.stderr.decode()
        result = subprocess.run(
            [sys.executable, "-c", child, str(tmp_path), "exclusive"], capture_output=True, timeout=10
        )
        assert result.returncode != 0 and b"still active" in result.stderr
    with GovernanceRuntimeLease(tmp_path, exclusive=True):
        result = subprocess.run([sys.executable, "-c", child, str(tmp_path), "shared"], capture_output=True, timeout=10)
        assert result.returncode != 0 and b"still active" in result.stderr
    result = subprocess.run([sys.executable, "-c", child, str(tmp_path), "exclusive"], capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()
