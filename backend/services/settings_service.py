"""Shared global-settings mapping used by the REST API and the MCP server."""

from __future__ import annotations

from backend.config import DEFAULT_SELF_REVIEW_PROMPT, DEFAULT_VERIFY_PROMPT, CPLConfig
from backend.models.api_schemas import SettingsResponse, UpdateSettingsRequest

# Request field -> (config section, config attribute)
_FIELD_MAP: dict[str, tuple[str, str]] = {
    "max_concurrent_jobs": ("runtime", "max_concurrent_jobs"),
    "auto_push": ("completion", "auto_push"),
    "cleanup_worktree": ("completion", "cleanup_worktree"),
    "delete_branch_after_merge": ("completion", "delete_branch_after_merge"),
    "artifact_retention_days": ("retention", "artifact_retention_days"),
    "max_artifact_size_mb": ("retention", "max_artifact_size_mb"),
    "auto_archive_days": ("retention", "auto_archive_days"),
    "verify": ("verification", "verify"),
    "self_review": ("verification", "self_review"),
    "max_turns": ("verification", "max_turns"),
    "verify_prompt": ("verification", "verify_prompt"),
    "self_review_prompt": ("verification", "self_review_prompt"),
    "cli_sidecars": ("runtime", "cli_sidecars"),
}


def config_to_settings_response(config: CPLConfig) -> SettingsResponse:
    return SettingsResponse(
        max_concurrent_jobs=config.runtime.max_concurrent_jobs,
        auto_push=config.completion.auto_push,
        cleanup_worktree=config.completion.cleanup_worktree,
        delete_branch_after_merge=config.completion.delete_branch_after_merge,
        artifact_retention_days=config.retention.artifact_retention_days,
        max_artifact_size_mb=config.retention.max_artifact_size_mb,
        auto_archive_days=config.retention.auto_archive_days,
        verify=config.verification.verify,
        self_review=config.verification.self_review,
        max_turns=config.verification.max_turns,
        verify_prompt=config.verification.verify_prompt or DEFAULT_VERIFY_PROMPT,
        self_review_prompt=config.verification.self_review_prompt or DEFAULT_SELF_REVIEW_PROMPT,
        cli_sidecars=config.runtime.cli_sidecars,
    )


def apply_settings_update(config: CPLConfig, body: UpdateSettingsRequest) -> None:
    """Apply a validated update to *config* in place. Only provided fields change."""
    updates = body.model_dump(exclude_none=True)
    for field, (section, attr) in _FIELD_MAP.items():
        if field in updates:
            setattr(getattr(config, section), attr, updates[field])
