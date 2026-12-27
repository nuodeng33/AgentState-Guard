"""The ASG DSH stream is bound to a native turn, never to a second prompt."""

import json
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.execution import execution_router
from agentguard.execution import dsh
from agentguard.execution.protocol import ProtocolError
from agentguard.execution.providers import DshTextProvider, ProviderError
from agentguard.execution.team_protocol import answer_events, read_output
from tests.test_execution_core import wait_for
from tests.test_execution_failures import queue_run, read_events, read_run
from tests.test_execution_providers import FakeRpc
from tests.test_execution_targets import member

pytest_plugins = ("tests.test_execution_core",)


@pytest.fixture
def reviewer(setup, monkeypatch):
    monkeypatch.setattr(dsh, "verified_program", lambda _entry: ["verified"])
    monkeypatch.setattr(dsh, "DshTextProcess", FakeRpc)
    runtime, work = setup["runtime"], setup["work_id"]
    runtime.accepting = True
    with runtime.service() as svc:
        row = member(svc, setup, provider=dsh.PROVIDER)
    rpc = FakeRpc(
        {
            "initialize": {
                "protocolVersion": 1,
                "agentInfo": {"name": "deepseek-harness-acp"},
                "_meta": {"asgSteering": 1},
            },
            "session/new": {"sessionId": "reviewer"},
        }
    )
    rpc.alive = True
    rpc.pid = psutil.Process().pid
    runtime.provider_factory = lambda session, event: DshTextProvider(
        rpc, on_event=event
    )
    runtime._connect(row["id"])
    rid = queue_run(setup, row)
    app = FastAPI()
    app.include_router(execution_router(runtime))
    with TestClient(app) as client:
        url = f"/api/v1/works/{work}/sessions/{row['id']}"
        caps = client.get(url).json()["capabilities"]
        assert caps["steer"] and caps["steer_protocol"] == "DSH_NEXT_STEP"
        assert caps["scope_enforcement"] == "NO_TOOLS" and not caps["write"]
        yield row, rid, client, url + f"/runs/{rid}/steer", rpc


def reply(params):
    return {
        "outcome": "injected",
        "requestId": params["requestId"],
        "sessionId": params["sessionId"],
        "turnId": params["expectedTurnId"],
        "promptKey": params["promptKey"],
    }


def test_claim_and_draft_are_bound_to_exact_prompt_and_turn(setup, reviewer):
    row, rid, client, url, rpc = reviewer
    runtime = setup["runtime"]
    rpc.results["_asg/steer"] = reply
    command = {"request_id": str(uuid4()), "input": "Please change 10:00 to 11:25."}

    def prompt(data):
        key = data["_meta"]["asgPrompt"]
        target = {"sessionId": "reviewer", "turnId": "dsh:3", "promptKey": key}

        def emit(method, **changes):
            rpc.on_message({"method": method, "params": {**target, **changes}})

        for bad in (
            {"promptKey": "other"},
            {"turnId": "dsh:0"},
            {"sessionId": "other"},
            {"sessionId": None},
        ):
            emit("_asg/turn", **bad)
        assert read_run(setup, row, rid)["state"] == "DISPATCHING"
        emit("_asg/turn")
        emit("_asg/turn", turnId="dsh:4")
        current = read_run(setup, row, rid)
        assert current["native_turn_id"] == "dsh:3" and current["state"] == "RUNNING"
        command["expected_revision"] = current["revision"]
        response = client.post(url, json=command)
        assert response.status_code == 200 and response.json()["state"] == "ACCEPTED"
        assert client.post(url, json=command).json() == response.json()
        assert (
            client.post(url, json={**command, "request_id": str(uuid4())}).status_code
            == 409
        )
        assert rpc.calls[-1] == (
            "_asg/steer",
            {
                "sessionId": "reviewer",
                "expectedTurnId": "dsh:3",
                "text": command["input"],
                "promptKey": key,
                "requestId": command["request_id"],
            },
        )
        for bad in (
            {"turnId": "dsh:5"},
            {"promptKey": "old"},
            {"sessionId": None},
            {"threadId": "sth"},
        ):
            emit("_asg/claimed", requestId=command["request_id"], **bad)
        emit("_asg/claimed", requestId="unrelated")
        emit("_asg/claimed", requestId=command["request_id"])
        emit("_asg/claimed", requestId=command["request_id"])

        def output(item, text, kind="agent_message_chunk", **kwargs):
            emit(
                "session/update",
                update={
                    "sessionUpdate": kind,
                    "content": {"type": "text", "text": text},
                    "messageId": item,
                },
                **kwargs,
            )

        output("foo", "secret internal", "agent_thought_chunk")
        output("early", "wrong message", promptKey="stale")
        output("other", "wrong message", turnId="dsh:4")
        output("assistantA", "opening 10:00", asgDraft=True)
        output("assistantB", "opening 11:25")
        return {
            "stopReason": "end_turn",
            "_meta": {"asgPrompt": key, "asgTurn": "dsh:3", "unclaimed": 0},
        }

    rpc.results["session/prompt"] = prompt
    runtime._dispatch(row["id"], rid)
    wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == "COMPLETED")
    assert client.post(url, json=command).json()["state"] == "ACCEPTED"
    events = read_events(setup, rid)["items"]
    kinds = [e["type"] for e in events]
    for kind in (
        "DISPATCH_INTENT",
        "DISPATCH_ACCEPTED",
        "STEER_INTENT",
        "STEER_ACCEPTED",
        "PROVIDER_RESULT",
    ):
        assert kinds.count(kind) == 1
    assert sum(e["payload"].get("kind") == "guidance.claimed" for e in events) == 1
    assert not any(
        x in json.dumps(events) for x in ("wrong message", "secret internal")
    )
    assert [m for m, _ in rpc.calls if m in ("session/prompt", "_asg/steer")] == [
        "session/prompt",
        "_asg/steer",
    ]
    assert not rpc.notifications
    with runtime.journal() as svc:
        assert read_output(svc.conn, rid)[0] == "opening 11:25"
        assert len(answer_events(svc.conn, rid, terminal=True)) == 1
    feed = client.get(f"/api/v1/works/{setup['work_id']}/timeline").json()["items"]
    assert [
        (x["kind"], x["text"]) for x in feed if x["kind"] in ("PROGRESS", "REPORT")
    ] == [("REPORT", "opening 11:25"), ("PROGRESS", "opening 10:00")]
    provider = runtime.channels[row["id"]]["provider"]
    with pytest.raises(ProviderError, match="STEER_TARGET_CHANGED"):
        provider.steer_turn("reviewer", "dsh:3", "late", request_id=str(uuid4()))


@pytest.mark.parametrize(
    "result,expected",
    [
        ({"outcome": "rejected"}, "REJECTED"),
        ({"outcome": "injected", "turnId": "dsh:4"}, "UNCERTAIN"),
        ({}, "UNCERTAIN"),
    ],
)
def test_late_or_unmatched_ack_never_restarts_or_cancels(
    setup, reviewer, result, expected
):
    row, rid, client, url, rpc = reviewer
    rpc.results["_asg/steer"] = result

    def prompt(data):
        key = data["_meta"]["asgPrompt"]
        rpc.on_message(
            {
                "method": "_asg/turn",
                "params": {
                    "sessionId": "reviewer",
                    "turnId": "dsh:1",
                    "promptKey": key,
                },
            }
        )
        revision = read_run(setup, row, rid)["revision"]
        command = {
            "request_id": str(uuid4()),
            "input": "Only in this turn",
            "expected_revision": revision,
        }
        assert client.post(url, json=command).json()["state"] == expected
        assert client.post(url, json=command).json()["state"] == expected
        return {
            "stopReason": "end_turn",
            "_meta": {"asgPrompt": key, "asgTurn": "dsh:1", "unclaimed": 0},
        }

    rpc.results["session/prompt"] = prompt
    setup["runtime"]._dispatch(row["id"], rid)
    final = "COMPLETED" if expected == "REJECTED" else "UNCERTAIN"
    result = wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == final)
    if final == "UNCERTAIN":
        assert result["reason_code"] == "STEER_UNCONFIRMED"
    assert sum(method == "_asg/steer" for method, _ in rpc.calls) == 1
    assert sum(method == "session/prompt" for method, _ in rpc.calls) == 1
    assert not rpc.notifications


def test_old_answer_published_before_guidance_is_reclassified(setup, reviewer):
    row, rid, client, url, rpc = reviewer
    rpc.results["_asg/steer"] = reply
    request = str(uuid4())

    def prompt(data):
        key = data["_meta"]["asgPrompt"]
        fields = {"sessionId": "reviewer", "turnId": "dsh:1", "promptKey": key}

        def emit(method, **values):
            rpc.on_message({"method": method, "params": {**fields, **values}})

        def text(mid, value):
            emit(
                "session/update",
                update={
                    "messageId": mid,
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": value},
                },
            )

        emit("_asg/turn")
        text("first", "old draft")
        command = {
            "request_id": request,
            "input": "Revise",
            "expected_revision": read_run(setup, row, rid)["revision"],
        }
        assert client.post(url, json=command).json()["state"] == "ACCEPTED"
        emit("_asg/claimed", requestId=request)
        text("last", "updated answer")
        return {
            "stopReason": "end_turn",
            "_meta": {"asgTurn": "dsh:1", "asgPrompt": key, "unclaimed": 0},
        }

    rpc.results["session/prompt"] = prompt
    setup["runtime"]._dispatch(row["id"], rid)
    wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == "COMPLETED")
    with setup["runtime"].journal() as svc:
        assert len(answer_events(svc.conn, rid)) == 1
        assert read_output(svc.conn, rid)[0] == "updated answer"
    rows = client.get(f"/api/v1/works/{setup['work_id']}/timeline").json()["items"]
    assert [
        (r["kind"], r["text"]) for r in rows if r["kind"] in ("REPORT", "PROGRESS")
    ] == [
        ("REPORT", "updated answer"),
        ("PROGRESS", "old draft"),
    ]


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setattr(dsh, "DshTextProcess", FakeRpc)
    rpc = FakeRpc(
        {
            "initialize": {
                "protocolVersion": 1,
                "agentInfo": {"name": "deepseek-harness-acp"},
                "_meta": {"asgSteering": 1},
            },
            "session/new": {"sessionId": "reviewer"},
            "_asg/steer": reply,
        }
    )
    rpc.alive = True
    events = []
    provider = DshTextProvider(rpc, events.append)
    provider.initialize()
    provider.create_session(str(Path.cwd()), read_only=True)
    return rpc, provider, events


def _turn(rpc, data, number=1):
    key = data["_meta"]["asgPrompt"]
    turn = f"dsh:{number}"
    target = {"sessionId": "reviewer", "turnId": turn, "promptKey": key}

    def emit(method, **changes):
        rpc.on_message({"method": method, "params": {**target, **changes}})

    emit("_asg/turn")
    return emit, {
        "stopReason": "end_turn",
        "_meta": {"asgTurn": turn, "asgPrompt": key, "unclaimed": 0},
    }


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "wrong-turn",
        "no-answer",
        "rejected-claim",
        "pending",
        "bad-count",
        "missing-count",
    ],
)
def test_no_completion_for_unconsumed_or_contradictory_guidance(bridge, fault):
    rpc, provider, events = bridge
    request = str(uuid4())

    def prompt(data):
        emit, result = _turn(rpc, data)
        if fault == "rejected-claim":
            rpc.results["_asg/steer"] = {"outcome": "rejected"}
            with pytest.raises(ProviderError):
                provider.steer_turn("reviewer", "dsh:1", "new", request_id=request)
        else:
            provider.steer_turn("reviewer", "dsh:1", "new", request_id=request)
        if fault != "missing":
            emit(
                "_asg/claimed",
                requestId=request,
                turnId="dsh:2" if fault == "wrong-turn" else "dsh:1",
            )
        emit(
            "session/update",
            asgDraft=fault == "no-answer",
            update={
                "messageId": "answer",
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": "ignored" if fault == "no-answer" else "new",
                },
            },
        )
        if fault == "pending":
            result["_meta"]["unclaimed"] = 1
        if fault == "bad-count":
            result["_meta"]["unclaimed"] = False
        if fault == "missing-count":
            result["_meta"].pop("unclaimed")
        return result

    rpc.results["session/prompt"] = prompt
    with pytest.raises(ProtocolError, match="STEER_UNCONFIRMED"):
        provider.start_turn("reviewer", "start")
    assert not any(e["kind"] == "turn.completed" for e in events)
    assert not rpc.notifications


def test_late_rejection_racing_completion_preserves_original_result(bridge):
    rpc, provider, _ = bridge
    request_started = threading.Event()
    response_sent = threading.Event()
    turn_started = threading.Event()

    def prompt(data):
        _, result = _turn(rpc, data)
        turn_started.set()
        assert request_started.wait(5)
        return result

    def late_rejection(_):
        request_started.set()
        assert response_sent.wait(5)
        return {"outcome": "rejected"}

    rpc.results.update({"session/prompt": prompt, "_asg/steer": late_rejection})
    rpc.flush_events = lambda timeout: response_sent.set()
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(provider.start_turn, "reviewer", "start")
        assert turn_started.wait(5)
        with pytest.raises(ProviderError, match="STEER_TARGET_CHANGED"):
            provider.steer_turn("reviewer", "dsh:1", "late", request_id=str(uuid4()))
        assert result.result(timeout=5)["status"] == "completed"


@pytest.mark.parametrize("early", [True, False])
def test_cancel_is_fenced_and_cannot_escape_to_next_turn(bridge, early):
    rpc, provider, events = bridge

    def first(data):
        if early:
            provider.cancel("reviewer")
            assert not rpc.notifications
        _, result = _turn(rpc, data)
        provider.cancel("reviewer", "dsh:1")
        assert rpc.notifications == [
            (
                "session/cancel",
                {
                    "sessionId": "reviewer",
                    "promptKey": data["_meta"]["asgPrompt"],
                    "expectedTurnId": "dsh:1",
                },
            )
        ]
        with pytest.raises(ProviderError, match="STEER_TARGET_CHANGED"):
            provider.steer_turn("reviewer", "dsh:1", "late", request_id=str(uuid4()))
        result["stopReason"] = "cancelled"
        return result

    def second(data):
        _, result = _turn(rpc, data, 2)
        with pytest.raises(ProviderError, match="EXECUTION_PROVIDER_TURN_MISMATCH"):
            provider.cancel("reviewer", "dsh:1")
        return result

    rpc.results["session/prompt"] = first
    assert provider.start_turn("reviewer", "first")["status"] == "interrupted"
    rpc.results["session/prompt"] = second
    assert provider.start_turn("reviewer", "second")["status"] == "completed"
    assert len(rpc.notifications) == 1
    assert [e["native_turn_id"] for e in events if e["kind"] == "turn.completed"] == [
        "dsh:1",
        "dsh:2",
    ]


@pytest.mark.skipif(
    not shutil.which("node"), reason="Node is needed to exercise the bundled transport"
)
def test_dsh_transport_filters_stale_cancel_and_removes_unclaimed_messages():
    # Use the shipped transform with no DSH app, user profile or provider.
    # Only an in-memory ACP stream and an event emitter are provided.
    source = Path(dsh.__file__).with_name("dsh_steer.mjs").read_text(encoding="utf8")
    attach = source[
        source.index("function attach(ctx)") : source.index("// The verified overlay")
    ]
    setup = """
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
const ctx=new EventEmitter(), sent=[], forwarded=[];
const Readable= {toWeb:()=>null}, Writable=Readable;
const ndJsonStream=()=>({
  writable:{getWriter:()=>({write:async x=>{sent.push(x)}})},
  readable:{pipeThrough:s=>s}
});
let io;
const acp={apply:(_,options)=>{io=options.stream}};
const createUserMessage=({source})=>({id:'note',source});
"""
    run = """
attach(ctx);
const inbox={nextStep:[],remove(id){this.nextStep=this.nextStep.filter(m=>m.id!==id)}};
const agent={status:'idle',session:{id:'reviewer'},inbox,inject:m=>inbox.nextStep.push(m)};
ctx.emit('agent/created',{agent});
const input=io.readable.writable.getWriter(),output=io.writable.getWriter();
const pump=io.readable.readable.pipeTo(new WritableStream({write:msg=>forwarded.push(msg)}));
const sessionId=agent.session.id;
const prompt=async (id,key)=>{
  agent.status='idle';
  await input.write({method:'session/prompt',id,params:{sessionId,_meta:{asgPrompt:key}}});
  agent.status='running';
  ctx.emit('agent/inbox/claimed',{agent,turn:id,message:{id:'p'+id,source:{kind:'user'}}});
};
const first={sessionId,expectedTurnId:'dsh:1',promptKey:'first'};
const cancel=async params=>input.write({method:'session/cancel',params});
await prompt(1,'first');
ctx.emit('session/event',agent.session,{type:'assistant/message',data:{turn:1,message:{id:'old'}}});
await input.write({id:4,method:'_asg/steer',params:{...first,text:'new',requestId:'guide'}});
assert.equal(inbox.nextStep.length,1);
await output.write({method:'session/update',params:{sessionId,update:{messageId:'old',sessionUpdate:'agent_message_chunk'}}});
assert.equal(sent.at(-1).params.asgDraft,true);
ctx.emit('session/event',agent.session,{type:'turn/end',data:{turn:1}});
assert.equal(inbox.nextStep.length,0);
await cancel(first);
await output.write({id:1,result:{stopReason:'end_turn'}});
assert.equal(sent.at(-1).result._meta.unclaimed,1);
await prompt(2,'second');
const second={sessionId,expectedTurnId:'dsh:2',promptKey:'second'};
const count=sent.length;
await output.write({method:'session/update',params:{sessionId,update:{messageId:'old',sessionUpdate:'agent_message_chunk'}}});
assert.equal(sent.length,count);
ctx.emit('session/event',agent.session,{type:'assistant/message',data:{turn:2,message:{id:'fresh'}}});
await output.write({method:'session/update',params:{sessionId,update:{messageId:'fresh',sessionUpdate:'agent_thought_chunk'}}});
assert.equal(sent.length,count);
await output.write({method:'session/update',params:{sessionId,update:{messageId:'fresh',sessionUpdate:'agent_message_chunk'}}});
assert.equal(sent.at(-1).params.turnId,'dsh:2');
assert.equal(sent.at(-1).params.promptKey,'second');
assert.equal(sent.at(-1).params.asgDraft,undefined);
await cancel(first);
await cancel({...second,sessionId:'other'});
await cancel({...second,expectedTurnId:'dsh:1'});
await cancel({...second,promptKey:'first'});
await cancel({sessionId});
await cancel(second);
await cancel(second);
await input.close();
await pump;
assert.deepEqual(forwarded.filter(m=>m.method==='session/cancel'),
  [{jsonrpc:'2.0',method:'session/cancel',params:{sessionId}}]);
"""
    result = subprocess.run(
        [shutil.which("node"), "--input-type=module", "-"],
        input=(setup + attach + run).encode(),
        capture_output=True,
        timeout=12,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf8", "replace")
