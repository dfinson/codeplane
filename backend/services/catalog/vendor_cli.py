"""Thin wrappers over the Copilot and Claude plugin CLIs.

CodePlane reuses each vendor's own marketplace commands for discovery and
installation instead of reimplementing them. Every call goes through an
injectable :data:`Runner`, so tests never spawn a real CLI. The default runner
runs headless (no console window on Windows, no stdin).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from backend.services.recipe.windows_process import WindowsCommandJob

log = structlog.get_logger()

_DEFAULT_TIMEOUT_S = 300.0
_DRAIN_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class CliResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def output(self) -> str:
        return "\n".join(part for part in (self.stdout.strip(), self.stderr.strip()) if part)


Runner = Callable[[list[str], "Path | None"], Awaitable[CliResult]]


class VendorCliError(RuntimeError):
    """A vendor CLI is missing or a command failed."""


async def _kill_tree(proc: asyncio.subprocess.Process, windows_job: WindowsCommandJob | None) -> None:
    """Kill the CLI and every process it started, then reap it within a bound.

    Git and vendor installers can leave children holding the output pipes, so
    killing only the direct child could leave the final drain waiting forever.
    """
    # os.name drives behavior (tests patch it); sys.platform lets mypy narrow killpg/SIGKILL.
    if os.name == "posix" and sys.platform != "win32":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    else:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        if windows_job is not None:
            with contextlib.suppress(OSError):
                windows_job.terminate()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.communicate(), _DRAIN_TIMEOUT_S)


async def run_headless(argv: list[str], cwd: Path | None = None, *, timeout: float = _DEFAULT_TIMEOUT_S) -> CliResult:
    """Run ``argv`` without a console window and capture its output.

    The CLI runs in its own process group (POSIX) or job object (Windows), so a
    timeout or cancellation stops everything it started.
    """
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "NO_COLOR": "1", "CI": "1"}
    windows_job: WindowsCommandJob | None = None
    launch = argv
    try:
        if os.name == "nt":
            from backend.services.recipe.windows_process import WindowsCommandJob

            windows_job = WindowsCommandJob()
            launch = windows_job.launch_argv(argv)
        proc = await asyncio.create_subprocess_exec(
            *launch,
            cwd=str(cwd) if cwd else None,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name == "posix",
        )
    except OSError as exc:
        if windows_job is not None:
            with contextlib.suppress(OSError):
                windows_job.close()
        return CliResult(127, "", f"failed to start {argv[0]}: {exc}")
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        await _kill_tree(proc, windows_job)
        raise
    finally:
        if windows_job is not None:
            # The job kills anything still in it when its last handle closes.
            with contextlib.suppress(OSError):
                windows_job.close()
    return CliResult(
        proc.returncode if proc.returncode is not None else -1,
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
    )


async def _default_runner(argv: list[str], cwd: Path | None) -> CliResult:
    return await run_headless(argv, cwd)


@dataclass(frozen=True)
class MarketplaceInfo:
    name: str
    source: str
    is_default: bool = False


@dataclass(frozen=True)
class VendorPlugin:
    """A plugin as a vendor marketplace reports it."""

    name: str
    marketplace: str
    description: str = ""
    version: str | None = None
    installed: bool = False
    enabled: bool = False
    install_path: Path | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _parse_json(result: CliResult, what: str) -> Any:
    if not result.ok:
        raise VendorCliError(f"{what} failed: {result.output or f'exit {result.returncode}'}")
    text = result.stdout.strip()
    # Some CLIs print a banner before the JSON payload.
    start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if start < 0:
        raise VendorCliError(f"{what} returned no JSON")
    try:
        return json.loads(text[start:])
    except ValueError as exc:
        raise VendorCliError(f"{what} returned invalid JSON: {exc}") from exc


def copilot_home() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")


class _VendorCli:
    binary_name: str

    def __init__(self, runner: Runner | None = None, binary: str | None = None) -> None:
        self._runner = runner or _default_runner
        self._binary = binary

    def binary(self) -> str:
        found = self._binary or shutil.which(self.binary_name)
        if not found:
            raise VendorCliError(f"The {self.binary_name} CLI is not installed or not on PATH")
        return found

    async def _run(self, *args: str) -> CliResult:
        argv = [self.binary(), *args]
        result = await self._runner(argv, None)
        log.info("catalog_vendor_cli", cli=self.binary_name, args=list(args), returncode=result.returncode)
        return result

    async def _checked(self, what: str, *args: str) -> CliResult:
        result = await self._run(*args)
        if not result.ok:
            raise VendorCliError(f"{what} failed: {result.output or f'exit {result.returncode}'}")
        return result


class CopilotCli(_VendorCli):
    binary_name = "copilot"

    async def marketplaces(self) -> list[MarketplaceInfo]:
        data = _parse_json(await self._run("plugin", "marketplace", "list", "--json"), "copilot marketplace list")
        out: list[MarketplaceInfo] = []
        for entry in data if isinstance(data, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                out.append(MarketplaceInfo(entry["name"], str(entry.get("source") or ""), bool(entry.get("isDefault"))))
        return out

    async def add_marketplace(self, source: str) -> CliResult:
        return await self._checked("copilot marketplace add", "plugin", "marketplace", "add", source)

    async def plugins(self, marketplace: str) -> list[VendorPlugin]:
        browse = _parse_json(
            await self._run("plugin", "marketplace", "browse", marketplace, "--json"),
            "copilot marketplace browse",
        )
        installed = {p.name: p for p in await self.installed() if p.marketplace == marketplace}
        out: list[VendorPlugin] = []
        for entry in browse if isinstance(browse, list) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                continue
            have = installed.pop(entry["name"], None)
            out.append(
                VendorPlugin(
                    name=entry["name"],
                    marketplace=marketplace,
                    description=str(entry.get("description") or ""),
                    version=have.version if have else None,
                    installed=have is not None,
                    enabled=have.enabled if have else False,
                    install_path=have.install_path if have else None,
                )
            )
        out.extend(installed.values())
        return out

    async def installed(self) -> list[VendorPlugin]:
        data = _parse_json(await self._run("plugin", "list", "--json"), "copilot plugin list")
        out: list[VendorPlugin] = []
        for entry in data if isinstance(data, list) else []:
            if not isinstance(entry, dict) or entry.get("source") == "builtin":
                continue
            name, marketplace = entry.get("name"), entry.get("marketplace")
            if not isinstance(name, str) or not isinstance(marketplace, str):
                continue
            path = copilot_home() / "installed-plugins" / marketplace / name
            out.append(
                VendorPlugin(
                    name=name,
                    marketplace=marketplace,
                    version=str(entry["version"]) if entry.get("version") is not None else None,
                    installed=True,
                    enabled=bool(entry.get("enabled", True)),
                    install_path=path if path.is_dir() else None,
                )
            )
        return out

    async def install(self, name: str, marketplace: str) -> CliResult:
        return await self._checked("copilot plugin install", "plugin", "install", f"{name}@{marketplace}")

    async def uninstall(self, name: str, marketplace: str) -> CliResult:
        return await self._checked("copilot plugin uninstall", "plugin", "uninstall", f"{name}@{marketplace}")


class ClaudeCli(_VendorCli):
    binary_name = "claude"

    async def marketplaces(self) -> list[MarketplaceInfo]:
        data = _parse_json(await self._run("plugin", "marketplace", "list", "--json"), "claude marketplace list")
        entries = data.get("marketplaces", []) if isinstance(data, dict) else data
        out: list[MarketplaceInfo] = []
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                source = entry.get("source")
                if isinstance(source, dict):
                    source = source.get("repo") or source.get("url") or source.get("path") or json.dumps(source)
                out.append(MarketplaceInfo(entry["name"], str(source or "")))
        return out

    async def add_marketplace(self, source: str) -> CliResult:
        return await self._checked("claude marketplace add", "plugin", "marketplace", "add", source, "--scope", "user")

    async def _listing(self) -> dict[str, Any]:
        data = _parse_json(
            await self._run("plugin", "list", "--json", "--available"),
            "claude plugin list",
        )
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _split_id(plugin_id: str) -> tuple[str, str]:
        name, _, marketplace = plugin_id.partition("@")
        return name, marketplace

    def _installed_entries(self, data: dict[str, Any]) -> list[VendorPlugin]:
        out: list[VendorPlugin] = []
        for entry in data.get("installed") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            name, marketplace = self._split_id(entry["id"])
            path = Path(entry["installPath"]) if isinstance(entry.get("installPath"), str) else None
            out.append(
                VendorPlugin(
                    name=name,
                    marketplace=marketplace,
                    version=str(entry["version"]) if entry.get("version") is not None else None,
                    installed=True,
                    enabled=bool(entry.get("enabled", True)),
                    install_path=path if path is not None and path.is_dir() else None,
                    extra={"scope": entry.get("scope")},
                )
            )
        return out

    async def installed(self) -> list[VendorPlugin]:
        return self._installed_entries(await self._listing())

    async def plugins(self, marketplace: str) -> list[VendorPlugin]:
        data = await self._listing()
        installed = {p.name: p for p in self._installed_entries(data) if p.marketplace == marketplace}
        out: list[VendorPlugin] = []
        for entry in data.get("available") or []:
            if not isinstance(entry, dict):
                continue
            plugin_id = entry.get("pluginId")
            name, mkt = self._split_id(plugin_id) if isinstance(plugin_id, str) else (entry.get("name"), "")
            mkt = str(entry.get("marketplaceName") or mkt)
            if not isinstance(name, str) or mkt != marketplace:
                continue
            have = installed.pop(name, None)
            out.append(
                VendorPlugin(
                    name=name,
                    marketplace=marketplace,
                    description=str(entry.get("description") or ""),
                    version=have.version if have else None,
                    installed=have is not None,
                    enabled=have.enabled if have else False,
                    install_path=have.install_path if have else None,
                    extra={"install_count": entry.get("installCount")},
                )
            )
        out.extend(installed.values())
        return out

    async def install(self, name: str, marketplace: str) -> CliResult:
        return await self._checked(
            "claude plugin install", "plugin", "install", f"{name}@{marketplace}", "-s", "user", "-y"
        )

    async def uninstall(self, name: str, marketplace: str) -> CliResult:
        return await self._checked(
            "claude plugin uninstall", "plugin", "uninstall", f"{name}@{marketplace}", "-s", "user", "-y"
        )
