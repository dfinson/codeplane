"""Setup and preflight-check sub-package."""

from backend.services.setup.checks import (
    AgentAuthStatus,
    AgentCLIStatus,
    check_agent_auth,
    check_agent_cli,
    find_cpl_processes,
)
from backend.services.setup.service import (
    diagnose_configuration,
    validate_preflight,
)
from backend.services.setup.wizard import execute_setup_wizard

__all__ = [
    "AgentAuthStatus",
    "AgentCLIStatus",
    "check_agent_auth",
    "check_agent_cli",
    "diagnose_configuration",
    "execute_setup_wizard",
    "find_cpl_processes",
    "validate_preflight",
]
