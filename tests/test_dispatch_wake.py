"""A single dispatch resumes only the previously authorized participant."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.execution import execution_router
from agentguard.recovery.protection_domains import DomainError
from tests.test_execution_core import Discovery, create_session, wait_for

pytest_plugins = ("tests.test_execution_core",)


def test_dispatch_after_disconnect_runs_once_and_replays_receipt(setup):
    runtime = setup["runtime"]
    runtime.start()
    wait_for(lambda: runtime.accepting, bool)
    session = create_session(setup)
    sid = session["id"]
    runtime.close_session(sid)
    with runtime.service() as service:
        service.session_state(sid, "DISCONNECTED", "SESSION_CONNECTION_LOST")
    app = FastAPI()
    app.include_router(execution_router(runtime))
    route = f"/api/v1/works/{setup['work_id']}/sessions/{sid}"
    with TestClient(app) as client:
        before = client.get(route).json()
        assert before["dispatch_readiness"] == {"state": "CAN_START", "source_kind": "NATIVE"}
        command = {"request_id": str(uuid4()), "input": "Update the file", "requirement_version": 1,
                   "expected_revision": before["revision"]}
        stale = client.post(route + "/dispatch", json={**command, "requirement_version": 2})
        assert stale.json()["reason_code"] == "WORK_REQUIREMENT_CHANGED"
        assert setup["owner"]["creates"] == 1
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: client.post(route + "/dispatch", json=command), range(2)))
        assert [r.status_code for r in replies] == [201, 201], [r.text for r in replies]
        result = replies[0].json()
        assert replies[1].json() == client.post(route + "/dispatch", json=command).json() == result
        wait_for(lambda: client.get(route + "/runs/" + result["run_id"]).json(), lambda r: r["state"] == "COMPLETED")
        assert setup["owner"]["creates"] == 2 and setup["owner"]["sends"] == 1
        assert client.post(route + "/dispatch", json={**command, "input": "changed"}).json()["reason_code"] == "WORK_REQUEST_REUSED"


@pytest.mark.parametrize("action", ["connect", "dispatch"])
@pytest.mark.parametrize("observation", ["ready", "timeout", "disabled", "shutdown"])
def test_early_manual_launch_waits_only_for_first_observation(setup, monkeypatch, action, observation):
    runtime = setup["runtime"]
    runtime.start()
    wait_for(lambda: runtime.accepting, bool)
    sid = create_session(setup)["id"]
    runtime.close_session(sid)
    with runtime.service() as service:
        service.session_state(sid, "DISCONNECTED", "CORE_RESTARTED")
    protection = runtime.protection
    protection.background_discovery = True
    first = protection.initial_discovery_complete
    first.clear()
    waits = []
    sources = Discovery.sources

    def inventory(self):
        data = sources(self)
        if not first.is_set():
            data["items"][0]["state"] = "NOT_PROBED"
        elif observation == "disabled":
            data["items"][0]["enabled"] = False
        return data

    def observe(timeout):
        waits.append(timeout)
        if observation == "timeout":
            return False
        if observation == "shutdown":
            runtime.stop_event.set()
        first.set()
        return True

    monkeypatch.setattr(Discovery, "sources", inventory)
    monkeypatch.setattr(first, "wait", observe)
    app = FastAPI()
    app.include_router(execution_router(runtime))
    path = f"/api/v1/works/{setup['work_id']}/sessions/{sid}"
    with TestClient(app) as client:
        revision = client.get(path).json()["revision"]
        assert not waits
        command = {"request_id": str(uuid4()), "expected_revision": revision}
        if action == "dispatch":
            command.update(input="Update the file", requirement_version=1)
        else:
            command.update(control_consent=True)
        result = client.post(path + "/" + action, json=command)
        assert waits == [4]
        if observation != "ready":
            reason = "EXECUTION_RUNTIME_UNAVAILABLE" if observation == "shutdown" else "DISCOVERY_SOURCE_NOT_CURRENT"
            assert result.json()["reason_code"] == reason
            assert setup["owner"]["creates"] == 1 and setup["owner"]["sends"] == 0
            return
        assert result.is_success, result.text
        assert client.post(path + "/" + action, json=command).json() == result.json()
        assert waits == [4]
        wait_for(lambda: client.get(path).json(), lambda row: row["state"] == "READY")
        if action == "dispatch":
            run = path + "/runs/" + result.json()["run_id"]
            wait_for(lambda: client.get(run).json(), lambda row: row["state"] == "COMPLETED")
        assert setup["owner"]["creates"] == 2
        assert setup["owner"]["sends"] == int(action == "dispatch")


def test_changed_wsl_registration_never_wakes_replacement(setup, monkeypatch):
    domains = setup["runtime"].domains
    source = {"kind": "WSL", "source_id": "fixture", "guid": "expected", "disk_identity": {"ino": 42}, "connected": False}
    monkeypatch.setattr(domains, "_source", lambda _: source)
    wakes = []
    monkeypatch.setattr(domains, "connect", lambda sid, start: wakes.append((sid, start)))
    binding = {"source_id": "fixture", "identity": {"guid": "expected", "disk_identity": {"ino": 11}}}
    with pytest.raises(DomainError, match="DOMAIN_IDENTITY_CHANGED"):
        domains.wake_bound_wsl(binding)
    assert wakes == []
    binding["identity"]["disk_identity"] = {"ino": 42}
    domains.wake_bound_wsl(binding)
    assert wakes == [("fixture", True)]
