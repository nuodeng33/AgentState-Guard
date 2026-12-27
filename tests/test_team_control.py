"""Exercise control races with real team state and a controlled provider."""

import json

import pytest

from tests.test_autonomous_team import (
    assignment,
    authorize,
    control,
    member,
    respond,
    status,
    step,
)
from tests.test_execution_core import wait_for
from tests.test_execution_failures import response_command

pytest_plugins = ("tests.test_autonomous_team",)


@pytest.fixture
def planning(team):
    lead, writer = [member(team, name) for name in ("lead", "writer")]
    authorize(team, [lead, writer])
    return team, step(team, "PLAN")


def read_run(case, plan):
    with case.runtime.service() as service:
        return service.run(case.work, plan["session_id"], plan["run_id"])


def ask(provider, kind):
    payload = (
        {"allowed_decisions": ["ALLOW_ONCE", "DENY"], "summary": "Controlled action"}
        if kind == "approval.requested"
        else {"questions": [{"id": "q1", "question": "Which page?", "secret": False}]}
    )
    provider.on_event(
        {
            "kind": kind,
            "payload": payload,
            "native_session_id": provider.native_id,
            "native_turn_id": provider.turn_id,
            "native_request_id": "controlled-request",
        }
    )


def stop_before_cancel(case, plan, monkeypatch):
    # Deterministically deliver a callback between the persisted stop and native cancel.
    cancel = case.runtime._cancel
    monkeypatch.setattr(case.runtime, "_cancel", lambda *args: None)
    assert control(case, "stop")["state"] == "STOPPED"
    assert read_run(case, plan)["state"] == "CANCELLING"
    return cancel


@pytest.mark.parametrize("kind", ["approval.requested", "input.requested"])
def test_late_action_cannot_replace_team_cancellation(planning, monkeypatch, kind):
    case, plan = planning
    cancel = stop_before_cancel(case, plan, monkeypatch)
    provider = case.providers[plan["session_id"]]
    ask(provider, kind)
    run = read_run(case, plan)
    assert run["state"] == "CANCELLING" and not run["pending_actions"]
    cancel(plan["session_id"], plan["run_id"])
    assert case.owner["cancels"] == 1 and not provider.answers
    assert status(case)["state"] == "STOPPED"


def test_stop_blocks_an_approved_but_unsent_response(planning, monkeypatch):
    case, plan = planning
    sid, run_id = plan["session_id"], plan["run_id"]
    provider = case.providers[sid]
    ask(provider, "approval.requested")
    action, = read_run(case, plan)["pending_actions"]
    command = response_command(action, {"decision": "ALLOW_ONCE"})
    with case.runtime.service() as service:
        service.response(case.work, sid, run_id, command)
    cancel = stop_before_cancel(case, plan, monkeypatch)
    case.runtime.send_response(sid, run_id, command)
    assert not provider.answers and read_run(case, plan)["state"] == "CANCELLING"
    with case.runtime.service() as service:
        assert not service.conn.execute(
            """SELECT 1 FROM work_run_events WHERE run_id=?
               AND type IN ('RESPONSE_DISPATCH_INTENT', 'RESPONSE_SENT')""",
            (run_id,),
        ).fetchone()
    cancel(sid, run_id)
    assert case.owner["cancels"] == 1


def test_collection_preserves_completed_turn_awaiting_resume(planning):
    case, plan = planning
    assert control(case, "pause")["state"] == "PAUSED"
    respond(case, plan, {"assignments": [assignment("A2")]})
    wait_for(lambda: read_run(case, plan), lambda r: r["state"] == "COMPLETED")
    with case.runtime.service() as service, service.db.transaction() as conn:
        conn.execute(
            "UPDATE work_runs SET completed_at='2001-01-01T00:00:00+00:00' WHERE id=?",
            (plan["run_id"],),
        )
        service.collect()
        assert conn.execute(
            "SELECT 1 FROM protection_version_dependencies WHERE owner_kind='run' AND owner_id=?",
            (plan["run_id"],),
        ).fetchone()
    assert read_run(case, plan)["history_status"] != "SUMMARY_ONLY"
    control(case, "resume")
    assert step(case, "EXECUTE")["depends_on"] == [plan["task_id"]]
    assert case.owner["sends"] == 2


def test_old_turn_cannot_supply_an_empty_review_with_a_pass(planning, monkeypatch):
    case, plan = planning
    provider = case.providers[plan["session_id"]]
    old_turn = provider.turn_id
    respond(case, plan, {"assignments": [assignment("A2")]})
    work = step(case, "EXECUTE")
    start_turn = provider.start_turn

    def review_with_late_output(*args, **kwargs):
        # The new run is dispatching, but neither turn.started nor the ACK has
        # identified its native turn yet. This message belongs to an old turn.
        previous = {
            "decision": "PASS",
            "feedback": "Old approval",
            "title": "An earlier draft",
            "result": "WRONG-TURN-OUTPUT",
        }
        provider.on_event(
            {
                "kind": "output.completed",
                "native_session_id": provider.native_id,
                "native_turn_id": old_turn,
                "payload": {"text": json.dumps(previous), "item_id": "old-item"},
            }
        )
        return start_turn(*args, **kwargs)

    monkeypatch.setattr(provider, "start_turn", review_with_late_output)
    respond(case, work, "Current work")
    step(case, "REVIEW")
    assert provider.turn_id != old_turn
    provider.finish()
    current = wait_for(
        lambda: status(case), lambda t: t["state"] in {"HELD", "COMPLETED"}
    )
    assert current["state"] == "HELD" and current["result"] is None
    with case.runtime.service() as service:
        assert not service.work.get(case.work)["artifacts"]
