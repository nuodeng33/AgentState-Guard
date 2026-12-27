"""Durable, at-most-once text guidance for a verified active turn."""

from __future__ import annotations

import json
import sqlite3

from agentguard.evidence.models import EventType
from agentguard.work.service import WorkError

from .kimi import STORE as KIMI_STORE
from .kimi import KimiReviewProvider
from .protocol import RpcRemoteError
from .providers import CodexProvider, DshTextProvider, ProviderError
from .recovery import dispatch_receipt
from .service import (
    CONTROL_RESERVE,
    RUN_BUDGET,
    digest,
    encoded,
    reject_sensitive,
    safe,
)
from .targets import native_target

# Hold this space across the non-transactional RPC. The largest fixed response
# (including ExecutionService.append overhead) is smaller than this allowance.
_ACK_BYTES = 512


def _receipt(session_id, run_id, request_id, state, reason=None):
    result = {
        "request_id": request_id,
        "session_id": session_id,
        "run_id": run_id,
        "state": state,
    }
    if reason:
        result["reason_code"] = reason
    return result


def _ack(service, conn, run_id, seq, state, payload):
    conn.execute(
        "UPDATE work_runs SET journal_bytes=journal_bytes-? WHERE id=?",
        (_ACK_BYTES, run_id),
    )
    service.append(conn, run_id, "STEER_" + state, payload, response_to=seq)


def _record(service, conn, intent_seq, receipt):
    # Commit the event and the public idempotency receipt together. An interrupted
    # commit leaves the original UNCERTAIN receipt, never a retryable send.
    payload = {"request_id": receipt["request_id"]}
    if "reason_code" in receipt:
        payload["reason_code"] = receipt["reason_code"]
    _ack(service, conn, receipt["run_id"], intent_seq, receipt["state"], payload)
    conn.execute(
        "UPDATE work_requests SET response_json=? WHERE request_id=?",
        (encoded(receipt), receipt["request_id"]),
    )


def recover_steering(service, conn):
    """On startup, finish interrupted receipts without invoking a provider."""
    # Start with the run IDs so SQLite uses work_events_pending(run_id,type,seq)
    # instead of scanning the full journal, which can contain 512 MiB of text.
    for run_id, seq, request_id in conn.execute(
        """SELECT i.run_id,i.seq,json_extract(i.payload_json,'$.request_id')
           FROM work_runs r CROSS JOIN work_run_events i ON i.run_id=r.id
           WHERE i.type='STEER_INTENT' AND NOT EXISTS (
             SELECT 1 FROM work_run_events ack
             WHERE ack.run_id=i.run_id AND ack.response_to=i.seq)"""
    ).fetchall():
        _ack(
            service,
            conn,
            run_id,
            seq,
            "UNCERTAIN",
            {"request_id": request_id, "reason_code": "STEER_UNCONFIRMED"},
        )


def advertises_guidance(session, capabilities):
    if capabilities.get("steer") is not True:
        return False
    if session["provider"] == "CODEX":
        return True
    if session["provider"] == "KIMI_CODE":
        return (
            session["store_id"] == KIMI_STORE
            and bool(session["read_only"])
            and capabilities.get("steer_protocol") == "KIMI_ACP"
            and capabilities.get("scope_enforcement") == "NO_TOOLS"
            and capabilities.get("write") is False
        )
    if session["provider"] == "DEEPSEEK_HARNESS":
        return (
            session["source_id"] == "local"
            and bool(session["read_only"])
            and capabilities.get("steer_protocol") == "DSH_NEXT_STEP"
            and capabilities.get("scope_enforcement") == "NO_TOOLS"
            and capabilities.get("write") is False
        )
    return False


def supports_guidance(provider, session, capabilities):
    clients = {
        "CODEX": CodexProvider,
        "DEEPSEEK_HARNESS": DshTextProvider,
        "KIMI_CODE": KimiReviewProvider,
    }
    return advertises_guidance(session, capabilities) and isinstance(
        provider, clients[session["provider"]]
    )


def _active(runtime, session, run):
    if not runtime.accepting or runtime.stop_event.is_set():
        raise WorkError("EXECUTION_RUNTIME_UNAVAILABLE", 503)
    capabilities = json.loads(session["capabilities_json"])
    if capabilities.get("steer") is not True:
        raise WorkError("STEER_UNSUPPORTED")
    if (
        run["state"] != "RUNNING"
        or run["dispatch_state"] != "ACCEPTED"
        or (not run["native_turn_id"] and session["provider"] != "KIMI_CODE")
        or session["state"] != "READY"
    ):
        raise WorkError("STEER_RUN_NOT_ACTIVE")
    channel = runtime.channels.get(session["id"])
    if (
        not channel
        or not session["generation"]
        or channel["generation"] != run["generation"]
        or session["generation"] != run["generation"]
        or channel["session_id"] != session["id"]
        or channel.get("run_id") != run["id"]
        or channel.get("cancel_sent")
        or channel.get("native_session_id") != session["native_session_id"]
        or channel.get("awaiting_turn") is not None
        or channel.get("streaming") != (run["id"], run["native_turn_id"])
        or not supports_guidance(channel.get("provider"), session, capabilities)
        or not channel["provider"].rpc.alive
    ):
        raise WorkError("STEER_TARGET_CHANGED")
    return channel


def _verify(service, session, run, channel, placement):
    """Bind to both the original dispatch and the current, unchanged grant."""
    snapshot = json.loads(run["input_json"])
    if (
        digest(snapshot) != run["input_digest"]
        or run["scope_id"] != session["scope_id"]
        or snapshot["identity"] != json.loads(session["identity_json"])
        or snapshot["authorization"] != json.loads(session["authorization_json"])
        or any(
            channel["session"][key] != session[key]
            for key in (
                "id",
                "work_id",
                "source_id",
                "provider",
                "scope_id",
                "application_id",
                "store_id",
                "identity_json",
                "authorization_json",
            )
        )
        or native_target(service, session) != channel["native_session_id"]
    ):
        raise WorkError("STEER_TARGET_CHANGED")
    received = dict(
        service.conn.execute(
            """SELECT type,payload_digest FROM work_run_events
           WHERE run_id=? AND type IN ('DISPATCH_INTENT','DISPATCH_ACCEPTED')""",
            (run["id"],),
        )
    )
    if received.get("DISPATCH_INTENT") != digest(
        dispatch_receipt(channel)
    ) or received.get("DISPATCH_ACCEPTED") != digest(
        {"native_turn_id": run["native_turn_id"]}
    ):
        raise WorkError("STEER_TARGET_CHANGED")
    work_id = session["work_id"]
    if (
        service.work._work(service.conn, work_id)["requirement_version"]
        != run["requirement_version"]
    ):
        raise WorkError("WORK_REQUIREMENT_CHANGED")
    if "execution_location" in snapshot and placement != snapshot["execution_location"]:
        raise WorkError("EXECUTION_SCOPE_PLACEMENT_CHANGED")
    # Planned steps already validate their frozen task and team selection in
    # check_planned_send. Directly assigned sessions can also have a task.
    task = snapshot.get("task")
    if task and "stage_plan" not in snapshot:
        row = service.conn.execute(
            "SELECT updated_at FROM work_tasks WHERE work_id=? AND id=?",
            (work_id, task["id"]),
        ).fetchone()
        if not row or task["id"] != session["task_id"] or task["updated_at"] != row[0]:
            raise WorkError("WORK_STAGE_TASK_CHANGED")
        service.work.require_stage_active(service.conn, work_id, task["id"])
    service.check_planned_send(work_id, run["id"])
    service.verify_shared_context(work_id, snapshot.get("shared_context"))


def _dispatch(runtime, command, channel, provider, expected_session, expected_run):
    # Do not hold a database transaction or the runtime lock over an RPC. The
    # thread and turn are pinned here, never looked up again from a later run.
    try:
        with runtime.journal() as service, runtime.lock:
            work_id = expected_run["work_id"]
            run = service.one("work_runs", expected_run["id"], work_id)
            session = service.one("work_sessions", expected_session["id"], work_id)
            if (
                run["revision"] != command.expected_revision + 1
                or any(
                    run[k] != expected_run[k]
                    for k in ("session_id", "generation", "scope_id", "native_turn_id")
                )
                or any(
                    session[k] != expected_session[k]
                    for k in (
                        "generation",
                        "native_session_id",
                        "identity_json",
                        "authorization_json",
                        "binding_id",
                        "scope_id",
                    )
                )
                or _active(runtime, session, run) is not channel
                or channel["provider"] is not provider
            ):
                raise WorkError("STEER_TARGET_CHANGED")
    except (WorkError, OSError, RuntimeError, ValueError, sqlite3.Error):
        return "REJECTED", "STEER_TARGET_CHANGED"
    try:
        provider.steer_turn(
            expected_session["native_session_id"],
            expected_run["native_turn_id"],
            command.input,
            request_id=str(command.request_id),
            **(
                {"expected_run_id": expected_run["id"]}
                if isinstance(provider, KimiReviewProvider)
                else {}
            ),
        )
        return "ACCEPTED", None
    except RpcRemoteError as error:
        if error.error_code == -32601:
            return "REJECTED", "STEER_UNSUPPORTED"
        if error.error_code in (-32600, -32602):
            return "REJECTED", "STEER_REJECTED"
    except ProviderError as error:
        if error.reason_code in {
            "STEER_UNSUPPORTED",
            "STEER_INPUT_INVALID",
            "STEER_TARGET_CHANGED",
        }:
            return "REJECTED", error.reason_code
    except (OSError, RuntimeError, ValueError):
        pass
    return "UNCERTAIN", "STEER_UNCONFIRMED"


def steer(runtime, work_id, session_id, run_id, command):
    request_id = str(command.request_id)
    target = [work_id, session_id, run_id]
    reject_sensitive(command.input)
    if safe(command.input) != command.input:
        raise WorkError("WORK_CONTENT_SENSITIVE", 422)
    intent = {"input": command.input, "request_id": request_id}
    reservation = None
    with runtime.service() as service:
        previous = service.work.receipt("run-steer", target, command)
        if previous is not None:
            return previous
        session = service.one("work_sessions", session_id, work_id)
        run = service.one("work_runs", run_id, work_id)
        if run["session_id"] != session_id:
            raise WorkError("RUN_NOT_FOUND", 404)
        with runtime.lock:
            channel = _active(runtime, session, run)
        # Steer must never connect, wake or close a channel on validation failure.
        selection = service.validate_selection(
            session["application_id"],
            session["store_id"],
            session["scope_id"],
            expected=json.loads(session["identity_json"]),
        )
        # Resolve physical ancestry outside both the writer transaction and
        # the runtime lock, so a slow source cannot block existing turns.
        placement = service.domains.execution_location(selection["identity"]["binding"])

        def reserve(conn, timestamp):
            nonlocal reservation
            active = service.one("work_runs", run_id, work_id)
            member = service.one("work_sessions", session_id, work_id)
            if (
                active["session_id"] != session_id
                or _active(runtime, member, active) is not channel
                or active["native_turn_id"] != run["native_turn_id"]
                or member["native_session_id"] != session["native_session_id"]
            ):
                raise WorkError("STEER_TARGET_CHANGED")
            if active["revision"] != command.expected_revision:
                raise WorkError("RUN_REVISION_CONFLICT")
            if conn.execute(
                """SELECT 1 FROM work_run_events i LEFT JOIN work_run_events a
                   ON a.run_id=i.run_id AND a.response_to=i.seq
                   WHERE i.run_id=? AND i.type='STEER_INTENT'
                   AND (a.seq IS NULL OR a.type='STEER_UNCERTAIN') LIMIT 1""",
                (run_id,),
            ).fetchone():
                raise WorkError("STEER_UNCONFIRMED")
            _verify(service, member, active, channel, placement)
            # Match ExecutionService.append accounting for both records. Never
            # use the bytes reserved for cancellation, approval and completion.
            if (
                active["journal_bytes"]
                + len(encoded(intent).encode())
                + 256
                + _ACK_BYTES
                > RUN_BUDGET - CONTROL_RESERVE
            ):
                raise WorkError("STEER_JOURNAL_LIMIT")
            seq = service.append(conn, run_id, "STEER_INTENT", intent)
            service.ledger(
                conn,
                run_id,
                EventType.POLICY_EVALUATED,
                "STEER_INTENT",
                work_id=work_id,
                session_id=session_id,
                request_id=request_id,
                input_digest=digest(command.input),
            )
            conn.execute(
                "UPDATE work_runs SET revision=revision+1,journal_bytes=journal_bytes+? WHERE id=?",
                (_ACK_BYTES, run_id),
            )
            reservation = (seq, channel["provider"], member, active)
            return _receipt(
                session_id, run_id, request_id, "UNCERTAIN", "STEER_UNCONFIRMED"
            )

        with runtime.lock:
            saved = service.work._command("run-steer", target, command, reserve)
    if reservation is None:  # The same id committed during validation.
        return saved
    seq, provider, member, active = reservation
    state, reason = _dispatch(runtime, command, channel, provider, member, active)
    receipt = _receipt(session_id, run_id, request_id, state, reason)
    try:
        with runtime.journal() as service, service.db.transaction() as conn:
            _record(service, conn, seq, receipt)
            if reason == "STEER_UNSUPPORTED":
                conn.execute(
                    """UPDATE work_sessions SET capabilities_json=json_set(capabilities_json,'$.steer',json('false'))
                                WHERE id=? AND generation=?""",
                    (session_id, run["generation"]),
                )
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        # A committed intent prevents a duplicate even if recording the ACK failed.
        return saved
    return receipt
