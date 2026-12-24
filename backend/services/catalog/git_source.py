"""Fetch git library sources into immutable, commit-addressed snapshots."""

from __future__ import annotations

import os
import re
import shutil
import stat
import uuid
from typing import TYPE_CHECKING, Any

from backend.services.catalog.vendor_cli import CliResult, Runner, VendorCliError, run_headless

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _clear_readonly_and_retry(func: Callable[..., Any], path: str, _exc: object) -> None:
    # Git writes object files read-only, which Windows refuses to delete.
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _rmtree(path: Path) -> None:
    if not path.exists():
        return
    shutil.rmtree(path, onexc=_clear_readonly_and_retry)


async def _default_runner(argv: list[str], cwd: Path | None) -> CliResult:
    return await run_headless(argv, cwd)


async def fetch_git_source(
    url: str,
    ref: str | None,
    *,
    source_id: str,
    sources_dir: Path,
    runner: Runner | None = None,
) -> tuple[Path, str]:
    """Shallow-fetch ``ref`` (branch, tag or commit; default HEAD) of ``url``.

    Returns the snapshot directory ``<sources_dir>/<source_id>@<sha>`` and the
    resolved commit SHA. A snapshot is never modified after it is written, so
    an approval recorded against its contents stays meaningful.
    """
    run = runner or _default_runner
    sources_dir.mkdir(parents=True, exist_ok=True)
    work = sources_dir / f".fetch-{source_id}-{uuid.uuid4().hex[:8]}"
    work.mkdir()

    async def git(*args: str) -> CliResult:
        result = await run(["git", *args], work)
        if not result.ok:
            raise VendorCliError(f"git {args[0]} failed: {result.output or f'exit {result.returncode}'}")
        return result

    try:
        await git("init", "--quiet")
        await git("remote", "add", "origin", url)
        await git("fetch", "--depth", "1", "origin", ref or "HEAD")
        await git("checkout", "--quiet", "--detach", "FETCH_HEAD")
        sha = (await git("rev-parse", "HEAD")).stdout.strip()
        if not _SHA_RE.match(sha):
            raise VendorCliError(f"git rev-parse returned an unexpected value: {sha!r}")
        target = sources_dir / f"{source_id}@{sha}"
        if target.exists():
            _rmtree(work)
        else:
            _rmtree(work / ".git")
            work.rename(target)
        return target, sha
    except BaseException:
        _rmtree(work)
        raise


def prune_snapshots(sources_dir: Path, source_id: str, keep: Path | None) -> None:
    """Remove every snapshot of ``source_id`` except ``keep``."""
    if not sources_dir.is_dir():
        return
    for path in sources_dir.glob(f"{source_id}@*"):
        if keep is None or path.resolve() != keep.resolve():
            _rmtree(path)
