"""The PyInstaller entry point must work with and without a logging parent."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("handles", ["none", "stderr", "both"])
def test_desktop_logging_handles_and_exit_status(handles, tmp_path):
    # Keep the interpreter and global uvicorn logging configuration isolated.
    program = """
import runpy
import sys
from pathlib import Path
root, handles = sys.argv[1:]
sys.path.insert(0,root)
import agentguard.cli
import uvicorn
if handles != "both":
    sys.stdout = None
if handles == "none":
    sys.stderr = None
def check():
    config = uvicorn.Config(lambda: None, access_log=False)
    assert config.log_config
    print("background ready")
    print("test diagnostic", file=sys.stderr)
    return 7
agentguard.cli.main = check
runpy.run_path(str(Path(root)/"desktop/src-tauri/desktop_sidecar.py"),run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", program, str(ROOT), handles],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=45,
        check=False,
    )
    assert result.returncode == 7, result.stderr
    if handles == "both":
        assert "background ready" in result.stdout
    if handles == "stderr":
        assert "background ready" in result.stderr
    if handles != "none":
        assert "test diagnostic" in result.stderr
    assert not list(tmp_path.iterdir())
