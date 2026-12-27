"""Public phase, plan and tool receipts. All provider frames are synthetic."""

import json

import psutil
import pytest

from agentguard.execution import dsh
from agentguard.execution.providers import CodexProvider, DshTextProvider, normalize
from agentguard.execution.team_protocol import answer_events, read_output
from agentguard.work.service import WorkError
from tests.test_autonomous_team import assignment, authorize, member, status, step
from tests.test_execution_core import wait_for
from tests.test_execution_failures import queue_run, read_events, read_run, running_run
from tests.test_execution_providers import FakeRpc, codex_rpc
from tests.test_execution_targets import member as new_target

pytest_plugins = ("tests.test_autonomous_team",)


def notify(provider, method, **params):
    body = {
        "threadId": provider.native_id,
        "turnId": getattr(provider, "turn_id", "turn-1"),
        **params,
    }
    for event in normalize("CODEX", {"method": method, "params": body}):
        provider.on_event(event)


def output(provider, item, text, phase=None):
    notify(
        provider,
        "item/completed",
        item={"type": "agentMessage", "id": item, "text": text, "phase": phase},
    )


def text_events(setup, channel, rid):
    setup["runtime"]._flush(channel)
    return [
        e["payload"] for e in read_events(setup, rid)["items"] if e["type"] == "TEXT"
    ]


def test_tools_exclude_messages_reasoning_unknown_types_and_raw_arguments():
    forbidden = "sensitive-value-not-for-display"
    assert not normalize(
        "CODEX",
        {
            "method": "item/agentMessage/delta",
            "params": {"phase": "analysis", "delta": forbidden},
        },
    )
    for kind in (
        "reasoning",
        "userMessage",
        "functionCallOutput",
        "plan",
        "contextCompaction",
        "unknown",
    ):
        for method in ("item/started", "item/completed"):
            assert not normalize(
                "CODEX",
                {
                    "method": method,
                    "params": {"item": {"type": kind, "id": "item", "text": forbidden}},
                },
            )
    for method in (
        "item/reasoning/textDelta",
        "item/reasoning/summaryTextDelta",
        "item/commandExecution/outputDelta",
        "turn/diff/updated",
    ):
        assert not normalize(
            "CODEX", {"method": method, "params": {"delta": forbidden}}
        )
    for mode in ("hide", "block"):
        assert not normalize(
            "CODEX",
            {
                "method": "item/completed",
                "params": {
                    "item": {
                        "type": "agentMessage",
                        "id": "item",
                        "text": forbidden,
                        "moderation": {"display": {"mode": mode}},
                    }
                },
            },
        )
    for kind in (
        "commandExecution",
        "fileChange",
        "mcpToolCall",
        "dynamicToolCall",
        "webSearch",
    ):
        events = normalize(
            "CODEX",
            {
                "method": "item/completed",
                "params": {
                    "item": {
                        "type": kind,
                        "id": "public-id",
                        "command": forbidden,
                        "env": {"KEY": forbidden},
                        "status": "failed",
                        "aggregatedOutput": forbidden,
                        "arguments": forbidden,
                        "result": forbidden,
                    }
                },
            },
        )
        assert events[0]["kind"] == "tool.completed"
        assert events[0]["payload"] == {
            "item_id": "public-id",
            "item_type": kind,
            "status": "failed",
        }


@pytest.mark.parametrize("provider", ["DEEPSEEK_HARNESS", "KIMI_CODE"])
def test_acp_plan_and_chunk_ids_are_observed_without_thoughts_or_tool_io(provider):
    def events(kind, **data):
        return normalize(
            provider,
            {
                "method": "session/update",
                "params": {"sessionId": "s", "update": {"sessionUpdate": kind, **data}},
            },
        )

    body = {"type": "text", "text": "Public update"}
    assert not events("agent_thought_chunk", content=body)
    chunk = events("agent_message_chunk", messageId="m-17", content=body)[0]
    assert chunk["native_session_id"] == "s" and chunk["payload"]["item_id"] == "m-17"
    assert (
        chunk["payload"]["text"] == "Public update" and "phase" not in chunk["payload"]
    )
    assert events("agent_message_chunk", content=body)[0]["payload"]["item_id"] is None
    plan = events(
        "plan",
        entries=[
            {"content": "Review checklist", "status": "completed"},
            {"content": "Confirm changes", "status": "in_progress", "priority": "high"},
            {"content": "Final review", "status": "pending"},
        ],
    )[0]
    assert plan["kind"] == "plan.updated"
    assert plan["payload"] == {
        "steps": [
            {"step": "Review checklist", "status": "completed"},
            {"step": "Confirm changes", "status": "inProgress"},
            {"step": "Final review", "status": "pending"},
        ]
    }
    tool = events(
        "tool_call_update",
        toolCallId="call",
        title="command",
        rawInput="sensitive",
        status="completed",
        rawOutput="private",
    )[0]
    assert tool["payload"] == {
        "item_id": "call",
        "item_type": "tool_call",
        "status": "completed",
    }


def test_plan_is_bounded_sanitized_and_scoped_to_current_run(setup):
    _, rid, channel = running_run(setup)
    provider = channel["provider"]
    plan = [
        {"step": "Verify password=secret12345", "status": "completed"},
        {"step": "文" * 300, "status": "inProgress"},
    ]
    notify(provider, "turn/plan/updated", explanation="do not store", plan=plan * 20)
    notify(provider, "turn/plan/updated", plan=plan, turnId="another-turn")
    notify(provider, "turn/plan/updated", plan=plan, turnId=None)
    notify(provider, "turn/plan/updated", plan=plan, threadId="different")
    notify(provider, "turn/plan/updated", plan=[{"step": "unknown", "status": "other"}])
    notify(provider, "turn/plan/updated", plan="unknown")
    rows = read_events(setup, rid)["items"]
    plans = [
        e["payload"]
        for e in rows
        if e["type"] == "STATUS" and e["payload"].get("kind") == "plan.updated"
    ]
    assert len(plans) == 1 and plans[0]["truncated"] is True
    assert len(plans[0]["steps"]) == 32 and len(plans[0]["steps"][1]["step"]) == 240
    assert not any(
        value in json.dumps(rows)
        for value in ("secret12345", "do not store", "another-turn")
    )
    assert not any(e["type"] in ("TEXT", "TOOL") for e in rows)
    with (
        setup["runtime"].journal() as service,
        pytest.raises(WorkError, match="TEAM_OUTPUT_MISSING"),
    ):
        read_output(service.conn, rid)


def test_late_labels_correct_prior_text_and_completion_adds_only_the_missing_suffix(
    setup,
):
    _, rid, channel = running_run(setup)
    provider = channel["provider"]
    notify(provider, "item/agentMessage/delta", itemId="progress", delta="Checking")
    assert text_events(setup, channel, rid) == [
        {"item_id": "progress", "text": "Checking"}
    ]
    output(provider, "progress", "Checking files", "commentary")
    output(provider, "progress", "Checking files", "commentary")
    notify(
        provider,
        "item/started",
        item={"type": "agentMessage", "id": "draft", "phase": "partial_answer"},
    )
    notify(provider, "item/agentMessage/delta", itemId="draft", delta="Draft")
    output(provider, "draft", "Draft", "partial_answer")
    with setup["runtime"].journal() as service:
        assert answer_events(service.conn, rid) == []
        with pytest.raises(WorkError, match="TEAM_OUTPUT_MISSING"):
            read_output(service.conn, rid)
    for _ in range(2):
        notify(provider, "item/agentMessage/delta", itemId="result", delta="go")
    output(provider, "result", "gogo!", "final_answer")
    output(provider, "result", "gogo!", "final_answer")
    rows = text_events(setup, channel, rid)
    assert "".join(v["text"] for v in rows) == "Checking filesDraftgogo!"
    assert any(
        v.get("phase") == "partial_answer" and v["text"] == "Draft" for v in rows
    )
    assert any(v.get("phase") == "final_answer" for v in rows)
    receipts = read_events(setup, rid)["items"]
    phases = [
        e["payload"]
        for e in receipts
        if e["type"] == "STATUS" and e["payload"]["kind"] == "message.phase"
    ]
    assert [v["phase"] for v in phases] == [
        "commentary",
        "partial_answer",
        "final_answer",
    ]
    assert not any(e["type"] == "TOOL" for e in receipts)
    with setup["runtime"].journal() as svc:
        body, evidence = read_output(svc.conn, rid)
        assert body == "gogo!"
        assert [e["seq"] for e in evidence] == [
            e["seq"]
            for e in receipts
            if e["type"] == "TEXT" and e["payload"]["item_id"] == "result"
        ]


def test_split_credential_is_filtered_before_a_text_batch_is_saved(setup):
    _, rid, channel = running_run(setup)
    provider = channel["provider"]
    for delta in ("Proof Bearer ", "fixture-value-only"):
        notify(provider, "item/agentMessage/delta", itemId="answer", delta=delta)
    saved = text_events(setup, channel, rid)
    assert "fixture-value-only" not in json.dumps(saved)
    assert saved[0]["text"].startswith("Proof ")


def test_legacy_multiple_items_are_unchanged_for_save_and_team_selection(setup):
    _, rid, channel = running_run(setup)
    provider = channel["provider"]
    output(provider, "first", "First")
    output(provider, "second", "Second")
    output(provider, "second", "Second")
    assert "".join(e["text"] for e in text_events(setup, channel, rid)) == "FirstSecond"
    with setup["runtime"].journal() as svc:
        assert read_output(svc.conn, rid)[0] == "Second"
        assert len(answer_events(svc.conn, rid)) == 2
    output(provider, "third", "Final", "final_answer")
    output(provider, "later", "Postscript")
    text_events(setup, channel, rid)
    with setup["runtime"].journal() as svc:
        assert read_output(svc.conn, rid)[0] == "Final"


def test_dsh_uses_real_acp_chunk_boundaries_without_promoting_plans_or_replays(
    setup, monkeypatch
):
    monkeypatch.setattr(dsh, "verified_program", lambda _entry: ["fixture"])
    monkeypatch.setattr(dsh, "DshTextProcess", FakeRpc)
    runtime = setup["runtime"]
    with runtime.service() as svc:
        row = new_target(svc, setup, provider=dsh.PROVIDER)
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
    runtime.provider_factory = lambda session, event: DshTextProvider(
        rpc, on_event=event
    )
    runtime._connect(row["id"])
    rid = queue_run(setup, row)

    def emit(kind, **data):
        rpc.on_message(
            {
                "method": "session/update",
                "params": {
                    "sessionId": "reviewer",
                    "update": {"sessionUpdate": kind, **data},
                },
            }
        )

    def prompt(_params):
        emit("plan", entries=[{"content": "Read details", "status": "in_progress"}])
        emit("agent_thought_chunk", content={"type": "text", "text": "private"})
        emit("user_message_chunk", content={"type": "text", "text": "replayed"})
        for message, text in (("a", "Reviewing"), ("b", "Final "), ("b", "report")):
            emit(
                "agent_message_chunk",
                messageId=message,
                content={"type": "text", "text": text},
            )
        return {"stopReason": "end_turn"}

    rpc.results["session/prompt"] = prompt
    runtime._dispatch(row["id"], rid)
    wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == "COMPLETED")
    rows = read_events(setup, rid)["items"]
    assert [e["payload"] for e in rows if e["type"] == "TEXT"] == [
        {"item_id": "a", "text": "Reviewing"},
        {"item_id": "b", "text": "Final report"},
    ]
    assert any(e["payload"].get("kind") == "plan.updated" for e in rows)
    assert not any(x in json.dumps(rows) for x in ("private", "replayed"))
    with runtime.journal() as svc:
        assert read_output(svc.conn, rid)[0] == "Final report"
        timeline = svc.timeline(row["work_id"], row["id"], None, 100)
        assert {e["text"] for e in timeline["items"] if e["kind"] == "REPORT"} == {
            "Reviewing",
            "Final report",
        }


def codex_capture(setup):
    runtime = setup["runtime"]
    with runtime.service() as svc:
        row = new_target(svc, setup)
    identity = json.loads(row["identity_json"])
    rpc = codex_rpc()
    rpc.pid = psutil.Process().pid
    rpc.results["initialize"]["codexHome"] = identity["store_path"]
    rpc.results["thread/read"] = {
        "thread": {
            "id": "thread-1",
            "cwd": str(setup["workspace"]),
            "status": {"type": "idle"},
        }
    }
    rpc.results["thread/name/set"] = {}
    runtime.provider_factory = lambda session, event: CodexProvider(rpc, on_event=event)
    runtime._connect(row["id"])
    rid = queue_run(setup, row)

    def emit(method, **payload):
        rpc.on_message(
            {
                "method": method,
                "params": {"threadId": "thread-1", "turnId": "turn-1", **payload},
            }
        )

    return runtime, row, rpc, rid, emit


def test_native_codex_ack_filters_old_turns_and_links_late_phase_to_first_text(setup):
    runtime, row, rpc, rid, emit = codex_capture(setup)

    def start(_params):
        emit(
            "item/agentMessage/delta",
            itemId="earlier",
            delta="wrong turn",
            turnId="stale",
        )
        emit("item/agentMessage/delta", itemId="comment", delta="Progress")
        # Older clients may repeat a completion to supply a late phase.
        emit(
            "item/completed",
            item={"type": "agentMessage", "id": "comment", "text": "Progress"},
        )
        emit(
            "item/completed",
            item={
                "type": "agentMessage",
                "id": "comment",
                "text": "Progress",
                "phase": "commentary",
            },
        )
        emit(
            "item/completed",
            item={
                "type": "agentMessage",
                "id": "answer",
                "text": "All done",
                "phase": "final_answer",
            },
        )
        return {"turn": {"id": "turn-1", "status": "inProgress"}}

    rpc.results["turn/start"] = start
    runtime._dispatch(row["id"], rid)
    emit("turn/completed", turn={"id": "turn-1", "status": "completed"})
    wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == "COMPLETED")
    rows = read_events(setup, rid)["items"]
    first = next(e for e in rows if e["type"] == "TEXT")
    assert first["payload"] == {"item_id": "comment", "text": "Progress"}
    assert "wrong turn" not in json.dumps(rows)
    with runtime.journal() as svc:
        timeline = svc.timeline(row["work_id"], row["id"], None, 100)
        progress = [e for e in timeline["items"] if e["kind"] == "PROGRESS"]
        assert len(progress) == 1 and progress[0]["text"] == "Progress"
        assert progress[0]["origin"] == {
            "session_id": row["id"],
            "run_id": rid,
            "event_seq": first["seq"],
        }
        assert read_output(svc.conn, rid)[0] == "All done"


@pytest.mark.parametrize("hidden_at", ["start", "completion", "turn"])
def test_moderated_message_never_reaches_the_journal_or_a_recipient(setup, hidden_at):
    runtime, row, _, rid, emit = codex_capture(setup)
    runtime._dispatch(row["id"], rid)
    hidden = {
        "moderation": {"display": {"mode": "hide" if hidden_at == "start" else "block"}}
    }
    item = {"id": "restricted-id", "type": "agentMessage", "phase": "final_answer"}
    emit("item/started", item={**item, **(hidden if hidden_at == "start" else {})})
    emit("item/agentMessage/delta", itemId=item["id"], delta="NEVER-PUBLISH")
    channel = runtime.channels[row["id"]]
    assert not text_events(setup, channel, rid)
    with runtime.journal() as svc:
        assert not answer_events(svc.conn, rid)
        assert "NEVER-PUBLISH" not in json.dumps(
            svc.timeline(row["work_id"], None, None, 100)
        )
    snapshot = {**item, "text": "NEVER-PUBLISH", **hidden}
    if hidden_at != "turn":
        emit("item/completed", item=snapshot if hidden_at == "completion" else item)
        # A duplicate with no moderation information does not undo a block.
        emit("item/completed", item={**item, "text": "NEVER-PUBLISH"})
    emit(
        "item/completed",
        item={
            "id": "public",
            "type": "agentMessage",
            "text": "Public report",
            "phase": "final_answer",
        },
    )
    emit(
        "turn/completed",
        turn={"id": "turn-1", "status": "completed", "items": [snapshot]},
    )
    wait_for(lambda: read_run(setup, row, rid), lambda r: r["state"] == "COMPLETED")
    events = read_events(setup, rid)
    assert "NEVER-PUBLISH" not in json.dumps(
        events
    ) and "restricted-id" not in json.dumps(events)
    with runtime.journal() as svc:
        assert read_output(svc.conn, rid)[0] == "Public report"
        assert len(answer_events(svc.conn, rid)) == 1
        rows = svc.timeline(row["work_id"], None, None, 100)["items"]
        assert [r["text"] for r in rows if r["kind"] == "REPORT"] == ["Public report"]


def test_legacy_deltas_flush_only_on_their_turn_and_a_block_cannot_cross_turns():
    rpc = codex_rpc()
    events = []
    client = CodexProvider(rpc, on_event=events.append)

    def emit(turn_id, method, **params):
        frame = {"threadId": "session", "turnId": turn_id, **params}
        rpc.on_message({"method": method, "params": frame})

    emit(
        "old",
        "item/started",
        item={
            "id": "same",
            "type": "agentMessage",
            "moderation": {"display": {"mode": "block"}},
        },
    )
    emit("old", "item/agentMessage/delta", itemId="same", delta="Never")
    emit("new", "item/agentMessage/delta", itemId="same", delta="Public")
    emit("new", "item/agentMessage/delta", itemId="same", delta=" answer")
    assert not events
    emit("old", "turn/completed", turn={"id": "old", "status": "completed"})
    assert [event["kind"] for event in events] == ["turn.completed"]
    emit("new", "turn/completed", turn={"id": "new", "status": "completed"})
    assert "".join(e["payload"].get("text", "") for e in events) == "Public answer"
    assert events[-1]["kind"] == "turn.completed"
    assert not client._drafts.items(("session", "new"))


@pytest.mark.parametrize("prefix", [0, 18019])
def test_multichunk_snapshot_does_not_lose_or_repeat_unicode(setup, prefix):
    _, rid, channel = running_run(setup)
    provider = channel["provider"]
    body = "交付🗂️完成" * 5000
    if prefix:
        notify(
            provider, "item/agentMessage/delta", itemId="report", delta=body[:prefix]
        )
    output(provider, "report", body, "final_answer")
    output(provider, "report", body, "final_answer")
    assert "".join(e["text"] for e in text_events(setup, channel, rid)) == body
    with setup["runtime"].journal() as svc:
        assert read_output(svc.conn, rid)[0] == body


def test_conflicting_completion_cannot_be_silently_spliced_into_the_journal(setup):
    session, rid, channel = running_run(setup)
    provider = channel["provider"]
    notify(provider, "item/agentMessage/delta", itemId="result", delta="A")
    output(provider, "result", "B", "final_answer")
    assert text_events(setup, channel, rid) == [{"item_id": "result", "text": "A"}]
    assert read_run(setup, session, rid)["output_truncated"]
    assert any(
        e["type"] == "OUTPUT_TRUNCATED" for e in read_events(setup, rid)["items"]
    )


def test_team_uses_only_public_terminal_answers_for_handoffs_and_delivery(team):
    lead, writer = [member(team, k) for k in ("lead", "writer")]
    authorize(team, [lead, writer], max_rounds=1)

    def finish(kind, body):
        current = step(team, kind)
        provider = team.providers[current["session_id"]]
        notify(
            provider,
            "turn/plan/updated",
            plan=[{"step": "Private plan marker", "status": "completed"}],
        )
        output(provider, "update", "BLOCKED: progress-only marker", "commentary")
        output(provider, "draft", "BLOCKED: unapproved draft marker", "partial_answer")
        output(provider, "answer", body, "final_answer")
        output(provider, "answer", body, "final_answer")
        provider.finish()

    finish("PLAN", json.dumps({"assignments": [assignment("A2")]}))
    finish("EXECUTE", "Checked final report.")
    finish(
        "REVIEW",
        json.dumps(
            {
                "decision": "PASS",
                "result": "Final report",
                "feedback": "Verified",
                "title": "Report",
            }
        ),
    )
    done = wait_for(
        lambda: status(team), lambda t: t["state"] in ("COMPLETED", "HELD"), timeout=15
    )
    assert done["state"] == "COMPLETED" and done["result"]["body"] == "Final report"
    assert done["steps"][1]["handoff"]["summary"] == "Checked final report."
    assert not done["open_issues"]
    assert "Checked final report." in team.owner["prompts"][-1]
    assert "progress-only marker" not in team.owner["prompts"][-1]
