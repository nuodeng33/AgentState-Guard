"""Exercise the real API, journal and background leases without a live account."""

import base64
import json
import time
from uuid import uuid4

import pytest

from agentguard.execution import desktop_policy as policy
from agentguard.execution import desktop_runtime as desktop
from agentguard.execution.models import CreateSession
from agentguard.execution.providers import CodexProvider
from agentguard.work.service import WorkError
from tests.test_execution_core import wait_for
from tests.test_execution_providers import codex_rpc
from tests.test_pending_instructions import QueueProvider
from tests.test_stage_plans import PlanCase

pytest_plugins = ("tests.test_execution_core",)


class App:
    def __init__(self):
        self.closed = False
        self.text = ""

    def open(self, source=""):
        self.text = source
        return self.read()

    def read(self):
        assert not self.closed
        return {
            "png": b"\x89PNG\r\n\x1a\n" + self.text.encode(),
            "width": 200,
            "height": 100,
            "text": self.text,
        }

    def set_text(self, value):
        self.text = value
        return self.read()

    def close(self):
        self.closed = True


class Agent(QueueProvider):
    def enable_desktop(self, grant, action):
        self.action = action

    def call(self, action, override=None, **kwargs):
        return self.action(
            {
                "threadId": self.native_id,
                "turnId": self.turn_id,
                "callId": str(uuid4()),
                "tool": "asg_desktop",
                "arguments": {"action": action, **kwargs},
                **(override or {}),
            }
        )

    def finish(self, status="completed"):
        self.on_event(
            {
                "kind": "turn.completed",
                "payload": {"status": status},
                "native_session_id": self.native_id,
                "native_turn_id": self.turn_id,
            }
        )


class Desk(PlanCase):
    def factory(self, session, event):
        agent = Agent(session, event, self.owner)
        self.providers[session["id"]] = agent
        return agent

    def add(self, grant, scope=None):
        with self.runtime.service() as svc:
            row = svc.create_session(
                self.work,
                CreateSession(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(self.work)["revision"],
                    scope_id=scope or self.setup["scope_id"],
                    application_id=self.setup["application_id"],
                    store_id=self.setup["store_id"],
                    control_consent=True,
                    nickname="Same name",
                    desktop=grant,
                    read_only=not (grant or {}).get("output_path"),
                ),
            )
        self.runtime.notify()
        sid = row["session_id"]
        return wait_for(
            lambda: self.client.get(self.root + "/sessions/" + sid).json(),
            lambda x: x["state"] == "READY",
        )

    def send(self, session):
        return self.client.post(
            self.root + "/sessions/" + session["id"] + "/dispatch",
            json={
                "request_id": str(uuid4()),
                "expected_revision": session["revision"],
                "requirement_version": 1,
                "input": "Check the example.",
            },
        )

    def start(self, grant, scope=None):
        session = self.add(grant, scope)
        response = self.send(session)
        assert response.status_code in {200, 201}, response.text
        path = self.root + "/runs/" + response.json()["run_id"]
        wait_for(
            lambda: self.client.get(path).json(), lambda x: x["state"] == "RUNNING"
        )
        return self.providers[session["id"]], path

    def done(self, provider, path):
        provider.finish()
        return wait_for(
            lambda: self.client.get(path).json(),
            lambda x: x["state"] in {"COMPLETED", "FAILED"},
        )


@pytest.fixture
def desk(setup, monkeypatch):
    applications = []

    def factory(app):
        instance = App()
        applications.append(instance)
        return instance

    monkeypatch.setattr(policy, "available", lambda app: True)
    monkeypatch.setattr(desktop, "_application", factory)
    case = Desk(setup)
    case.apps = applications
    yield case
    case.client.close()


EDIT = {"app": "NOTEPAD", "input_path": "A.txt", "output_path": "edited.md"}


def test_lease_pins_session_and_turn_and_attests_capture(desk):
    agent, path = desk.start(EDIT)
    view = path + "/desktop"
    assert desk.client.get(view).json()["state"] == "READY" and not desk.apps
    for wrong in (
        {"threadId": "other"},
        {"turnId": "old"},
        {"tool": "shell"},
        {"namespace": "system"},
        {"callId": ""},
    ):
        with pytest.raises(WorkError):
            agent.call("open", wrong)
    with pytest.raises(WorkError, match="DESKTOP_OPEN_FIRST"):
        agent.call("read")
    assert not desk.apps
    assert agent.call("open", {"callId": "first"})["text"] == "old contents"
    with pytest.raises(WorkError, match="DESKTOP_DUPLICATE_CALL"):
        agent.call("append", {"callId": "first"}, text="wrong")
    for bad in [{"pid": 1}, {"path": "file.md"}, {"text": "intrusion"}]:
        with pytest.raises(WorkError, match="DESKTOP_ACTION_INVALID"):
            agent.call("open", **bad)
    assert agent.call("append", text="测试")["text"] == "old contents测试"
    result = agent.call("save")
    assert result["saved"]["path"] == "edited.md"
    assert (desk.setup["workspace"] / "edited.md").read_text(encoding="utf8") == result[
        "text"
    ]
    assert (desk.setup["workspace"] / "A.txt").read_text() == "old contents"
    assert desk.client.get(view.replace(desk.work, str(uuid4()))).status_code == 404
    assert desk.client.post(view, json={"action": "read"}).status_code == 405
    assert desk.done(agent, path)["state"] == "COMPLETED"
    wait_for(lambda: desk.apps[0].closed, bool)
    frame = desk.client.get(view)
    assert frame.headers["cache-control"] == "no-store"
    assert frame.json()["state"] == "CLOSED"
    assert base64.b64decode(frame.json()["png_base64"]).endswith(
        result["text"].encode()
    )
    records = [
        x["payload"]
        for x in desk.client.get(path + "/events").json()["items"]
        if x["type"] == "DESKTOP"
    ]
    assert [x["last_action"] for x in records] == ["open", "append", "save"]
    assert "old contents" not in json.dumps(records) and "png_base64" not in json.dumps(
        records
    )
    with pytest.raises(WorkError):
        agent.call("open")
    hub = desk.runtime.desktops
    screen = hub.screens[path.rsplit("/", 1)[1]]
    screen.last_use = time.monotonic() - desktop.PREVIEW_SECONDS - 1
    hub.sweep()
    assert desk.client.get(view).json()["state"] == "EXPIRED"
    assert desk.client.get(view).json()["png_base64"] is None


def test_same_name_different_screens_stop_exact_target(desk, monkeypatch):
    # The Windows desktop adapters are simulated here, including two verified
    # local roots. Linux CI's temporary mount can have unknown scope identity.
    def location(binding):
        return {
            "domain": "NATIVE",
            "kind": "LOCAL_DRIVE",
            "chain": [binding["identity"]["root"]],
        }

    monkeypatch.setattr(desk.runtime.domains, "execution_location", location)
    second = desk.setup["workspace"].parent / "second"
    second.mkdir()
    (second / "form.html").write_text("other page")
    with desk.runtime.service() as svc:
        other_scope = svc.protection.register("local", str(second), str(uuid4()))[
            "scope_id"
        ]
    a, pa = desk.start({"app": "NOTEPAD"})
    b, pb = desk.start({"app": "BROWSER", "input_path": "form.html"}, other_scope)
    a.call("open")
    assert b.call("open")["text"] == "other page"
    sa, sb = (desk.client.get(p + "/desktop").json() for p in (pa, pb))
    assert sa["screen_id"] != sb["screen_id"]

    def stop(screen):
        return desk.client.post(
            pa + "/desktop/stop", json={"request_id": str(uuid4()), "screen_id": screen}
        )

    assert stop(sb["screen_id"]).status_code == 409
    assert stop(sa["screen_id"]).json()["state"] == "STOPPED"
    assert stop(sa["screen_id"]).json()["png_base64"] is None
    with pytest.raises(WorkError, match="DESKTOP_STOPPED"):
        a.call("open")
    assert b.call("read")["text"] == "other page"
    assert len(desk.apps) == 2 and not desk.apps[1].closed
    assert desk.done(a, pa)["reason_code"] == "DESKTOP_STOPPED"
    assert desk.done(b, pb)["state"] == "COMPLETED"
    wait_for(lambda: all(app.closed for app in desk.apps), bool)


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("skip", "DESKTOP_NOT_USED"),
        ("no-save", "DESKTOP_OUTPUT_MISSING"),
        ("replace", "DESKTOP_OUTPUT_CHANGED"),
        ("idle", "DESKTOP_IDLE_TIMEOUT"),
        ("budget", "DESKTOP_ACTION_LIMIT"),
        ("tamper", "DESKTOP_EVIDENCE_INVALID"),
    ],
)
def test_claimed_success_is_not_an_application_receipt(desk, mode, reason, monkeypatch):
    agent, path = desk.start(EDIT)
    if mode != "skip":
        agent.call("open")
    if mode == "replace":
        agent.call("save")
        (desk.setup["workspace"] / "edited.md").write_text("changed independently")
    elif mode == "idle":
        hub = desk.runtime.desktops
        hub.screens[path.rsplit("/", 1)[1]].last_use -= desktop.IDLE_SECONDS + 1
        hub.sweep()
    elif mode == "budget":
        monkeypatch.setattr(policy, "MAX_ACTIONS", 1)
        with pytest.raises(WorkError, match="DESKTOP_ACTION_LIMIT"):
            agent.call("read")
    elif mode == "tamper":
        with desk.runtime.journal() as svc, svc.db.transaction() as conn:
            svc.append(
                conn,
                path.rsplit("/", 1)[1],
                "DESKTOP",
                {"app": "NOTEPAD", "screen_id": "other", "state": "OPEN"},
            )
    outcome = desk.done(agent, path)
    assert outcome["state"] == "FAILED"
    assert outcome["reason_code"] == reason


@pytest.mark.parametrize(
    "grant,reason",
    [
        ({"app": "NOTEPAD", "input_path": "missing.txt"}, "DESKTOP_INPUT_UNAVAILABLE"),
        ({"app": "NOTEPAD", "output_path": "A.txt"}, "DESKTOP_OUTPUT_EXISTS"),
    ],
)
def test_bad_input_or_existing_output_never_sends_a_prompt(desk, grant, reason):
    response = desk.send(desk.add(grant))
    assert response.status_code in (409, 422)
    assert response.json()["reason_code"] == reason
    assert desk.owner["sends"] == 0 and not desk.apps


def test_desktop_authorization_does_not_transfer_to_other_session(desk):
    member = desk.add(EDIT)
    with desk.runtime.service() as svc:
        for mode in ("CONTINUE", "FORK"):
            with pytest.raises(WorkError, match="DESKTOP_SESSION_RESERVED"):
                svc.create_session(
                    desk.work,
                    CreateSession(
                        request_id=uuid4(),
                        expected_revision=svc.work.get(desk.work)["revision"],
                        scope_id=desk.setup["scope_id"],
                        application_id=desk.setup["application_id"],
                        store_id=desk.setup["store_id"],
                        control_consent=True,
                        binding_id=member["binding_id"],
                        mode=mode,
                    ),
                )
    assert len(desk.providers) == 1


def test_ordinary_and_planning_turns_have_no_screen(desk):
    a, path = desk.start(None)
    assert not hasattr(a, "action")
    assert desk.client.get(path + "/desktop").status_code == 404
    assert desk.done(a, path)["state"] == "COMPLETED"
    for kind in ("PLAN", "REVIEW"):
        assert (
            desktop.run_grant(
                {"authorization": {"desktop": EDIT}, "team": {"kind": kind}}
            )
            is None
        )
    assert not desk.apps


def test_grant_rejects_unsupported_targets_paths_and_permissions(monkeypatch):
    selected = {
        "provider": "CODEX",
        "source_id": "local",
        "identity": {"binding": {"kind": "NATIVE"}},
    }
    monkeypatch.setattr(policy, "available", lambda _: True)
    for change in [
        {"source_id": "other"},
        {"provider": "DEEPSEEK_HARNESS"},
        {"provider": "CLAUDE"},
        {"identity": {"binding": {"kind": "WSL"}}},
    ]:
        with pytest.raises(WorkError, match="DESKTOP_PERMISSION_INVALID"):
            policy.validate(EDIT, {**selected, **change}, read_only=False, mode="NEW")
    for change in [
        {"input_path": "../a.txt"},
        {"input_path": "C:/b.txt"},
        {"output_path": "a.txt"},
        {"output_path": "sub/file.md"},
        {"output_path": "NUL.txt"},
        {"app": "BROWSER"},
        {"app": "BROWSER", "input_path": "page.html"},
        {"output_path": "file.ps1"},
    ]:
        with pytest.raises(WorkError, match="DESKTOP_PERMISSION_INVALID"):
            policy.validate({**EDIT, **change}, selected, read_only=False, mode="NEW")
    for mode, read_only in [("CONTINUE", False), ("NEW", True)]:
        with pytest.raises(WorkError, match="DESKTOP_PERMISSION_INVALID"):
            policy.validate(EDIT, selected, read_only=read_only, mode=mode)
    monkeypatch.setattr(policy, "available", lambda _: False)
    with pytest.raises(WorkError, match="DESKTOP_APP_UNAVAILABLE"):
        policy.validate(EDIT, selected, read_only=False, mode="NEW")


def test_dynamic_tool_only_serves_its_own_application_and_session():
    rpc = codex_rpc()
    agent = CodexProvider(rpc)
    calls = []
    agent.enable_desktop(EDIT, lambda data: calls.append(data) or {"ok": True})
    agent.initialize()
    agent.create_session("/repo")
    agent.start_turn("thread-1", "check")
    sent = dict(rpc.calls)
    assert sent["initialize"]["capabilities"]["experimentalApi"]
    start = sent["thread/start"]
    assert start["sandbox"] == "read-only"
    assert start["dynamicTools"] == [policy.tool_spec(EDIT)]
    assert sent["turn/start"]["sandboxPolicy"]["type"] == "readOnly"
    assert all(
        not start["config"]["features"][k]
        for k in [
            "apps",
            "plugins",
            "shell_tool",
            "multi_agent",
            "computer_use",
            "browser_use",
        ]
    )
    assert not start["config"]["mcp_servers"]["external"]["enabled"]
    data = {
        "tool": "asg_desktop",
        "threadId": "thread-1",
        "callId": "op",
        "turnId": "turn-1",
        "arguments": {"action": "open"},
    }
    for rid, thread in [(1, "other"), (2, []), (3, "thread-1"), (3, "thread-1")]:
        agent._message(
            {
                "method": "item/tool/call",
                "id": rid,
                "params": {**data, "threadId": thread},
            }
        )
    assert calls == [data]
    assert [r["result"]["success"] for r in rpc.responses] == [
        False,
        False,
        True,
        False,
    ]
    for method in (
        "item/commandExecution/requestApproval",
        "item/fileChange/requestApproval",
    ):
        agent._message({"method": method, "id": 4, "params": {"threadId": "thread-1"}})
        assert rpc.responses[-1]["result"] == {"decision": "decline"}
    assert not agent._pending
    normal = codex_rpc()
    other = CodexProvider(normal)
    other.initialize()
    other.create_session("/repo")
    assert "dynamicTools" not in dict(normal.calls)["thread/start"]


def test_team_can_require_only_the_editors_exact_file():
    from types import SimpleNamespace

    from agentguard.execution.models import TeamFile
    from agentguard.execution.team_files import file_rules

    member, page = str(uuid4()), str(uuid4())
    members = [
        {
            "id": sid,
            "provider": "CODEX",
            "read_only": 0,
            "authorization_json": json.dumps({"desktop": grant}),
        }
        for sid, grant in [
            (member, EDIT),
            (page, {"app": "BROWSER", "input_path": "form.html"}),
        ]
    ]

    def rules(path, sid):
        return file_rules(
            SimpleNamespace(files=[TeamFile(path=path, session_id=sid)]), members
        )

    assert rules("edited.md", member)[0]["path"] == "edited.md"
    for path, sid in [("edited.md", page), ("else.md", member), ("else.md", None)]:
        with pytest.raises(WorkError, match="TEAM_FILE_WRITER_REQUIRED"):
            rules(path, sid)
