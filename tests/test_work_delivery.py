"""Version-bound delivery and provenance using real Work/protection persistence."""

from uuid import uuid4

import pytest

from agentguard.execution.models import ContextRef, StartRun
from agentguard.work.delivery import (
    AcceptSubmission,
    CreateSubmission,
    DeliveryService,
    ReviewSubmission,
    SaveRunArtifact,
)
from agentguard.work.models import CreateWork, ReviseRequirement, SaveArtifact
from agentguard.work.service import WorkError
from tests.test_execution_core import create_session, wait_for

pytest_plugins = ['tests.test_execution_core']


def finished(setup):
    runtime = setup['runtime']
    runtime.start()
    wait_for(lambda: runtime.accepting, bool)
    session = create_session(setup)
    with runtime.service() as service:
        run_id = service.start_run(setup['work_id'], session['id'], StartRun(request_id=uuid4(),
            expected_revision=session['revision'], requirement_version=1, input='Do work'))['run_id']
    runtime.notify()
    def read():
        with runtime.journal() as service:
            return service.one('work_runs', run_id)
    wait_for(read, lambda row: row['state'] == 'COMPLETED')
    return session, run_id


def test_output_promotion_submission_review_acceptance_and_changed_requirement(setup):
    session, run_id = finished(setup)
    work_id = setup['work_id']
    with setup['runtime'].service() as service:
        delivery = DeliveryService(service)
        artifact_command = SaveRunArtifact(request_id=uuid4(), expected_revision=2, title='Actual output')
        artifact = delivery.save_output(work_id, session['id'], run_id, artifact_command)
        assert delivery.save_output(work_id, session['id'], run_id, artifact_command) == artifact
        saved = service.work.artifact(work_id, artifact['artifact_id'], 1)
        assert saved['body'] == 'samesame'
        assert saved['source'] == 'AGENT_RUN' and saved['source_run_id'] == run_id
        assert saved['source_session_id'] == session['id']
        run = service.run(work_id, session['id'], run_id)
        submit_command = CreateSubmission(request_id=uuid4(), expected_revision=artifact['revision'], requirement_version=1,
            run_id=run_id, responsibility='Implementer', artifact_refs=[{'artifact_id': artifact['artifact_id'], 'version': 1}],
            file_refs=[{'scope_id': setup['scope_id'], 'version_id': run['file_result']['version_id']}])
        submission = delivery.submit(work_id, submit_command)
        assert delivery.submit(work_id, submit_command) == submission
        review = delivery.decide(work_id, submission['submission_id'], ReviewSubmission(request_id=uuid4(),
            expected_revision=submission['revision'], decision='CHANGES_REQUESTED', body='More verification needed', reviewer='Reviewer'))
        saved_review = service.work.review(work_id, review['review_id'])
        assert saved_review['refs'] == delivery.submissions(work_id)['items'][0]['refs']
        assert saved_review['refs']['files'][0]['version_id'] == run['file_result']['version_id']
        assert saved_review['refs']['files'][0]['digest']
        ref = ContextRef(kind='review', ref_id=review['review_id'])
        contexts, versions = service._contexts(work_id, [ref])
        assert contexts == [{'ref': ref.model_dump(mode='json'), 'body': saved_review['body']}]
        assert versions == []
        facts, _ = service._pending_semantics(
            service.one('work_sessions', session['id'], work_id), 1, [ref.model_dump(mode='json')],
        )
        assert facts['context_versions'] == [[ref.model_dump(mode='json'), saved_review['body']]]
        with pytest.raises(WorkError, match='CONTEXT_NOT_IN_WORK'):
            service._contexts(str(uuid4()), [ref])
        accept_command = AcceptSubmission(request_id=uuid4(), expected_revision=review['revision'], decision='ACCEPTED', basis='Inspected fixed version', owner='Owner')
        with pytest.raises(WorkError, match='SUBMISSION_APPROVED_REVIEW_REQUIRED'):
            delivery.decide(work_id, submission['submission_id'], accept_command, acceptance=True)
        approved = delivery.decide(work_id, submission['submission_id'], ReviewSubmission(request_id=uuid4(),
            expected_revision=review['revision'], decision='APPROVED', reviewer='Reviewer', body='Verified again'))
        accept_command = accept_command.model_copy(update={'expected_revision': approved['revision']})
        acceptance = delivery.decide(work_id, submission['submission_id'], accept_command, acceptance=True)
        assert delivery.decide(work_id, submission['submission_id'], accept_command, acceptance=True) == acceptance
        record = delivery.submissions(work_id)['items'][0]['acceptances'][0]
        assert record['decision'] == 'ACCEPTED'
        assert record['approved_review_id'] == approved['review_id']
        dependency = service.conn.execute("SELECT 1 FROM protection_version_dependencies WHERE owner_kind='submission' AND owner_id=? AND version_id=?",
                                          (submission['submission_id'], run['file_result']['version_id'])).fetchone()
        assert dependency
        revision = service.work.revise(work_id, ReviseRequirement(request_id=uuid4(), expected_revision=acceptance['revision'], body='New requirement'))['revision']
        current = delivery.submissions(work_id)['items'][0]
        assert not current['current_requirement']
        assert current['acceptances'][0]['decision'] == 'ACCEPTED'
        with pytest.raises(WorkError, match='WORK_REQUIREMENT_CHANGED'):
            delivery.decide(work_id, submission['submission_id'], AcceptSubmission(request_id=uuid4(), expected_revision=revision,
                decision='ACCEPTED', basis='Should be refused', owner='Owner'), acceptance=True)


def test_acceptance_uses_latest_review_of_exact_submission(setup):
    work_id = setup['work_id']
    with setup['runtime'].service() as service:
        delivery = DeliveryService(service)
        manual = service.work.save_artifact(work_id, SaveArtifact(request_id=uuid4(), expected_revision=1,
            requirement_version=1, title='Cut', body='First cut'))
        def submit():
            return delivery.submit(work_id, CreateSubmission(request_id=uuid4(),
                expected_revision=service.work.get(work_id)['revision'], requirement_version=1, responsibility='Author',
                artifact_refs=[{'artifact_id': manual['artifact_id'], 'version': 1}]))['submission_id']
        def review(target, decision):
            return delivery.decide(work_id, target, ReviewSubmission(request_id=uuid4(),
                expected_revision=service.work.get(work_id)['revision'], decision=decision, reviewer='Reviewer', body='Feedback'))
        def accept(target):
            return delivery.decide(work_id, target, AcceptSubmission(request_id=uuid4(),
                expected_revision=service.work.get(work_id)['revision'], decision='ACCEPTED', owner='Owner', basis='Verified'), acceptance=True)
        first = submit()
        with pytest.raises(WorkError, match='SUBMISSION_APPROVED_REVIEW_REQUIRED'):
            accept(first)
        review(first, 'APPROVED')
        review(first, 'CHANGES_REQUESTED')
        with pytest.raises(WorkError, match='SUBMISSION_APPROVED_REVIEW_REQUIRED'):
            accept(first)
        review(first, 'APPROVED')
        second = submit()
        with pytest.raises(WorkError, match='SUBMISSION_APPROVED_REVIEW_REQUIRED'):
            accept(second)
        assert len(delivery.submissions(work_id)['items'][0]['acceptances']) == 0


def test_user_edited_output_and_manual_artifact_are_distinct(setup):
    session, run_id = finished(setup)
    with setup['runtime'].service() as service:
        delivery = DeliveryService(service)
        promoted = delivery.save_output(setup['work_id'], session['id'], run_id,
            SaveRunArtifact(request_id=uuid4(), expected_revision=2, title='Edited output', body='User correction'))
        artifact = service.work.artifact(setup['work_id'], promoted['artifact_id'], 1)
        assert artifact['source'] == 'USER_EDITED_RUN_OUTPUT'
        assert artifact['source_session_id'] == session['id']
        assert artifact['source_events']
        manual = service.work.save_artifact(setup['work_id'], SaveArtifact(request_id=uuid4(), expected_revision=promoted['revision'],
            requirement_version=1, title='Human note', body='Hand written'))
        manual_artifact = service.work.artifact(setup['work_id'], manual['artifact_id'], 1)
        assert manual_artifact['source'] == 'MANUAL'
        assert manual_artifact['source_session_id'] is None
        revision = SaveRunArtifact(request_id=uuid4(), expected_revision=manual['revision'],
                                   artifact_id=manual['artifact_id'], title='Revised human note')
        updated = delivery.save_output(setup['work_id'], session['id'], run_id, revision)
        assert updated['artifact_id'] == manual['artifact_id'] and updated['version'] == 2
        assert delivery.save_output(setup['work_id'], session['id'], run_id, revision) == updated
        assert service.work.artifact(setup['work_id'], manual['artifact_id'], 1)['source'] == 'MANUAL'
        assert service.work.artifact(setup['work_id'], manual['artifact_id'], 2)['source_run_id'] == run_id


def test_unresolved_or_cross_work_source_keeps_the_artifact_readable(setup):
    _, run_id = finished(setup)
    work_id = setup['work_id']
    with setup['runtime'].service() as service:
        other_work_id = service.work.create(CreateWork(
            request_id=uuid4(), title='Other work', owner='Owner', requirement='Keep its records separate',
        ))['work_id']
        cases = [
            (work_id, 'AGENT_RUN', str(uuid4())),
            (other_work_id, 'AGENT_RUN', run_id),
            (work_id, 'MANUAL', run_id),
        ]
        with service.db.transaction() as conn:
            artifacts = [
                (target_work, source, source_run, service.work._store_artifact(
                    conn, target_work, None, 'Historical output', 'Saved body', 1,
                    '2026-01-01T00:00:00Z', source=source, source_run_id=source_run,
                ))
                for target_work, source, source_run in cases
            ]
        for target_work, source, source_run, (artifact_id, version) in artifacts:
            read = service.work.artifact(target_work, artifact_id, version)
            assert read['body'] == 'Saved body'
            assert read['source'] == source
            assert read['source_run_id'] == source_run
            assert read['source_session_id'] is None


def test_delivery_cannot_use_wrong_work_or_invalid_versions(setup):
    session, run_id = finished(setup)
    with setup['runtime'].service() as service:
        delivery = DeliveryService(service)
        with pytest.raises(WorkError, match='SUBMISSION_EMPTY'):
            delivery.submit(setup['work_id'], CreateSubmission(request_id=uuid4(), expected_revision=2, requirement_version=1, responsibility='Owner'))
        with pytest.raises(WorkError, match='SUBMISSION_ARTIFACT_NOT_FOUND'):
            delivery.submit(setup['work_id'], CreateSubmission(request_id=uuid4(), expected_revision=2, requirement_version=1,
                responsibility='Owner', artifact_refs=[{'artifact_id': uuid4(), 'version': 1}]))
        with pytest.raises(WorkError, match='RUN_OUTPUT_SELECTION_INVALID'):
            delivery.save_output(setup['work_id'], session['id'], run_id, SaveRunArtifact(request_id=uuid4(),
                expected_revision=2, title='Bad selection', event_seqs=[1, 1]))


def test_unsubmitted_expired_history_is_summary_and_control_evidence_survives(setup):
    session, run_id = finished(setup)
    with setup['runtime'].service() as service:
        with service.db.transaction() as conn:
            conn.execute("UPDATE work_runs SET completed_at='2020-01-01T00:00:00+00:00' WHERE id=?", (run_id,))
            service.collect()
        run = service.run(setup['work_id'], session['id'], run_id)
        assert run['history_status'] == 'SUMMARY_ONLY' and 'input' not in run
        events = service.events(setup['work_id'], run_id)
        assert events['history_status'] == 'SUMMARY_ONLY'
        assert any(event['type'] == 'RUN_COMPLETED' for event in events['items'])
        assert not any(event['type'] == 'TEXT' for event in events['items'])
        assert service.conn.execute('SELECT input_json FROM work_runs WHERE id=?', (run_id,)).fetchone()[0] == '{}'


def test_submitted_run_is_not_pruned(setup):
    session, run_id = finished(setup)
    with setup['runtime'].service() as service:
        run = service.run(setup['work_id'], session['id'], run_id)
        DeliveryService(service).submit(setup['work_id'], CreateSubmission(request_id=uuid4(), expected_revision=2, requirement_version=1,
            run_id=run_id, responsibility='Owner', file_refs=[{'scope_id': setup['scope_id'], 'version_id': run['file_result']['version_id']}]))
        with service.db.transaction() as conn:
            conn.execute("UPDATE work_runs SET completed_at='2020-01-01T00:00:00+00:00' WHERE id=?", (run_id,))
            service.collect()
        assert service.one('work_runs', run_id)['history_status'] == 'FULL'


@pytest.mark.parametrize('submitted', [False, True])
def test_artifact_origin_survives_retention_even_without_submission_run_reference(setup, submitted):
    session, run_id = finished(setup)
    with setup['runtime'].service() as service:
        delivery = DeliveryService(service)
        artifact = delivery.save_output(setup['work_id'], session['id'], run_id,
            SaveRunArtifact(request_id=uuid4(), expected_revision=2, title='Retained output'))
        if submitted:
            delivery.submit(setup['work_id'], CreateSubmission(request_id=uuid4(), expected_revision=artifact['revision'],
                requirement_version=1, responsibility='Owner',
                artifact_refs=[{'artifact_id': artifact['artifact_id'], 'version': artifact['version']}]))
        with service.db.transaction() as conn:
            conn.execute("UPDATE work_runs SET completed_at='2020-01-01T00:00:00+00:00' WHERE id=?", (run_id,))
            service.collect()
        assert service.one('work_runs', run_id)['history_status'] == 'FULL'
        assert any(event['type'] == 'TEXT' for event in service.events(setup['work_id'], run_id)['items'])
        assert service.conn.execute("SELECT 1 FROM protection_version_dependencies WHERE owner_kind='run' AND owner_id=?",
                                    (run_id,)).fetchone()
