"""Stage facts persist independently of a run ending or a Work being revised."""

import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from agentguard.execution.models import CreateSession, StartRun
from agentguard.storage.migrations import MigrationEngine
from agentguard.work.models import WriteTask
from agentguard.work.service import WorkError
from tests.test_execution_core import wait_for
from tests.test_pending_instructions import boot
from tests.test_work_api import _client, _request, _work

pytest_plugins = ("tests.test_execution_core",)


def test_manual_stage_completion_preserves_history_and_requires_all_parents(tmp_path):
    with _client(tmp_path) as client:
        root = "/api/v1/works/" + _work(client)
        foreign = "/api/v1/works/" + _work(client)

        def revision():
            return client.get(root).json()["revision"]

        def create(title, parents=()):
            response = client.post(
                root + "/tasks",
                json=_request(
                    expected_revision=revision(),
                    title=title,
                    body="Fixed description",
                    assignee="Editor",
                    depends_on=list(parents),
                ),
            )
            assert response.status_code == 201
            return response.json()["task_id"]

        def stage(task):
            return client.get(root + "/tasks/" + task).json()["stage"]

        first, second = create("Music"), create("Text")
        finish = create("Delivery", [first, second])
        path = root + "/tasks/" + finish + "/complete"
        assert stage(finish)["blocked_by"] == [first, second]
        assert (
            client.post(path, json=_request(expected_revision=revision())).json()[
                "reason_code"
            ]
            == "WORK_STAGE_DEPENDENCIES_INCOMPLETE"
        )
        assert (
            client.post(
                foreign + "/tasks/" + first + "/complete",
                json=_request(expected_revision=1),
            ).status_code
            == 404
        )
        assert (
            client.post(
                root + "/tasks/" + first + "/complete",
                json=_request(expected_revision=revision(), run_id=str(uuid4())),
            ).status_code
            == 422
        )
        for index, parent in enumerate((first, second)):
            answer = client.post(
                root + "/tasks/" + parent + "/complete",
                json=_request(expected_revision=revision()),
            )
            assert answer.status_code == 200
            assert stage(finish)["state"] == ("WAITING" if index == 0 else "ACTIVE")
        command = _request(expected_revision=revision())
        receipt = client.post(path, json=command).json()
        assert (
            receipt["stage"]["source"] == "MANUAL"
            and receipt["stage"]["run_id"] is None
        )
        assert receipt["stage"]["assignee"] == "Editor"
        assert client.post(path, json=command).json() == receipt
        assert (
            client.post(path, json=_request(expected_revision=revision())).json()[
                "reason_code"
            ]
            == "WORK_STAGE_ALREADY_COMPLETED"
        )
        assert (
            client.put(
                root + "/tasks/" + finish,
                json=_request(expected_revision=revision(), title="Replacement"),
            ).status_code
            == 409
        )
        changed = client.post(
            root + "/requirements",
            json=_request(expected_revision=revision(), body="New requirement"),
        )
        assert changed.status_code in (200, 201)
        snapshot = stage(finish)
        assert snapshot["requirement_version"] == 1 and snapshot["snapshot"]["task"][
            "depends_on"
        ] == [first, second]
        assert (
            snapshot["snapshot"]["task"]["title"] == "Delivery"
            and snapshot["snapshot"]["task"]["body"] == "Fixed description"
        )
        summary = next(
            task for task in client.get(root).json()["tasks"] if task["id"] == finish
        )["stage"]
        assert summary == receipt["stage"]


def test_authorized_stage_requires_exact_success_files_and_current_task(setup):
    session, run_id, providers = boot(setup, task=True)
    runtime, work_id, task_id = setup["runtime"], setup["work_id"], session["task_id"]
    now = datetime.now(UTC).isoformat()
    with runtime.service() as svc:

        def finish(task=task_id):
            with svc.db.transaction() as conn:
                return svc.work.complete_stage(conn, work_id, task, now, run_id=run_id)

        with pytest.raises(WorkError, match="WORK_STAGE_RUN_NOT_COMPLETED"):
            finish()
        other = svc.work.write_task(
            work_id,
            WriteTask(
                request_id=uuid4(),
                expected_revision=svc.work.get(work_id)["revision"],
                title="Other",
            ),
        )["task_id"]
        with pytest.raises(WorkError, match="WORK_STAGE_RUN_TASK_MISMATCH"):
            finish(other)
        providers[0].finish()
        wait_for(
            lambda: svc.run(work_id, session["id"], run_id)["state"],
            lambda s: s == "COMPLETED",
        )
        original_files = svc.one("work_runs", run_id)["file_result_json"]
        for changes in ({"status": "UNKNOWN"}, {"version_id": "missing"}):
            with svc.db.transaction() as conn:
                conn.execute(
                    "UPDATE work_runs SET file_result_json=? WHERE id=?",
                    (json.dumps({**json.loads(original_files), **changes}), run_id),
                )
            with pytest.raises(WorkError, match="WORK_STAGE_FILE_RESULT_UNAVAILABLE"):
                finish()
        with svc.db.transaction() as conn:
            conn.execute(
                "UPDATE work_runs SET file_result_json=? WHERE id=?",
                (original_files, run_id),
            )
            # A Work-wide session can carry a per-run task binding.
            conn.execute(
                "UPDATE work_sessions SET task_id=NULL WHERE id=?", (session["id"],)
            )
        receipt = finish()
        assert (
            receipt["stage"]["source"] == "AUTHORIZED_RUN"
            and receipt["stage"]["run_id"] == run_id
        )
        detail = svc.work.task(work_id, task_id)["stage"]["snapshot"]
        suffix = session["native_session_id"][-8:]
        assert receipt["stage"]["native_id_suffix"] == detail["execution"]["native_id_suffix"] == suffix
        assert (
            detail["execution"]["version_id"]
            == json.loads(original_files)["version_id"]
        )
        assert (
            detail["execution"]["input_digest"]
            == svc.one("work_runs", run_id)["input_digest"]
        )
        with svc.db.transaction() as conn:
            conn.execute(
                "UPDATE work_sessions SET task_id=? WHERE id=?",
                (task_id, session["id"]),
            )
        with pytest.raises(WorkError, match="WORK_STAGE_ALREADY_COMPLETED"):
            svc.start_run(
                work_id,
                session["id"],
                StartRun(
                    request_id=uuid4(),
                    expected_revision=svc.session(work_id, session["id"])["revision"],
                    requirement_version=1,
                    input="Cannot rerun this completed stage",
                ),
            )


def test_new_dependency_rejects_queued_send_and_prevents_another_start(setup):
    runtime, work_id = setup["runtime"], setup["work_id"]
    with runtime.service() as svc:

        def task(title, task_id=None, parents=()):
            return svc.work.write_task(
                work_id,
                WriteTask(
                    request_id=uuid4(),
                    expected_revision=svc.work.get(work_id)["revision"],
                    title=title,
                    depends_on=list(parents),
                ),
                task_id,
            )["task_id"]

        parent, child = task("Parent"), task("Child")
        created = svc.create_session(
            work_id,
            CreateSession(
                request_id=uuid4(),
                expected_revision=svc.work.get(work_id)["revision"],
                task_id=child,
                control_consent=True,
                **{
                    key: setup[key]
                    for key in ("application_id", "store_id", "scope_id")
                },
            ),
        )
        sid = created["session_id"]
    runtime._connect(sid)
    with runtime.service() as svc:

        def start():
            return svc.start_run(
                work_id,
                sid,
                StartRun(
                    request_id=uuid4(),
                    expected_revision=svc.session(work_id, sid)["revision"],
                    requirement_version=1,
                    input="Work on child",
                ),
            )

        rid = start()["run_id"]
        task("Child", child, [parent])
    runtime._dispatch(sid, rid)
    with runtime.service() as svc:
        result = svc.run(work_id, sid, rid)
        assert result["state"] == "FAILED" and result["dispatch_state"] == "NOT_SENT"
        assert result["reason_code"] == "WORK_STAGE_DEPENDENCIES_INCOMPLETE"
        assert setup["owner"]["sends"] == 0
        with pytest.raises(WorkError, match="WORK_STAGE_DEPENDENCIES_INCOMPLETE"):
            start()


def test_v22_migration_leaves_existing_tasks_open(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY,name TEXT,applied_at TEXT,checksum TEXT,duration_ms INTEGER)"
        )
        engine = MigrationEngine(path)
        assert not engine.migrate(conn, target=21)["errors"]
        saved = ("legacy-task", "work", "Existing", "Body", None, "[]", "then", "then")
        conn.execute("INSERT INTO work_tasks VALUES (?,?,?,?,?,?,?,?)", saved)
        conn.commit()
        assert not engine.migrate(conn, target=22)["errors"]
        assert conn.execute(
            "SELECT count(*) FROM work_stage_completions"
        ).fetchone() == (0,)
        assert not engine.rollback(conn, 21)["errors"]
        assert conn.execute("SELECT * FROM work_tasks").fetchone() == saved
