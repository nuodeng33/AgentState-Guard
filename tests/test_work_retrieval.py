"""Sharing authority, typed provenance and cleanup of local Work embeddings."""

from uuid import uuid4

import pytest

from agentguard.execution.models import (
    AuthorizeStages,
    ContextPreview,
    StartRun,
    WorkSharing,
)
from agentguard.execution.service import ExecutionService, now
from agentguard.storage.db import StateDB
from agentguard.work import retrieval, vector_index
from agentguard.work.models import CreateWork, WriteTask
from agentguard.work.service import WorkError
from tests.test_execution_failures import ready_session

pytest_plugins = ("tests.test_execution_core",)
QUERY = ContextPreview(requirement_version=1, input="orchard playback")


@pytest.fixture
def encoded(monkeypatch):
    # Production Core tests run without the optional native model dependencies.
    calls = []

    def encode(texts):
        calls.extend(text for text in texts if not text.startswith(retrieval._PREFIX))
        return [
            [1.0, 0.0] + [0.0] * 510
            if "orchard" in text or "fruit trees" in text
            else [0.0, 1.0] + [0.0] * 510
            for text in texts
        ]

    monkeypatch.setattr(retrieval, "_encoder", lambda: encode)
    return calls


def _share(service, work_id, enabled=True):
    revision = service.work.get(work_id)["revision"]
    service.set_sharing(
        work_id,
        WorkSharing(request_id=uuid4(), enabled=enabled, expected_revision=revision),
    )


def _task(service, work_id, body, task_id=None):
    command = WriteTask(
        request_id=uuid4(),
        title="Listen",
        body=body,
        expected_revision=service.work.get(work_id)["revision"],
    )
    return service.work.write_task(work_id, command, task_id)["task_id"]


def _count(conn, work_id):
    return conn.execute(
        "SELECT COUNT(*) FROM work_context_vectors WHERE work_id=?", (work_id,)
    ).fetchone()[0]


def test_granted_vectors_reopen_change_and_revoke_independently(setup, encoded):
    work_id = setup["work_id"]
    with setup["runtime"].service() as service:
        task = _task(service, work_id, "orchard original")
        assert service.shared_context(work_id, QUERY)["status"] == "OFF"
        assert encoded == []
        _share(service, work_id)
        result = service.shared_context(work_id, QUERY)
        assert result["items"][0]["ref"]["ref_id"] == task
        assert result["coverage"]["vector_index"] == "LOCAL"
        assert len(encoded) == 2 and _count(service.conn, work_id) == 2
        assert not service.conn.in_transaction

    with setup["runtime"].service() as service:
        encoded.clear()
        assert service.shared_context(work_id, QUERY)["items"] == result["items"]
        assert not encoded
        other = service.work.create(
            CreateWork(
                request_id=uuid4(),
                owner="Other",
                title="Other",
                requirement="Implement A",
            )
        )["work_id"]
        _task(service, other, "orchard original")
        _share(service, other)
        service.shared_context(other, QUERY)
        assert (
            len(encoded) == 2
        )  # Identical text in another Work does not hit this Work's index.
        encoded.clear()
        _task(service, work_id, "orchard revision", task)
        assert (
            service.shared_context(work_id, QUERY)["items"][0]["body"]
            == "orchard revision"
        )
        assert encoded == ["Listen\norchard revision"]
        assert _count(service.conn, work_id) == 2
        _share(service, work_id, False)
        assert _count(service.conn, work_id) == 0 and _count(service.conn, other) == 2
        assert service.work.task(work_id, task)["body"] == "orchard revision"


def test_warm_semantic_match_survives_a_long_chain_of_newer_unrelated_tasks(
    setup, encoded
):
    work_id = setup["work_id"]
    with setup["runtime"].service() as service:
        _share(service, work_id)
        earlier = _task(service, work_id, "fruit trees on location")
        assert (
            service.shared_context(work_id, QUERY)["items"][0]["ref"]["ref_id"]
            == earlier
        )
        for number in range(70):
            _task(service, work_id, f"scenery {number}")
        encoded.clear()
        result = service.shared_context(work_id, QUERY)
        assert result["items"][0]["ref"]["ref_id"] == earlier
        assert len(encoded) == vector_index.ENCODE_LIMIT
        assert result["coverage"]["unindexed"] == 70 - vector_index.ENCODE_LIMIT
        assert service.shared_context(work_id, QUERY)["coverage"]["unindexed"] == 0
        assert len(encoded) == 70


def test_regrant_in_the_middle_of_inference_cannot_repopulate_old_index(
    setup, encoded, monkeypatch
):
    work_id = setup["work_id"]
    with setup["runtime"].service() as service:
        _share(service, work_id)
        before = service.context_sharing(work_id)
        original = retrieval._encoder()

        def revoke_during_encode(texts):
            if not texts[0].startswith(retrieval._PREFIX):
                with setup["runtime"].service() as other:
                    _share(other, work_id, False)
                    _share(other, work_id, True)
            return original(texts)

        monkeypatch.setattr(retrieval, "_encoder", lambda: revoke_during_encode)
        with pytest.raises(WorkError, match="WORK_CONTEXT_GRANT_CHANGED"):
            service.shared_context(work_id, QUERY)
        assert _count(service.conn, work_id) == 0
        assert (
            service.context_sharing(work_id)["grant_revision"]
            > before["grant_revision"]
        )
        assert not service.conn.in_transaction


def test_expiry_orphans_capacity_and_model_change_affect_only_embeddings(
    setup, encoded, monkeypatch
):
    with setup["runtime"].service() as service:
        work_id = setup["work_id"]
        _share(service, work_id)
        task = _task(service, work_id, "orchard source")
        service.shared_context(work_id, QUERY)
        with service.db.transaction() as conn:
            conn.execute(
                "UPDATE work_context_vectors SET embedding=zeroblob(2048) WHERE kind='task'"
            )
        encoded.clear()
        assert (
            service.shared_context(work_id, QUERY)["items"][0]["body"]
            == "orchard source"
        )
        assert encoded == ["Listen\norchard source"]
        _task(service, work_id, "orchard updated", task)
        with service.db.transaction() as conn:
            service.collect()
            assert _count(conn, work_id) == 1
            conn.execute("UPDATE work_context_vectors SET last_used=1")
            service.collect()
            assert _count(conn, work_id) == 0
        service.shared_context(work_id, QUERY)
        monkeypatch.setattr(vector_index, "MODEL_ID", "a-different-model")
        encoded.clear()
        service.shared_context(work_id, QUERY)
        assert len(encoded) == 2
        monkeypatch.setattr(vector_index, "WORK_LIMIT", 2)
        monkeypatch.setattr(vector_index, "GLOBAL_LIMIT", 3)
        _task(service, work_id, "orchard extended")
        service.shared_context(work_id, QUERY)
        assert _count(service.conn, work_id) == 2
        other = service.work.create(
            CreateWork(
                request_id=uuid4(),
                owner="Other",
                title="Other",
                requirement="Independent",
            )
        )["work_id"]
        _task(service, other, "orchard marker")
        _share(service, other)
        service.shared_context(other, QUERY)
        assert _count(service.conn, work_id) + _count(service.conn, other) == 3
        assert service.work.task(work_id, task)["body"] == "orchard updated"
        assert service.work.get(other)["requirement"] == "Independent"


def test_query_only_database_degrades_to_transient_inference_without_holding_a_lock(
    setup, encoded
):
    work_id = setup["work_id"]
    with setup["runtime"].service() as service:
        _share(service, work_id)
        _task(service, work_id, "orchard tape")
        service.conn.execute("PRAGMA query_only=ON")
        result = service.shared_context(work_id, QUERY)
        assert result["items"][0]["body"] == "orchard tape"
        assert result["coverage"]["vector_index"] == "TRANSIENT"
        assert _count(service.conn, work_id) == 0
        assert not service.conn.in_transaction


def test_only_active_team_can_query_its_own_completed_handoff(setup, encoded):
    session = ready_session(setup)
    work_id = setup["work_id"]
    with setup["runtime"].service() as service:
        _share(service, work_id)
        task = _task(service, work_id, "orchard internal planning notes")
        receipt = service.start_run(
            work_id,
            session["id"],
            StartRun(
                request_id=uuid4(),
                expected_revision=session["revision"],
                requirement_version=1,
                input="The journal must not be searched",
            ),
        )
        run_id = receipt["run_id"]
        with service.db.transaction() as conn:
            conn.execute(
                "UPDATE work_runs SET state='COMPLETED',completed_at=? WHERE id=?",
                (now(), run_id),
            )
        plan = service.authorize_stages(
            work_id,
            AuthorizeStages(
                request_id=uuid4(),
                expected_revision=service.work.get(work_id)["revision"],
                requirement_version=1,
                consent=True,
                steps=[
                    {
                        "task_id": task,
                        "session_id": session["id"],
                        "instruction": "Review",
                    }
                ],
            ),
        )["plan"]["id"]
        with service.db.transaction() as conn:
            conn.execute(
                """INSERT INTO work_teams (plan_id,goal,criteria,lead_session_id,max_rounds,phase)
                VALUES (?,'Project','Review',?,2,'WORKING')""",
                (plan, session["id"]),
            )
            conn.execute(
                """INSERT INTO work_team_members (plan_id,session_id,alias,name,fingerprint)
                VALUES (?,?,'member','Agent','verified')""",
                (plan, session["id"]),
            )
            conn.execute(
                """INSERT INTO work_team_nodes (plan_id,task_id,kind,round,summary)
                VALUES (?,?,'EXECUTE',1,'orchard calibrated')""",
                (plan, task),
            )
            conn.execute(
                "UPDATE work_stage_steps SET state='COMPLETED',run_id=? WHERE plan_id=?",
                (run_id, plan),
            )
        encoded.clear()
        assert service.shared_context(work_id, QUERY)["items"] == []
        assert (
            retrieval.retrieve(
                service.conn, work_id, QUERY.input, 1, team_id=str(uuid4())
            )["items"]
            == []
        )
        other_id = service.work.create(
            CreateWork(
                request_id=uuid4(),
                owner="Someone else",
                title="Foreign Work",
                requirement="Orchard unrelated",
            )
        )["work_id"]
        _share(service, other_id)
        assert (
            retrieval.retrieve(service.conn, other_id, QUERY.input, 1, team_id=plan)[
                "items"
            ]
            == []
        )
        with pytest.raises(WorkError, match="STAGE_PLAN_NOT_FOUND"):
            service.shared_context(other_id, QUERY, team_id=plan)
        result = service.shared_context(work_id, QUERY, team_id=plan)
        assert result["items"][0]["ref"] == {
            "kind": "handoff",
            "ref_id": run_id,
            "version": None,
        }
        assert result["items"][0]["body"] == "orchard calibrated"
        assert encoded == ["Listen\norchard calibrated"]
        with service.db.transaction() as conn:
            conn.execute(
                "UPDATE work_stage_plans SET state='COMPLETED' WHERE id=?", (plan,)
            )
            vector_index.collect_vectors(conn)
            assert not conn.execute(
                "SELECT 1 FROM work_context_vectors WHERE team_id=?", (plan,)
            ).fetchone()
            assert (
                conn.execute(
                    "SELECT summary FROM work_team_nodes WHERE plan_id=?", (plan,)
                ).fetchone()[0]
                == "orchard calibrated"
            )
            assert _count(conn, work_id) == 1
        with pytest.raises(WorkError, match="TEAM_NOT_FOUND"):
            service.shared_context(work_id, QUERY, team_id=plan)
        assert (
            retrieval.retrieve(service.conn, work_id, QUERY.input, 1, team_id=plan)[
                "items"
            ]
            == []
        )


def test_real_model_reuses_persisted_vectors_after_state_reopens(tmp_path):
    pytest.importorskip("onnxruntime")
    pytest.importorskip("tokenizers")
    db = StateDB(tmp_path / "model.db")
    db.connect()
    try:
        service = ExecutionService(db, None)
        work_id = service.work.create(
            CreateWork(
                request_id=uuid4(),
                title="声音",
                owner="Test",
                requirement="字幕、音轨与转场",
            )
        )["work_id"]
        _task(service, work_id, "片尾现场声音在第十一秒淡出，两秒后完全静音。")
        _share(service, work_id)
        query = ContextPreview(
            input="片尾现场声音在什么时候淡出？", requirement_version=1
        )
        initial = service.shared_context(work_id, query)
        assert initial["items"][0]["body"].startswith("片尾现场声音")
        assert _count(service.conn, work_id) == 2
        db.close()
        db.connect()
        service = ExecutionService(db, None)
        writes = service.conn.total_changes
        assert service.shared_context(work_id, query)["items"] == initial["items"]
        assert service.conn.total_changes == writes
    finally:
        db.close()
