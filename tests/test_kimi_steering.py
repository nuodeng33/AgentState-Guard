"""Kimi-specific prompt serialization, permission boundaries and receipt semantics."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.execution import execution_router
from agentguard.execution import kimi
from agentguard.execution.models import CreateSession
from agentguard.execution.protocol import ProtocolError, RpcRemoteError, RpcTimeout
from agentguard.execution.providers import ProviderError
from agentguard.execution.team_protocol import read_output
from agentguard.work.service import WorkError
from tests.test_execution_core import wait_for
from tests.test_execution_failures import queue_run, read_events, read_run
from tests.test_execution_providers import FakeRpc

pytest_plugins = ("tests.test_execution_core",)
ID = "c" * 64
WSL = {"kind": "WSL", "label": "Ubuntu", "connected": True}
ENTRY = "/opt/kimi/dist/main.mjs"


@pytest.fixture
def rpc(monkeypatch):
    monkeypatch.setattr(kimi, "KimiReviewProcess", FakeRpc)
    peer = FakeRpc(
        {
            "initialize": {
                "protocolVersion": 1,
                "agentInfo": {"name": "Kimi Code CLI", "version": "2.11.1"},
                "_meta": {"steering": {"supported": True}},
            },
            "authenticate": {},
            "session/new": {"sessionId": "reader"},
            "_session/steering": {"outcome": "injected"},
        }
    )
    peer.alive = True
    peer.pid = psutil.Process().pid
    peer.workspace = "/project"
    peer.review_id = ID
    return peer


def emit(
    rpc, kind="agent_message_chunk", *, item="msg_0_1", text="draft", sid="reader"
):
    rpc.on_message(
        {
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": kind,
                    "messageId": item,
                    "content": {"type": "text", "text": text},
                },
            },
        }
    )


def initialized(peer, output):
    provider = kimi.KimiReviewProvider(peer, output.append)
    caps = provider.initialize()
    assert caps["steer"] and not caps["write"] and not caps["resume"]
    assert (
        caps["scope_enforcement"] == "NO_TOOLS" and caps["steer_protocol"] == "KIMI_ACP"
    )
    assert (
        provider.create_session(peer.workspace, read_only=True)["native_session_id"]
        == "reader"
    )
    assert peer.calls[-1] == ("session/new", {"cwd": "/work", "mcpServers": []})
    return provider


@pytest.mark.parametrize(
    "malformed",
    [
        {"_meta": {}},
        {"_meta": {"steering": {"supported": 1}}},
        {"agentInfo": {"name": "different", "version": "2.11.1"}},
        {"agentInfo": {"name": "Kimi Code CLI", "version": "2.11.0"}},
    ],
)
def test_requires_exact_client_and_advertised_capability(rpc, malformed):
    rpc.results["initialize"].update(malformed)
    with pytest.raises(ProviderError, match="KIMI_REVIEW_AGENT_UNSUPPORTED"):
        kimi.KimiReviewProvider(rpc).initialize()
    assert len(rpc.calls) == 1


def test_auth_and_reverse_tool_denials(rpc):
    def denied(_):
        raise RpcRemoteError(-32000)

    rpc.results["authenticate"] = denied
    with pytest.raises(ProviderError, match="KIMI_REVIEW_AUTH_REQUIRED"):
        kimi.KimiReviewProvider(rpc).initialize()
    assert [m for m, _ in rpc.calls] == ["initialize", "authenticate"]
    rpc.results["authenticate"] = {}
    provider = initialized(rpc, [])
    for method in (
        "session/request_permission",
        "terminal/create",
        "fs/read_text_file",
    ):
        rpc.on_message(
            {
                "method": method,
                "id": str(uuid4()),
                "params": {"sessionId": "reader", "path": "/work/project"},
            }
        )
        assert rpc.responses[-1]["error"]["code"] == -32601
    for args in ({"read_only": False}, {"read_only": True, "mode": "RESUME"}):
        with pytest.raises(ProviderError, match="KIMI_TEXT_REVIEW_ONLY"):
            provider.create_session(rpc.workspace, **args)


@pytest.mark.parametrize("unconfirmed", [False, True])
def test_full_core_uses_config_identity_and_only_one_acp_prompt(
    setup, monkeypatch, rpc, unconfirmed
):
    runtime, work = setup["runtime"], setup["work_id"]
    runtime.accepting = True
    rpc.workspace = str(setup["workspace"])
    monkeypatch.setattr(kimi, "profile", lambda *args, **kwargs: {"identity": ID})
    with runtime.service() as svc:
        with svc.db.transaction() as conn:
            conn.execute(
                """UPDATE discovery_applications SET metadata_json=json_set(metadata_json,
               '$.provider','KIMI_CODE','$.version','2.11.1') WHERE id=?""",
                (setup["application_id"],),
            )
        join = CreateSession(
            request_id=uuid4(),
            expected_revision=svc.work.get(work)["revision"],
            application_id=setup["application_id"],
            scope_id=setup["scope_id"],
            store_id=kimi.STORE,
            kimi_profile_id=ID,
            read_only=True,
            control_consent=True,
        )
        for changes in (
            {"read_only": False},
            {"mode": "CONTINUE"},
            {"kimi_profile_id": "f" * 64},
            {"kimi_profile_id": None},
        ):
            with pytest.raises(WorkError, match="KIMI_TEXT"):
                svc.create_session(
                    work, join.model_copy(update={"request_id": uuid4(), **changes})
                )
        member = svc.create_session(work, join)["session_id"]
        row = svc.one("work_sessions", member)
    runtime.provider_factory = lambda s, event: kimi.KimiReviewProvider(
        rpc, on_event=event
    )
    runtime._connect(member)
    rid = queue_run(setup, row)
    app = FastAPI()
    app.include_router(execution_router(runtime))
    with TestClient(app) as client:
        root = f"/api/v1/works/{work}"
        dest = f"{root}/sessions/{member}/runs/{rid}/steer"
        assert (
            client.get(f"{root}/sessions/{member}").json()["capabilities"]["steer"]
            is True
        )

        def prompt(params):
            emit(rpc, sid="someone-else", text="other agent")
            emit(rpc, kind="user_message_chunk", text="old answer")
            assert read_run(setup, row, rid)["state"] == "DISPATCHING"
            emit(rpc, kind="agent_thought_chunk", text="not public")
            emit(rpc)
            detail = client.get(root + "/runs/" + rid).json()
            assert (
                detail["state"] == "RUNNING"
                and detail["native_turn_id"] is None
                and detail["steer_ready"]
            )
            command = {
                "request_id": str(uuid4()),
                "expected_revision": detail["revision"],
                "input": "new information",
            }
            queued = client.post(
                f"{root}/sessions/{member}/pending-instruction",
                json={**command, "predecessor_run_id": rid, "requirement_version": 1},
            )
            assert (
                queued.status_code == 422
                and queued.json()["reason_code"] == "KIMI_TEXT_REVIEW_ONLY"
            )
            if unconfirmed:
                rpc.results["_session/steering"] = {
                    "outcome": "injected",
                    "sessionId": "someone-else",
                }
            result = client.post(dest, json=command)
            expected = "UNCERTAIN" if unconfirmed else "ACCEPTED"
            assert result.status_code == 200 and result.json()["state"] == expected, (
                result.text
            )
            assert client.post(dest, json=command).json() == result.json()
            assert rpc.calls[-1] == (
                "_session/steering",
                {
                    "sessionId": "reader",
                    "prompt": [{"type": "text", "text": "new information"}],
                },
            )
            emit(rpc, item="msg_1_1", text="final ")
            emit(rpc, text="stale delta")
            emit(rpc, item="msg_1_1", text="reply")
            return {"stopReason": "end_turn"}

        rpc.results["session/prompt"] = prompt
        runtime._dispatch(member, rid)
        if unconfirmed:
            assert read_run(setup, row, rid)["state"] == "UNCERTAIN"
            session = client.get(f"{root}/sessions/{member}").json()
            assert session["state"] == "DISCONNECTED" and member not in runtime.channels
            assert session["dispatch_readiness"]["state"] == "UNAVAILABLE"
            assert not any(
                r["kind"] == "REPORT"
                for r in client.get(root + "/timeline").json()["items"]
            )
            assert not rpc.notifications
            return
        wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == "COMPLETED")
        assert not rpc.notifications
        assert [m for m, _ in rpc.calls] == [
            "initialize",
            "authenticate",
            "session/new",
            "session/prompt",
            "_session/steering",
        ]
        log = read_events(setup, rid)["items"]
        assert not any(
            s in json.dumps(log)
            for s in ("not public", "other agent", "old answer", "stale delta")
        )
        with runtime.journal() as service:
            assert read_output(service.conn, rid)[0] == "final reply"
        rows = client.get(root + "/timeline").json()["items"]
        assert [
            (r["kind"], r["text"]) for r in rows if r["kind"] in ("REPORT", "PROGRESS")
        ] == [("REPORT", "final reply"), ("PROGRESS", "draft")]


def test_inflight_steer_cannot_cross_a_prompt_boundary(rpc):
    events = []
    provider = initialized(rpc, events)
    active = threading.Event()
    in_progress = threading.Event()
    release = threading.Event()

    def prompt(params):
        emit(rpc)
        active.set()
        assert in_progress.wait(3)
        emit(rpc, item="msg_1", text="new result")
        return {"stopReason": "end_turn"}

    def inject(params):
        in_progress.set()
        assert release.wait(4)
        return {"outcome": "injected"}

    rpc.results["session/prompt"] = prompt
    rpc.results["_session/steering"] = inject

    def steer(rid):
        provider.steer_turn(
            "reader", None, "revise", expected_run_id=rid, request_id="g"
        )

    def run():
        return provider.start_turn(
            "reader", "first", cwd="/project", read_only=True, run_id="one"
        )

    with ThreadPoolExecutor(2) as pool:
        result = pool.submit(run)
        assert active.wait(3)
        with pytest.raises(ProviderError, match="STEER_TARGET_CHANGED"):
            steer("two")
        with pytest.raises(ProviderError, match="STEER_TARGET_CHANGED"):
            provider.cancel("reader", expected_run_id="two")
        sent = pool.submit(steer, "one")
        assert in_progress.wait(3)
        assert not result.done()
        release.set()
        sent.result(4)
        assert result.result(4)["status"] == "completed"
    with pytest.raises(ProviderError, match="STEER_TARGET_CHANGED"):
        steer("one")
    assert not rpc.notifications


@pytest.mark.parametrize(
    "reply", ["idle", "malformed", "timeout", "wrong_session", "null"]
)
def test_refusal_or_lost_receipt_never_defaults_to_new_instruction(rpc, reply):
    events = []
    provider = initialized(rpc, events)

    def steer():
        provider.steer_turn(
            "reader", None, "revise", expected_run_id="one", request_id="g"
        )

    def prompt(params):
        emit(rpc)
        with pytest.raises(ProtocolError):
            steer()
        return {"stopReason": "end_turn"}

    def inject(params):
        if reply == "timeout":
            raise RpcTimeout()
        if reply == "wrong_session":
            return {"outcome": "injected", "sessionId": "wrong"}
        if reply == "null":
            return None
        return (
            {"outcome": "promptRequired", "reason": "noRunningTurn"}
            if reply == "idle"
            else {}
        )

    rpc.results["session/prompt"] = prompt
    rpc.results["_session/steering"] = inject

    def first():
        return provider.start_turn(
            "reader", "first", cwd="/project", read_only=True, run_id="one"
        )

    if reply == "idle":
        assert first()["status"] == "completed"
    else:
        with pytest.raises(ProtocolError, match="STEER_UNCONFIRMED"):
            first()
        assert "final_answer" not in json.dumps(events)
        with pytest.raises(ProviderError, match="STEER_UNCONFIRMED"):
            provider.start_turn(
                "reader", "next", cwd="/project", read_only=True, run_id="two"
            )
    assert not rpc.notifications
    assert sum(m == "session/prompt" for m, _ in rpc.calls) == 1


def test_missing_message_identity_never_promotes_a_previous_draft(rpc):
    events = []
    provider = initialized(rpc, events)

    def prompt(_):
        emit(rpc)
        emit(rpc, item=None, text="unidentified result")
        return {"stopReason": "end_turn"}

    rpc.results["session/prompt"] = prompt
    with pytest.raises(ProtocolError, match="EXECUTION_OUTPUT_MISMATCH"):
        provider.start_turn(
            "reader", "read", cwd="/project", read_only=True, run_id="one"
        )
    assert "final_answer" not in json.dumps(events)


def test_probe_requires_owner_opt_in_and_rechecks_profile(monkeypatch):
    monkeypatch.delenv("ASG_KIMI_REVIEW_CONFIG", raising=False)
    with pytest.raises(WorkError, match=kimi.CONFIG):
        kimi.profile(WSL, ENTRY)
    monkeypatch.setenv("ASG_KIMI_REVIEW_CONFIG", "/opt/asg/connection.toml")
    monkeypatch.setenv("WSLENV", "PRIVATE_ACCESS")
    monkeypatch.setenv("KIMI_MODEL_API_KEY", "do not copy")
    with pytest.raises(WorkError, match=kimi.SANDBOX):
        kimi.profile({**WSL, "connected": False}, ENTRY)

    def check(args, **kw):
        assert args[-4:] == ["check", ENTRY, "/opt/asg/connection.toml", ID]
        assert "WSLENV" not in kw["env"] and "KIMI_MODEL_API_KEY" not in kw["env"]
        result = {
            "ok": True,
            "identity": "a" * 64,
            "model": "review",
            "base_url": "http://127.0.0.1:40000/v1",
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(result).encode())

    monkeypatch.setattr(kimi.subprocess, "run", check)
    with pytest.raises(WorkError, match=kimi.UNVERIFIED):
        kimi.profile(WSL, ENTRY, expected=ID)
