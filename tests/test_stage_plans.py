"""Run the stage scheduler with real Core transactions and controlled native events."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.execution import execution_router
from agentguard.execution.models import AuthorizeStages, CreateSession, WorkSharing
from agentguard.execution.runtime import ExecutionRuntime
from agentguard.work.delivery import DeliveryService, SaveRunArtifact
from agentguard.work.models import (
    CreateWork,
    ReviseRequirement,
    SaveArtifact,
    WriteTask,
)
from agentguard.work.service import WorkError
from tests.test_execution_core import wait_for
from tests.test_execution_failures import queue_run
from tests.test_pending_instructions import QueueProvider, pending_read, queue

pytest_plugins = ("tests.test_execution_core",)


class PlanProvider(QueueProvider):
    def __init__(self, session, on_event, owner):
        super().__init__(session, on_event, owner)
        self.directory = Path(json.loads(session["identity_json"])["binding"]["root"])
        self.answers = []

    def finish(self, status="completed"):
        if status == "completed":
            (self.directory / "output.txt").write_text(self.turn_id)
        self.on_event(
            {
                "kind": "turn.completed",
                "payload": {"status": status},
                "native_session_id": self.native_id,
                "native_turn_id": self.turn_id,
            }
        )

    def reply(self, request, response):
        self.answers.append((request, response))


class PlanCase:
    def __init__(self, setup):
        self.setup = setup
        self.runtime = setup["runtime"]
        self.work = setup["work_id"]
        self.owner = setup["owner"]
        self.owner["prompts"] = []
        self.providers = {}
        self.runtime.provider_factory = self.factory
        self.runtime.start()
        wait_for(lambda: self.runtime.accepting, bool)
        app = FastAPI()
        app.include_router(execution_router(self.runtime))
        self.client = TestClient(app)
        self.root = "/api/v1/works/" + self.work

    def factory(self, session, event):
        provider = PlanProvider(session, event, self.owner)
        self.providers[session["id"]] = provider
        return provider

    def task(self, title, parents=()):
        with self.runtime.service() as svc:
            return svc.work.write_task(
                self.work,
                WriteTask(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(self.work)["revision"],
                    title=title,
                    depends_on=list(parents),
                ),
            )["task_id"]

    def session(self, new_scope=False):
        with self.runtime.service() as svc:
            scope = self.setup["scope_id"]
            if new_scope:
                directory = self.setup["workspace"].parent / str(uuid4())
                directory.mkdir()
                scope = svc.protection.register("local", str(directory), str(uuid4()))[
                    "scope_id"
                ]
            sid = svc.create_session(
                self.work,
                CreateSession(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(self.work)["revision"],
                    scope_id=scope,
                    application_id=self.setup["application_id"],
                    store_id=self.setup["store_id"],
                    control_consent=True,
                ),
            )["session_id"]
        self.runtime.notify()

        def status():
            with self.runtime.service() as svc:
                return svc.session(self.work, sid)["state"]

        wait_for(status, lambda value: value == "READY")
        return sid

    def approval(self, steps, requirement_version=1):
        with self.runtime.service() as svc:
            revision = svc.work.get(self.work)["revision"]
        return {
            "request_id": str(uuid4()),
            "expected_revision": revision,
            "requirement_version": requirement_version,
            "consent": True,
            "steps": [
                {"task_id": task, "session_id": sid, "instruction": text}
                for task, sid, text in steps
            ],
        }

    def approve(self, steps, requirement_version=1):
        command = self.approval(steps, requirement_version)
        created = self.client.post(self.root + "/stage-plan", json=command)
        assert created.status_code == 201, created.text
        replay = self.client.post(self.root + "/stage-plan", json=command)
        assert replay.json() == created.json()
        return created.json()["plan"]["id"]

    def plan(self):
        with self.runtime.service() as svc:
            return svc.stage_plan(self.work)["plan"]

    def revoke(self):
        plan = self.plan()
        response = self.client.post(
            self.root + "/stage-plan/" + plan["id"] + "/revoke",
            json={"request_id": str(uuid4()), "expected_revision": plan["revision"]},
        )
        assert response.status_code == 200, response.text

    def run(self, task):
        step = next(s for s in self.plan()["steps"] if s["task_id"] == task)
        if not step["run_id"]:
            return {}
        with self.runtime.service() as svc:
            return svc.run(self.work, step["session_id"], step["run_id"])


@pytest.fixture
def case(setup):
    value = PlanCase(setup)
    yield value
    value.client.close()


def test_planned_run_cannot_become_an_unplanned_queue_parent(case):
    task, sid = case.task("First stage"), case.session()
    case.approve([(task, sid, "Review")])
    run = wait_for(lambda: case.run(task), lambda r: r.get("state") == "RUNNING")
    for revoked in (False, True):
        if revoked:
            case.revoke()
        with pytest.raises(WorkError, match="STAGE_PLAN_SESSION_RESERVED"):
            queue(case.setup, sid, run["id"])
        assert pending_read(case.setup, sid) is None
        assert case.run(task)["state"] == "RUNNING"
    assert case.owner["sends"] == 1 and case.owner["cancels"] == 0


def test_preexisting_legacy_queue_on_a_stage_is_held_after_finalization(
    case, monkeypatch
):
    from agentguard.execution.pending import PendingInstructionMixin

    task, sid = case.task("Review"), case.session()
    case.approve([(task, sid, "Review")])
    run = wait_for(lambda: case.run(task), lambda r: r.get("state") == "RUNNING")
    # An older build could persist this queue before its predecessor ended.
    with monkeypatch.context() as legacy:
        legacy.setattr(
            PendingInstructionMixin, "_require_pending_owner", lambda *_: None
        )
        queue(case.setup, sid, run["id"])
    case.providers[sid].finish()
    item = wait_for(
        lambda: pending_read(case.setup, sid), lambda r: r["state"] == "HELD"
    )
    assert item["reason_code"] == "STAGE_PLAN_SESSION_RESERVED"
    assert item["promoted_run_id"] is None
    wait_for(case.plan, lambda p: p["state"] == "COMPLETED")
    assert case.owner["sends"] == 1


@pytest.mark.parametrize("held", [False, True])
def test_stage_authorization_respects_only_the_selected_pending_slot(case, held):
    first, second = case.task("First"), case.task("Second")
    sid, free = case.session(), case.session(new_scope=True)
    run_id = queue_run(case.setup, {"id": sid})
    queue(case.setup, sid, run_id)
    if held:
        with case.runtime.service() as service:
            service.hold_pending(sid, "TEST_HOLD")
    command = case.approval([(first, free, "First"), (second, sid, "Second")])
    denied = case.client.post(case.root + "/stage-plan", json=command)
    assert denied.status_code == 409
    assert denied.json()["reason_code"] == "PENDING_INSTRUCTION_SLOT_OCCUPIED"
    assert case.plan() is None
    assert pending_read(case.setup, sid)["state"] == ("HELD" if held else "PENDING")
    case.approve([(first, free, "Separate session")])
    wait_for(lambda: case.run(first), lambda r: r.get("state") == "RUNNING")


def test_manual_queue_remains_blocked_until_held_stage_releases_its_session(case):
    task, sid = case.task("Waiting"), case.session()
    run_id = queue_run(case.setup, {"id": sid})
    plan_id = case.approve([(task, sid, "Review")])
    with case.runtime.service() as service:
        service.hold_stage(case.work, plan_id, task, "TEST_HOLD")
    assert case.plan()["state"] == "HELD"
    with pytest.raises(WorkError, match="STAGE_PLAN_SESSION_RESERVED"):
        queue(case.setup, sid, run_id)
    case.revoke()
    queue(case.setup, sid, run_id)
    assert pending_read(case.setup, sid)["state"] == "PENDING"


def test_concurrent_authorization_and_queue_use_one_session_reservation(case):
    task, sid = case.task("Waiting"), case.session()
    run_id = queue_run(case.setup, {"id": sid})
    barrier = threading.Barrier(2)
    command = AuthorizeStages.model_validate(case.approval([(task, sid, "Review")]))

    def reserve(plan):
        barrier.wait(timeout=8)
        try:
            if plan:
                with case.runtime.service() as service:
                    service.authorize_stages(case.work, command)
            else:
                queue(case.setup, sid, run_id)
            return "OK"
        except WorkError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(reserve, [True, False]))
    if case.plan():
        assert results == ["OK", "STAGE_PLAN_SESSION_RESERVED"]
        assert pending_read(case.setup, sid) is None
    else:
        assert results == ["PENDING_INSTRUCTION_SLOT_OCCUPIED", "OK"]
        assert pending_read(case.setup, sid)["state"] == "PENDING"


@pytest.mark.parametrize("sharing", [False, True])
def test_sequential_plan_waits_for_answer_and_seals_the_exact_file_version(
    case, sharing, monkeypatch
):
    if sharing:
        from agentguard.work import retrieval

        monkeypatch.setattr(
            retrieval, "_similarities", lambda texts, query, **_: [1.0] * len(texts)
        )
        with case.runtime.service() as svc:
            svc.set_sharing(
                case.work,
                WorkSharing(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(case.work)["revision"],
                    enabled=True,
                ),
            )
    a = case.task("Storyboard")
    b = case.task("Final captions", [a])
    sid = case.session()
    case.approve(
        [
            (a, sid, "First approved instruction"),
            (b, sid, "Second approved instruction"),
        ]
    )
    before = wait_for(lambda: case.run(a), lambda r: r.get("state") == "RUNNING")
    provider = case.providers[sid]
    provider.on_event(
        {
            "kind": "input.requested",
            "native_session_id": provider.native_id,
            "native_turn_id": provider.turn_id,
            "native_request_id": "review",
            "payload": {
                "questions": [{"id": "q", "question": "Approve cut?", "secret": False}]
            },
        }
    )
    question = wait_for(
        lambda: case.run(a), lambda r: r.get("state") == "WAITING_INPUT"
    )["pending_actions"][0]
    assert not case.run(b) and case.owner["sends"] == 1
    response = case.client.post(
        case.root + "/runs/" + before["id"] + "/responses",
        json={
            "request_id": str(uuid4()),
            "event_seq": question["event_seq"],
            "action_ref": question["action_ref"],
            "response": {"answers": {"q": {"answers": ["Yes"]}}},
        },
    )
    assert response.status_code == 200, response.text
    wait_for(lambda: provider.answers, bool)
    assert not case.run(b)
    fragments = ["ASG-", "UI-WAKE", "-OK"]
    for fragment in fragments:
        provider.on_event(
            {
                "kind": "output.delta",
                "native_session_id": provider.native_id,
                "native_turn_id": provider.turn_id,
                "payload": {"text": fragment, "item_id": "upstream-response"},
            }
        )
        # Each flush represents a separate polling interval in the real journal.
        with case.runtime.lock:
            case.runtime._flush(case.runtime.channels[sid])
    provider.finish()
    second = wait_for(lambda: case.run(b), lambda r: r.get("state") == "RUNNING")
    refs = second["input"]["stage_plan"]["predecessors"]
    assert (
        len(refs) == 1 and refs[0]["task_id"] == a and refs[0]["run_id"] == before["id"]
    )
    if sharing:
        excerpts = refs[0]["excerpts"]
        with case.runtime.journal() as svc:
            rows = svc.conn.execute(
                "SELECT seq, payload_digest FROM work_run_events WHERE run_id=? AND type='TEXT' ORDER BY seq",
                (before["id"],),
            ).fetchall()
        assert [item["text"] for item in excerpts] == fragments
        assert [item["item_id"] for item in excerpts] == ["upstream-response"] * 3
        assert [(item["seq"], item["digest"]) for item in excerpts] == rows
        assert [seq for seq, _ in rows] == list(range(rows[0][0], rows[0][0] + 3))
        heading = (
            "Prior stage output (reference material), task "
            + a
            + " run "
            + before["id"]
        )
        assert case.owner["prompts"][1].count(heading) == 1
    else:
        assert "excerpts" not in refs[0]
    assert case.owner["prompts"][1].count("ASG-UI-WAKE-OK") == int(sharing)
    provider.finish()
    plan = wait_for(case.plan, lambda p: p["state"] == "COMPLETED")
    assert [s["state"] for s in plan["steps"]] == ["COMPLETED", "COMPLETED"]
    assert [s["run_id"] for s in plan["steps"]] == [before["id"], second["id"]]
    assert before["input"]["task"]["id"] == a and second["input"]["task"]["id"] == b
    assert [p.split("Current input:\n")[-1] for p in case.owner["prompts"]] == [
        "First approved instruction",
        "Second approved instruction",
    ]
    assert len(provider.answers) == 1
    with case.runtime.service() as svc:
        for task, rid in ((a, before["id"]), (b, second["id"])):
            stage = svc.work.task(case.work, task)["stage"]
            assert stage["native_id_suffix"] == case.providers[stage["session_id"]].native_id[-8:]
            snapshot = stage["snapshot"]
            assert (
                snapshot["execution"]["run_id"] == rid
                and snapshot["execution"]["version_digest"]
            )
            assert snapshot["task"]["depends_on"] == ([] if task == a else [a])

        def manual_artifact(work_id):
            return svc.work.save_artifact(
                work_id,
                SaveArtifact(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(work_id)["revision"],
                    requirement_version=1,
                    title="Delivery",
                    body="Hand-saved first version",
                ),
            )["artifact_id"]

        artifact = manual_artifact(case.work)
        delivered = DeliveryService(svc).save_output(
            case.work,
            sid,
            before["id"],
            SaveRunArtifact(
                request_id=uuid4(),
                expected_revision=svc.work.get(case.work)["revision"],
                artifact_id=artifact,
                title="Checked output",
            ),
        )
        assert delivered["artifact_id"] == artifact and delivered["version"] == 2
        versions = svc.work.get(case.work)["artifacts"]
        assert [(v["id"], v["version"]) for v in versions] == [
            (artifact, 1),
            (artifact, 2),
        ]
        assert (
            "source_task_id" not in versions[0] and "source_run_id" not in versions[0]
        )
        assert (versions[1]["source_task_id"], versions[1]["source_run_id"]) == (
            a,
            before["id"],
        )
        assert svc.work.artifact(case.work, artifact, 2)["body"] == "ASG-UI-WAKE-OK"

        other = svc.work.create(
            CreateWork(
                request_id=uuid4(),
                title="Independent work",
                owner="Editor",
                requirement="Own brief",
            )
        )["work_id"]
        foreign = manual_artifact(other)
        with pytest.raises(WorkError):
            DeliveryService(svc).save_output(
                other,
                sid,
                before["id"],
                SaveRunArtifact(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(other)["revision"],
                    artifact_id=foreign,
                    title="Foreign run",
                ),
            )
        unrelated = svc.work.get(other)["artifacts"]
        assert (
            len(unrelated) == 1
            and unrelated[0]["id"] == foreign
            and unrelated[0]["version"] == 1
        )
        assert (
            "source_task_id" not in unrelated[0] and "source_run_id" not in unrelated[0]
        )


def test_new_plan_inherits_existing_stage_with_its_historical_requirement(case):
    parent = case.task("Recorded v1 deliverable")
    sid = case.session()
    case.approve([(parent, sid, "Produce v1")])
    earlier = wait_for(
        lambda: case.run(parent), lambda row: row.get("state") == "RUNNING"
    )
    case.providers[sid].finish()
    wait_for(case.plan, lambda plan: plan["state"] == "COMPLETED")
    with case.runtime.service() as svc:
        svc.work.revise(
            case.work,
            ReviseRequirement(
                request_id=uuid4(),
                expected_revision=svc.work.get(case.work)["revision"],
                body="Revised deliverable",
            ),
        )
        initial = svc.work.task(case.work, parent)["stage"]
    child = case.task("Deliver v2", [parent])
    with case.runtime.service() as svc:
        revision = svc.work.get(case.work)["revision"]
        assert svc.work.task(case.work, child)["stage"]["state"] == "ACTIVE"
    denied = case.client.post(
        case.root + "/stage-plan",
        json={
            "request_id": str(uuid4()),
            "expected_revision": revision,
            "requirement_version": 2,
            "consent": True,
            "steps": [
                {
                    "task_id": parent,
                    "session_id": sid,
                    "instruction": "Cannot close v1 a second time",
                }
            ],
        },
    )
    assert (
        denied.status_code == 409
        and denied.json()["reason_code"] == "STAGE_ALREADY_COMPLETED"
    )
    case.approve([(child, sid, "Deliver revision 2")], requirement_version=2)
    active = wait_for(
        lambda: case.run(child), lambda row: row.get("state") == "RUNNING"
    )
    assert active["requirement_version"] == 2
    refs = active["input"]["stage_plan"]["predecessors"]
    assert len(refs) == 1
    assert (refs[0]["task_id"], refs[0]["run_id"], refs[0]["requirement_version"]) == (
        parent,
        earlier["id"],
        1,
    )
    case.providers[sid].finish()
    wait_for(case.plan, lambda plan: plan["state"] == "COMPLETED")
    with case.runtime.service() as svc:
        assert svc.work.task(case.work, parent)["stage"] == initial
        assert svc.work.task(case.work, child)["stage"]["requirement_version"] == 2
    assert case.owner["sends"] == 2


def test_parallel_branches_only_unlock_join_after_both_file_results(case, monkeypatch):
    # Physical-scope discovery has its own tests. CI may place the entire
    # temporary directory on an unverified mount, so simulate the two proven,
    # disjoint locations when exercising the scheduler's parallel path.
    def location(binding):
        return {
            "domain": "NATIVE",
            "kind": "LOCAL_DRIVE",
            "chain": [binding["identity"]["root"]],
        }

    monkeypatch.setattr(case.runtime.domains, "execution_location", location)
    a, b = case.task("Audio"), case.task("Captions")
    c = case.task("Delivery", [a, b])
    first, second = case.session(), case.session(new_scope=True)
    case.approve([(a, first, "Mix"), (b, second, "Subtitle"), (c, first, "Assemble")])
    for task in (a, b):
        wait_for(
            lambda current=task: case.run(current),
            lambda r: r.get("state") == "RUNNING",
        )
    assert not case.run(c)
    case.providers[first].finish()
    wait_for(case.plan, lambda p: p["steps"][0]["state"] == "COMPLETED")
    assert case.run(b)["state"] == "RUNNING" and not case.run(c)
    case.providers[second].finish()
    joined = wait_for(lambda: case.run(c), lambda r: r.get("state") == "RUNNING")
    assert joined["input"]["task"]["id"] == c
    case.providers[first].finish()
    wait_for(case.plan, lambda p: p["state"] == "COMPLETED")
    assert case.owner["sends"] == 3


@pytest.mark.parametrize("change", ["revoke", "requirement", "task"])
def test_changed_grant_before_native_send_never_invokes_provider(
    case, monkeypatch, change
):
    first = case.task("Review")
    sid = case.session()
    reserved = threading.Event()
    allow = threading.Event()
    original = case.runtime._dispatch

    def gate(*args):
        reserved.set()
        assert allow.wait(15)
        return original(*args)

    monkeypatch.setattr(case.runtime, "_dispatch", gate)
    try:
        case.approve([(first, sid, "Approved wording")])
        assert reserved.wait(10)
        if change == "revoke":
            case.revoke()
        else:
            with case.runtime.service() as svc:
                rev = svc.work.get(case.work)["revision"]
                if change == "task":
                    svc.work.write_task(
                        case.work,
                        WriteTask(
                            request_id=uuid4(),
                            expected_revision=rev,
                            title="Edited assignment",
                        ),
                        first,
                    )
                else:
                    svc.work.revise(
                        case.work,
                        ReviseRequirement(
                            request_id=uuid4(),
                            expected_revision=rev,
                            body="Changed requirement",
                        ),
                    )
    finally:
        allow.set()
    run = wait_for(lambda: case.run(first), lambda r: r.get("state") == "FAILED")
    assert run["dispatch_state"] == "NOT_SENT" and case.owner["sends"] == 0
    assert run["reason_code"] in {
        "STAGE_PLAN_REVOKED",
        "STAGE_PLAN_INPUT_CHANGED",
        "WORK_REQUIREMENT_CHANGED",
        "STAGE_PLAN_HELD",
    }
    with case.runtime.service() as svc:
        assert svc.work.task(case.work, first)["stage"]["state"] == "ACTIVE"


@pytest.mark.parametrize("change", ["revoke", "task", "requirement", "missing_files"])
def test_native_completion_is_preserved_while_only_valid_authority_seals_a_stage(
    case, monkeypatch, change
):
    from agentguard.recovery.protection import ProtectionService

    a = case.task("Review")
    b = case.task("Delivery", [a])
    sid = case.session()
    case.approve([(a, sid, "First"), (b, sid, "Next")])
    first = wait_for(lambda: case.run(a), lambda r: r.get("state") == "RUNNING")
    if change == "revoke":
        case.revoke()
    elif change == "missing_files":
        monkeypatch.setattr(
            ProtectionService, "capture", lambda *_a, **_kw: {"status": "UNKNOWN"}
        )
    else:
        with case.runtime.service() as svc:
            rev = svc.work.get(case.work)["revision"]
            if change == "task":
                svc.work.write_task(
                    case.work,
                    WriteTask(
                        request_id=uuid4(), expected_revision=rev, title="Modified"
                    ),
                    a,
                )
            else:
                svc.work.revise(
                    case.work,
                    ReviseRequirement(
                        request_id=uuid4(), expected_revision=rev, body="Changed"
                    ),
                )
    case.providers[sid].finish()
    result = wait_for(lambda: case.run(a), lambda r: r.get("state") == "COMPLETED")
    if change == "revoke":
        final = wait_for(case.plan, lambda p: p["steps"][0]["state"] == "COMPLETED")
        assert final["state"] == "REVOKED"
    else:
        wait_for(case.plan, lambda p: p["steps"][0]["state"] == "HELD")
    assert not case.run(b) and case.owner["sends"] == 1
    with case.runtime.service() as svc:
        stage = svc.work.task(case.work, a)["stage"]
        if change == "revoke":
            assert (
                stage["source"] == "AUTHORIZED_RUN" and stage["run_id"] == first["id"]
            )
        else:
            assert stage["state"] == "ACTIVE" and stage["run_id"] is None
        assert result["file_result"]["status"] == (
            "UNKNOWN" if change == "missing_files" else "AVAILABLE"
        )


@pytest.mark.parametrize("confirmed", [True, False])
def test_restart_with_accepted_run_preserves_its_id_and_never_replays(
    case, monkeypatch, confirmed
):
    a = case.task("A")
    b = case.task("B", [a])
    sid = case.session()
    case.approve([(a, sid, "first"), (b, sid, "second")])
    first = wait_for(lambda: case.run(a), lambda r: r.get("state") == "RUNNING")
    old = case.runtime
    if not confirmed:
        monkeypatch.setattr(case.providers[sid], "cancel", lambda *_: None)
    old.close()
    fresh = ExecutionRuntime(
        old.db_path,
        old.domains,
        old.catalog_context,
        old.protection,
        provider_factory=case.factory,
    )
    try:
        case.runtime = fresh
        fresh.start()
        wait_for(lambda: fresh.accepting, bool)
        held = wait_for(case.plan, lambda p: p["state"] == "HELD")
        assert (
            held["steps"][0]["run_id"] == first["id"]
            and held["steps"][1]["run_id"] is None
        )
        assert (
            case.run(a)["state"] == ("CANCELLED" if confirmed else "UNCERTAIN")
            and case.owner["sends"] == 1
        )
    finally:
        fresh.close()
