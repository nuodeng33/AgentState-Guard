"""Link only observed protection edges within a managed run's actual version lineage."""

from uuid import uuid4

import pytest

from agentguard.execution.models import CreateSession
from agentguard.recovery.protection import ProtectionService
from agentguard.work.models import WriteTask
from tests.test_execution_core import wait_for
from tests.test_execution_failures import queue_run, read_run

pytest_plugins = ("tests.test_execution_core",)


def start(setup):
    runtime = setup["runtime"]
    # A user edit is captured on start. Its batch is the incoming edge of the
    # baseline and must never be labelled as observed during this run.
    (setup["workspace"] / "A.txt").write_text("before dispatch")
    setup["owner"]["wait"] = True
    with runtime.service() as svc:
        task = svc.work.write_task(
            setup["work_id"],
            WriteTask(title="Synthetic task", expected_revision=1, request_id=uuid4()),
        )["task_id"]
        session = svc.create_session(
            setup["work_id"],
            CreateSession(
                expected_revision=svc.work.get(setup["work_id"])["revision"],
                task_id=task,
                application_id=setup["application_id"],
                scope_id=setup["scope_id"],
                store_id=setup["store_id"],
                request_id=uuid4(),
                control_consent=True,
            ),
        )
    runtime._connect(session["session_id"])
    with runtime.service() as svc:
        row = svc.session(setup["work_id"], session["session_id"])
    run = queue_run(setup, row)
    runtime._dispatch(row["id"], run)
    assert read_run(setup, row, run)["state"] == "RUNNING"
    return row, run


def finish(setup, row, run):
    provider = setup["runtime"].channels[row["id"]]["provider"]
    provider.on_event(
        {
            "kind": "turn.completed",
            "payload": {"status": "completed"},
            "native_session_id": provider.native_id,
            "native_turn_id": "turn-1",
        }
    )
    return wait_for(
        lambda: read_run(setup, row, run), lambda r: r["state"] == "COMPLETED"
    )


def test_unchanged_run_does_not_claim_the_edit_that_created_its_baseline(setup):
    session, rid = start(setup)
    result = finish(setup, session, rid)
    assert result["file_result"]["version_id"] == result["baseline_id"]
    with setup["runtime"].service() as svc:
        [change] = svc.protection.work_changes(setup["work_id"])["items"]
        assert change["after_id"] == result["baseline_id"]
        assert change["association"] == "DIRECTORY_OBSERVATION"
        assert change["task_ids"] == []


def test_only_after_baseline_edges_are_observed_and_only_explicit_links_are_user_links(
    setup,
):
    session, rid = start(setup)
    work = setup["work_id"]
    mids = []
    with setup["runtime"].service() as svc:
        for value in ("first intermediate", "second intermediate"):
            (setup["workspace"] / "A.txt").write_text(value)
            mids.append(
                svc.protection.capture(setup["scope_id"], force=True)["version_id"]
            )
    # Finish observes the same bytes as the last background capture.
    result = finish(setup, session, rid)
    assert result["file_result"]["version_id"] == mids[-1]
    with setup["runtime"].service() as svc:
        guard = svc.protection
        changes = {item["after_id"]: item for item in guard.work_changes(work)["items"]}
        assert set(changes) == {result["baseline_id"], *mids}
        assert changes[result["baseline_id"]]["association"] == "DIRECTORY_OBSERVATION"
        for version in mids:
            assert changes[version]["association"] == "OBSERVED_DURING_MANAGED_RUN"
            assert changes[version]["task_ids"] == [session["task_id"]]
            assert changes[version]["attribution"] == "UNATTRIBUTED"
        request = str(uuid4())
        args = (
            work,
            "batch",
            changes[mids[0]]["id"],
            session["task_id"],
            request,
            svc.work.get(work)["revision"],
        )
        assert guard.link(*args) == guard.link(*args)
        updated = {item["after_id"]: item for item in guard.work_changes(work)["items"]}
        assert updated[mids[0]]["association"] == "USER_LINKED"
        assert updated[mids[0]]["attribution"] == "UNATTRIBUTED"
        assert updated[mids[1]]["association"] == "OBSERVED_DURING_MANAGED_RUN"


@pytest.mark.parametrize("case", ["disconnected", "capture_failed"])
def test_unverified_run_boundaries_do_not_link_even_the_last_valid_batch(
    setup, monkeypatch, case
):
    session, rid = start(setup)
    with setup["runtime"].service() as svc:
        (setup["workspace"] / "A.txt").write_text("an intermediate version")
        mid = svc.protection.capture(setup["scope_id"], force=True)["version_id"]
        if case == "disconnected":
            with svc.db.transaction() as conn:
                conn.execute(
                    "UPDATE protection_versions SET parent_id=NULL WHERE id=?", (mid,)
                )
            (setup["workspace"] / "A.txt").write_text("outside known lineage")
        else:
            monkeypatch.setattr(
                ProtectionService, "capture", lambda *_a, **_kw: {"status": "DEGRADED"}
            )
    result = finish(setup, session, rid)
    assert result["baseline_id"] != result["file_result"]["version_id"]
    if case == "capture_failed":
        assert result["file_result"]["status"] == "UNKNOWN"
    with setup["runtime"].service() as svc:
        assert all(
            item["association"] == "DIRECTORY_OBSERVATION"
            for item in svc.protection.work_changes(setup["work_id"])["items"]
        )
