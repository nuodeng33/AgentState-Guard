"""Use real Work API requests, stage planning and journal transactions."""

import json
from uuid import uuid4

import pytest

from agentguard.execution.models import WorkSharing
from agentguard.work.delivery import DeliveryService, SaveRunArtifact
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
from tests.test_stage_plans import PlanCase

pytest_plugins = ("tests.test_execution_core",)


@pytest.fixture
def team(setup):
    case = PlanCase(setup)
    case.endpoint = case.root + "/team"
    yield case
    case.client.close()


def timeline(case, **filters):
    r = case.client.get(case.root + "/timeline", params=filters)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    data = r.json()
    assert data["work_id"] == case.work
    return data


def by_kind(case, kind):
    return [r for r in timeline(case)["items"] if r["kind"] == kind]


def evidence(case, link):
    with case.runtime.journal() as svc:
        run = svc.run(case.work, link["session_id"], link["run_id"])
        assert run["session_id"] == link["session_id"]
        return svc.events(
            case.work, link["run_id"], after=link["event_seq"] - 1, limit=1
        )["items"][0]


def test_lead_partial_responses_are_navigable_drafts_not_dispatches_or_reviews(team):
    lead, writer = [member(team, k) for k in ("lead", "writer")]
    authorize(team, [lead, writer])
    for role in ("PLAN", "REVIEW"):
        run = step(team, role)
        with team.runtime.service() as svc, svc.db.transaction() as conn:
            seq = svc.append(
                conn, run["run_id"], "TEXT", {"item_id": "old", "text": "Draft."}
            )
            svc.append(
                conn,
                run["run_id"],
                "STATUS",
                {"kind": "message.phase", "item_id": "old", "phase": "partial_answer"},
            )
        draft = by_kind(team, "PROGRESS")[0]
        assert draft["draft_role"] == role and draft["origin"]["event_seq"] == seq
        assert evidence(team, draft["origin"])["payload"]["text"] == "Draft."
        assert not by_kind(team, "REVIEW")
        if role == "PLAN":
            assert not by_kind(team, "ASSIGNMENT")
            respond(team, run, {"assignments": [assignment("A2", "write")]})
            respond(team, step(team, "EXECUTE", session=writer), "Complete.")


def test_team_links_only_the_actual_recipient_and_its_receipt(team):
    assert timeline(team)["items"] == []
    lead, writer, editor, spare = [
        member(team, k, nickname="Same") for k in ("lead", "writer", "editor", "spare")
    ]
    authorize(team, [lead, writer, editor])
    plan = step(team, "PLAN")
    respond(
        team,
        plan,
        {
            "assignments": [
                assignment("A2", "draft"),
                assignment("A3", "check", ["draft"]),
            ]
        },
    )
    first = step(team, "EXECUTE", session=writer)
    assert timeline(team)["active"]
    jobs = {r["to"]: r for r in by_kind(team, "ASSIGNMENT")}
    assert jobs[editor]["state"] == "QUEUED" and jobs[editor]["destination"] is None
    assert jobs[writer]["state"] == "ACCEPTED" and jobs[writer]["from"] == lead
    assert not by_kind(team, "HANDOFF")
    respond(team, first, "Two pages. First handoff.")
    second = step(team, "EXECUTE", session=editor)
    [handoff] = by_kind(team, "HANDOFF")
    assert (handoff["from"], handoff["to"]) == (writer, editor)
    assert handoff["text"] == "Two pages. First handoff."
    assert handoff["origin"]["run_id"] == first["run_id"]
    assert handoff["destination"]["run_id"] == second["run_id"]
    assert (
        next(r for r in by_kind(team, "ASSIGNMENT") if r["to"] == editor)["id"]
        == jobs[editor]["id"]
    )
    respond(team, second, "Checked both pages.")
    review = step(team, "REVIEW")
    respond(
        team,
        review,
        {
            "decision": "PASS",
            "feedback": "Verified.",
            "title": "Review copy",
            "result": "Page one. Page two.",
        },
    )
    wait_for(lambda: status(team), lambda r: r["state"] == "COMPLETED", timeout=18)
    complete = timeline(team)
    rows = complete["items"]
    expected = [r for r in rows if r["kind"] in {"ASSIGNMENT", "HANDOFF"}]
    transfers = timeline(team, transfers_only=True, limit=2)
    older = timeline(team, transfers_only=True, before=transfers["next_cursor"])
    assert transfers["items"] + older["items"] == expected
    assert (
        team.client.get(
            team.root + "/timeline", params={"before": transfers["next_cursor"]}
        ).status_code
        == 422
    )
    assert timeline(team, session_id=editor, transfers_only=True)["items"] == [
        r for r in expected if editor in (r["from"], r["to"])
    ]
    assert (
        not complete["active"]
        and not complete["has_more"]
        and complete["next_cursor"] is None
    )
    assert [row["kind"] for row in rows[:2]] == ["DELIVERY", "REVIEW"]
    assert rows[0]["artifact_id"] and rows[0]["version"] == 1
    assert rows[1]["text"] == "Verified."
    assert len([r for r in rows if r["kind"] == "REPORT"]) == 2
    assert {(r["from"], r["to"]) for r in rows if r["kind"] == "HANDOFF"} == {
        (writer, editor),
        (writer, lead),
        (editor, lead),
    }
    for row in rows:
        if row["kind"] in ("ASSIGNMENT", "HANDOFF"):
            assert row["state"] == "ACCEPTED"
            assert row["from"] == row["origin"]["session_id"]
            assert row["to"] == row["destination"]["session_id"]
            assert evidence(team, row["origin"])["type"] == "TEXT"
            assert evidence(team, row["destination"])["type"] == "DISPATCH_ACCEPTED"
    for m in complete["members"]:
        sid = m["session_id"]
        assert m["name"] == "Same"
        assert timeline(team, session_id=sid)["items"] == [
            r for r in rows if sid in (r["from"], r["to"])
        ]
    assert not timeline(team, session_id=spare)["items"] and spare not in team.providers
    assert not any(
        tag in json.dumps(rows)
        for tag in ("assignments", "decision", "scope_root", "system_prompt")
    )
    with team.runtime.service() as svc:
        rev = svc.session(team.work, writer)["revision"]
    result = team.client.post(
        team.root + "/sessions/" + writer + "/archive",
        json={"request_id": str(uuid4()), "expected_revision": rev},
    )
    assert result.status_code == 200, result.text
    assert timeline(team)["items"] == rows
    assert [m["session_id"] for m in timeline(team)["members"] if m["archived"]] == [
        writer
    ]


def test_pagination_is_scoped_and_survives_new_messages(team):
    lead, writer = [member(team, k) for k in ("lead", "writer")]
    authorize(team, [lead, writer])
    plan = step(team, "PLAN")
    respond(team, plan, {"assignments": [assignment("A2")]})
    first = step(team, "EXECUTE")
    prior = timeline(team)["items"]
    page = timeline(team, limit=1)
    seen = list(page["items"])
    cursor = page["next_cursor"]
    assert page["has_more"] and cursor
    for params, expected in (
        ({"session_id": writer, "before": cursor}, 422),
        ({"before": "invalid"}, 422),
        ({"session_id": str(uuid4())}, 404),
        ({"limit": 0}, 422),
        ({"limit": 101}, 422),
    ):
        assert (
            team.client.get(team.root + "/timeline", params=params).status_code
            == expected
        )
    respond(team, first, "Both pages.")
    step(team, "REVIEW")
    while page["has_more"]:
        page = timeline(team, before=page["next_cursor"], limit=1)
        seen.extend(page["items"])
        assert len(seen) <= len(prior)
    assert seen == prior
    assert len(timeline(team)["items"]) > len(prior)
    assert len({row["id"] for row in seen}) == len(prior)


@pytest.mark.parametrize("sharing", [False, True])
def test_manual_dependency_requires_shared_excerpt_and_hides_answers(
    team, sharing, monkeypatch
):
    if sharing:
        from agentguard.work import retrieval

        monkeypatch.setattr(
            retrieval, "_similarities", lambda texts, query, **_: [1.0] * len(texts)
        )
        with team.runtime.service() as svc:
            svc.set_sharing(
                team.work,
                WorkSharing(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(team.work)["revision"],
                    enabled=True,
                ),
            )
    first = team.task("Write")
    second = team.task("Proof", [first])
    a, b = team.session(), team.session(new_scope=True)
    team.approve([(first, a, "Write two pages."), (second, b, "Check two pages.")])
    before = wait_for(lambda: team.run(first), lambda r: r.get("state") == "RUNNING")
    provider = team.providers[a]

    def emit(kind, payload, **kw):
        provider.on_event(
            {
                "kind": kind,
                "native_session_id": provider.native_id,
                "native_turn_id": provider.turn_id,
                "payload": payload,
                **kw,
            }
        )

    emit(
        "input.requested",
        {
            "title": "Pick a format",
            "questions": [{"id": "q", "question": "Format?", "secret": False}],
        },
        native_request_id="q1",
    )
    pending = wait_for(
        lambda: team.run(first), lambda r: r.get("state") == "WAITING_INPUT"
    )["pending_actions"][0]
    [question] = by_kind(team, "QUESTION")
    assert question["state"] == "WAITING" and question["text"] == "Format?"
    response = team.client.post(
        team.root + "/runs/" + before["id"] + "/responses",
        json={
            "request_id": str(uuid4()),
            "event_seq": pending["event_seq"],
            "action_ref": pending["action_ref"],
            "response": {"answers": {"q": {"answers": ["SECRET-ANSWER"]}}},
        },
    )
    assert response.status_code == 200, response.text
    wait_for(
        lambda: by_kind(team, "RESPONSE"),
        lambda rows: rows and rows[0]["state"] == "SENT",
    )
    assert "SECRET-" not in json.dumps(timeline(team))
    for item, phase, body in [
        ("status", "commentary", "Preparing"),
        ("body", "final_answer", "Page one. " + "x" * 670),
    ]:
        emit("output.delta", {"item_id": item, "phase": phase, "text": body})
    provider.finish()
    wait_for(lambda: team.run(second), lambda r: r.get("state") == "RUNNING")
    assert by_kind(team, "PROGRESS")[0]["text"] == "Preparing"
    [report] = by_kind(team, "REPORT")
    assert len(report["text"]) == 640 and report["truncated"]
    handoffs = by_kind(team, "HANDOFF")
    if sharing:
        [record] = handoffs
        assert record["text"] == report["text"] and record["origin"] == report["origin"]
        assert record["from"] == a and record["to"] == b
    else:
        assert not handoffs
    with team.runtime.service() as svc:
        for body in (None, "Changed by hand"):
            DeliveryService(svc).save_output(
                team.work,
                a,
                before["id"],
                SaveRunArtifact(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(team.work)["revision"],
                    title="Saved",
                    body=body,
                ),
            )
        auto = svc.conn.execute(
            "SELECT body FROM work_artifact_versions WHERE source='AGENT_RUN' AND source_run_id=?",
            (before["id"],),
        ).fetchone()
        assert auto[0] == "Page one. " + "x" * 670
    [automatic] = by_kind(team, "DELIVERY")
    assert automatic["from"] == a


def test_paused_unstarted_assignment_and_failed_run_have_different_receipts(team):
    lead, writer, editor = [member(team, k) for k in ("lead", "writer", "editor")]
    authorize(team, [lead, writer, editor])
    respond(
        team,
        step(team, "PLAN"),
        {
            "assignments": [
                assignment("A2", "draft"),
                assignment("A3", "check", ["draft"]),
            ]
        },
    )
    step(team, "EXECUTE", session=writer)
    control(team, "pause")
    waiting = next(r for r in by_kind(team, "ASSIGNMENT") if r["to"] == editor)
    assert waiting["state"] == "HELD" and waiting["destination"] is None
    assert not by_kind(team, "HANDOFF")
    team.providers[writer].finish("failed")
    wait_for(
        lambda: by_kind(team, "INTERRUPTION"),
        lambda rows: any(r["state"] == "FAILED" for r in rows),
    )
    assert not by_kind(team, "HANDOFF")
    assert editor not in team.providers


def test_secret_request_is_only_a_locator_and_cannot_be_answered_from_the_feed(team):
    sid = team.session()
    task = team.task("Input")
    team.approve([(task, sid, "Ask once.")])
    task_run = wait_for(lambda: team.run(task), lambda r: r.get("state") == "RUNNING")
    provider = team.providers[sid]
    provider.on_event(
        {
            "kind": "input.requested",
            "native_session_id": provider.native_id,
            "native_turn_id": provider.turn_id,
            "native_request_id": "secret",
            "payload": {
                "title": "SECRET-TITLE",
                "questions": [
                    {"id": "q", "secret": True, "question": "SECRET-QUESTION"}
                ],
            },
        }
    )
    pending = wait_for(
        lambda: team.run(task), lambda r: r.get("state") == "WAITING_INPUT"
    )["pending_actions"][0]
    [question] = by_kind(team, "QUESTION")
    assert question["state"] == "WAITING" and not question["text"]
    assert question["origin"]["event_seq"] == pending["event_seq"]
    response = team.client.post(
        team.root + "/runs/" + task_run["id"] + "/responses",
        json={
            "request_id": str(uuid4()),
            "event_seq": pending["event_seq"],
            "action_ref": pending["action_ref"],
            "response": {"answers": {"q": {"answers": ["SECRET-ANSWER"]}}},
        },
    )
    assert response.status_code == 422
    assert not by_kind(team, "RESPONSE")
    assert "SECRET-" not in json.dumps(timeline(team))


def test_incomplete_output_requires_explicit_selection_and_cannot_auto_handoff(team):
    from agentguard.work.service import WorkError

    first = team.task("Draft")
    second = team.task("Review", [first])
    a, b = team.session(), team.session(new_scope=True)
    team.approve([(first, a, "Draft."), (second, b, "Review.")])
    before = wait_for(lambda: team.run(first), lambda r: r.get("state") == "RUNNING")
    with team.runtime.service() as svc, svc.db.transaction() as conn:
        seq = svc.append(
            conn, before["id"], "TEXT", {"item_id": "draft", "text": "Unconfirmed."}
        )
        svc.append(
            conn,
            before["id"],
            "OUTPUT_TRUNCATED",
            {"reason_code": "EXECUTION_OUTPUT_MISMATCH"},
        )
        conn.execute(
            "UPDATE work_runs SET output_truncated=1 WHERE id=?", (before["id"],)
        )
    team.providers[a].finish()
    wait_for(lambda: team.run(second), lambda r: r.get("state") == "RUNNING")
    assert not by_kind(team, "HANDOFF")
    with team.runtime.service() as svc:
        with pytest.raises(WorkError, match="STAGE_PLAN_OUTPUT_INCOMPLETE"):
            svc.stage_handoff(
                svc.conn, team.work, team.plan()["id"], second, share=True
            )
        for selection in ([], [seq]):
            cmd = SaveRunArtifact(
                request_id=uuid4(),
                expected_revision=svc.work.get(team.work)["revision"],
                title="Excerpt",
                event_seqs=selection,
            )
            if selection:
                assert (
                    DeliveryService(svc).save_output(team.work, a, before["id"], cmd)[
                        "version"
                    ]
                    == 1
                )
            else:
                with pytest.raises(WorkError, match="RUN_OUTPUT_INCOMPLETE"):
                    DeliveryService(svc).save_output(team.work, a, before["id"], cmd)


def test_preview_keeps_numeric_messages_separate_and_skips_private_frames(team):
    task = team.task("Check")
    sid = team.session()
    team.approve([(task, sid, "Check.")])
    run = wait_for(lambda: team.run(task), lambda r: r.get("state") == "RUNNING")
    with team.runtime.service() as svc, svc.db.transaction() as conn:
        for marker in (
            {"private": True},
            {"secret": True},
            {"replay": True},
            {"item_type": "reasoning"},
            {"phase": "unknown"},
        ):
            svc.append(
                conn,
                run["id"],
                "TEXT",
                {"item_id": 7, "text": "hidden frame", **marker},
            )
        for index, text in [
            (1, "First. <thi"),
            (1, "nk>hidden</think>"),
            (2, "Second. Bearer "),
            (2, "fake-value-test"),
        ]:
            svc.append(conn, run["id"], "TEXT", {"item_id": index, "text": text})
    reports = by_kind(team, "REPORT")
    assert (
        len(reports) == 2
        and reports[1]["text"] == "First."
        and reports[0]["text"].startswith("Second.")
    )
    assert "hidden" not in json.dumps(reports)
    assert "fake-value" not in json.dumps(reports)
