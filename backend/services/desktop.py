"""Native desktop integration for a locally running CodePlane server.

These helpers open OS windows (folder picker, file explorer) on the machine
running the server, so callers must only use them for local, non-proxied
requests.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

_TK_PICKER = (
    "import sys, tkinter as tk\n"
    "from tkinter import filedialog\n"
    "root = tk.Tk()\n"
    "root.withdraw()\n"
    "root.attributes('-topmost', True)\n"
    "path = filedialog.askdirectory(parent=root, initialdir=sys.argv[1], mustexist=True,"
    " title='Choose a repository folder')\n"
    "root.destroy()\n"
    "sys.stdout.write(path or '')\n"
)


def _no_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _picker_command(initial: str) -> list[str]:
    if sys.platform == "darwin":
        return ["osascript", "-e", "POSIX path of (choose folder with prompt \"Choose a repository folder\")"]
    if sys.platform.startswith("linux") and shutil.which("zenity"):
        return ["zenity", "--file-selection", "--directory", f"--filename={initial}{os.sep}"]
    return [sys.executable, "-c", _TK_PICKER, initial]


def pick_folder(initial: str | None = None) -> str | None:
    """Show the native folder picker and return the chosen path, or None if cancelled."""
    start = str(Path(initial).expanduser()) if initial else str(Path.home())
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        _picker_command(start),
        capture_output=True,
        text=True,
        check=False,
        creationflags=_no_window_flags(),
    )
    chosen = result.stdout.strip()
    if result.returncode != 0:
        error = result.stderr.strip()
        if error and "cancel" not in error.lower():
            raise OSError(error)
        return None
    if not chosen:
        return None
    return str(Path(chosen).expanduser().resolve())


def open_folder(path: str) -> None:
    """Reveal a folder in the OS file manager."""
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
