"""Drive real Work HTTP, SQLite, scope capture and scheduling with controlled agent turns."""

import json
from contextlib import contextmanager
from uuid import uuid4

import pytest

from agentguard.execution.models import CreateSession
from tests.test_execution_core import wait_for
from tests.test_stage_plans import PlanCase

pytest_plugins = ("tests.test_execution_core",)


@pytest.fixture
def team(setup):
    case = PlanCase(setup)
    case.endpoint = case.root + "/team"
    yield case
    case.client.close()


def member(case, name, *, scope_id=None, nickname=None):
    with case.runtime.service() as service:
        if not scope_id:
            path = case.setup["workspace"].parent / name
            path.mkdir()
            scope_id = service.protection.register("local", str(path), str(uuid4()))[
                "scope_id"
            ]
        created = service.create_session(
            case.work,
            CreateSession(
                expected_revision=service.work.get(case.work)["revision"],
                request_id=uuid4(),
                scope_id=scope_id,
                store_id=case.setup["store_id"],
                application_id=case.setup["application_id"],
                control_consent=True,
                nickname=nickname if nickname is not None else name,
                defer_start=True,
            ),
        )
        sid = created["session_id"]
        row = service.session(case.work, sid)
        assert (
            row["state"] == "DISCONNECTED"
            and row["dispatch_readiness"]["state"] == "CAN_START"
        )
        assert row["native_session_id"] is None
        return sid


def status(case):
    response = case.client.get(case.endpoint)
    assert response.status_code == 200, response.text
    return response.json()["team"]


def authorize(case, ids, **changes):
    with case.runtime.service() as svc:
        rev = svc.work.get(case.work)["revision"]
    command = {
        "request_id": str(uuid4()),
        "expected_revision": rev,
        "requirement_version": 1,
        "goal": "Edit the book",
        "criteria": "Two pages, checked by an editor",
        "session_ids": ids,
        "consent": True,
        "lead_session_id": ids[0],
        "max_rounds": 2,
    }
    command.update(changes)
    response = case.client.post(case.endpoint, json=command)
    assert response.status_code == 201, response.text
    assert case.client.post(case.endpoint, json=command).json() == response.json()
    return command


def control(case, action):
    snapshot = status(case)
    route = case.endpoint + "/" + snapshot["id"] + "/" + action
    command = {"request_id": str(uuid4()), "expected_revision": snapshot["revision"]}
    response = case.client.post(route, json=command)
    assert response.status_code == 200, response.text
    assert case.client.post(route, json=command).json() == response.json()
    return response.json()["team"]


def step(case, kind, number=1, session=None):
    def read():
        data = status(case)
        if data["state"] == "HELD":
            pytest.fail(data["reason_code"] + " " + str(data["steps"][-1]))
        return next(
            (
                s
                for s in data["steps"]
                if s["kind"] == kind
                and s["round"] == number
                and s["run_state"] == "RUNNING"
                and (session is None or s["session_id"] == session)
            ),
            None,
        )

    return wait_for(read, bool, timeout=20)


def respond(case, task, reply):
    provider = case.providers[task["session_id"]]
    text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
    for chunk in (text[:5], text[5:]):
        provider.on_event(
            {
                "kind": "output.delta",
                "native_session_id": provider.native_id,
                "native_turn_id": provider.turn_id,
                "payload": {"text": chunk, "item_id": task["run_id"]},
            }
        )
    provider.finish()


def assignment(agent, key="edit", after=()):
    return {
        "id": key,
        "agent": agent,
        "title": "Draft " + key,
        "instruction": "Produce a checked text for " + key,
        "after": list(after),
    }


def test_only_selected_members_wake_and_revise_until_a_single_saved_result(team):
    leader, writer, unused = [member(team, k) for k in ("lead", "writer", "unused")]
    assert not team.providers
    command = authorize(team, [leader, writer])
    plan = step(team, "PLAN")
    assert set(team.providers) == {leader}
    respond(team, plan, {"assignments": [assignment("A2")]})
    work = step(team, "EXECUTE")
    assert work["session_id"] == writer and work["depends_on"] == [plan["task_id"]]
    respond(team, work, "One page. Marker UNIQUE-FIRST.")
    review = step(team, "REVIEW")
    assert "UNIQUE-FIRST" in team.owner["prompts"][-1]
    respond(
        team, review, {"decision": "REVISE", "feedback": "Add the missing second page."}
    )
    replan = step(team, "PLAN", 2)
    assert replan["depends_on"] == [review["task_id"]]
    assert "missing second page" in team.owner["prompts"][-1]
    respond(team, replan, {"assignments": [assignment("A2", "correction")]})
    second = step(team, "EXECUTE", 2)
    assert "UNIQUE-FIRST" in team.owner["prompts"][-1]
    assert "missing second page" in team.owner["prompts"][-1]
    respond(team, second, "Two pages now. Verified line count.")
    final = step(team, "REVIEW", 2)
    respond(
        team,
        final,
        {
            "decision": "PASS",
            "feedback": "Two pages confirmed.",
            "title": "Finished book",
            "result": "Page one. Page two.",
        },
    )
    complete = wait_for(
        lambda: status(team), lambda t: t["state"] == "COMPLETED", timeout=15
    )
    assert complete["result"]["body"] == "Page one. Page two."
    assert team.client.post(team.endpoint, json=command).status_code == 201
    assert unused not in team.providers and team.owner["sends"] == 6
    assert len(complete["steps"]) == len({s["run_id"] for s in complete["steps"]}) == 6
    with team.runtime.service() as svc:
        data = svc.work.get(team.work)
        assert len(data["artifacts"]) == 1
        assert data["artifacts"][0]["source_run_id"] == final["run_id"]
        assert all(t["stage"]["state"] == "COMPLETED" for t in data["tasks"])
        assert svc.session(team.work, unused)["native_session_id"] is None
        assert not svc.runs(team.work, unused)["items"]
        assert (
            svc.conn.execute("SELECT COUNT(*) FROM work_acceptances").fetchone()[0] == 0
        )

    wait_for(lambda: len(team.runtime.channels), lambda n: n == 0, timeout=10)


def test_lead_cannot_expand_team_or_launch_foreign_member(team):
    lead, worker, excluded = [member(team, k) for k in ("lead", "worker", "extra")]
    with team.runtime.service() as svc:
        revision = svc.work.get(team.work)["revision"]
    body = {
        "request_id": str(uuid4()),
        "goal": "goal",
        "criteria": "test",
        "session_ids": [lead, worker],
        "lead_session_id": excluded,
        "expected_revision": revision,
        "requirement_version": 1,
        "consent": True,
    }
    assert (
        team.client.post(team.endpoint, json=body).json()["reason_code"]
        == "TEAM_RECIPIENT_NOT_SELECTED"
    )
    assert (
        team.client.post(
            team.endpoint, json={**body, "lead_session_id": lead, "consent": False}
        ).status_code
        == 422
    )
    assert status(team) is None and not team.providers
    authorize(team, [lead, worker])
    respond(
        team,
        step(team, "PLAN"),
        {"assignments": [assignment("A2"), assignment("A3", "injection")]},
    )
    data = wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
    assert (
        data["reason_code"] == "TEAM_RECIPIENT_NOT_SELECTED" and not data["can_resume"]
    )
    assert set(team.providers) == {lead} and team.owner["sends"] == 1
    assert len(data["steps"]) == 1 and data["result"] is None
    assert control(team, "stop")["state"] == "STOPPED"


def test_parallel_workers_join_once_then_pause_resume_and_extend_explicitly(team):
    lead, a, b = [member(team, k) for k in ("lead", "first", "second")]
    authorize(team, [lead, a, b], max_rounds=1)
    respond(
        team,
        step(team, "PLAN"),
        {
            "assignments": [
                assignment("A2", "one"),
                assignment("A3", "two"),
                assignment("A2", "merge", ["one", "two"]),
            ]
        },
    )
    first = step(team, "EXECUTE", session=a)
    second = step(team, "EXECUTE", session=b)
    assert team.owner["sends"] == 3
    respond(team, first, "First finding.")
    wait_for(lambda: status(team), lambda t: t["steps"][1]["state"] == "COMPLETED")
    assert not status(team)["steps"][3]["run_id"]
    paused = control(team, "pause")
    assert paused["state"] == "PAUSED" and paused["can_resume"]
    respond(team, second, "Second finding.")
    wait_for(lambda: team.run(second["task_id"]), lambda r: r["state"] == "COMPLETED")
    assert status(team)["state"] == "PAUSED" and team.owner["sends"] == 3
    control(team, "resume")
    joined = step(team, "EXECUTE", session=a)
    assert set(joined["depends_on"]) == {first["task_id"], second["task_id"]}
    prompt = team.owner["prompts"][-1]
    assert "First finding." in prompt and "Second finding." in prompt
    respond(team, joined, "A merged draft")
    review = step(team, "REVIEW")
    assert len(review["depends_on"]) == 3
    respond(team, review, {"decision": "REVISE", "feedback": "Fix one date"})
    held = wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
    assert held["reason_code"] == "TEAM_ROUND_LIMIT" and held["can_resume"]
    assert not held["result"] and team.owner["sends"] == 5
    extended = control(team, "resume")
    assert extended["round"] == extended["max_rounds"] == 2
    repeat = step(team, "PLAN", 2)
    stop = control(team, "stop")
    assert stop["state"] == "STOPPED" and not stop["result"]
    wait_for(lambda: team.run(repeat["task_id"]), lambda r: r["state"] == "CANCELLED")
    assert team.owner["cancels"] == 1


@contextmanager
def restart(team):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agentguard.api.execution import execution_router
    from agentguard.execution.runtime import ExecutionRuntime

    old = team.runtime
    old.close()
    fresh = ExecutionRuntime(
        old.db_path,
        old.domains,
        old.catalog_context,
        old.protection,
        provider_factory=team.factory,
    )
    team.runtime = fresh
    app = FastAPI()
    app.include_router(execution_router(fresh))
    team.client.close()
    team.client = TestClient(app)
    try:
        fresh.start()
        wait_for(lambda: fresh.accepting, bool)
        yield fresh
    finally:
        fresh.close()


def test_restart_from_paused_checkpoint_preserves_completed_worker_and_reuses_lead(
    team,
    monkeypatch,
):
    lead, author = [member(team, k) for k in ("lead", "author")]
    authorize(team, [lead, author])
    respond(team, step(team, "PLAN"), {"assignments": [assignment("A2")]})
    worker = step(team, "EXECUTE")
    control(team, "pause")
    respond(team, worker, "Persisted across a restart.")
    wait_for(lambda: team.run(worker["task_id"]), lambda r: r["state"] == "COMPLETED")
    # On a real cold start the execution lease precedes the first agent inventory.
    monkeypatch.setattr(team.runtime.protection, "background_discovery", True)
    team.runtime.protection.initial_discovery_complete.clear()
    with restart(team) as fresh:
        assert status(team)["state"] == "PAUSED"
        assert not fresh.channels
        control(team, "resume")
        waiting = wait_for(lambda: status(team), lambda t: t["phase"] == "REVIEWING")
        assert waiting["reason_code"] == "TEAM_WAITING_DISCOVERY"
        previous = fresh.last_plan_check
        wait_for(lambda: fresh.last_plan_check, lambda ts: ts > previous)
        assert not fresh.channels and status(team)["steps"][-1]["state"] == "WAITING"
        fresh.protection.initial_discovery_complete.set()
        review = step(team, "REVIEW")
        assert "Persisted across a restart." in team.owner["prompts"][-1]
        respond(
            team,
            review,
            {
                "decision": "PASS",
                "feedback": "Checked",
                "title": "Book",
                "result": "Two pages",
            },
        )
        done = wait_for(lambda: status(team), lambda t: t["state"] == "COMPLETED")
        assert team.owner["sends"] == 3
        assert done["steps"][1]["run_id"] == worker["run_id"]


def test_confirmed_failure_replans_once_after_siblings_finish_without_replaying_completed_work(
    team,
):
    lead, a, b, c = [member(team, k) for k in ("lead", "first", "second", "helper")]
    authorize(team, [lead, a, b, c])
    respond(
        team,
        step(team, "PLAN"),
        {
            "assignments": [
                assignment("A2", "one"),
                assignment("A3", "two"),
                assignment("A4", "merge", ["one", "two"]),
                assignment("A4", "more", ["merge"]),
            ]
        },
    )
    first = step(team, "EXECUTE", session=a)
    second = step(team, "EXECUTE", session=b)
    team.providers[a].finish("failed")
    settled = wait_for(
        lambda: status(team), lambda d: d["steps"][1]["state"] in ("HELD", "FAILED")
    )
    assert settled["state"] == "ACTIVE", settled["reason_code"]
    assert [s["state"] for s in settled["steps"]] == [
        "COMPLETED",
        "FAILED",
        "RUNNING",
        "SKIPPED",
        "SKIPPED",
    ]
    assert c not in team.providers
    respond(team, second, "Retain this verified result.")
    replan = step(team, "PLAN", 2)
    assert replan["depends_on"] == [second["task_id"]]
    assert (
        "Draft one" in team.owner["prompts"][-1]
        and "Retain this verified result." in team.owner["prompts"][-1]
    )
    respond(team, replan, {"assignments": [assignment("A4", "finish")]})
    retry = step(team, "EXECUTE", 2)
    assert "Draft one" in team.owner["prompts"][-1]
    assert "Retain this verified result." in team.owner["prompts"][-1]
    respond(team, retry, "Remaining work done.")
    review = step(team, "REVIEW", 2)
    assert "Retain this verified result." in team.owner["prompts"][-1]
    respond(
        team,
        review,
        {
            "decision": "PASS",
            "feedback": "Checked",
            "title": "Book",
            "result": "All work",
        },
    )
    done = wait_for(lambda: status(team), lambda t: t["state"] == "COMPLETED")
    assert done["steps"][1]["run_id"] == first["run_id"] and team.owner["sends"] == 6
    with team.runtime.service() as svc:
        a_task = svc.work.task(team.work, first["task_id"])
        assert (
            a_task["stage"]["team_id"] == done["id"]
            and a_task["stage"]["plan_state"] == "FAILED"
        )
        assert a_task["stage"]["state"] != "COMPLETED"
        assert len(svc.runs(team.work, b)["items"]) == 1
        overview = svc.execution_summary(team.work)
        assert not overview["counts"] and not overview["items"]
        assert any(
            r["id"] == first["run_id"] and r["state"] == "FAILED"
            for r in overview["recent"]
        )


def test_failed_worker_with_partial_write_never_triggers_automatic_resend(team):
    lead, writer = [member(team, k) for k in ("lead", "author")]
    authorize(team, [lead, writer])
    respond(team, step(team, "PLAN"), {"assignments": [assignment("A2")]})
    work = step(team, "EXECUTE")
    provider = team.providers[writer]
    (provider.directory / "partial.txt").write_text("In progress")
    provider.finish("failed")
    held = wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
    assert held["reason_code"] == "TEAM_FAILED_WORKSPACE_UNCERTAIN"
    assert not held["can_resume"]
    assert held["steps"][-1]["run_id"] == work["run_id"] and team.owner["sends"] == 2
    assert not control(team, "stop")["result"]


@pytest.mark.parametrize("phase", ["STARTING", "QUEUED", "SENDING"])
def test_restart_only_requeues_provably_unsent_team_steps(team, monkeypatch, phase):
    lead, author = [member(team, k) for k in ("lead", "author")]
    target = "_connect" if phase == "STARTING" else "_dispatch"
    monkeypatch.setattr(team.runtime, target, lambda *args: None)
    authorize(team, [lead, author])
    if phase == "STARTING":

        def connecting():
            with team.runtime.service() as svc:
                return svc.session(team.work, lead)["state"]

        wait_for(connecting, lambda s: s == "CONNECTING")
        control(team, "pause")
    else:
        row = wait_for(
            lambda: status(team)["steps"][0], lambda d: d["run_state"] == "QUEUED"
        )
        if phase == "SENDING":
            with team.runtime.service() as svc, svc.db.transaction() as conn:
                conn.execute(
                    "UPDATE work_runs SET state='DISPATCHING',dispatch_state='SENDING' WHERE id=?",
                    (row["run_id"],),
                )
    assert team.owner["sends"] == 0
    with restart(team) as runtime:
        if phase == "SENDING":
            held = wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
            assert held["steps"][0]["run_state"] == "UNCERTAIN"
            assert (
                not held["can_resume"]
                and not runtime.channels
                and team.owner["sends"] == 0
            )
            assert control(team, "stop")["state"] == "STOPPED"
            return
        if phase == "STARTING":
            assert status(team)["state"] == "PAUSED" and not runtime.channels
            control(team, "resume")
        plan = step(team, "PLAN")
        assert team.owner["sends"] == 1 and set(team.providers) == {lead}
        if phase == "QUEUED":
            assert plan["run_id"] != row["run_id"]
            with runtime.service() as svc:
                original = svc.one("work_runs", row["run_id"])
                assert (
                    original["state"] == "INTERRUPTED"
                    and original["dispatch_state"] == "NOT_SENT"
                )
        control(team, "stop")


def test_changed_sharing_prevents_paused_team_resume_and_later_results(team):
    from agentguard.execution.models import WorkSharing

    lead, author = [member(team, k) for k in ("lead", "author")]
    authorize(team, [lead, author])
    plan = step(team, "PLAN")
    control(team, "pause")
    with team.runtime.service() as svc:
        svc.set_sharing(
            team.work,
            WorkSharing(
                request_id=uuid4(),
                expected_revision=svc.work.get(team.work)["revision"],
                enabled=True,
            ),
        )
    held = status(team)
    assert (
        held["state"] == "HELD"
        and not held["can_resume"]
        and held["reason_code"] == "WORK_CONTEXT_GRANT_CHANGED"
    )
    response = team.client.post(
        team.endpoint + "/" + held["id"] + "/resume",
        json={"request_id": str(uuid4()), "expected_revision": held["revision"]},
    )
    assert response.json()["reason_code"] == "WORK_CONTEXT_GRANT_CHANGED"
    respond(team, plan, {"assignments": [assignment("A2")]})
    wait_for(lambda: team.run(plan["task_id"]), lambda r: r["state"] == "COMPLETED")
    assert control(team, "stop")["state"] == "STOPPED"
    assert set(team.providers) == {lead}


def test_format_repair_is_bounded_and_never_invokes_an_unselected_member(team):
    lead, author = [member(team, k) for k in ("lead", "author")]
    authorize(team, [lead, author])
    first = step(team, "PLAN")
    respond(team, first, {"assignments": [assignment("A2", "cycle", ["cycle"])]})
    repair = step(team, "PLAN")
    assert repair["depends_on"] == [first["task_id"]]
    respond(team, repair, {"assignments": [assignment("A1", "lead_only")]})
    held = wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
    assert held["reason_code"] == "TEAM_INVALID_PLAN" and not held["can_resume"]
    assert team.owner["sends"] == 2 and set(team.providers) == {lead}


def test_stream_burst_batches_only_the_confirmed_turn(team, monkeypatch):
    from threading import get_ident

    lead, writer = [member(team, k) for k in ("lead", "author")]
    authorize(team, [lead, writer])
    respond(team, step(team, "PLAN"), {"assignments": [assignment("A2")]})
    job = step(team, "EXECUTE")
    provider = team.providers[writer]
    runtime = team.runtime
    original = runtime.journal
    calls = []
    caller = get_ident()

    def counted():
        if get_ident() == caller:
            calls.append(None)
        return original()

    def delta(turn, text):
        provider.on_event(
            {
                "kind": "output.delta",
                "native_session_id": provider.native_id,
                "native_turn_id": turn,
                "payload": {"text": text, "item_id": "burst"},
            }
        )

    # Hold the same lock as the event consumer to make a single burst deterministic.
    with runtime.lock, monkeypatch.context() as patch:
        patch.setattr(runtime, "journal", counted)
        for _ in range(1500):
            delta(provider.turn_id, "校")
        delta("old-turn", "PREVIOUS")
        delta(provider.turn_id, "END")
        runtime._flush(runtime.channels[writer])
        assert len(calls) <= 3
    provider.finish()
    review = step(team, "REVIEW")
    assert review["depends_on"] == [job["task_id"]]
    assert "校" * 1500 + "END" in team.owner["prompts"][-1]
    assert "PREVIOUS" not in team.owner["prompts"][-1]
    with team.runtime.service() as svc:
        events = svc.events(team.work, job["run_id"])["items"]
        assert len([e for e in events if e["type"] == "TEXT"]) == 1
    control(team, "stop")


def test_two_codex_members_in_one_scope_wake_serially_and_remain_distinct(team):
    lead = member(team, "reviewer")
    first, second = [
        member(team, k, scope_id=team.setup["scope_id"], nickname="")
        for k in ("copy", "check")
    ]
    authorize(team, [lead, first, second])
    plan = step(team, "PLAN")
    names = [m["name"] for m in status(team)["members"]]
    assert len(set(names)) == 3
    assert first[:8] in names[1] and second[:8] in names[2]
    brief = team.owner["prompts"][-1]
    assert brief.count('"workspace": "W2"') == 2
    assert str(team.setup["workspace"]) not in brief
    respond(
        team,
        plan,
        {"assignments": [assignment("A2", "draft"), assignment("A3", "verify")]},
    )
    work = step(team, "EXECUTE")
    assert len(team.providers) == 2
    other = first if work["session_id"] == second else second
    with team.runtime.service() as svc:
        current = status(team)
        delayed = next(t for t in current["steps"] if t["session_id"] == other)
        svc.advance_stage(team.work, current["id"], delayed["task_id"])
        assert svc.session(team.work, other)["reason_code"] == "SESSION_ON_DEMAND"
    respond(team, work, "First worker completed.")
    remaining = step(team, "EXECUTE", session=other)
    assert (
        remaining["activated_at"]
        >= next(t for t in status(team)["steps"] if t["run_id"] == work["run_id"])[
            "completed_at"
        ]
    )
    assert team.owner["sends"] == 3
    control(team, "stop")
