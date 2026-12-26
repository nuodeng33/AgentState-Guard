"""Exercise the real headless Chromium protocol only on supported Windows hosts."""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
import pytest

from agentguard.execution import private_browser as screen


def test_no_browser_launch_without_a_verified_machine_install(monkeypatch):
    monkeypatch.setattr(screen, "_installed", list)
    assert not screen.private_browser_available()
    browser = screen.PrivateBrowser()
    with pytest.raises(screen.PrivateBrowserError, match="PRIVATE_BROWSER_UNAVAILABLE"):
        browser.open("<p>Test</p>")
    assert browser._job is None and browser._temp is None
    browser.close()
    browser.close()


def test_bad_input_never_opens_a_browser_or_calls_a_control():
    browser = screen.PrivateBrowser()
    for value in (None, "", "\t", "\x00", "\ud800", "页" * 175000):
        with pytest.raises(screen.PrivateBrowserError, match="PAGE_INVALID"):
            browser.open(value)
    for target in ("first button", "#save", "javascript:1", ""):
        with pytest.raises(screen.PrivateBrowserError, match="TARGET_STALE"):
            browser.click(target)
    for invalid in (None, 1, {}):
        with pytest.raises(screen.PrivateBrowserError, match="ACTION_INVALID"):
            browser.click(invalid)
    with pytest.raises(screen.PrivateBrowserError, match="ACTION_INVALID"):
        browser.fill("field", "1" * 4097)
    with pytest.raises(screen.PrivateBrowserError, match="CLOSED"):
        browser.read()
    browser.close()
    with pytest.raises(screen.PrivateBrowserError, match="CLOSED"):
        browser.open("<p>unavailable</p>")


_PAGE = """<!doctype html><meta charset="utf-8">
<style>body{font:20px system-ui;padding:30px}button,input{font:inherit}</style>
<label for="place">目的地<input id="place"></label>
<button onclick="document.getElementById('result').textContent='已核实 ' + document.getElementById('place').value">核对</button>
<p id="result">准备</p>
<script>document.querySelector('p').textContent = "等待输入"</script>
"""
_live = pytest.mark.skipif(
    os.name != "nt" or not screen.private_browser_available(),
    reason="Requires Windows x64 and machine-wide Chrome",
)


def _capture(snapshot):
    assert snapshot["png"].startswith(b"\x89PNG\r\n\x1a\n")
    assert (snapshot["width"], snapshot["height"]) == (1024, 700)
    assert snapshot["method"] == "CHROME_PRIVATE_PIPE"


@_live
def test_concurrent_screens_do_not_share_controls_files_or_disposal():
    gate = threading.Barrier(2, timeout=30)
    targets = {}
    roots = {}
    values = ("五台山", "千岛湖")

    def exercise(index):
        browser = screen.PrivateBrowser()
        try:
            first = browser.open(_PAGE)
            _capture(first)
            assert "等待输入" in first["text"]
            controls = first["controls"]
            assert [(x["role"], x["label"]) for x in controls] == [("textbox", "目的地"), ("button", "核对")]
            targets[index] = controls[0]["id"]
            profile = Path(browser._temp.name)
            roots[index] = profile
            owned = psutil.Process(browser._job.pid)
            assert not (profile / "profile" / "DevToolsActivePort").exists()
            assert "--remote-debugging-pipe" in owned.cmdline()
            assert all(
                "--remote-debugging-port" not in arg and "--no-sandbox" not in arg for arg in owned.cmdline()
            )
            gate.wait()
            with pytest.raises(screen.PrivateBrowserError, match="TARGET_STALE"):
                browser.fill(targets[1 - index], "other session")
            second = browser.fill(targets[index], values[index])
            assert values[index] in second["text"]
            third = browser.click(controls[1]["id"])
            _capture(third)
            assert "已核实 " + values[index] in third["text"]
            assert values[1 - index] not in third["text"] and "other session" not in third["text"]
            assert first["png"] != third["png"]
            gate.wait()
            if index == 0:
                browser.close()
            gate.wait()
            if index == 1:
                assert values[index] in browser.read()["text"]
            return third["png"], owned
        except Exception:
            gate.abort()
            raise
        finally:
            browser.close()

    with ThreadPoolExecutor(max_workers=2) as workers:
        jobs = [workers.submit(exercise, i) for i in (0, 1)]
        for job in jobs:
            if job.exception() and not isinstance(job.exception(), threading.BrokenBarrierError):
                job.result()
        snapshots = [job.result() for job in jobs]
    assert roots[0] != roots[1] and not any(path.exists() for path in roots.values())
    assert snapshots[0][0] != snapshots[1][0]
    assert not psutil.wait_procs([p for _, p in snapshots], timeout=5)[1]


@_live
def test_replaced_controls_are_not_rebound_by_caption_or_position():
    page = """<!doctype html>
    <button id="save" onclick="this.replaceWith(this.cloneNode(true))">Save</button>
    <input type="password"><input type="file"><button disabled>Blocked</button>
    <input hidden><a href="https://placeholder.invalid/">Link</a>
    <input type="checkbox" aria-label="Review">
    <select name="duration"><option value="shared">5</option><option value="shared">8</option>
    <optgroup disabled><option>9</option></optgroup></select>"""
    browser = screen.PrivateBrowser()
    try:
        initial = browser.open(page)
        button, check, choice = initial["controls"]
        changed = browser.click(button["id"])
        assert button["id"] != changed["controls"][0]["id"]
        with pytest.raises(screen.PrivateBrowserError, match="TARGET_STALE"):
            browser.click(button["id"])
        with pytest.raises(screen.PrivateBrowserError, match="ACTION_INVALID"):
            browser.fill(check["id"], "1")
        assert "Review = checked" in browser.click(check["id"])["text"]
        for option in ("shared", "9"):
            with pytest.raises(screen.PrivateBrowserError, match="ACTION_INVALID"):
                browser.fill(choice["id"], option)
        assert "duration = 8" in browser.fill(choice["id"], "8")["text"]
    finally:
        browser.close()


@_live
def test_page_cannot_connect_to_a_local_service_or_read_storage(tmp_path):
    import socket

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(0.25)
        port = listener.getsockname()[1]
        link = f"http://127.0.0.1:{port}/not-permitted"
        document = tmp_path / "not-authorized.txt"
        document.write_text("No document access", encoding="utf-8")
        page = f"""<!doctype html><img src="{link}"><p>Offline</p>
            <script>
                const p=document.querySelector('p');
                try {{ localStorage.x = 123; p.append(' saved') }} catch {{ p.append(' denied') }}
                if(navigator.onLine) p.append(' online');
                fetch('{link}').then(()=>p.append(' reached')).catch(()=>p.append(' blocked'));
                fetch('{document.as_uri()}').then(()=>p.append(' file')).catch(()=>p.append(' closed'));
                setTimeout(()=>p.append(' active'),100);
            </script>"""
        browser = screen.PrivateBrowser()
        try:
            first = browser.open(page)
            assert "Offline denied" in first["text"]
            deadline = time.monotonic() + 3
            while True:
                updated = browser.read()
                if "active" in updated["text"] or time.monotonic() > deadline:
                    break
                time.sleep(0.04)
            assert sorted(updated["text"].split()) == sorted(
                ["Offline", "denied", "blocked", "closed", "active"]
            )
            with pytest.raises(TimeoutError):
                listener.accept()
        finally:
            browser.close()


@_live
def test_window_open_cannot_create_new_browser_windows():
    browser = screen.PrivateBrowser()
    try:
        with pytest.raises(screen.PrivateBrowserError, match="NAVIGATION_BLOCKED"):
            browser.open('<script>window.open("https://second.invalid/")</script>')
            browser.read()
    finally:
        browser.close()


@_live
def test_navigation_stops_the_binding_instead_of_controlling_a_different_document():
    browser = screen.PrivateBrowser()
    try:
        initial = browser.open(
            "<button onclick=\"location.replace('https://other.invalid/not-current')\">Go</button>"
        )
        with pytest.raises(screen.PrivateBrowserError, match="NAVIGATION_BLOCKED"):
            browser.click(initial["controls"][0]["id"])
            browser.read()
        with pytest.raises(screen.PrivateBrowserError, match="CLOSED"):
            browser.read()
    finally:
        browser.close()


@_live
def test_rejected_edit_leaves_original_value_and_successful_edit_remains_text():
    browser = screen.PrivateBrowser()
    try:
        first = browser.open(
            '<input type="number" value="12" id="amount"><textarea name="comment"></textarea>'
        )
        amount, comment = first["controls"]
        with pytest.raises(screen.PrivateBrowserError, match="ACTION_INVALID"):
            browser.fill(amount["id"], "not a number")
        assert "amount = 12" in browser.read()["text"]
        literal = '<b>not HTML</b> "example"'
        assert literal in browser.fill(comment["id"], literal)["text"]
    finally:
        browser.close()


@_live
def test_timeout_stops_the_owned_job_and_clears_temporary_data():
    browser = screen.PrivateBrowser()
    try:
        browser.open(_PAGE)
        folder = Path(browser._temp.name)
        pid = psutil.Process(browser._job.pid)
        children = [pid, *pid.children(recursive=True)]
        with pytest.raises(screen.PrivateBrowserError, match="TIMEOUT"), browser._guard(0.1):
            time.sleep(0.3)
        assert not psutil.wait_procs(children, timeout=5)[1]
        assert not folder.exists()
        with pytest.raises(screen.PrivateBrowserError, match="CLOSED"):
            browser.read()
    finally:
        browser.close()
