"""Run-owned local app leases. No HTTP endpoint can inject desktop actions."""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from agentguard.work.service import WorkError

from . import desktop_policy as policy
from .service import digest, now

LIVE = ("OPENING", "OPEN")
IDLE_SECONDS = 180
PREVIEW_SECONDS = 300
PREVIEW_COUNT = 8


def run_grant(snapshot):
    if (snapshot.get("team") or {}).get("kind") in {"PLAN", "REVIEW"}:
        return None
    return (snapshot.get("authorization") or {}).get("desktop")


def _application(app):
    if app == "NOTEPAD":
        from .private_win import PrivateNotepad

        return PrivateNotepad()
    if app == "BROWSER":
        from .private_browser import PrivateBrowser

        return PrivateBrowser()
    raise WorkError("DESKTOP_PERMISSION_INVALID")


def _empty(run, grant, state):
    return {
        "run_id": run["id"],
        "session_id": run["session_id"],
        **grant,
        "state": state,
        "screen_id": None,
        "last_action": None,
        "step": 0,
        "reason_code": "DESKTOP_SNAPSHOT_EXPIRED" if state == "EXPIRED" else None,
        "width": None,
        "height": None,
        "updated_at": None,
        "png_base64": None,
    }


def _arguments(data, grant):
    if not isinstance(data, dict):
        raise WorkError("DESKTOP_ACTION_INVALID")
    action = data.get("action")
    if (
        action
        not in policy.tool_spec(grant)["inputSchema"]["properties"]["action"]["enum"]
    ):
        raise WorkError("DESKTOP_ACTION_INVALID")
    expected = {"action"}
    if action in ("click", "fill"):
        expected.add("target")
        target = data.get("target")
        if not isinstance(target, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,96}", target
        ):
            raise WorkError("DESKTOP_ACTION_INVALID")
    if action in ("fill", "set_text", "append"):
        expected.add("text")
        policy.check_text(
            data.get("text"), maximum=4096 if action == "fill" else policy.MAX_TEXT
        )
    if set(data) != expected:
        raise WorkError("DESKTOP_ACTION_INVALID")
    return action


def _checked_run(service, link):
    from .targets import native_target

    sid, generation, thread, turn, rid = link
    run = service.one("work_runs", rid)
    session = service.one("work_sessions", sid, run["work_id"])
    snapshot = json.loads(run["input_json"])
    grant = run_grant(snapshot)
    if (
        not grant
        or session["source_id"] != "local"
        or session["provider"] != "CODEX"
        or session["state"] != "READY"
        or run["state"] != "RUNNING"
        or run["dispatch_state"] != "ACCEPTED"
        or not thread
        or not turn
        or not generation
        or session["native_session_id"] != thread
        or run["native_turn_id"] != turn
        or session["generation"] != generation
        or run["generation"] != generation
        or run["session_id"] != sid
        or run["scope_id"] != session["scope_id"]
        or native_target(service, session) != thread
        or digest(snapshot) != run["input_digest"]
        or json.loads(session["identity_json"]) != snapshot.get("identity")
        or json.loads(session["authorization_json"]) != snapshot.get("authorization")
        or snapshot["authorization"].get("consent") is not True
        or snapshot["authorization"].get("mode") != "NEW"
        or bool(session["read_only"]) != snapshot["authorization"].get("read_only")
        or snapshot["identity"]["binding"]["kind"] != "NATIVE"
        or snapshot["authorization"]["identity_digest"] != digest(snapshot["identity"])
    ):
        raise WorkError("DESKTOP_TARGET_MISMATCH")
    return run, grant, snapshot


def _safe_detail(exc):
    code = getattr(exc, "code", None)
    if isinstance(code, str) and re.fullmatch(
        r"(?:DESKTOP_|PRIVATE_BROWSER_|PRIVATE_DESKTOP_|WORK_CONTENT_|WORKSPACE_)[A-Z_]{2,66}",
        code,
    ):
        return code
    return "DESKTOP_APP_UNAVAILABLE"


class Screen:
    """One thread owns the application, its window handles and shutdown."""

    def __init__(self, runtime, link, run, grant):
        self.runtime = runtime
        self.link = link
        self.grant = grant
        self.lock = threading.RLock()
        self.view = _empty(run, grant, "OPENING")
        self.view.update(screen_id=str(uuid4()), updated_at=now())
        self.last_use = time.monotonic()
        self.last_frame = 0.0
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="asg-desktop")
        self.app = None
        self.finished = threading.Event()
        self.calls = set()
        self.refreshing = False
        self.saved = None

    def snapshot(self):
        with self.lock:
            return dict(self.view)

    def record(self, service):
        # The event contains no screenshots, document text or raw tool arguments.
        with self.lock:
            evidence = {
                key: self.view[key]
                for key in (
                    "app",
                    "screen_id",
                    "step",
                    "last_action",
                    "state",
                    "reason_code",
                )
            }
            if self.saved:
                evidence["saved"] = self.saved
            with service.db.transaction() as conn:
                service.append(conn, self.link[-1], "DESKTOP", evidence)

    def _dispose(self):
        try:
            if self.app is not None:
                self.app.close()
        finally:
            self.app = None
            self.finished.set()

    def end(self, state="CLOSED", reason=None):
        with self.lock:
            if self.view["state"] not in LIVE:
                return
            self.view.update(state=state, reason_code=reason, updated_at=now())
            self.last_use = time.monotonic()
            if state != "CLOSED":
                self.view["png_base64"] = None
            self.pool.submit(self._dispose)
            self.pool.shutdown(wait=False)
            if state in {"STOPPED", "FAILED"}:
                # Includes expiry, stop from the UI and asynchronous frame errors.
                with self.runtime.journal() as service:
                    self.record(service)

    def _frame(self, frame):
        png = frame["png"]
        if (
            not isinstance(png, bytes)
            or not png.startswith(b"\x89PNG\r\n\x1a\n")
            or len(png) > 3 * 1024 * 1024
        ):
            raise WorkError("DESKTOP_FRAME_INVALID")
        result = {
            "text": policy.check_text(frame["text"]),
            "controls": frame.get("controls", []),
        }
        policy.check_text(json.dumps(result["controls"], ensure_ascii=False))
        with self.lock:
            self._active()
            self.view.update(
                png_base64=base64.b64encode(png).decode("ascii"),
                state="OPEN",
                width=frame["width"],
                height=frame["height"],
                updated_at=now(),
                reason_code=None,
            )
            self.last_frame = time.monotonic()
        return result

    def _active(self):
        if self.view["state"] not in LIVE:
            raise WorkError(self.view.get("reason_code") or "DESKTOP_CLOSED")

    def _execute(self, data):
        action = data["action"]
        with self.lock:
            self._active()
        with self.runtime.service() as service:
            run, grant, snapshot = _checked_run(service, self.link)
            if grant != self.grant:
                raise WorkError("DESKTOP_TARGET_MISMATCH")
            if action == "open":
                if self.app:
                    frame = self.app.read()
                else:
                    source = policy.baseline_text(service, run, grant)
                    self._active()
                    self.app = _application(grant["app"])
                    if grant["app"] == "BROWSER":
                        frame = self.app.open(source)
                    else:
                        frame = self.app.open()
                        if source:
                            self._active()
                            frame = self.app.set_text(source)
            elif not self.app:
                raise WorkError("DESKTOP_OPEN_FIRST")
            elif action in ("read", "save"):
                frame = self.app.read()
            elif action == "close":
                self.end()
                return {"closed": True}
            elif action == "click":
                frame = self.app.click(data["target"])
            elif action == "fill":
                frame = self.app.fill(data["target"], data["text"])
            else:
                prefix = self.app.read()["text"] if action == "append" else ""
                value = policy.check_text(prefix + data["text"])
                if self.saved:
                    raise WorkError("DESKTOP_OUTPUT_EXISTS")
                self._active()
                frame = self.app.set_text(value)
            result = self._frame(frame)
            if action == "save":
                # Recheck the exact dispatch at the write, serializing with cancel.
                with self.lock, service.db.transaction():
                    self._active()
                    _, current, stamp = _checked_run(service, self.link)
                    if (
                        current != grant
                        or stamp != snapshot
                        or snapshot["authorization"]["read_only"]
                        or not grant.get("output_path")
                        or self.saved
                    ):
                        raise WorkError("DESKTOP_PERMISSION_INVALID")
                    self.saved = policy.export_text(
                        snapshot["identity"]["binding"],
                        grant["output_path"],
                        result["text"],
                    )
            if self.saved:
                result["saved"] = self.saved
            result.update(
                app=grant["app"],
                action=action,
                remaining=policy.MAX_ACTIONS - self.view["step"],
            )
            return result

    def call(self, call_id, data, service):
        with self.lock:
            self._active()
            if call_id in self.calls:
                raise WorkError("DESKTOP_DUPLICATE_CALL")
            if len(self.calls) >= policy.MAX_ACTIONS:
                self.end("FAILED", "DESKTOP_ACTION_LIMIT")
                raise WorkError("DESKTOP_ACTION_LIMIT")
            self.calls.add(call_id)
            self.last_use = time.monotonic()
            self.view.update(
                step=len(self.calls), last_action=data["action"], updated_at=now()
            )
            task = self.pool.submit(self._execute, data)
        try:
            return task.result(timeout=30)
        except Exception as error:
            code = (
                "DESKTOP_ACTION_TIMEOUT"
                if isinstance(error, TimeoutError)
                else _safe_detail(error)
            )
            if (
                code
                in {
                    "PRIVATE_BROWSER_TARGET_STALE",
                    "PRIVATE_BROWSER_ACTION_INVALID",
                    "DESKTOP_CONTENT_INVALID",
                    "DESKTOP_OUTPUT_EXISTS",
                }
                and self.snapshot()["state"] == "OPEN"
            ):
                with self.lock:
                    self.view.update(reason_code=code, updated_at=now())
            else:
                self.end("FAILED", code)
            raise WorkError(code) from error
        finally:
            with self.lock:
                if self.view["state"] not in {"STOPPED", "FAILED"}:
                    self.record(service)

    def refresh(self):
        # A viewer can request a fresh frame without extending the agent's lease.
        with self.lock:
            if (
                self.view["state"] != "OPEN"
                or self.refreshing
                or time.monotonic() - self.last_frame < 1
            ):
                return
            self.refreshing = True
            self.pool.submit(self._refresh_once)

    def _refresh_once(self):
        try:
            if self.snapshot()["state"] == "OPEN" and self.app:
                self._frame(self.app.read())
        except Exception as error:  # noqa: BLE001 - a native backend failure must revoke this lease
            self.end("FAILED", _safe_detail(error))
        finally:
            with self.lock:
                self.refreshing = False


class DesktopHub:
    def __init__(self, runtime):
        self.runtime = runtime
        self.lock = threading.RLock()
        self.screens = {}
        self.closed = False

    def _find(self, service, run, grant, link, action):
        rid = run["id"]
        with self.lock:
            if self.closed:
                raise WorkError("DESKTOP_STOPPED")
            screen = self.screens.get(rid)
            if screen:
                if screen.link != link or screen.grant != grant:
                    raise WorkError("DESKTOP_TARGET_MISMATCH")
                return screen
            if action != "open":
                raise WorkError("DESKTOP_OPEN_FIRST")
            # Even an expired or evicted preview cannot be opened a second time.
            if service.conn.execute(
                "SELECT 1 FROM work_run_events WHERE run_id=? AND type='DESKTOP' LIMIT 1",
                (rid,),
            ).fetchone():
                raise WorkError("DESKTOP_STOPPED")
            if (
                sum(not s.finished.is_set() for s in self.screens.values())
                >= policy.MAX_SCREENS
            ):
                raise WorkError("DESKTOP_LIMIT")
            screen = Screen(self.runtime, link, run, grant)
            self.screens[rid] = screen
            return screen

    def invoke(self, sid, generation, params):
        if (
            not isinstance(params, dict)
            or params.get("tool") != "asg_desktop"
            or params.get("namespace") not in (None, "")
        ):
            raise WorkError("DESKTOP_PERMISSION_INVALID")
        thread, turn, call_id = (
            params.get(k) for k in ("threadId", "turnId", "callId")
        )
        if not all(
            isinstance(v, str) and 0 < len(v) <= 256 for v in (thread, turn, call_id)
        ):
            raise WorkError("DESKTOP_TARGET_MISMATCH")
        with self.runtime.lock:
            channel = self.runtime.channels.get(sid)
            if (
                not channel
                or channel["generation"] != generation
                or channel.get("native_session_id") != thread
                or not channel.get("run_id")
                or channel.get("awaiting_turn") is not None
            ):
                raise WorkError("DESKTOP_TARGET_MISMATCH")
            link = (sid, generation, thread, turn, channel["run_id"])
        data = params.get("arguments")
        with self.runtime.journal() as service:
            run, grant, _ = _checked_run(service, link)
            action = _arguments(data, grant)
            screen = self._find(service, run, grant, link, action)
            return screen.call(call_id, data, service)

    def view(self, work_id, rid, stop=None):
        with self.runtime.journal() as service:
            run = service.one("work_runs", rid, work_id)
            grant = run_grant(json.loads(run["input_json"]))
            if not grant:
                raise WorkError("DESKTOP_NOT_AUTHORIZED", 404)
            prior = service.conn.execute(
                "SELECT 1 FROM work_run_events WHERE run_id=? AND type='DESKTOP' LIMIT 1",
                (rid,),
            ).fetchone()
        with self.lock:
            screen = self.screens.get(rid)
        if not screen:
            if stop:
                raise WorkError("DESKTOP_TARGET_MISMATCH")
            return _empty(
                run,
                grant,
                "READY"
                if not prior and run["state"] in {"QUEUED", "DISPATCHING", "RUNNING"}
                else "EXPIRED",
            )
        if screen.link[0] != run["session_id"] or screen.grant != grant:
            raise WorkError("DESKTOP_TARGET_MISMATCH")
        if stop:
            if str(stop.screen_id) != screen.view["screen_id"]:
                raise WorkError("DESKTOP_TARGET_MISMATCH")
            screen.end("STOPPED", "DESKTOP_STOPPED")
        else:
            screen.refresh()
        return screen.snapshot()

    def release(self, rid):
        with self.lock:
            screen = self.screens.get(rid)
        if screen:
            screen.end()

    def sweep(self):
        clock = time.monotonic()
        with self.lock:
            ended = []
            for rid, screen in list(self.screens.items()):
                if (
                    screen.view["state"] in LIVE
                    and clock - screen.last_use > IDLE_SECONDS
                ):
                    screen.end("STOPPED", "DESKTOP_IDLE_TIMEOUT")
                if screen.finished.is_set():
                    ended.append((screen.last_use, rid))
            for index, (last, rid) in enumerate(sorted(ended, reverse=True)):
                if index >= PREVIEW_COUNT or clock - last > PREVIEW_SECONDS:
                    self.screens.pop(rid, None)

    def close(self):
        with self.lock:
            self.closed = True
            screens = list(self.screens.values())
        for s in screens:
            s.end("STOPPED", "DESKTOP_STOPPED")
        for s in screens:
            s.finished.wait(timeout=12)
