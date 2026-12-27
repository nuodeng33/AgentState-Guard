"""Exercise lost-turn handoff via Work HTTP and isolated provider fixtures."""

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.protection import protection_router
from agentguard.evidence.ledger import verify_ledger
from agentguard.execution import recovery
from agentguard.recovery.scope_concurrency import active_run_conflict
from tests.test_autonomous_team import authorize, control, member, restart, status, step
from tests.test_execution_core import wait_for

pytest_plugins = ("tests.test_autonomous_team",)


def inspect(team, path):
    resp = team.client.get(path)
    assert resp.status_code == 200, resp.text
    return resp.json()


def decision(snapshot, action="release", **kwargs):
    return {
        "request_id": str(uuid4()),
        "action": action,
        "expected_revision": snapshot["revision"],
        "inspection_digest": snapshot["inspection_digest"],
        "confirmed": True,
        **kwargs,
    }


def simulate_unconfirmed_send(team, monkeypatch):
    lead, worker = [member(team, n) for n in ("lead", "author")]
    monkeypatch.setattr(team.runtime, "_dispatch", lambda *args: None)
    authorize(team, [lead, worker])
    row = wait_for(
        lambda: status(team)["steps"][0],
        lambda item: item["run_state"] == "QUEUED",
        timeout=15,
    )
    with team.runtime.service() as svc, svc.db.transaction() as conn:
        conn.execute(
            "UPDATE work_runs SET state='DISPATCHING',dispatch_state='SENDING' WHERE id=?",
            (row["run_id"],),
        )
    return lead, worker, row["run_id"]


def test_lost_send_requires_stop_and_review_of_current_snapshot_before_handoff(
    team, monkeypatch
):
    lead, worker, rid = simulate_unconfirmed_send(team, monkeypatch)
    path = team.root + f"/runs/{rid}/recovery"
    with restart(team) as runtime:
        wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
        held = inspect(team, path)
        assert (
            held["reason"] == "STOP_TEAM"
            and held["transport"] == "UNTRACKED"
            and held["external_check"]
        )
        assert (
            team.client.post(path, json=decision(held, external_verified=True)).json()[
                "reason_code"
            ]
            == "RUN_RECOVERY_BLOCKED"
        )
        assert control(team, "stop")["state"] == "STOPPED"
        offline = inspect(team, path)
        assert (
            offline["reason"] == "REVIEW"
            and not offline["native_check"]
            and offline["workspace"]["changed"] == 0
        )
        assert team.client.get(path.replace(team.work, str(uuid4()))).status_code == 404
        assert (
            team.client.post(path, json=decision(offline)).json()["reason_code"]
            == "RUN_EXTERNAL_CHECK_REQUIRED"
        )
        assert (
            team.client.post(path, json=decision(offline, confirmed=False)).status_code
            == 422
        )
        assert (
            team.client.post(
                path, json=decision(offline, external_verified=1)
            ).status_code
            == 422
        )
        assert (
            team.client.post(
                path, json=decision(offline, remotely_cancel=True)
            ).status_code
            == 422
        )
        update = Path(offline["workspace"]["scope_root"]) / "late-file.txt"
        update.write_text("Produced before supervision was lost.", encoding="utf-8")
        count_before = None
        with runtime.service() as svc:
            count_before = svc.conn.execute(
                "SELECT count(*) FROM protection_versions"
            ).fetchone()[0]
        assert (
            team.client.post(
                path, json=decision(offline, external_verified=True)
            ).json()["reason_code"]
            == "RUN_INSPECTION_CHANGED"
        )
        preview = inspect(team, path)
        assert preview["workspace"]["changes"] == [
            {"path": "late-file.txt", "kind": "ADDED"}
        ]
        assert "Produced before" not in str(preview)
        with runtime.service() as svc:
            assert (
                active_run_conflict(svc.conn, preview["workspace"]["scope_id"], {})
                == "EXECUTION_WRITER_BUSY"
            )
            assert (
                svc.conn.execute("SELECT count(*) FROM protection_versions").fetchone()[
                    0
                ]
                == count_before
            )
        payload = decision(preview, external_verified=True)
        resp = team.client.post(path, json=payload)
        assert resp.status_code == 200, resp.text
        result = resp.json()
        assert (
            result["state"] == "INTERRUPTED"
            and result["reason_code"] == "RUN_HANDOFF_CONFIRMED"
        )
        assert (
            result["version_id"] != preview["workspace"]["baseline_id"]
            and not result["replayed"]
        )
        assert team.client.post(path, json=payload).json() == result
        assert (
            team.client.post(path, json={**payload, "action": "disconnect"}).json()[
                "reason_code"
            ]
            == "WORK_REQUEST_REUSED"
        )
        assert team.client.get(path).json()["reason_code"] == "RUN_NOT_UNCERTAIN"
        assert team.owner["sends"] == 0 and not runtime.channels
        assert (
            update.read_text(encoding="utf-8")
            == "Produced before supervision was lost."
        )
        with runtime.service() as svc:
            run = svc.run(team.work, lead, rid)
            assert (
                run["state"] == "INTERRUPTED"
                and run["dispatch_state"] == "SENDING"
                and not run["result"]
            )
            assert run["file_result"]["version_id"] == result["version_id"]
            assert run["file_result"]["attribution"] == "UNATTRIBUTED"
            assert active_run_conflict(svc.conn, run["scope_id"], {}) is None
            assert not svc.execution_summary(team.work)["counts"]
            assert (
                svc.execution_summary(team.work)["recent"][0]["state"] == "INTERRUPTED"
            )
            assert not svc.work.get(team.work)["artifacts"]
            assert (
                svc.conn.execute(
                    "SELECT count(*) FROM work_stage_completions"
                ).fetchone()[0]
                == 0
            )
            assert (
                svc.conn.execute(
                    "SELECT count(*) FROM protection_version_dependencies WHERE owner_kind='run' AND owner_id=?",
                    (rid,),
                ).fetchone()[0]
                == 2
            )
            assert (
                len(
                    [
                        e
                        for e in svc.events(team.work, rid)["items"]
                        if e["payload"].get("reason_code") == "RUN_HANDOFF_CONFIRMED"
                    ]
                )
                == 1
            )
            assert not verify_ledger(svc.conn)
        # Only explicit authorization starts fresh work in the original directory.
        authorize(team, [lead, worker])
        fresh = step(team, "PLAN")
        assert (
            fresh["run_id"] != rid
            and fresh["session_id"] == lead
            and team.owner["sends"] == 1
        )
        control(team, "stop")


def test_confirmed_handoffs_allow_only_verified_new_and_legacy_run_previews(
    team, monkeypatch
):
    lead, _, rid = simulate_unconfirmed_send(team, monkeypatch)
    path = team.root + f"/runs/{rid}/recovery"
    with restart(team) as runtime:
        wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
        control(team, "stop")
        workspace = inspect(team, path)["workspace"]
        file = Path(workspace["scope_root"]) / "handoff.txt"
        file.write_text("Preserve this file until confirmed.", encoding="utf-8")
        review = inspect(team, path)
        reply = team.client.post(path, json=decision(review, external_verified=True))
        assert reply.status_code == 200, reply.text
        scope = workspace["scope_id"]
        with runtime.service() as svc:
            handoff = svc.run(team.work, lead, rid)["file_result"]
            assert (
                handoff["scope_id"] == scope
                and handoff["reason_code"] == "RUN_HANDOFF_SNAPSHOT"
            )
        app = FastAPI()
        app.include_router(protection_router(runtime.protection))
        with TestClient(app) as client:
            changes = team.root + f"/runs/{rid}/file-changes"
            params = {"scope_id": scope, "session_id": lead}

            def replace_receipt(files):
                with runtime.journal() as svc, svc.db.transaction() as conn:
                    conn.execute(
                        "UPDATE work_runs SET file_result_json=? WHERE id=?",
                        (json.dumps(files), rid),
                    )

            fresh = client.get(changes, params=params)
            assert fresh.status_code == 200, fresh.text
            [entry] = fresh.json()["files"]
            assert entry["relative_path"] == file.name
            request = {
                **params,
                "work_id": team.work,
                "run_id": rid,
                "file_ids": [entry["file_id"]],
            }
            legacy = {key: value for key, value in handoff.items() if key != "scope_id"}
            detail = team.root + f"/runs/{rid}"
            recent = team.root + f"/sessions/{lead}/runs"
            for files in (handoff, legacy):
                replace_receipt(files)
                for view in ("full", "summary"):
                    record = team.client.get(detail, params={"view": view}).json()
                    assert record["file_result"] == handoff
                [item] = team.client.get(recent).json()["items"]
                assert item["id"] == rid and item["file_result"] == handoff
                assert client.get(changes, params=params).json() == fresh.json()
                for mode in ("undo_run", "undo_run_content"):
                    preview = client.post(
                        "/api/v1/recovery/previews", json={**request, "mode": mode}
                    )
                    assert (
                        preview.status_code == 200
                        and preview.json()["status"] == "READY"
                    ), preview.text
                with runtime.journal() as svc:
                    row = svc.one("work_runs", rid)
                    assert (
                        row["state"] == "INTERRUPTED"
                        and json.loads(row["file_result_json"]) == files
                    )
            for invalid in (
                {**legacy, "scope_id": None},
                {**legacy, "scope_id": str(uuid4())},
                {**legacy, "version_id": legacy["baseline_id"]},
                {**legacy, "reason_code": "RUN_COMPLETED"},
            ):
                replace_receipt(invalid)
                assert team.client.get(detail).json()["file_result"] == invalid
                assert client.get(changes, params=params).status_code == 410
                assert (
                    client.post(
                        "/api/v1/recovery/previews",
                        json={**request, "mode": "undo_run_content"},
                    ).status_code
                    == 410
                )
            replace_receipt(legacy)
            with runtime.journal() as svc, svc.db.transaction() as conn:
                conn.execute(
                    "UPDATE work_runs SET history_status='SUMMARY_ONLY' WHERE id=?",
                    (rid,),
                )
            assert client.get(changes, params=params).status_code == 410
            assert team.client.get(detail).json()["file_result"] == legacy
            assert (
                file.read_text(encoding="utf-8")
                == "Preserve this file until confirmed."
            )
            assert team.owner["sends"] == 0


def test_active_channel_requires_an_explicit_separate_disconnect_before_release(team):
    lead, worker = [member(team, n) for n in ("lead", "worker")]
    authorize(team, [lead, worker])
    plan = step(team, "PLAN")
    rid = plan["run_id"]
    path = team.root + f"/runs/{rid}/recovery"
    assert team.client.get(path).json()["reason_code"] == "RUN_NOT_UNCERTAIN"
    team.runtime._fail_run(rid, "UNCERTAIN", "CONNECTION_UNCONFIRMED")
    wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
    control(team, "stop")
    check = inspect(team, path)
    assert (
        check["channel"] == "CONNECTED"
        and check["native_check"]
        and check["reason"] == "DISCONNECT"
    )
    assert (
        team.client.post(path, json=decision(check, external_verified=True)).json()[
            "reason_code"
        ]
        == "RUN_RECOVERY_BLOCKED"
    )
    assert team.providers[lead].alive
    command = decision(check, action="disconnect")
    reply = team.client.post(path, json=command)
    assert reply.status_code == 200, reply.text
    assert not team.providers[lead].alive and lead not in team.runtime.channels
    assert reply.json()["state"] == "UNCERTAIN"
    offline = inspect(team, path)
    assert offline["reason"] == "REVIEW" and offline["channel"] == "OFFLINE"
    assert (
        team.client.post(path, json=decision(check, external_verified=True)).json()[
            "reason_code"
        ]
        == "RUN_REVISION_CONFLICT"
    )
    assert (
        team.client.post(path, json=decision(offline, external_verified=True)).json()[
            "state"
        ]
        == "INTERRUPTED"
    )
    assert team.owner["sends"] == 1 and team.owner["cancels"] == 0
    # A delayed retry never disconnects a subsequently authorized run.
    authorize(team, [lead, worker])
    fresh = step(team, "PLAN")
    assert fresh["run_id"] != rid and team.owner["sends"] == 2
    assert team.client.post(path, json=command).json() == reply.json()
    assert (
        team.providers[lead].alive
        and team.runtime.channels[lead]["run_id"] == fresh["run_id"]
    )
    control(team, "stop")


def test_previous_process_identity_is_checked_on_every_confirmation(team, monkeypatch):
    lead, worker = [member(team, n) for n in ("lead", "worker")]
    original = recovery.dispatch_receipt
    identity = SimpleNamespace(create_time=lambda: 100.2)
    monkeypatch.setattr(
        recovery,
        "psutil",
        SimpleNamespace(
            Process=lambda pid: identity,
            NoSuchProcess=psutil.NoSuchProcess,
            Error=psutil.Error,
        ),
    )

    def dispatch(channel):
        return original(
            {
                "generation": channel["generation"],
                "provider": SimpleNamespace(rpc=SimpleNamespace(pid=23456)),
            }
        )

    monkeypatch.setattr(recovery, "dispatch_receipt", dispatch)
    authorize(team, [lead, worker])
    plan = step(team, "PLAN")
    rid = plan["run_id"]
    path = team.root + f"/runs/{rid}/recovery"
    team.runtime._fail_run(rid, "UNCERTAIN", "CONNECTION_UNCONFIRMED")
    wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
    control(team, "stop")
    team.runtime.close_session(lead)
    with team.runtime.service() as svc:
        svc.session_state(lead, "DISCONNECTED", "SESSION_CONNECTION_LOST")
    blocked = inspect(team, path)
    assert blocked["transport"] == "ACTIVE" and blocked["reason"] == "TRANSPORT_ACTIVE"
    assert (
        team.client.post(path, json=decision(blocked, external_verified=True)).json()[
            "reason_code"
        ]
        == "RUN_RECOVERY_BLOCKED"
    )
    # A different birth time means this PID belongs to a new, unrelated process.
    identity.create_time = lambda: 150.7
    preview = inspect(team, path)
    assert (
        preview["reason"] == "REVIEW"
        and preview["transport"] == "ENDED"
        and not preview["external_check"]
    )
    identity.create_time = lambda: 100.2
    assert (
        team.client.post(path, json=decision(preview)).json()["reason_code"]
        == "RUN_INSPECTION_CHANGED"
    )

    def inaccessible():
        raise psutil.AccessDenied(23456)

    identity.create_time = inaccessible
    unknown = inspect(team, path)
    assert unknown["reason"] == "TRANSPORT_UNKNOWN"
    assert (
        team.client.post(path, json=decision(unknown, external_verified=True)).json()[
            "reason_code"
        ]
        == "RUN_RECOVERY_BLOCKED"
    )

    def gone():
        raise psutil.NoSuchProcess(23456)

    identity.create_time = gone
    assert (
        team.client.post(path, json=decision(inspect(team, path))).json()["state"]
        == "INTERRUPTED"
    )
    assert team.owner["sends"] == 1


def test_dsh_lost_ack_has_no_codex_lookup_and_can_be_checked_offline(team, monkeypatch):
    from agentguard.execution import dsh
    from agentguard.execution.models import CreateSession, StartRun
    from tests.test_execution_core import Provider

    monkeypatch.setattr(dsh, "verified_program", lambda _: ["fixture-only"])
    monkeypatch.setattr(
        team.runtime,
        "provider_factory",
        lambda saved, event: Provider(saved, event, team.owner),
    )
    team.owner["lost_ack"] = True
    with team.runtime.service() as service, service.db.transaction() as conn:
        conn.execute(
            "UPDATE discovery_applications SET metadata_json=json_set(metadata_json,'$.provider',?) WHERE id=?",
            (dsh.PROVIDER, team.setup["application_id"]),
        )
    with team.runtime.service() as service:
        sid = service.create_session(
            team.work,
            CreateSession(
                request_id=uuid4(),
                expected_revision=1,
                control_consent=True,
                read_only=True,
                application_id=team.setup["application_id"],
                store_id=dsh.STORE,
                scope_id=team.setup["scope_id"],
            ),
        )["session_id"]
        session = wait_for(
            lambda: service.session(team.work, sid), lambda v: v["state"] == "READY"
        )
        started = service.start_run(
            team.work,
            sid,
            StartRun(
                request_id=uuid4(),
                expected_revision=session["revision"],
                input="Review these notes.",
                requirement_version=1,
            ),
        )
        rid = started["run_id"]
        wait_for(
            lambda: service.one("work_runs", rid), lambda v: v["state"] == "UNCERTAIN"
        )
    path = team.root + f"/runs/{rid}/recovery"
    preview = wait_for(
        lambda: inspect(team, path), lambda value: value["reason"] == "DISCONNECT"
    )
    assert (
        preview["provider"] == "DEEPSEEK_HARNESS"
        and not preview["native_check"]
        and not preview["has_turn_id"]
    )
    assert (
        team.client.post(path, json=decision(preview, action="disconnect")).json()[
            "state"
        ]
        == "UNCERTAIN"
    )
    ready = inspect(team, path)
    assert ready["reason"] == "REVIEW"
    assert (
        team.client.post(path, json=decision(ready, external_verified=True)).json()[
            "state"
        ]
        == "INTERRUPTED"
    )
    assert team.owner["sends"] == 1 and not team.runtime.channels


def test_native_terminal_without_output_cannot_be_marked_as_recovered_success(
    team, monkeypatch
):
    from tests.test_execution_failures import native_read_responses

    lead, worker = [member(team, n) for n in ("lead", "worker")]
    authorize(team, [lead, worker])
    task = step(team, "PLAN")
    rid = task["run_id"]
    path = team.root + f"/runs/{rid}"
    team.runtime._fail_run(rid, "UNCERTAIN", "LOST_CONNECTION")
    wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
    provider = team.providers[lead]
    native_read_responses(
        monkeypatch,
        team.runtime.channels[lead],
        [
            {
                "data": [{"id": provider.turn_id, "status": "completed"}],
                "nextCursor": None,
            }
        ],
    )
    preview = inspect(team, path + "/recovery")
    assert preview["native_check"]
    reply = team.client.post(
        path + "/reconcile",
        json={"request_id": str(uuid4()), "expected_revision": preview["revision"]},
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["native_status"] == "completed"
    after = wait_for(
        lambda: status(team), lambda t: t["steps"][0]["run_state"] == "COMPLETED"
    )
    assert after["state"] == "HELD" and not after["can_resume"] and not after["result"]
    assert (
        team.client.post(path + "/recovery", json=decision(preview)).json()[
            "reason_code"
        ]
        == "RUN_NOT_UNCERTAIN"
    )
    assert team.owner["sends"] == 1
    with team.runtime.service() as svc:
        run = svc.run(team.work, lead, rid)
        assert run["file_result"]["status"] == "AVAILABLE"
        assert not active_run_conflict(svc.conn, run["scope_id"], {})
        assert not svc.conn.execute(
            "SELECT 1 FROM work_stage_completions WHERE run_id=?", (rid,)
        ).fetchone()
    control(team, "stop")


@pytest.mark.parametrize(
    "failure", ["capture-failed", "directory-changed", "worker-active"]
)
def test_unchecked_changes_or_inflight_provider_leave_reservation_intact(
    team, monkeypatch, failure
):
    from agentguard.recovery.protection import ProtectionService

    _, _, rid = simulate_unconfirmed_send(team, monkeypatch)
    path = team.root + f"/runs/{rid}/recovery"
    with restart(team) as runtime:
        wait_for(lambda: status(team), lambda t: t["state"] == "HELD")
        control(team, "stop")
        preview = inspect(team, path)
        payload = decision(preview, external_verified=True)
        if failure == "capture-failed":
            monkeypatch.setattr(
                ProtectionService, "capture", lambda *args, **kw: {"status": "PAUSED"}
            )
        elif failure == "worker-active":
            with runtime.lock:
                runtime.jobs.add("run:" + rid)
            assert inspect(team, path)["reason"] == "CHANNEL_BUSY"
        else:
            original = ProtectionService.capture

            def changed(service, *args, **kwargs):
                root = Path(preview["workspace"]["scope_root"])
                (root / "late.txt").write_text(
                    "late write after preview", encoding="utf-8"
                )
                return original(service, *args, **kwargs)

            monkeypatch.setattr(ProtectionService, "capture", changed)
        rejected = team.client.post(path, json=payload)
        assert rejected.status_code == 409
        assert rejected.json()["reason_code"] in {
            "EXECUTION_BASELINE_UNAVAILABLE",
            "RUN_INSPECTION_CHANGED",
        }
        with runtime.service() as svc:
            assert svc.one("work_runs", rid)["state"] == "UNCERTAIN"
            assert (
                active_run_conflict(svc.conn, preview["workspace"]["scope_id"], {})
                == "EXECUTION_WRITER_BUSY"
            )
            assert (
                svc.conn.execute(
                    "SELECT count(*) FROM evidence_ledger_events WHERE result='RUN_HANDOFF_CONFIRMED'"
                ).fetchone()[0]
                == 0
            )
        assert team.owner["sends"] == 0
