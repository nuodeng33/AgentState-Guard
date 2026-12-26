"""Thin PyInstaller entry point for AgentState Guard desktop sidecar.

Packaged as agentguard-sidecar.exe by PyInstaller.
Launched by Tauri as an external binary (sidecar).

Calls agentguard.cli:main() which dispatches to the serve subcommand
based on CLI arguments passed by the Tauri sidecar manager.

Usage (standalone):
    agentguard-sidecar.exe --directory <data_dir> serve --host 127.0.0.1 --port 8787
"""

import os
import sys
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path

# Ensure the bundled package root is on sys.path when running as PyInstaller EXE
if getattr(sys, "frozen", False):
    _root = Path(sys._MEIPASS)
    pkg_dir = _root / "agentguard"
    if pkg_dir.is_dir():
        sys.path.insert(0, str(_root))

if __name__ == "__main__":
    # The Tauri parent supplies both log handles. A standalone windowless
    # launch can have neither. Uvicorn needs an isatty-capable stream while
    # configuring its loggers, before the loopback server starts.
    with ExitStack() as handles:
        if sys.stderr is None:
            sink = sys.stdout or handles.enter_context(
                open(os.devnull, "w", encoding="utf-8")
            )
            handles.enter_context(redirect_stderr(sink))
        if sys.stdout is None:
            handles.enter_context(redirect_stdout(sys.stderr))

        from agentguard.cli import main

        raise SystemExit(main())
