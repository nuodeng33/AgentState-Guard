"""Regression checks for Work-scoped evidence, consent, and parallel reservations."""
import json
from uuid import uuid4

from agentguard.execution.models import ContextPreview, StartRun, WorkSharing
from agentguard.recovery.scope_concurrency import active_run_conflict, conflict_reason
from agentguard.work import retrieval
from agentguard.work.models import (
    CreateWork,
    ReviseRequirement,
    SaveArtifact,
    WriteTask,
)
from tests.test_execution_failures import ready_session

pytest_plugins = ("tests.test_execution_core",)


def set_sharing(service, work_id, enabled):
    return service.set_sharing(work_id, WorkSharing(
        request_id=uuid4(), expected_revision=service.work.get(work_id)["revision"], enabled=enabled,
    ))


def test_historical_and_current_context_are_local_to_work(setup, monkeypatch):
    work_id = setup["work_id"]
    with setup["runtime"].service() as service:
        service.work.create(CreateWork(request_id=uuid4(), title="Other", owner="Local", requirement="PRIVATE OTHER WORK"))
        service.work.revise(work_id, ReviseRequirement(request_id=uuid4(), body="Current brief", expected_revision=1))
        service.work.save_artifact(work_id, SaveArtifact(request_id=uuid4(), requirement_version=1,
            title="Historical evidence", body="Earlier candidate", expected_revision=2))
        service.work.write_task(work_id, WriteTask(request_id=uuid4(), title="Listen on headphones",
            body="Check the cue", expected_revision=3))
        args = ContextPreview(requirement_version=2, input="Earlier candidate")
        assert service.shared_context(work_id, args)["status"] == "OFF"
        set_sharing(service, work_id, True)
        def score(texts, query, **_):
            assert not any("PRIVATE OTHER WORK" in text for text in texts)
            return [0.99 if "Earlier candidate" in text else 0.8 for text in texts]
        monkeypatch.setattr(retrieval, "_similarities", score)
        value = service.shared_context(work_id, args)
        found = next(item for item in value['items'] if item['ref']['kind'] == 'artifact')
        assert found['historical'] and found['requirement_version'] == 1 and found['ref']['version'] == 1
        assert found['body'] == 'Earlier candidate'
        assert value['progress'] == []
        def unavailable(texts, query, **_):
            raise ImportError('private loader error')
        monkeypatch.setattr(retrieval, "_similarities", unavailable)
        degraded = service.shared_context(work_id, args)
        assert degraded['status'] == 'UNAVAILABLE' and degraded['items'] == []
        assert 'private loader error' not in str(degraded)


def test_revoked_grant_cannot_send_a_prepared_run_even_after_reenable(setup, monkeypatch):
    session = ready_session(setup)
    runtime, work_id = setup['runtime'], setup['work_id']
    monkeypatch.setattr(retrieval, '_similarities', lambda texts, query, **_: [1.0] * len(texts))
    with runtime.service() as service:
        set_sharing(service, work_id, True)
        command = StartRun(request_id=uuid4(), expected_revision=session['revision'], requirement_version=1, input='Review the brief')
        run = service.start_run(work_id, session['id'], command)
        assert service.start_run(work_id, session['id'], command) == run
        frozen = service.run(work_id, session['id'], run['run_id'])['input']['shared_context']
        assert frozen['items'] and frozen['grant_revision'] > 0
        set_sharing(service, work_id, False)
        set_sharing(service, work_id, True)
    runtime._dispatch(session['id'], run['run_id'])
    with runtime.service() as service:
        failed = service.run(work_id, session['id'], run['run_id'])
        assert failed['state'] == 'FAILED' and failed['reason_code'] == 'WORK_CONTEXT_GRANT_CHANGED'
        assert failed['dispatch_state'] == 'NOT_SENT' and setup['owner']['sends'] == 0


def test_preview_is_a_work_local_read_and_requires_current_requirement(setup, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agentguard.api.execution import execution_router

    runtime, work_id = setup['runtime'], setup['work_id']
    with runtime.service() as service:
        other = service.work.create(CreateWork(request_id=uuid4(), title='Foreign', owner='Owner', requirement='PRIVATE'))
        set_sharing(service, work_id, True)
    monkeypatch.setattr(retrieval, '_similarities', lambda texts, query, **_: [1.0] * len(texts))
    app = FastAPI()
    app.include_router(execution_router(runtime))
    with TestClient(app) as client:
        route = '/api/v1/works/' + work_id + '/context-preview'
        payload = {'input': 'Check requirement', 'requirement_version': 1}
        response = client.post(route, json=payload)
        assert response.status_code == 200
        assert response.json()['items'][0]['ref']['ref_id'] == work_id
        assert 'PRIVATE' not in response.text
        stale = client.post(route, json={**payload, 'requirement_version': 2})
        assert stale.status_code == 409 and stale.json()['reason_code'] == 'WORK_REQUIREMENT_CHANGED'
        assert client.post(route.replace(work_id, other['work_id']), json=payload).json()['status'] == 'OFF'
    with runtime.journal() as service:
        assert service.conn.execute('SELECT COUNT(*) FROM work_runs').fetchone() == (0,)


def test_shared_progress_uses_recorded_states_without_prompts(setup, monkeypatch):
    session = ready_session(setup)
    with setup['runtime'].service() as service:
        work_id = setup['work_id']
        command = StartRun(request_id=uuid4(), expected_revision=session['revision'], requirement_version=1, input='Private dispatch wording')
        run = service.start_run(work_id, session['id'], command)
        set_sharing(service, work_id, True)
        monkeypatch.setattr(retrieval, '_similarities', lambda texts, query, **_: [1.0] * len(texts))
        progress = service.shared_context(work_id, ContextPreview(input='Progress', requirement_version=1))['progress']
        assert len(progress) == 1 and progress[0]['run_id'] == run['run_id'] and progress[0]['state'] == 'QUEUED'
        assert 'Private dispatch wording' not in json.dumps(progress)

        set_sharing(service, work_id, False)
        with service.db.transaction() as conn:
            conn.execute("UPDATE work_runs SET state='COMPLETED' WHERE id=?", (run['run_id'],))
        overview = service.execution_summary(work_id)
        assert not overview['items'] and not overview['counts']
        assert len(overview['recent']) == 1 and overview['recent'][0]['id'] == run['run_id']
        assert overview['recent'][0]['state'] == 'COMPLETED'
        assert 'Private dispatch wording' not in json.dumps(overview)


def test_pending_retrieval_stays_frozen_and_revoked_grant_holds_it(setup, monkeypatch):
    from tests.test_pending_instructions import boot, pending_read, queue, wait_for

    session, predecessor, providers = boot(setup)
    monkeypatch.setattr(retrieval, '_similarities', lambda texts, query, **_: [1.0] * len(texts))
    runtime, work_id = setup['runtime'], setup['work_id']
    with runtime.service() as service:
        set_sharing(service, work_id, True)
    _, receipt = queue(setup, session['id'], predecessor)
    with runtime.service() as service:
        frozen = json.loads(service._pending_row(receipt['pending_id'])['snapshot_json'])['shared_context']
        assert frozen['items'] and frozen['progress'][0]['run_id'] == predecessor
        set_sharing(service, work_id, False)
    providers[0].finish()
    held = wait_for(lambda: pending_read(setup, session['id']), lambda item: item['state'] == 'HELD')
    assert held['reason_code'] == 'WORK_CONTEXT_GRANT_CHANGED'
    assert setup['owner']['sends'] == 1


def _place(chain, domain='NATIVE'):
    return {'domain': domain, 'kind': 'LOCAL_DRIVE' if domain == 'NATIVE' else 'LOCAL_FS',
            'disk': {'dev': 3, 'ino': 44}, 'chain': [{'dev': 2, 'ino': i} for i in chain]}


def test_parallel_physical_reservations_include_other_work_and_unknown_runs(setup, monkeypatch):
    session = ready_session(setup)
    with setup['runtime'].service() as service:
        scope = setup['scope_id']
        a = _place([4,3,2,1])
        monkeypatch.setattr(service.domains, 'execution_location', lambda binding: a)
        cmd = StartRun(request_id=uuid4(), expected_revision=session['revision'], requirement_version=1,input='Prepare')
        run_id = service.start_run(setup['work_id'], session['id'], cmd)['run_id']
        with service.db.transaction() as conn:
            assert active_run_conflict(conn, scope, a) == 'EXECUTION_WRITER_BUSY'
            assert active_run_conflict(conn, 'alias', _place([7,4,3,2,1])) == 'EXECUTION_WRITER_BUSY'
            assert active_run_conflict(conn, 'distinct', _place([6,5,2,1])) is None
            assert active_run_conflict(conn, 'distro', _place([9,8,1], 'WSL')) is None
            assert active_run_conflict(conn, 'unverified-mount', {}) == 'EXECUTION_SCOPE_CONFLICT_UNVERIFIED'
            conn.execute("UPDATE work_runs SET state='UNCERTAIN' WHERE id=?", (run_id,))
            assert active_run_conflict(conn, 'alias', a) == 'EXECUTION_WRITER_BUSY'
        assert conflict_reason({}, a) == 'EXECUTION_SCOPE_CONFLICT_UNVERIFIED'
