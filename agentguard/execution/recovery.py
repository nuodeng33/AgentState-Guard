"""Inspect a lost run and record a deliberate, evidence-preserving handoff.

The original provider may have completed work. A release is an interruption of
ASG supervision, never a provider result, rollback, retry or approval.
"""

from __future__ import annotations

import json
from typing import Literal

import psutil
from pydantic import Field, field_validator

from agentguard.core.sanitizer import sanitize_text
from agentguard.evidence.models import EventType
from agentguard.recovery.protection import digest as manifest_digest
from agentguard.recovery.protection import same_entry
from agentguard.work.models import Command
from agentguard.work.service import WorkError

from .service import digest, encoded


class RecoverRun(Command):
    action: Literal["disconnect", "release"]
    expected_revision: int = Field(strict=True, ge=1)
    inspection_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: bool = Field(strict=True)
    external_verified: bool = Field(default=False, strict=True)

    @field_validator("confirmed")
    @classmethod
    def must_confirm(cls, value):
        if not value:
            raise ValueError("An explicit decision is required")
        return value


def dispatch_receipt(channel):
    """Record the local transport identity before sending, without commands or paths."""
    receipt = {"generation": channel["generation"]}
    pid = getattr(channel["provider"].rpc, "pid", None)
    if type(pid) is int and pid > 0:
        # A failed identity probe must never let a currently live PID look retired.
        receipt["transport_pid"] = pid
        try:
            receipt["transport_started"] = psutil.Process(pid).create_time()
        except (psutil.Error, OSError):
            pass
    return receipt


def _transport(service, run):
    row = service.conn.execute(
        """SELECT payload_json,payload_digest FROM work_run_events
           WHERE run_id=? AND type='DISPATCH_INTENT'""",
        (run["id"],),
    ).fetchone()
    if not row:
        return "UNTRACKED"
    metadata = json.loads(row[0])
    if digest(metadata) != row[1] or metadata.get("generation") != run["generation"]:
        return "UNKNOWN"
    pid = metadata.get("transport_pid")
    if pid is None:
        return "UNTRACKED"
    if type(pid) is not int or not 0 < pid < 2**32:
        return "UNKNOWN"
    try:
        process = psutil.Process(pid)
        # The PID may have been reused. Never signal a process by this number.
        if (
            "transport_started" in metadata
            and process.create_time() != metadata["transport_started"]
        ):
            return "ENDED"
        return "ACTIVE"
    except psutil.NoSuchProcess:
        return "ENDED"
    except (psutil.Error, OSError, OverflowError, ValueError):
        return "UNKNOWN"


def _connection_state(runtime, session, run):
    """The caller holds runtime.lock. A dispatch in flight can still acquire a channel."""
    sid, rid = session["id"], run["id"]
    if session["state"] == "CONNECTING" or any(
        job in {"session:" + sid, "run:" + rid, "cancel:" + rid, "finalize:" + rid}
        or job.startswith("response:" + rid + ":")
        for job in runtime.jobs
    ):
        return "BUSY"
    channel = runtime.channels.get(sid)
    if not channel:
        return "OFFLINE"
    if (
        channel.get("run_id") not in (rid, None)
        or channel.get("generation") != session["generation"]
        or not channel.get("provider")
        or not session["native_session_id"]
        or channel.get("native_session_id") != session["native_session_id"]
    ):
        return "BUSY"
    return "CONNECTED"


def _status(runtime, service, run, session):
    if run["state"] != "UNCERTAIN":
        raise WorkError("RUN_NOT_UNCERTAIN")
    if run["scope_id"] != session["scope_id"]:
        raise WorkError("RUN_RECOVERY_SCOPE_CHANGED")
    plan = service.conn.execute(
        """SELECT p.state, t.plan_id FROM work_stage_steps st JOIN work_stage_plans p ON st.plan_id=p.id
           LEFT JOIN work_teams t ON t.plan_id=p.id WHERE st.run_id=?""",
        (run["id"],),
    ).fetchone()
    channel = _connection_state(runtime, session, run)
    transport = _transport(service, run)
    remote = json.loads(session["identity_json"])["binding"]["kind"] != "NATIVE"
    if plan and plan[0] in ("HELD", "ACTIVE"):
        reason = "STOP_TEAM" if plan[1] else "REVOKE_PLAN"
    elif channel == "BUSY":
        reason = "CHANNEL_BUSY"
    elif channel == "CONNECTED":
        reason = "DISCONNECT"
    elif transport == "ACTIVE":
        reason = "TRANSPORT_ACTIVE"
    elif transport == "UNKNOWN":
        reason = "TRANSPORT_UNKNOWN"
    else:
        reason = "REVIEW"
    return {
        "run_id": run["id"],
        "revision": run["revision"],
        "provider": session["provider"],
        "dispatch_state": run["dispatch_state"],
        "has_turn_id": bool(run["native_turn_id"]),
        "native_check": bool(
            session["provider"] == "CODEX"
            and run["native_turn_id"]
            and channel == "CONNECTED"
        ),
        "channel": channel,
        "transport": transport,
        "remote": remote,
        "reason": reason,
        "external_check": remote or transport == "UNTRACKED",
    }


def _workspace(service, run, session):
    protection = service.protection
    scope = protection.scope(run["scope_id"])
    if not scope["enabled"] or scope["status"] == "RETIRED":
        raise WorkError("EXECUTION_SCOPE_UNAVAILABLE")
    binding = json.loads(scope["binding_json"])
    identity = json.loads(session["identity_json"])
    original = json.loads(run["input_json"])["identity"]
    if (
        original["scope"] != scope["identity_digest"]
        or identity["scope"] != scope["identity_digest"]
        or any(
            binding[k] != original["binding"][k]
            for k in ("source_id", "root", "identity", "kind")
        )
    ):
        raise WorkError("RUN_RECOVERY_SCOPE_CHANGED")
    baseline = protection.version(run["baseline_id"], view="summary")
    if baseline["scope_id"] != scope["id"]:
        raise WorkError("RUN_RECOVERY_SCOPE_CHANGED")
    before = protection._manifest(run["baseline_id"])
    manifest, epoch = protection._scan(scope)
    after = protection._clean(manifest)
    changes = []
    for key in before.keys() | after.keys():
        a, b = before.get(key), after.get(key)
        if same_entry(a, b):
            continue
        kind = "ADDED" if not a else "REMOVED" if not b else "MODIFIED"
        changes.append({"path": sanitize_text((a or b)["relative_path"]), "kind": kind})
    changes.sort(key=lambda c: c["path"])
    return {
        "scope_id": scope["id"],
        "scope_revision": scope["revision"],
        "scope_root": sanitize_text(binding["root"]),
        "epoch": epoch,
        "baseline_id": run["baseline_id"],
        "workspace_digest": manifest_digest(after),
        "changed": len(changes),
        "changes": changes[:20],
    }


def _inspect(runtime, service, run, session, workspace):
    status = _status(runtime, service, run, session)
    status["workspace"] = workspace
    status["inspection_digest"] = digest(
        [status, session["revision"], session["generation"], run["last_seq"]]
    )
    return status


def inspect_run(runtime, work_id, run_id):
    with runtime.service() as service, service.protection.lock:
        run = service.one("work_runs", run_id, work_id)
        session = service.one("work_sessions", run["session_id"], work_id)
        if run["state"] != "UNCERTAIN":
            raise WorkError("RUN_NOT_UNCERTAIN")
        workspace = _workspace(service, run, session)
        with runtime.lock, service.db.transaction(immediate=False):
            run = service.one("work_runs", run_id, work_id)
            session = service.one("work_sessions", run["session_id"], work_id)
            return _inspect(runtime, service, run, session, workspace)


def _validate(inspection, command):
    if inspection["revision"] != command.expected_revision:
        raise WorkError("RUN_REVISION_CONFLICT")
    if inspection["inspection_digest"] != command.inspection_digest:
        raise WorkError("RUN_INSPECTION_CHANGED")
    allowed = "DISCONNECT" if command.action == "disconnect" else "REVIEW"
    if inspection["reason"] != allowed:
        raise WorkError("RUN_RECOVERY_BLOCKED")
    if (
        allowed == "REVIEW"
        and inspection["external_check"]
        and not command.external_verified
    ):
        raise WorkError("RUN_EXTERNAL_CHECK_REQUIRED")


def _capture_checked(service, workspace):
    # Record, never restore. If the directory changed since inspection, do not
    # retire the reservation. The newly observed version remains ordinary evidence.
    scope_id = workspace["scope_id"]
    capture = service.protection.capture(scope_id, force=True)
    if capture.get("status") not in ("RECORDED", "UNCHANGED") or not capture.get(
        "version_id"
    ):
        raise WorkError("EXECUTION_BASELINE_UNAVAILABLE")
    scope = service.protection.scope(scope_id)
    version = service.protection.version(capture["version_id"], view="summary")
    if (
        version["digest"] != workspace["workspace_digest"]
        or version["scope_id"] != scope_id
        or scope["latest_id"] != version["id"]
        or scope["revision"] != workspace["scope_revision"]
        or json.loads(scope["binding_json"])["epoch"] != workspace["epoch"]
    ):
        raise WorkError("RUN_INSPECTION_CHANGED")
    return version["id"]


def recover_run(runtime, work_id, run_id, command):
    operation, target = "run-owner-handoff", [work_id, run_id]
    with runtime.service() as service, service.protection.lock:
        previous = service.work.receipt(operation, target, command)
        if previous is not None:
            return previous
        if not runtime.accepting:
            raise WorkError("EXECUTION_RUNTIME_UNAVAILABLE", 503)
        run = service.one("work_runs", run_id, work_id)
        session = service.one("work_sessions", run["session_id"], work_id)
        if run["state"] != "UNCERTAIN":
            raise WorkError("RUN_NOT_UNCERTAIN")
        workspace = _workspace(service, run, session)
        with runtime.lock:
            _validate(_inspect(runtime, service, run, session, workspace), command)
        version_id = (
            _capture_checked(service, workspace)
            if command.action == "release"
            else None
        )

        def apply(conn, timestamp):
            current = service.one("work_runs", run_id, work_id)
            member = service.one("work_sessions", run["session_id"], work_id)
            evidence = _inspect(runtime, service, current, member, workspace)
            _validate(evidence, command)
            if not runtime.accepting:
                raise WorkError("EXECUTION_RUNTIME_UNAVAILABLE", 503)
            sid = member["id"]
            reason = (
                "RUN_HANDOFF_CONFIRMED" if version_id else "RUN_RECOVERY_DISCONNECT"
            )
            if version_id:
                proof = conn.execute(
                    """SELECT 1 FROM protection_versions v JOIN protection_scopes s ON s.latest_id=v.id
                       WHERE v.id=? AND v.scope_id=? AND s.id=v.scope_id AND v.available=1 AND v.metadata_available=1
                       AND v.digest=? AND s.revision=? AND s.enabled=1""",
                    (
                        version_id,
                        run["scope_id"],
                        workspace["workspace_digest"],
                        workspace["scope_revision"],
                    ),
                ).fetchone()
                if not proof:
                    raise WorkError("RUN_INSPECTION_CHANGED")
                files = {
                    "status": "AVAILABLE",
                    "scope_id": run["scope_id"],
                    "version_id": version_id,
                    "baseline_id": run["baseline_id"],
                    "attribution": "UNATTRIBUTED",
                    "reason_code": "RUN_HANDOFF_SNAPSHOT",
                }
                conn.execute(
                    "INSERT OR IGNORE INTO protection_version_dependencies VALUES ('run',?,?)",
                    (run_id, version_id),
                )
                conn.execute(
                    """UPDATE work_runs SET state='INTERRUPTED',revision=revision+1,reason_code=?,
                       file_result_json=?,updated_at=?,completed_at=? WHERE id=?""",
                    (reason, encoded(files), timestamp, timestamp, run_id),
                )
            else:
                conn.execute(
                    "UPDATE work_runs SET revision=revision+1,reason_code=?,updated_at=? WHERE id=?",
                    (reason, timestamp, run_id),
                )
            conn.execute(
                """UPDATE work_sessions SET state='DISCONNECTED',generation=NULL,reason_code=?,
                   revision=revision+1,updated_at=? WHERE id=? AND state<>'ARCHIVED'""",
                (reason, timestamp, sid),
            )
            facts = {
                "reason_code": reason,
                "previous_reason_code": current["reason_code"],
                "inspection_digest": command.inspection_digest,
                "version_id": version_id,
                "baseline_id": run["baseline_id"],
                "changed_files": workspace["changed"],
                "transport": evidence["transport"],
                "external_verified": command.external_verified,
                "native_outcome": "UNKNOWN",
                "replayed": False,
            }
            service.append(conn, run_id, "RECONCILIATION", facts)
            service.ledger(
                conn,
                run_id,
                EventType.USER_APPROVED,
                reason,
                work_id=work_id,
                session_id=sid,
                request_id=str(command.request_id),
                **facts,
            )
            service.work._bump(conn, work_id, timestamp)
            return {
                "run_id": run_id,
                "state": "INTERRUPTED" if version_id else "UNCERTAIN",
                "reason_code": reason,
                "replayed": False,
                "version_id": version_id,
            }

        with runtime.lock:
            channel = runtime.channels.get(session["id"])
            result = service.work._command(operation, target, command, apply)
        if command.action == "disconnect" and channel is not None:
            # Only the exact channel observed above, never a process found by PID.
            # RpcProcess.close joins callbacks, so this must be outside runtime.lock.
            runtime._close_channel(channel)
    runtime.notify()
    return result
