"""Use disposable Work bindings and simulated app-server/ACP replies only."""

import json
from uuid import uuid4

import psutil
import pytest

from agentguard.discovery.application_probe import probe_entry
from agentguard.discovery.catalog import record_sessions
from agentguard.execution import dsh
from agentguard.execution.models import CreateSession, StartRun
from agentguard.execution.providers import CodexProvider, DshTextProvider, ProviderError
from agentguard.execution.scope_readiness import issue_proof
from agentguard.execution.targets import native_target, verify_client
from agentguard.work.service import WorkError
from tests.test_execution_providers import FakeRpc, codex_rpc
from tests.test_execution_scope import selection

pytest_plugins = ("tests.test_execution_core",)


def member(svc, setup, mode="NEW", binding=None, provider="CODEX"):
    app = svc.catalog._save_application(
        "local", probe_entry(psutil.Process().exe()), registered=True
    )
    with svc.db.transaction() as conn:
        conn.execute(
            "UPDATE discovery_applications SET metadata_json=json_set(metadata_json,'$.provider',?) WHERE id=?",
            (provider, app),
        )
    command = CreateSession(
        request_id=uuid4(),
        expected_revision=svc.work.get(setup["work_id"])["revision"],
        mode=mode,
        binding_id=binding,
        nickname="Same name",
        control_consent=True,
        application_id=app,
        scope_id=setup["scope_id"],
        store_id=dsh.STORE if provider == dsh.PROVIDER else setup["store_id"],
        read_only=provider == dsh.PROVIDER,
    )
    sid = svc.create_session(setup["work_id"], command)["session_id"]
    return svc.one("work_sessions", sid)


@pytest.mark.parametrize("mode", ["CONTINUE", "FORK"])
def test_import_uses_the_exact_original_thread_once_then_pins_its_result(setup, mode):
    with setup["runtime"].service() as svc:
        original = record_sessions(
            svc.db,
            "local",
            {
                "provider": "CODEX",
                "status": "AVAILABLE",
                "store_id": setup["store_id"],
                "sessions": [
                    {"session_id": "original", "cwd": str(setup["workspace"])}
                ],
            },
        )
        row = member(svc, setup, mode, original["sessions"][0]["binding_id"])
        assert native_target(svc, row, connecting=True) == "original"
        target = "fork" if mode == "FORK" else "original"
        svc.session_ready(row["id"], target, str(uuid4()), {"send": True})
        ready = svc.one("work_sessions", row["id"])
        assert native_target(svc, ready) == target
        assert (
            native_target(svc, {**ready, "mode": "CONTINUE"}, connecting=True) == target
        )
        with svc.db.transaction() as conn:
            conn.execute(
                "UPDATE protection_sessions SET metadata_json=json_set(metadata_json,'$.cwd',?) WHERE id=?",
                (str(setup["workspace"] / "sibling"), ready["binding_id"]),
            )
        with pytest.raises(WorkError, match="SESSION_WORKSPACE_MISMATCH"):
            native_target(svc, ready)


def test_same_name_and_same_work_do_not_make_two_threads_interchangeable(setup):
    with setup["runtime"].service() as svc:
        a, b = member(svc, setup), member(svc, setup)
        for row, native in ((a, "one"), (b, "two")):
            assert native_target(svc, row, connecting=True) is None
            svc.session_ready(row["id"], native, str(uuid4()), {"send": True})
        a, b = (svc.one("work_sessions", row["id"]) for row in (a, b))
        assert a["nickname"] == b["nickname"]
        assert native_target(svc, a) == "one" and native_target(svc, b) == "two"
        for altered in (
            {"native_session_id": "two"},
            {"native_session_id": "two", "binding_id": b["binding_id"]},
            {"work_id": str(uuid4())},
        ):
            with pytest.raises(
                WorkError, match="EXECUTION_PROVIDER_SESSION_ID_MISMATCH"
            ):
                native_target(svc, {**a, **altered})


def test_mismatched_source_program_scope_and_store_fail_before_wake(setup):
    with setup["runtime"].service() as svc:
        row = member(svc, setup)
        for key in ("source_id", "application_id", "scope_id", "store_id"):
            with pytest.raises(WorkError, match="IDENTITY_CHANGED"):
                native_target(svc, {**row, key: "other"}, connecting=True)
        with svc.db.transaction() as conn:
            conn.execute(
                "UPDATE discovery_session_stores SET metadata_json=json_set(metadata_json,'$.identity','replaced') WHERE id=?",
                (row["store_id"],),
            )
        with pytest.raises(WorkError, match="EXECUTION_STORE_IDENTITY_CHANGED"):
            native_target(svc, row, connecting=True)


def test_discovery_of_claude_does_not_launch_a_different_adapter(setup):
    with setup["runtime"].service() as svc:
        with pytest.raises(WorkError, match="EXECUTION_PROVIDER_UNSUPPORTED"):
            member(svc, setup, provider="CLAUDE")
        assert not svc.sessions(setup["work_id"])["items"]


def test_live_process_inventory_preserves_the_registered_launch_target(
    setup, monkeypatch
):
    """A native process can lack an interpreter entry while a team waits to wake."""
    from agentguard.discovery import signatures

    with setup["runtime"].service() as svc:
        row = member(svc, setup)
        identity = json.loads(row["identity_json"])
        path = identity["entry_path"]
        monkeypatch.setattr(signatures, "classify_metadata", lambda *_: ("CODEX", None))
        app = svc.catalog._save_application(
            "local",
            {"path": path, "entry_path": None},
            instances=[{"provider": "CODEX"}],
        )
        assert app == row["application_id"]
        assert native_target(svc, row, connecting=True) is None
        assert (
            svc.validate_selection(
                app, row["store_id"], row["scope_id"], expected=identity
            )["identity"]
            == identity
        )
        svc.session_ready(row["id"], "thread-one", str(uuid4()), {"send": True})
        active = svc.one("work_sessions", row["id"])
        assert native_target(svc, active) == "thread-one"
        for field in ("path", "entry_path"):
            with svc.db.transaction() as conn:
                conn.execute(
                    "UPDATE discovery_applications SET metadata_json=json_set(metadata_json,?,?) WHERE id=?",
                    ("$." + field, path + ".other", app),
                )
            with pytest.raises(WorkError, match="EXECUTION_IDENTITY_CHANGED"):
                native_target(svc, active)
            svc.catalog._save_application(
                "local", {"path": path, "entry_path": None}, instances=[]
            )
        with svc.db.transaction() as conn:
            conn.execute(
                "UPDATE discovery_applications SET path=? WHERE id=?",
                (path + ".other", app),
            )
        with pytest.raises(WorkError, match="EXECUTION_IDENTITY_CHANGED"):
            native_target(svc, active)


def test_dsh_requires_the_internal_text_only_store_and_acknowledged_handle(
    setup, monkeypatch
):
    monkeypatch.setattr(dsh, "verified_program", lambda _entry: ["fixture"])
    monkeypatch.setattr(dsh, "DshTextProcess", FakeRpc)
    with setup["runtime"].service() as svc:
        row = member(svc, setup, provider=dsh.PROVIDER)
        assert native_target(svc, row, connecting=True) is None
        for altered in (
            {"store_id": setup["store_id"]},
            {"mode": "FORK"},
            {"mode": "CONTINUE"},
        ):
            with pytest.raises(WorkError, match="DSH_TEXT_REVIEW_ONLY"):
                native_target(svc, {**row, **altered}, connecting=True)
        rpc = FakeRpc(
            {
                "initialize": {
                    "protocolVersion": 1,
                    "agentInfo": {"name": "deepseek-harness-acp"},
                },
                "session/new": {"sessionId": "reviewer"},
            }
        )
        rpc.pid = psutil.Process().pid
        provider = DshTextProvider(rpc)
        capabilities = provider.initialize()
        verify_client(provider, row, None, service=svc)
        provider.create_session(str(setup["workspace"]), read_only=True)
        svc.session_ready(row["id"], "reviewer", str(uuid4()), capabilities)
        ready = svc.one("work_sessions", row["id"])
        assert (
            native_target(svc, {**ready, "mode": "CONTINUE"}, connecting=True)
            == "reviewer"
        )
        verify_client(provider, ready, "reviewer", service=svc, dispatch_run="check")
        with pytest.raises(WorkError, match="SESSION_ID_MISMATCH"):
            verify_client(
                provider, ready, "unrelated", service=svc, dispatch_run="check"
            )
        assert [method for method, _ in rpc.calls] == ["initialize", "session/new"]


def test_wsl_requires_its_own_scope_receipt_home_and_case_sensitive_cwd():
    values = selection.__wrapped__()
    identity = values[0]
    row = {
        "source_id": "wsl-test",
        "provider": "CODEX",
        "identity_json": json.dumps(identity),
    }
    rpc = FakeRpc(
        {
            "thread/read": {
                "thread": {"id": "correct", "cwd": "/work", "status": {"type": "idle"}}
            }
        }
    )
    client = CodexProvider(rpc, scope_proof=issue_proof(*values))
    client.reported_home = identity["store_path"]
    verify_client(client, row, "correct")
    client.reported_home = "/home/user/Store"
    with pytest.raises(WorkError, match="EXECUTION_STORE_IDENTITY_CHANGED"):
        verify_client(client, row, "correct")
    client.reported_home = identity["store_path"]
    rpc.results["thread/read"]["thread"]["cwd"] = "/Work"
    with pytest.raises(WorkError, match="SESSION_WORKSPACE_MISMATCH"):
        verify_client(client, row, "correct")
    altered = {
        **row,
        "identity_json": json.dumps({**identity, "entry_path": "/other/codex"}),
    }
    with pytest.raises(WorkError, match="EXECUTION_SCOPE_PROOF_INVALID"):
        verify_client(client, altered, "correct")


@pytest.mark.parametrize(
    "existing",
    [
        {"turns": [{"id": "old"}]},
        {"forkedFromId": "old"},
        {"parentThreadId": "old"},
        {"attachedToThreadId": "old"},
    ],
)
def test_new_session_cannot_adopt_an_existing_thread(existing):
    rpc = codex_rpc()
    start = rpc.results["thread/start"]
    rpc.results["thread/start"] = lambda args: {
        **start(args),
        "thread": {"id": "thread-1", **existing},
    }
    provider = CodexProvider(rpc)
    provider.initialize()
    with pytest.raises(ProviderError, match="EXECUTION_PROVIDER_SESSION_ID_MISMATCH"):
        provider.create_session("/repo")
    assert not provider._sessions


def test_new_session_rejects_reused_archived_id_before_setting_a_name(setup):
    runtime = setup["runtime"]
    with runtime.service() as svc:
        first = member(svc, setup)
        svc.session_ready(first["id"], "thread-1", str(uuid4()), {"send": True})
        svc.session_state(first["id"], "ARCHIVED", "SESSION_ARCHIVED")
        other = member(svc, setup)
        rpc = codex_rpc()
        rpc.pid = psutil.Process().pid
        rpc.results["initialize"]["codexHome"] = json.loads(other["identity_json"])[
            "store_path"
        ]
        runtime.provider_factory = lambda session, event: CodexProvider(
            rpc, on_event=event
        )
        runtime._connect(other["id"])
        row = svc.one("work_sessions", other["id"])
        assert row["reason_code"] == "EXECUTION_PROVIDER_SESSION_ID_MISMATCH"
        assert not row["native_session_id"]
        assert not {"thread/read", "thread/name/set", "turn/start"}.intersection(
            dict(rpc.calls)
        )


def test_extra_native_turn_blocks_both_resume_and_queued_dispatch_before_send(setup):
    runtime = setup["runtime"]
    with runtime.service() as svc:
        row = member(svc, setup)
        identity = json.loads(row["identity_json"])
        rpc = codex_rpc()
        rpc.pid = psutil.Process().pid
        rpc.results["thread/name/set"] = {}
        rpc.results["initialize"]["codexHome"] = identity["store_path"]
        rpc.results["thread/read"] = {
            "thread": {
                "id": "thread-1",
                "cwd": str(setup["workspace"]),
                "status": {"type": "idle"},
            }
        }
        runtime.provider_factory = lambda session, event: CodexProvider(
            rpc, on_event=event
        )
        runtime._connect(row["id"])
        session = svc.one("work_sessions", row["id"])
        assert session["state"] == "READY", session["reason_code"]
        cid = session["native_session_id"]
        provider = runtime.channels[row["id"]]["provider"]
        remote = rpc.results["thread/read"]["thread"]
        remote["status"] = {"type": "active"}
        with pytest.raises(WorkError, match="SESSION_BUSY"):
            verify_client(provider, session, cid, service=svc, dispatch_run="first")
        remote["status"] = {"type": "idle"}
        remote["id"] = "other"
        with pytest.raises(WorkError, match="SESSION_ID_MISMATCH"):
            verify_client(provider, session, cid, service=svc, dispatch_run="first")
        remote["id"] = cid

        def start():
            return svc.start_run(
                row["work_id"],
                row["id"],
                StartRun(
                    request_id=uuid4(),
                    expected_revision=svc.one("work_sessions", row["id"])["revision"],
                    requirement_version=1,
                    input="Review draft",
                ),
            )["run_id"]

        first = start()
        rpc.calls.clear()
        # A fresh thread may not have a rollout until its first turn.
        runtime._dispatch(row["id"], first)
        assert rpc.calls[0] == ("thread/read", {"threadId": cid, "includeTurns": False})
        assert [
            m for m, _ in rpc.calls if m in ("turn/start", "thread/turns/list")
        ] == ["turn/start"]
        with svc.db.transaction() as conn:
            conn.execute(
                "UPDATE work_runs SET state='FINALIZING',result_json=? WHERE id=?",
                ('{"status":"completed"}', first),
            )
        runtime._finalize(row["id"], first)
        # A failed Core delivery check must not change the provider receipt.
        with svc.db.transaction() as conn:
            conn.execute("UPDATE work_runs SET state='FAILED' WHERE id=?", (first,))
        rpc.results["thread/turns/list"] = {
            "data": [{"id": "turn-1", "status": "completed"}]
        }
        verify_client(provider, session, cid, service=svc)
        assert rpc.calls[-1][1] == {
            "threadId": cid,
            "itemsView": "notLoaded",
            "sortDirection": "desc",
            "limit": 1,
        }
        rpc.results["thread/turns/list"]["data"][0]["id"] = "later-external-turn"
        with pytest.raises(WorkError, match="CODEX_THREAD_CHANGED"):
            verify_client(provider, session, cid, service=svc)
        second = start()
        runtime._dispatch(row["id"], second)
        blocked = svc.one("work_runs", second)
        assert blocked["reason_code"] == "CODEX_THREAD_CHANGED"
        assert blocked["dispatch_state"] == "NOT_SENT"
        assert sum(m == "turn/start" for m, _ in rpc.calls) == 1
