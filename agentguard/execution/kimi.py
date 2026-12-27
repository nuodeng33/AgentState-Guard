"""Opt-in text review using a verified Kimi Code installation on Linux or connected WSL."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

from agentguard.work.service import WorkError

from .protocol import ProtocolError, RpcProcess, RpcRemoteError
from .providers import (
    KimiProvider,
    ProviderError,
    _event,
    _object,
    _public_id,
    _text_events,
)

PROVIDER = "KIMI_CODE"
STORE = "ASG_KIMI_TEXT_REVIEW"
UNVERIFIED = "KIMI_TEXT_PROFILE_UNVERIFIED"
CONFIG = "KIMI_REVIEW_CONFIG_REQUIRED"
SANDBOX = "KIMI_REVIEW_SANDBOX_UNAVAILABLE"
AUTH = "KIMI_REVIEW_AUTH_REQUIRED"


def _command(source, entry, expected=None, *, serve=False):
    """Only fixed helper code and non-secret paths travel on the command line."""
    settings = os.environ.get("ASG_KIMI_REVIEW_CONFIG", "")
    if (
        not settings.startswith("/")
        or len(settings) > 4096
        or any(ord(c) < 32 for c in settings)
    ):
        raise WorkError(CONFIG, 422)
    if (
        not isinstance(entry, str)
        or not entry.startswith("/")
        or not entry.endswith("/dist/main.mjs")
    ):
        raise WorkError(UNVERIFIED, 422)
    if source["kind"] == "WSL" and source["connected"]:
        prefix = ["wsl.exe", "--distribution", source["label"], "--cd", "/", "--exec"]
    elif source["kind"] == "NATIVE" and sys.platform == "linux":
        prefix = []
    else:
        raise WorkError(SANDBOX, 422)
    code = Path(__file__).with_name("kimi_sandbox.py").read_text(encoding="utf8")
    argv = [
        *prefix,
        "/usr/bin/python3",
        "-I",
        "-B",
        "-c",
        code,
        "serve" if serve else "check" if expected else "probe",
        entry,
        settings,
    ]
    if expected or serve:
        if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
            raise WorkError(UNVERIFIED, 422)
        argv.append(expected)
    # Do not forward developer environment variables, login grants or WSLENV.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "LOCALAPPDATA")
    }
    if not prefix:
        env.update(PATH="/usr/bin:/bin", LANG="C.UTF-8")
    return {"argv": argv, "env": env}


def profile(source, entry, *, expected=None):
    try:
        launch = _command(source, entry, expected)
        result = subprocess.run(
            launch["argv"],
            env=launch["env"],
            timeout=8,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(result.stdout[:4096])
    except WorkError:
        raise
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise WorkError(SANDBOX, 422) from exc
    if not isinstance(data, dict) or data.get("ok") is not True or result.returncode:
        code = data.get("reason_code") if isinstance(data, dict) else None
        raise WorkError(
            code if code in (CONFIG, AUTH, SANDBOX, UNVERIFIED) else UNVERIFIED, 422
        )
    if (
        not isinstance(data.get("identity"), str)
        or expected is not None
        and data["identity"] != expected
        or not re.fullmatch("[0-9a-f]{64}", data["identity"])
        or not isinstance(data.get("model"), str)
        or not isinstance(data.get("base_url"), str)
    ):
        raise WorkError(UNVERIFIED, 422)
    return {key: data[key] for key in ("identity", "model", "base_url")}


def managed_capability(domains, item):
    if not os.environ.get("ASG_KIMI_REVIEW_CONFIG"):
        return {"state": "OBSERVATION_ONLY", "reason_code": CONFIG}
    if (
        not item.get("registered")
        or item.get("status") != "AVAILABLE"
        or item.get("path") != item.get("entry_path")
        or item.get("version") != "2.11.1"
    ):
        return {"state": "OBSERVATION_ONLY", "reason_code": UNVERIFIED}
    try:
        result = profile(domains.kimi_source(item["source_id"]), item["path"])
    except WorkError as exc:
        return {"state": "OBSERVATION_ONLY", "reason_code": exc.code}
    except (RuntimeError, OSError, ValueError):
        return {"state": "OBSERVATION_ONLY", "reason_code": SANDBOX}
    return {
        "state": "CANDIDATE",
        "reason_code": "KIMI_TEXT_REVIEW_ONLY",
        "profile_id": result["identity"],
        "model": result["model"],
        "base_url": result["base_url"],
    }


class KimiReviewProcess(RpcProcess):
    """Every child has a fresh private home. The project is never mounted."""

    def __init__(self, domains, identity, on_message):
        binding = identity["binding"]
        source = domains.kimi_source(binding["source_id"], binding)
        if identity["store_path"] != STORE or not identity.get("store"):
            raise ProtocolError(UNVERIFIED)
        self.workspace = binding["root"]
        self.review_id = identity["store"]
        launch = _command(source, identity["entry_path"], self.review_id, serve=True)
        super().__init__(**launch, on_message=on_message)


class KimiReviewProvider(KimiProvider):
    """Kimi has a session-scoped RPC, not a provider turn ID.

    Pin the ASG run for the whole prompt. Serialize entry, steering and exit,
    but never hold the gate during inference or while emitting UI events.
    """

    text_only = True
    request_methods = frozenset()  # never grant reverse tools or approvals

    def __init__(self, rpc, on_event=None):
        if not isinstance(rpc, KimiReviewProcess):
            raise ProviderError(UNVERIFIED)
        self._gate = threading.Lock()
        self._current = None
        self._ready_for_input = False
        self._blocked = False
        self._incomplete = False
        self._last_message = None
        self._superseded = set()
        super().__init__(rpc, on_event)

    def initialize(self, timeout=30):
        super().initialize(timeout)
        if not self._kimi_steering or self.capabilities["server_version"] != "2.11.1":
            raise ProviderError("KIMI_REVIEW_AGENT_UNSUPPORTED")
        try:
            self.rpc.request("authenticate", {"methodId": "login"}, timeout=timeout)
        except RpcRemoteError as exc:
            raise ProviderError(AUTH) from exc
        self.capabilities.update(
            steer=True,
            steer_protocol="KIMI_ACP",
            resume=False,
            load=False,
            list=False,
            reason_code="KIMI_TEXT_REVIEW_ONLY",
        )
        return dict(self.capabilities)

    def create_session(
        self,
        cwd,
        mode="NEW",
        native_id=None,
        read_only=False,
        *,
        native_session_id=None,
        timeout=30,
    ):
        if (
            cwd != self.rpc.workspace
            or mode != "NEW"
            or not read_only
            or self._sessions
            or native_id is not None
            or native_session_id is not None
        ):
            raise ProviderError("KIMI_TEXT_REVIEW_ONLY")
        try:
            return super().create_session("/work", read_only=True, timeout=timeout)
        except RpcRemoteError as exc:
            if exc.error_code == -32000:
                raise ProviderError(AUTH) from exc
            raise

    def normalize(self, raw):
        if raw.get("method") == "asg/protocolFailure":
            return super().normalize(raw)
        if raw.get("method") != "session/update" or "id" in raw:
            return []
        params = _object(raw.get("params"))
        update = _object(params.get("update"))
        sid = params.get("sessionId")
        kind = update.get("sessionUpdate")
        with self._lock:
            if (
                not self._current
                or sid != self._current[0]
                or "threadId" in params
                or "turnId" in params
            ):
                return []
            if kind not in ("agent_message_chunk", "agent_thought_chunk"):
                return []
            content = _object(update.get("content"))
            if (
                content.get("type") != "text"
                or not isinstance(content.get("text"), str)
                or not content["text"]
            ):
                return []
            events = []
            if not self._ready_for_input:
                self._ready_for_input = True
                events.append(_event("prompt.active", {}, params))
            # Activity only. No thought text or tool data enters the journal.
            if kind == "agent_message_chunk":
                item = _public_id(update.get("messageId"))
                if item is None:
                    self._incomplete = True
                    return events + [
                        _event(
                            "output.omitted",
                            {"reason_code": "EXECUTION_OUTPUT_MISMATCH"},
                            params,
                        )
                    ]
                if item in self._superseded:
                    return events
                if self._last_message is not None and self._last_message != item:
                    self._superseded.add(self._last_message)
                self._last_message = item
                events.extend(
                    _text_events(
                        "output.delta",
                        content["text"],
                        {
                            "item_id": item,
                            "phase": "partial_answer",
                        },
                        params,
                    )
                )
            return events

    def start_turn(
        self, native_session_id, text, cwd=None, read_only=None, *, run_id, timeout=600
    ):
        if cwd != self.rpc.workspace or read_only is not True or not run_id:
            raise ProviderError("KIMI_TEXT_REVIEW_ONLY")
        self._session(native_session_id)
        with self._gate, self._lock:
            if self._blocked:
                raise ProviderError("STEER_UNCONFIRMED")
            if self._current:
                raise ProviderError("SESSION_BUSY")
            self._current = (native_session_id, run_id)
            self._ready_for_input = False
            self._incomplete = False
            self._superseded.clear()
            self._last_message = None
        try:
            return super().start_turn(
                native_session_id, text, cwd="/work", read_only=True, timeout=timeout
            )
        finally:
            with self._gate, self._lock:
                if self._current == (native_session_id, run_id):
                    self._current = None
                    self._ready_for_input = False

    def _prompt(self, session_id, text, timeout):
        result = self.rpc.request(
            "session/prompt",
            {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": text}],
            },
            timeout=timeout,
        )
        self.rpc.flush_events(timeout=timeout)
        with self._gate, self._lock:
            self._current = None
            # A transport timeout is ambiguous even if session/prompt later
            # returns normally. Never promote the pre-guidance draft.
            if self._blocked:
                raise ProtocolError("STEER_UNCONFIRMED")
            item = self._last_message
            valid = (
                not self._incomplete
                and item is not None
                and item not in self._superseded
            )
        if result.get("stopReason") == "end_turn":
            if not valid:
                raise ProtocolError("EXECUTION_OUTPUT_MISMATCH")
            self._emit(
                _event(
                    "message.phase",
                    {"item_id": item, "phase": "final_answer"},
                    {"sessionId": session_id},
                )
            )
        return result, None

    def steer_turn(
        self,
        native_session_id,
        expected_turn_id,
        text,
        *,
        expected_run_id,
        request_id,
        timeout=10,
    ):
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > 4000
            or text.lstrip().startswith("/")
        ):
            raise ProviderError("STEER_INPUT_INVALID")
        with self._gate:
            with self._lock:
                if (
                    expected_turn_id is not None
                    or self._current != (native_session_id, expected_run_id)
                    or not self.capabilities.get("steer")
                    or not self._ready_for_input
                    or self._blocked
                    or self._pending
                    or not self.rpc.alive
                ):
                    raise ProviderError("STEER_TARGET_CHANGED")
                previous = self._last_message
            try:
                reply = self.rpc.request(
                    "_session/steering",
                    {
                        "sessionId": native_session_id,
                        "prompt": [{"type": "text", "text": text}],
                    },
                    timeout=timeout,
                )
                if (
                    not isinstance(reply, dict)
                    or reply.get("sessionId", native_session_id) != native_session_id
                ):
                    raise ProtocolError("STEER_UNCONFIRMED")
                if reply.get("outcome") == "promptRequired":
                    raise ProviderError("STEER_TARGET_CHANGED")
                if reply.get("outcome") != "injected":
                    raise ProtocolError("STEER_UNCONFIRMED")
            except ProviderError:
                raise
            except RpcRemoteError as error:
                if error.error_code not in (-32600, -32601, -32602):
                    self._blocked = True
                raise
            except (OSError, RuntimeError, ValueError):
                # A late session-scoped command must never reach a later prompt.
                self._blocked = True
                raise
            with self._lock:
                if previous is not None:
                    self._superseded.add(previous)

    def cancel(self, native_session_id, native_turn_id=None, *, expected_run_id):
        with self._gate:
            if self._current != (native_session_id, expected_run_id):
                raise ProviderError("STEER_TARGET_CHANGED")
            return super().cancel(native_session_id)
