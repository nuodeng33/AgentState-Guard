"""Home and tray share a single cross-work projection of actionable state."""

from uuid import uuid4

import pytest

from agentguard.api.work import work_router
from agentguard.work.delivery import (
    AcceptSubmission,
    CreateSubmission,
    DeliveryService,
    ReviewSubmission,
)
from agentguard.work.models import CreateWork, SaveArtifact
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
from tests.test_team_control import ask

pytest_plugins = ("tests.test_autonomous_team",)


@pytest.fixture
def inbox(team):
    team.client.app.include_router(work_router(team.setup["db_path"]))

    def read(**query):
        response = team.client.get("/api/v1/works/inbox", params=query)
        assert response.status_code == 200, response.text
        assert "input_json" not in response.text and "private-body" not in response.text
        return response.json()

    return read


def submit(service, wid, result):
    return DeliveryService(service).submit(
        wid,
        CreateSubmission(
            request_id=uuid4(),
            expected_revision=service.work.get(wid)["revision"],
            requirement_version=1,
            responsibility="Manager",
            artifact_refs=[{key: result[key] for key in ("artifact_id", "version")}],
        ),
    )["submission_id"]


def test_team_work_is_counted_once_then_yields_to_exact_delivery(inbox, team):
    assert inbox() == {
        "items": [],
        "counts": {"ATTENTION": 0, "RUNNING": 0, "REVIEW": 0},
        "has_more": False,
        "background_count": 0,
    }
    lead, worker = [member(team, n) for n in ("lead", "worker")]
    authorize(team, [lead, worker])
    initial = inbox()
    assert initial["background_count"] == 1 and initial["counts"]["RUNNING"] == 1
    respond(team, step(team, "PLAN"), {"assignments": [assignment("A2")]})
    job = step(team, "EXECUTE")
    current = inbox()
    assert (
        current["items"][0]["agent"] == "worker"
        and current["items"][0]["run_id"] == job["run_id"]
    )
    assert current["items"][0]["target"] == "RUN" and len(current["items"]) == 1
    respond(team, job, "private-body")
    respond(
        team,
        step(team, "REVIEW"),
        {
            "decision": "PASS",
            "title": "Report",
            "feedback": "Ready",
            "result": "private-body",
        },
    )
    done = wait_for(lambda: status(team), lambda t: t["state"] == "COMPLETED")
    review = inbox()
    assert review["counts"] == {"ATTENTION": 0, "RUNNING": 0, "REVIEW": 1}
    assert (
        review["background_count"] == 0 and review["items"][0]["target"] == "ARTIFACT"
    )
    assert review["items"][0]["artifact_id"] == done["result"]["artifact_id"]
    with team.runtime.service() as service:
        delivery = DeliveryService(service)
        sid = submit(service, team.work, done["result"])
        assert len(inbox()["items"]) == 1
        assert (
            inbox()["items"][0]["target"] == "DELIVERY"
            and inbox()["items"][0]["submission_id"] == sid
        )
        for decision in ("CHANGES_REQUESTED", "APPROVED"):
            delivery.decide(
                team.work,
                sid,
                ReviewSubmission(
                    request_id=uuid4(),
                    expected_revision=service.work.get(team.work)["revision"],
                    decision=decision,
                    body="private-body",
                    reviewer="Lead",
                ),
            )
            assert inbox()["items"][0]["state"] == decision
            assert inbox()["items"][0]["category"] == (
                "REVIEW" if decision == "APPROVED" else "ATTENTION"
            )
        delivery.decide(
            team.work,
            sid,
            AcceptSubmission(
                request_id=uuid4(),
                expected_revision=service.work.get(team.work)["revision"],
                decision="ACCEPTED",
                owner=service.work.get(team.work)["owner"],
                basis="Reference files matched.",
            ),
            acceptance=True,
        )
        assert not inbox()["items"]


def test_global_counts_filters_and_pagination_keep_provider_action_above_reviews(
    inbox, team
):
    lead, worker = [member(team, n) for n in ("lead", "worker")]
    authorize(team, [lead, worker])
    plan = step(team, "PLAN")
    with team.runtime.service() as svc:
        for i in range(2):
            work = svc.work.create(
                CreateWork(
                    request_id=uuid4(),
                    title=f"Other {i}",
                    owner="Editor",
                    requirement="private-body",
                )
            )["work_id"]
            artifact = svc.work.save_artifact(
                work,
                SaveArtifact(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(work)["revision"],
                    requirement_version=1,
                    title="Ready",
                    body="private-body",
                ),
            )
            submit(svc, work, artifact)
    ask(team.providers[lead], "input.requested")
    first = inbox(limit=1)
    assert first["counts"] == {"ATTENTION": 1, "RUNNING": 0, "REVIEW": 2}
    assert (
        first["items"][0]["run_id"] == plan["run_id"]
        and first["items"][0]["state"] == "WAITING_INPUT"
    )
    assert first["has_more"]
    second = inbox(category="REVIEW", limit=1)
    third = inbox(category="REVIEW", limit=1, offset=1)
    assert second["counts"] == first["counts"] == third["counts"]
    assert third["items"][0]["work_id"] != second["items"][0]["work_id"]
    assert not third["has_more"] and len(inbox(category="RUNNING")["items"]) == 0
    assert team.client.get("/api/v1/works/inbox?category=other").status_code == 422
    control(team, "stop")


def test_held_plan_without_active_run_keeps_tray_and_direct_action(inbox, team):
    lead, worker = [member(team, n) for n in ("lead", "worker")]
    authorize(team, [lead, worker])
    plan = step(team, "PLAN")
    control(team, "pause")
    respond(team, plan, {"assignments": [assignment("A2")]})
    wait_for(lambda: team.run(plan["task_id"]), lambda r: r["state"] == "COMPLETED")
    snapshot = inbox()
    assert snapshot["counts"] == {"ATTENTION": 1, "RUNNING": 0, "REVIEW": 0}
    assert (
        snapshot["items"][0]["target"] == "TEAM"
        and snapshot["items"][0]["state"] == "PAUSED"
    )
    assert snapshot["background_count"] == 1
    control(team, "stop")
    assert inbox()["background_count"] == 0 and not inbox()["items"]
