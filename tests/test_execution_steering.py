"""Real Core state, disposable bindings and synthetic Codex app-server frames."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.execution import execution_router
from agentguard.discovery.application_probe import probe_entry
from agentguard.execution import dsh, steering
from agentguard.execution.models import AuthorizeStages, SteerRun
from agentguard.execution.protocol import RpcRemoteError, RpcTimeout
from agentguard.execution.providers import CodexProvider, DshTextProvider
from agentguard.execution.service import CONTROL_RESERVE, RUN_BUDGET, ExecutionService
from agentguard.work.models import WriteTask
from agentguard.work.service import WorkError
from tests import test_execution_progress as progress
from tests.test_autonomous_team import (
    assignment,
    authorize,
    member,
    respond,
    status,
    step,
)
from tests.test_execution_core import wait_for
from tests.test_execution_failures import queue_run, read_events, read_run
from tests.test_execution_providers import FakeRpc, codex_rpc
from tests.test_execution_targets import member as register_session

pytest_plugins = ("tests.test_autonomous_team",)


@pytest.fixture
def active(setup, monkeypatch):
    def local_rpc():
        rpc = codex_rpc()
        rpc.alive = True
        rpc.results["initialize"]["userAgent"] = "codex_cli_rs/0.180.0-alpha.5.1 (test)"
        rpc.results["turn/steer"] = {"turnId": "turn-1"}
        return rpc

    monkeypatch.setattr(progress, "codex_rpc", local_rpc)
    runtime, session, rpc, rid, emit = progress.codex_capture(setup)
    runtime.accepting = True
    runtime._dispatch(session["id"], rid)
    row = read_run(setup, session, rid)
    assert row["state"] == "RUNNING", row
    app = FastAPI()
    app.include_router(execution_router(runtime))
    target = (setup["work_id"], session["id"], rid)
    endpoint = "/api/v1/works/{}/sessions/{}/runs/{}/steer".format(*target)
    body = {
        "request_id": str(uuid4()),
        "expected_revision": row["revision"],
        "input": "请保留既有格式。",
    }
    with TestClient(app) as client:
        yield client, endpoint, body, target, rpc, emit


def _events(setup, run):
    return [
        item
        for item in read_events(setup, run)["items"]
        if item["type"].startswith("STEER_")
    ]


def test_guidance_is_text_only_and_the_same_turn_finishes(setup, active):
    client, url, body, target, rpc, emit = active
    work, sid, rid = target
    sessions = f"/api/v1/works/{work}/sessions"
    assert client.get(sessions).json()["items"][0]["capabilities"]["steer"] is True
    assert client.get(f"{sessions}/{sid}").json()["capabilities"]["steer"] is True
    original = list(rpc.calls)

    def acknowledge(params):
        assert [e["type"] for e in _events(setup, rid)] == ["STEER_INTENT"]
        assert params == {
            "threadId": "thread-1",
            "expectedTurnId": "turn-1",
            "input": [{"type": "text", "text": body["input"]}],
        }
        return {"turnId": "turn-1"}

    rpc.results["turn/steer"] = acknowledge
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "session_id": sid,
        "run_id": rid,
        "request_id": body["request_id"],
        "state": "ACCEPTED",
    }
    assert response.headers["cache-control"] == "no-store"
    assert client.post(url, json=body).json() == response.json()
    assert (
        client.post(url, json={**body, "input": "changed"}).json()["reason_code"]
        == "WORK_REQUEST_REUSED"
    )
    assert (
        client.post(url, json={**body, "request_id": str(uuid4())}).json()[
            "reason_code"
        ]
        == "RUN_REVISION_CONFLICT"
    )
    assert [m for m, _ in rpc.calls[len(original) :]] == ["turn/steer"]
    current = read_run(setup, {"id": sid}, rid)
    assert (
        current["state"] == "RUNNING"
        and current["revision"] == body["expected_revision"] + 1
    )
    events = _events(setup, rid)
    assert [e["type"] for e in events] == ["STEER_INTENT", "STEER_ACCEPTED"]
    assert events[0]["payload"] == {
        "input": body["input"],
        "request_id": body["request_id"],
    }
    assert events[1]["payload"] == {"request_id": body["request_id"]}
    feed = client.get(f"/api/v1/works/{work}/timeline")
    assert feed.status_code == 200 and feed.headers["cache-control"] == "no-store"
    (guide,) = [row for row in feed.json()["items"] if row["kind"] == "GUIDANCE"]
    assert guide["state"] == "ACCEPTED" and guide["text"] == body["input"]
    assert guide["to"] == sid
    for key, event in zip(("origin", "destination"), events):
        assert guide[key] == {
            "session_id": sid,
            "run_id": rid,
            "event_seq": event["seq"],
        }
    emit(
        "item/completed",
        item={"type": "agentMessage", "id": "reply", "text": "Still on this turn"},
    )
    emit("turn/completed", turn={"id": "turn-1", "status": "completed"})
    wait_for(
        lambda: read_run(setup, {"id": sid}, rid), lambda r: r["state"] == "COMPLETED"
    )
    assert client.post(url, json=body).json() == response.json()
    assert (
        client.post(url, json={**body, "request_id": str(uuid4())}).json()[
            "reason_code"
        ]
        == "STEER_RUN_NOT_ACTIVE"
    )
    assert sum(method == "turn/steer" for method, _ in rpc.calls) == 1
    assert not any(method == "turn/interrupt" for method, _ in rpc.calls)


def test_rejects_wrong_object_and_changed_connection_without_sending(setup, active):
    client, url, body, target, rpc, _ = active
    runtime = setup["runtime"]
    _, sid, rid = target
    for key in target:
        assert client.post(url.replace(key, str(uuid4())), json=body).status_code == 404
    channel = runtime.channels[sid]
    for key, wrong in [
        ("generation", str(uuid4())),
        ("run_id", str(uuid4())),
        ("native_session_id", "other"),
        ("streaming", (rid, "later-turn")),
        ("cancel_sent", True),
        ("awaiting_turn", []),
    ]:
        saved = channel[key]
        channel[key] = wrong
        response = client.post(url, json=body)
        assert response.status_code == 409
        assert response.json()["reason_code"] == "STEER_TARGET_CHANGED"
        channel[key] = saved
    with runtime.journal() as svc, svc.db.transaction() as conn:
        conn.execute("UPDATE work_runs SET state='WAITING_APPROVAL' WHERE id=?", (rid,))
    assert client.post(url, json=body).json()["reason_code"] == "STEER_RUN_NOT_ACTIVE"
    assert not _events(setup, rid)
    assert not any(m == "turn/steer" for m, _ in rpc.calls)


def test_changed_physical_placement_refuses_only_the_guidance(
    setup, active, monkeypatch
):
    client, url, body, (_, sid, rid), rpc, _ = active
    runtime = setup["runtime"]
    original = runtime.domains.execution_location

    def moved(binding):
        location = original(binding)
        return {
            **location,
            "chain": [*location.get("chain", []), {"dev": 1, "ino": 12345}],
        }

    with monkeypatch.context() as changed:
        changed.setattr(runtime.domains, "execution_location", moved)
        result = client.post(url, json=body)
        assert result.status_code == 409
        assert result.json()["reason_code"] == "EXECUTION_SCOPE_PLACEMENT_CHANGED"
    assert read_run(setup, {"id": sid}, rid)["state"] == "RUNNING"
    assert not _events(setup, rid)
    assert client.post(url, json=body).json()["state"] == "ACCEPTED"
    assert [m for m, _ in rpc.calls if m.startswith("turn/")] == [
        "turn/start",
        "turn/steer",
    ]


@pytest.mark.parametrize("planned", [False, True])
def test_guidance_binds_to_the_original_task_only(setup, request, monkeypatch, planned):
    work = setup["work_id"]

    def save(title, assignee, task_id=None):
        with setup["runtime"].service() as service:
            return service.work.write_task(
                work,
                WriteTask(
                    request_id=uuid4(),
                    expected_revision=service.work.get(work)["revision"],
                    title=title,
                    assignee=assignee,
                ),
                task_id,
            )["task_id"]

    task = save("Review", "Editor")
    if planned:

        def queue_stage(context, session):
            with context["runtime"].service() as service:
                result = service.authorize_stages(
                    work,
                    AuthorizeStages(
                        request_id=uuid4(),
                        expected_revision=service.work.get(work)["revision"],
                        requirement_version=1,
                        consent=True,
                        steps=[
                            {
                                "task_id": task,
                                "session_id": session["id"],
                                "instruction": "Review the notice.",
                            }
                        ],
                    ),
                )
                service.advance_stage(work, result["plan"]["id"], task)
                return service.stage_plan(work)["plan"]["steps"][0]["run_id"]

        monkeypatch.setattr(progress, "queue_run", queue_stage)
    else:
        create = ExecutionService.create_session

        def assigned(service, wid, command):
            return create(
                service, wid, command.model_copy(update={"task_id": UUID(task)})
            )

        monkeypatch.setattr(ExecutionService, "create_session", assigned)

    client, url, body, (_, sid, rid), rpc, _ = request.getfixturevalue("active")
    save("Another stage", "Reader")
    assert client.post(url, json=body).json()["state"] == "ACCEPTED"
    save("Review", "Other editor", task)
    current = read_run(setup, {"id": sid}, rid)
    denied = client.post(
        url,
        json={
            **body,
            "request_id": str(uuid4()),
            "expected_revision": current["revision"],
        },
    )
    assert denied.status_code == 409
    assert denied.json()["reason_code"] == (
        "STAGE_PLAN_INPUT_CHANGED" if planned else "WORK_STAGE_TASK_CHANGED"
    )
    assert read_run(setup, {"id": sid}, rid)["state"] == "RUNNING"
    assert [e["type"] for e in _events(setup, rid)] == [
        "STEER_INTENT",
        "STEER_ACCEPTED",
    ]
    assert [m for m, _ in rpc.calls if m.startswith("turn/")] == [
        "turn/start",
        "turn/steer",
    ]


def test_input_bounds_sensitive_data_and_control_reserve(setup, active):
    client, url, body, target, rpc, _ = active
    _, _, rid = target
    for changed in [
        {"input": " "},
        {"input": "bad\x00value"},
        {"input": "a" * 4001},
        {"input": {"text": "abc"}},
        {"scope_id": str(uuid4())},
        {"turnId": "other"},
        {"tools": []},
        {"approvalPolicy": "never"},
        {"expected_revision": True},
        {"request_id": "not-a-uuid"},
    ]:
        assert client.post(url, json={**body, **changed}).status_code == 422
    secret = "api_key=sk-test-" + "x" * 24
    sensitive = client.post(url, json={**body, "input": secret})
    assert sensitive.status_code == 422 and secret not in sensitive.text
    assert sensitive.json()["reason_code"] == "WORK_CONTENT_SENSITIVE"
    with setup["runtime"].journal() as svc, svc.db.transaction() as conn:
        conn.execute(
            "UPDATE work_runs SET journal_bytes=? WHERE id=?",
            (RUN_BUDGET - CONTROL_RESERVE - 320, rid),
        )
    limited = client.post(url, json=body)
    assert (
        limited.status_code == 409
        and limited.json()["reason_code"] == "STEER_JOURNAL_LIMIT"
    )
    assert not _events(setup, rid)
    assert not any(m == "turn/steer" for m, _ in rpc.calls)


@pytest.mark.parametrize(
    "failure", ["timeout", "disconnected", "wrong-ack", "server-error"]
)
def test_unknown_receipt_cannot_resend_or_change_execution_state(
    setup, active, failure
):
    client, url, body, target, rpc, _ = active
    _, sid, rid = target

    def lost(_):
        if failure == "disconnected":
            rpc.alive = False
            raise ConnectionError()
        if failure == "wrong-ack":
            return {"turnId": "another-turn"}
        if failure == "server-error":
            raise RpcRemoteError(-32603)
        raise RpcTimeout()

    rpc.results["turn/steer"] = lost
    result = client.post(url, json=body)
    assert result.status_code == 200
    assert result.json()["state"] == "UNCERTAIN"
    assert result.json()["reason_code"] == "STEER_UNCONFIRMED"
    assert client.post(url, json=body).json() == result.json()
    rpc.alive = True
    current = read_run(setup, {"id": sid}, rid)
    assert current["state"] == "RUNNING"
    other = client.post(
        url,
        json={
            **body,
            "request_id": str(uuid4()),
            "expected_revision": current["revision"],
        },
    )
    assert (
        other.status_code == 409 and other.json()["reason_code"] == "STEER_UNCONFIRMED"
    )
    assert [e["type"] for e in _events(setup, rid)] == [
        "STEER_INTENT",
        "STEER_UNCERTAIN",
    ]
    assert sum(m == "turn/steer" for m, _ in rpc.calls) == 1


def test_rpc_is_not_under_runtime_lock_and_duplicate_requests_share_reservation(
    setup, active
):
    _, _, body, target, rpc, emit = active
    runtime = setup["runtime"]
    command = SteerRun(**body)
    entered, release = threading.Event(), threading.Event()

    def waiting(_):
        entered.set()
        assert release.wait(15)
        return {"turnId": "turn-1"}

    rpc.results["turn/steer"] = waiting
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(runtime.steer, *target, command)
        try:
            assert entered.wait(10)
            assert runtime.steer(*target, command)["state"] == "UNCERTAIN"
            emit(
                "item/completed",
                item={"type": "agentMessage", "id": "msg", "text": "Still running"},
            )
        finally:
            release.set()
        result = first.result(timeout=10)
    assert result["state"] == "ACCEPTED"
    assert runtime.steer(*target, command) == result
    assert sum(m == "turn/steer" for m, _ in rpc.calls) == 1


@pytest.mark.parametrize(
    "code,reason", [(-32601, "STEER_UNSUPPORTED"), (-32602, "STEER_REJECTED")]
)
def test_native_rejection_is_final_and_does_not_create_another_turn(
    setup, active, code, reason
):
    client, url, body, target, rpc, _ = active
    _, sid, rid = target

    def reject(params):
        assert params["expectedTurnId"] == "turn-1"
        raise RpcRemoteError(code)

    rpc.results["turn/steer"] = reject
    receipt = client.post(url, json=body).json()
    assert receipt["state"] == "REJECTED" and receipt["reason_code"] == reason
    assert client.post(url, json=body).json() == receipt
    if code == -32601:
        assert (
            client.get(url.split("/runs/")[0]).json()["capabilities"]["steer"] is False
        )
    assert [e["type"] for e in _events(setup, rid)] == [
        "STEER_INTENT",
        "STEER_REJECTED",
    ]
    assert read_run(setup, {"id": sid}, rid)["state"] == "RUNNING"
    assert [m for m, _ in rpc.calls if m.startswith("turn/")] == [
        "turn/start",
        "turn/steer",
    ]


def test_completion_races_intent_and_never_targets_next_turn(
    setup, active, monkeypatch
):
    client, url, body, target, rpc, emit = active
    _, sid, rid = target
    original = steering._dispatch

    def after_finish(*args):
        emit("turn/completed", turn={"id": "turn-1", "status": "completed"})
        wait_for(
            lambda: read_run(setup, {"id": sid}, rid),
            lambda r: r["state"] == "COMPLETED",
        )
        return original(*args)

    monkeypatch.setattr(steering, "_dispatch", after_finish)
    receipt = client.post(url, json=body).json()
    assert (
        receipt["state"] == "REJECTED"
        and receipt["reason_code"] == "STEER_TARGET_CHANGED"
    )
    assert read_run(setup, {"id": sid}, rid)["state"] == "COMPLETED"
    assert not any(m == "turn/steer" for m, _ in rpc.calls)


def test_crash_after_intent_never_replays_and_records_uncertainty_once(
    setup, active, monkeypatch
):
    client, url, body, target, rpc, _ = active
    runtime = setup["runtime"]

    def crash(*args):
        raise RuntimeError("interrupted commit")

    monkeypatch.setattr(steering, "_record", crash)
    expected = client.post(url, json=body).json()
    assert expected["state"] == "UNCERTAIN"
    assert [e["type"] for e in _events(setup, target[2])] == ["STEER_INTENT"]
    runtime._startup_reconcile()
    runtime._startup_reconcile()
    assert client.post(url, json=body).json() == expected
    assert [e["type"] for e in _events(setup, target[2])] == [
        "STEER_INTENT",
        "STEER_UNCERTAIN",
    ]
    assert sum(m == "turn/steer" for m, _ in rpc.calls) == 1


def test_unsupported_codex_protocol_and_dsh_do_not_steer(setup, monkeypatch):
    legacy = CodexProvider(codex_rpc())
    assert legacy.initialize()["steer"] is False
    monkeypatch.setattr(dsh, "verified_program", lambda _entry: ["fixture"])
    monkeypatch.setattr(dsh, "DshTextProcess", FakeRpc)
    runtime = setup["runtime"]
    runtime.accepting = True
    with runtime.service() as svc:
        row = register_session(svc, setup, provider=dsh.PROVIDER)
    rpc = FakeRpc(
        {
            "initialize": {
                "protocolVersion": 1,
                "agentInfo": {"name": "deepseek-harness-acp"},
            },
            "session/new": {"sessionId": "reviewer"},
        }
    )
    rpc.pid = psutil.Process().pid
    rpc.alive = True
    runtime.provider_factory = lambda session, event: DshTextProvider(
        rpc, on_event=event
    )
    runtime._connect(row["id"])
    rid = queue_run(setup, row)

    def prompt(_params):
        with runtime.journal() as svc:
            assert (
                svc.session(setup["work_id"], row["id"])["capabilities"]["steer"]
                is False
            )
        command = SteerRun(
            request_id=uuid4(), expected_revision=1, input="That same turn only"
        )
        with pytest.raises(WorkError, match="STEER_UNSUPPORTED"):
            runtime.steer(setup["work_id"], row["id"], rid, command)
        return {"stopReason": "end_turn"}

    rpc.results["session/prompt"] = prompt
    runtime._dispatch(row["id"], rid)
    wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == "COMPLETED")
    assert [m for m, _ in rpc.calls if m.startswith(("session/prompt", "turn/"))] == [
        "session/prompt"
    ]
    assert not _events(setup, rid)


def test_preapproved_team_member_accepts_guidance_inside_original_grant(team):
    runtime = team.runtime
    with runtime.service() as service:
        app = service.catalog._save_application(
            "local", probe_entry(psutil.Process().exe()), registered=True
        )
        with service.db.transaction() as conn:
            conn.execute(
                """UPDATE discovery_applications SET metadata_json=json_set(metadata_json,'$.provider','CODEX')
                            WHERE id=?""",
                (app,),
            )
        team.setup["application_id"] = app
    lead, writer = [member(team, name) for name in ("editor", "writer")]
    rpc = codex_rpc()
    rpc.pid = psutil.Process().pid
    rpc.alive = True
    rpc.results.update({"thread/name/set": {}, "turn/steer": {"turnId": "turn-1"}})

    def factory(session, event):
        if session["id"] != writer:
            return team.factory(session, event)
        identity = json.loads(session["identity_json"])
        rpc.results["initialize"].update(
            {
                "userAgent": "codex/0.180.0-alpha.5.1",
                "codexHome": identity["store_path"],
            }
        )
        rpc.results["thread/read"] = {
            "thread": {
                "id": "thread-1",
                "cwd": identity["binding"]["root"],
                "status": {"type": "idle"},
            }
        }
        return CodexProvider(rpc, on_event=event)

    runtime.provider_factory = factory
    authorize(team, [lead, writer], max_rounds=1)
    respond(team, step(team, "PLAN"), {"assignments": [assignment("A2")]})
    worker = step(team, "EXECUTE", session=writer)
    run_id = worker["run_id"]
    with runtime.journal() as service:
        original = service.one("work_runs", run_id)
        grant = service.one("work_sessions", writer)["authorization_json"]
    before = status(team)
    result = team.client.post(
        f"{team.root}/sessions/{writer}/runs/{run_id}/steer",
        json={
            "request_id": str(uuid4()),
            "expected_revision": original["revision"],
            "input": "Use the original heading.",
        },
    )
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "ACCEPTED"
    with runtime.journal() as service:
        assert service.one("work_runs", run_id)["input_json"] == original["input_json"]
        assert service.one("work_sessions", writer)["authorization_json"] == grant
    after = status(team)
    for key in ("id", "round", "runs_used", "max_runs", "revision"):
        assert after[key] == before[key]
    assert [m for m, _ in rpc.calls if m.startswith("turn/")] == [
        "turn/start",
        "turn/steer",
    ]
