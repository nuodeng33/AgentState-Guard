"""Only a checked Windows build can run a text-only DeepSeek Harness session."""
from uuid import uuid4

import pytest

from agentguard.execution import dsh
from agentguard.execution.models import CreateSession
from agentguard.execution.providers import DshTextProvider, ProviderError
from agentguard.work.service import WorkError
from tests.test_execution_providers import FakeRpc

pytest_plugins = ('tests.test_execution_core',)


def test_acp_denies_unverified_transport_mcp_host_methods_and_writable_mode(monkeypatch):
    rpc = FakeRpc({'initialize': {'protocolVersion': 1, 'agentInfo': {'name': 'deepseek-harness-acp'},
                                  'agentCapabilities': {'sessionCapabilities': {'resume': {}}}},
                   'session/new': {'sessionId': 'native-1'}, 'session/prompt': {'stopReason': 'end_turn'}})
    with pytest.raises(ProviderError, match='DSH_TEXT_PROFILE_UNVERIFIED'):
        DshTextProvider(rpc)
    monkeypatch.setattr(dsh, 'DshTextProcess', FakeRpc)
    events = []
    provider = DshTextProvider(rpc, events.append)
    capabilities = provider.initialize()
    assert capabilities['read_only_supported'] and not capabilities['write']
    with pytest.raises(ProviderError, match='DSH_TEXT_REVIEW_ONLY'):
        provider.create_session('/review', read_only=False)
    provider.create_session('/review', read_only=True)
    assert rpc.calls[-1] == ('session/new', {'cwd': '/review', 'mcpServers': []})
    for idx, method in enumerate(('session/request_permission', 'fs/write_text_file', 'terminal/create')):
        rpc.on_message({'id': idx, 'method': method, 'params': {'sessionId': 'native-1'}})
        assert rpc.responses[-1]['error']['code'] == -32601
    with pytest.raises(ProviderError, match='SCOPE_MISMATCH'):
        provider.start_turn('native-1', 'Review this text', read_only=False)
    rpc.on_message({'method': 'session/update', 'params': {'sessionId': 'native-1', 'update': {
        'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Checked'}}}})
    assert events[-1]['kind'] == 'output.delta'
    assert provider.start_turn('native-1', 'Review this text', read_only=True)['status'] == 'completed'
    provider.cancel('native-1')
    assert rpc.notifications[-1] == ('session/cancel', {'sessionId': 'native-1'})


def test_profile_verifier_rejects_extra_active_plugin_and_skips_user_environment(tmp_path, monkeypatch):
    credential = tmp_path / 'native-credentials'
    credential.touch()
    monkeypatch.setattr(dsh, 'credential_path', lambda: credential)
    monkeypatch.setattr(dsh, 'verified_program', lambda entry: ['official', '--profile', 'acp'])
    monkeypatch.setenv('NODE_OPTIONS', 'must-never-be-inherited')
    monkeypatch.setenv('DSH_HOME', 'must-never-be-inherited')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'must-never-be-inherited')
    monkeypatch.setenv('SystemRoot', 'C:/Windows')
    seen = []
    def config(argv, env, home):
        seen.append(list(argv))
        assert all(key.upper() not in {'NODE_OPTIONS', 'DEEPSEEK_API_KEY'} for key in env)
        assert env['DSH_HOME'] == str(tmp_path)
        assert any(k.upper() == 'SYSTEMROOT' for k in env)
        return dict.fromkeys(dsh._ALLOWED | {'tool-fs'}, True)
    monkeypatch.setattr(dsh, '_config', config)
    with pytest.raises(RuntimeError, match='DSH_TEXT_PROFILE_UNVERIFIED'):
        dsh._prepare('official', tmp_path, tmp_path/'managed-session')
    assert '--patch' in seen[-1]
    patch = (tmp_path/'asg-text-review.yml').read_text()
    assert 'id: tool-fs\n  disabled: true' in patch
    assert 'provider: deepseek-account' in patch


def test_catalog_admission_and_session_store_are_bound_to_asg(setup, monkeypatch):
    with setup['runtime'].service() as service, service.db.transaction() as conn:
        conn.execute("UPDATE discovery_applications SET metadata_json=json_set(metadata_json,'$.provider',?) WHERE id=?",
                     (dsh.PROVIDER, setup['application_id']))
    with setup['runtime'].service() as service:
        def command(**changes):
            data = {'request_id': uuid4(), 'expected_revision': 1, 'control_consent': True,
                    'application_id': setup['application_id'], 'store_id': dsh.STORE, 'read_only': True,
                    'scope_id': setup['scope_id']}
            return CreateSession(**{**data, **changes})
        assert service.catalog.applications()['items'][0]['managed_execution']['state'] == 'OBSERVATION_ONLY'
        with pytest.raises(WorkError, match='DSH_ASG_STORE_REQUIRED'):
            service.create_session(setup['work_id'], command(store_id=setup['store_id']))
        with pytest.raises(WorkError, match='DSH_TEXT_PROFILE_UNVERIFIED'):
            service.create_session(setup['work_id'], command())
        monkeypatch.setattr(dsh, 'verified_program', lambda _: ['verified'])
        with pytest.raises(WorkError, match='DSH_TEXT_REVIEW_ONLY'):
            service.create_session(setup['work_id'], command(read_only=False))
        with pytest.raises(WorkError, match='DSH_TEXT_REVIEW_ONLY'):
            service.create_session(setup['work_id'], command(mode='CONTINUE', binding_id='external'))
        assert service.create_session(setup['work_id'], command())['state'] == 'CONNECTING'
