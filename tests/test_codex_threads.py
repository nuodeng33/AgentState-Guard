"""Isolated Work DB and directory. Only the stdio peer is simulated."""

import json
from types import SimpleNamespace
from uuid import uuid4

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.execution import execution_router
from agentguard.discovery.application_probe import probe_entry
from agentguard.evidence.ledger import verify_ledger
from agentguard.execution import codex_threads as threads
from agentguard.execution.models import (
    CodexArchive,
    ConnectSession,
    CreateSession,
    SessionMutation,
    StartRun,
    StartTeam,
)
from agentguard.execution.protocol import RpcTimeout
from agentguard.work.service import WorkError

pytest_plugins = ("tests.test_execution_core",)


class LocalCodex:
    def __init__(self, setup):
        self.work = setup["work_id"]
        self.runtime = setup["runtime"]
        self.calls = []
        self.mutations = []
        self.launches = 0
        self.closes = 0
        self.before_write = None
        self.lost_reply = False
        self.pages = [{"data": []}]
        self.on_read = None
        with self.runtime.service() as svc:
            # On Windows the virtualenv launcher is not the running executable.
            process = psutil.Process()
            self.pid = process.pid
            app = svc.catalog._save_application(
                "local", probe_entry(process.exe()), registered=True
            )
            with svc.db.transaction() as conn:
                conn.execute(
                    "UPDATE discovery_applications SET metadata_json=json_set(metadata_json,'$.provider','CODEX') WHERE id=?",
                    (app,),
                )
            self.sid = svc.create_session(
                self.work,
                CreateSession(
                    request_id=uuid4(),
                    expected_revision=1,
                    control_consent=True,
                    application_id=app,
                    store_id=setup["store_id"],
                    scope_id=setup["scope_id"],
                    nickname="编校",
                ),
            )["session_id"]
            self.fresh = svc.one("work_sessions", self.sid)
            self.native = str(uuid4())
            svc.session_ready(self.sid, self.native, str(uuid4()), {"send": True})
        identity = json.loads(self.fresh["identity_json"])
        self.home = identity["store_path"]
        self.thread = {
            "id": self.native,
            "cwd": identity["binding"]["root"],
            "name": None,
            "status": {"type": "notLoaded"},
            "updatedAt": 100,
            "ephemeral": False,
        }

    def launch(self, **launch):
        assert launch["argv"][1:] == ["app-server", "--listen", "stdio://"]
        assert (
            launch["env"]["CODEX_HOME"]
            == json.loads(self.fresh["identity_json"])["store_path"]
        )
        self.launches += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closes += 1

    def notify(self, method):
        assert method == "initialized"

    def request(self, method, params, timeout):
        self.calls.append((method, params))
        assert 0 < timeout <= 10
        if method == "initialize":
            return {"codexHome": self.home}
        assert params["threadId"] == self.native
        if method == "thread/read":
            assert params["includeTurns"] is False
            if self.on_read:
                callback, self.on_read = self.on_read, None
                callback()
            return {"thread": dict(self.thread)}
        if method == "thread/turns/list":
            assert params["itemsView"] == "notLoaded"
            return self.pages[int(params.get("cursor", "0"))]
        assert method in ("thread/name/set", "thread/archive", "thread/unarchive")
        self.mutations.append(method)
        if self.before_write:
            self.before_write()
        if self.lost_reply:
            raise RpcTimeout()
        if method == "thread/name/set":
            self.thread["name"] = params["name"]
        return {"thread": dict(self.thread)} if method == "thread/unarchive" else {}

    def row(self):
        with self.runtime.service() as svc:
            return svc.one("work_sessions", self.sid)

    def public(self):
        with self.runtime.service() as svc:
            return svc.session(self.work, self.sid)

    def start(self):
        with self.runtime.service() as svc:
            return svc.start_run(
                self.work,
                self.sid,
                StartRun(
                    request_id=uuid4(),
                    expected_revision=svc.one("work_sessions", self.sid)["revision"],
                    requirement_version=1,
                    input="Edit the report",
                ),
            )["run_id"]

    def finish(self, turn):
        rid = self.start()
        with self.runtime.journal() as svc, svc.db.transaction() as conn:
            conn.execute(
                """UPDATE work_runs SET state='FINALIZING',dispatch_state='ACCEPTED',
                native_turn_id=?,result_json=? WHERE id=?""",
                (turn, '{"status":"completed"}', rid),
            )
        self.runtime._finalize(self.sid, rid)

    def command(self, archived=True, **options):
        args = {
            "request_id": uuid4(),
            "confirmed": True,
            "archived": archived,
            "expected_thread_id": self.native,
            "expected_revision": self.row()["revision"],
        }
        args.update(options)
        return CodexArchive(**args)

    def submit(self, command):
        return threads.manage_thread(self.runtime, self.work, self.sid, command)


@pytest.fixture
def peer(setup, monkeypatch):
    client = LocalCodex(setup)
    monkeypatch.setattr(threads, "RpcProcess", client.launch)
    return client


def test_label_only_an_unnamed_local_new_thread(peer):
    provider = SimpleNamespace(rpc=peer)
    title = threads.label_thread(provider, peer.fresh, "周会纪要", peer.native)
    assert title == f"ASG · 周会纪要 · 编校 · {peer.native[-8:]}"
    assert threads.label_thread(provider, peer.fresh, "周会纪要", peer.native) == title
    peer.thread["name"] = "Existing personal title"
    assert threads.label_thread(provider, peer.fresh, "Work", peer.native) is None
    assert peer.mutations == ["thread/name/set"]
    peer.thread["name"] = None
    before = len(peer.calls)
    for invalid in (
        {"mode": "FORK"},
        {"mode": "CONTINUE"},
        {"source_id": "wsl"},
        {"provider": "DEEPSEEK_HARNESS"},
    ):
        assert (
            threads.label_thread(
                provider, {**peer.fresh, **invalid}, "Work", peer.native
            )
            is None
        )
    assert len(peer.calls) == before
    peer.thread["cwd"] = "/elsewhere"
    assert threads.label_thread(provider, peer.fresh, "Work", peer.native) is None
    assert peer.mutations == ["thread/name/set"]


def test_http_requires_confirmation_and_never_caches_the_target(peer):
    app = FastAPI()
    app.include_router(execution_router(peer.runtime))
    path = f"/api/v1/works/{peer.work}/sessions/{peer.sid}/codex-archive"
    command = peer.command().model_dump(mode="json")
    with TestClient(app) as client:
        bad = client.post(path, json={**command, "confirmed": False})
        assert (
            bad.status_code == 422
            and bad.json()["reason_code"] == "CODEX_ARCHIVE_CONFIRM_REQUIRED"
        )
        assert (
            client.post(path, json={**command, "confirmed": "true"}).status_code == 422
        )
        assert not peer.launches
        response = client.post(path, json=command)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["archived"] is True
        assert client.post(path, json=command).json() == response.json()
        assert (
            client.post(path, json={**command, "archived": False}).json()["reason_code"]
            == "WORK_REQUEST_REUSED"
        )
        assert peer.mutations == ["thread/archive"]


def test_archive_and_restore_are_idempotent_and_only_restore_the_native_thread(peer):
    peer.finish("turn1")
    peer.finish("turn2")
    peer.pages = [
        {"data": [{"id": "turn1", "status": "completed"}], "nextCursor": "1"},
        {"data": [{"id": "turn2", "status": "completed"}], "nextCursor": None},
    ]
    assert peer.public()["codex_thread"] == {
        "owned": True,
        "title": None,
        "archive_state": "LOCAL",
    }
    archive = peer.command()
    result = peer.submit(archive)
    assert result["archived"] and result["state"] == "ARCHIVED"
    assert result["codex_thread"]["archive_state"] == "ARCHIVED"
    assert peer.submit(archive) == result and peer.launches == 1
    restore = peer.command(False)
    restored = peer.submit(restore)
    assert peer.submit(restore) == restored
    assert (
        not restored["archived"]
        and restored["codex_thread"]["archive_state"] == "RESTORED"
    )
    assert peer.public()["state"] == "ARCHIVED"
    assert peer.public()["dispatch_readiness"]["state"] == "UNAVAILABLE"
    assert peer.mutations == ["thread/archive", "thread/unarchive"]
    assert peer.launches == peer.closes == 2
    with peer.runtime.service() as svc:
        assert not verify_ledger(svc.conn)
        with pytest.raises(WorkError, match="SESSION_RECONCILIATION_REQUIRED"):
            svc.connect(
                peer.work,
                peer.sid,
                ConnectSession(
                    request_id=uuid4(),
                    expected_revision=restored["revision"],
                    control_consent=True,
                ),
            )


def test_already_archived_locally_can_opt_in_afterwards(peer):
    with peer.runtime.service() as svc:
        svc.mutate_session(
            peer.work,
            peer.sid,
            SessionMutation(
                request_id=uuid4(), expected_revision=peer.row()["revision"]
            ),
            archive=True,
        )
    assert peer.public()["codex_thread"]["archive_state"] == "LOCAL"
    assert peer.submit(peer.command())["archived"]
    assert peer.mutations == ["thread/archive"]


def test_confirmation_exact_target_and_no_active_run_before_launch(peer):
    for options, reason in [
        ({"confirmed": False}, "CODEX_ARCHIVE_CONFIRM_REQUIRED"),
        ({"expected_revision": 1}, "SESSION_REVISION_CONFLICT"),
        ({"expected_thread_id": str(uuid4())}, "CODEX_THREAD_CHANGED"),
        ({"archived": False}, "CODEX_THREAD_CHANGED"),
    ]:
        with pytest.raises(WorkError, match=reason):
            peer.submit(peer.command(**options))
    with pytest.raises(WorkError, match="SESSION_NOT_FOUND"):
        threads.manage_thread(peer.runtime, str(uuid4()), peer.sid, peer.command())
    peer.start()
    with pytest.raises(WorkError, match="CODEX_THREAD_BUSY"):
        peer.submit(peer.command())
    assert peer.launches == 0 and not peer.mutations


def test_source_and_original_grant_must_both_match_even_after_reconnect(peer):
    with peer.runtime.service() as svc, svc.db.transaction() as conn:
        conn.execute("UPDATE work_sessions SET mode='CONTINUE' WHERE id=?", (peer.sid,))
    assert peer.public()["codex_thread"]["owned"]
    with peer.runtime.service() as svc, svc.db.transaction() as conn:
        conn.execute(
            "UPDATE work_sessions SET authorization_json=json_set(authorization_json,'$.mode','CONTINUE') WHERE id=?",
            (peer.sid,),
        )
    assert not peer.public()["codex_thread"]["owned"]
    with pytest.raises(WorkError, match="CODEX_THREAD_NOT_OWNED"):
        peer.submit(peer.command())
    assert not peer.launches


def test_reject_reassigned_binding_before_opening_the_provider(peer):
    with peer.runtime.service() as svc, svc.db.transaction() as conn:
        conn.execute(
            "UPDATE protection_sessions SET provider_session_id=? WHERE provider_session_id=?",
            (str(uuid4()), peer.native),
        )
    with pytest.raises(WorkError, match="CODEX_THREAD_CHANGED"):
        peer.submit(peer.command())
    assert peer.launches == 0


def test_reject_foreign_directory_thread_store_activity_and_changed_history(peer):
    peer.finish("mine")
    mine = {"id": "mine", "status": "completed"}
    original = peer.thread.copy()
    for change, output, reason in [
        ({"id": "other"}, [mine], "CHANGED"),
        ({"cwd": "/another"}, [mine], "CHANGED"),
        ({"forkedFromId": "source"}, [mine], "CHANGED"),
        ({"parentThreadId": "source"}, [mine], "CHANGED"),
        ({"status": {"type": "active"}}, [mine], "BUSY"),
        ({}, [{"id": "mine", "status": "inProgress"}], "BUSY"),
        ({}, [{"id": "mine", "status": "failed"}], "CHANGED"),
        ({}, [mine, {"id": "outside", "status": "completed"}], "CHANGED"),
        ({}, [mine, mine], "CHANGED"),
        ({}, [], "CHANGED"),
    ]:
        peer.thread = {**original, **change}
        peer.pages = [{"data": output}]
        with pytest.raises(WorkError, match="CODEX_THREAD_" + reason):
            peer.submit(peer.command())
    peer.home = "/another-store"
    with pytest.raises(WorkError, match="CODEX_THREAD_CHANGED"):
        peer.submit(peer.command())
    assert peer.launches == peer.closes and not peer.mutations
    assert peer.public()["state"] == "READY"


def test_new_run_during_read_only_probe_wins_the_race(peer):
    peer.on_read = peer.start
    with pytest.raises(WorkError, match="SESSION_REVISION_CONFLICT"):
        peer.submit(peer.command())
    assert not peer.mutations


def test_member_reserved_for_future_work_is_not_archivable(peer):
    current = peer.row()
    with peer.runtime.service() as svc:
        lead = svc.create_session(
            peer.work,
            CreateSession(
                request_id=uuid4(),
                expected_revision=svc.work.get(peer.work)["revision"],
                control_consent=True,
                defer_start=True,
                application_id=current["application_id"],
                store_id=current["store_id"],
                scope_id=current["scope_id"],
            ),
        )["session_id"]
        svc.start_team(
            peer.work,
            StartTeam(
                request_id=uuid4(),
                expected_revision=svc.work.get(peer.work)["revision"],
                session_ids=[lead, peer.sid],
                lead_session_id=lead,
                consent=True,
                goal="Write",
                criteria="Check",
                requirement_version=1,
            ),
        )
    with pytest.raises(WorkError, match="CODEX_THREAD_BUSY"):
        peer.submit(peer.command())
    assert not peer.launches


def test_cannot_merge_different_turn_history_revisions(peer):
    peer.finish("mine")
    peer.pages = [
        {
            "data": [{"id": "mine", "status": "completed"}],
            "nextCursor": "1",
            "itemsRevision": "old",
        },
        {"data": [], "itemsRevision": "new"},
    ]
    with pytest.raises(WorkError, match="CODEX_THREAD_CHANGED"):
        peer.submit(peer.command())
    assert not peer.mutations


def test_restore_must_acknowledge_the_same_native_thread(peer):
    assert peer.submit(peer.command())["archived"]
    peer.before_write = lambda: peer.thread.update(id="other")
    restore = peer.command(False)
    for command in (restore, restore):
        with pytest.raises(WorkError, match="CODEX_ARCHIVE_UNCERTAIN"):
            peer.submit(command)
    assert peer.mutations == ["thread/archive", "thread/unarchive"]
    assert peer.public()["state"] == "ARCHIVED"
    assert peer.public()["codex_thread"]["archive_state"] == "UNAVAILABLE"


def test_lost_archive_reply_is_durable_and_never_resent(peer):
    peer.lost_reply = True
    command = peer.command()

    def while_processing():
        # An independent writer can enter while the provider RPC is in flight.
        with peer.runtime.journal() as svc, svc.db.transaction() as conn:
            assert conn.execute(
                "SELECT 1 FROM work_requests WHERE request_id=?",
                (str(command.request_id),),
            ).fetchone()
            assert (
                svc.session(peer.work, peer.sid)["codex_thread"]["archive_state"]
                == "UNAVAILABLE"
            )
        with pytest.raises(WorkError, match="CODEX_ARCHIVE_UNCERTAIN"):
            peer.submit(command)

    peer.before_write = while_processing
    with pytest.raises(WorkError, match="CODEX_ARCHIVE_UNCERTAIN"):
        peer.submit(command)
    assert peer.public()["state"] == "ARCHIVED"
    assert peer.public()["codex_thread"]["archive_state"] == "UNAVAILABLE"
    for retry in [command, peer.command(), peer.command(False)]:
        with pytest.raises(WorkError, match="CODEX_ARCHIVE_UNCERTAIN"):
            peer.submit(retry)
    assert peer.mutations == ["thread/archive"] and peer.launches == peer.closes == 1


def test_restart_keeps_uncertain_archive_local_and_never_replays(peer):
    command = peer.command()
    with peer.runtime.journal() as svc:
        row, turns = threads._guard(svc, peer.work, peer.sid, command)
        threads._reserve(
            svc, peer.work, peer.sid, command, turns, json.loads(row["identity_json"])
        )
    assert peer.public()["state"] == "ARCHIVING"
    peer.runtime._startup_reconcile()
    row = peer.public()
    assert row["state"] == "ARCHIVED"
    assert row["codex_thread"]["archive_state"] == "UNAVAILABLE"
    assert row["reason_code"] == "CODEX_ARCHIVE_UNCERTAIN"
    with pytest.raises(WorkError, match="CODEX_ARCHIVE_UNCERTAIN"):
        peer.submit(command)
    assert not peer.mutations
