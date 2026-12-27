"""Manage only the local Codex threads created by this Work."""

from __future__ import annotations

import json
import sqlite3
import time
import unicodedata

from agentguard.core.sanitizer import contains_sensitive_data
from agentguard.evidence.models import EventType
from agentguard.work.service import WorkError

from .protocol import RpcProcess
from .providers import CodexProvider, _path_key
from .scope_readiness import PreparedExecution
from .service import ACTIVE, digest, encoded, now
from .targets import native_target, verify_client

_OPERATION = "codex-archive"
_UNCERTAIN = "CODEX_ARCHIVE_UNCERTAIN"
_CHANGED = "CODEX_THREAD_CHANGED"
_BUSY = "CODEX_THREAD_BUSY"
_FAILED = "CODEX_THREAD_MAINTENANCE_FAILED"


def _created_here(session):
    identity = json.loads(session["identity_json"])
    grant = json.loads(session["authorization_json"])
    return (
        session["provider"] == "CODEX"
        and session["source_id"] == "local"
        and identity["binding"]["kind"] == "NATIVE"
        and identity["binding"].get("source_id") == "local"
        and grant.get("consent") is True
        and grant.get("mode") == "NEW"
        and grant.get("identity_digest") == digest(identity)
        and grant.get("read_only") == bool(session["read_only"])
    )


def public_thread(row):
    capabilities = json.loads(row["capabilities_json"])
    owned = bool(_created_here(row) and row["native_session_id"] and row["binding_id"])
    return {
        "owned": owned,
        "title": capabilities.get("codex_thread_title") if owned else None,
        "archive_state": capabilities.get("codex_archive_state", "LOCAL")
        if owned
        else "UNAVAILABLE",
    }


def _title_part(value, limit):
    value = " ".join((value or "").split())
    if contains_sensitive_data(value):
        return ""
    return "".join(c for c in value if not unicodedata.category(c).startswith("C"))[
        :limit
    ]


def _matches(thread, native_id, identity):
    return (
        isinstance(thread, dict)
        and thread.get("id") == native_id
        and isinstance(thread.get("cwd"), str)
        and _path_key(thread["cwd"]) == _path_key(identity["binding"]["root"])
        and not thread.get("ephemeral")
        and not thread.get("forkedFromId")
        and not thread.get("parentThreadId")
        and not thread.get("attachedToThreadId")
    )


def label_thread(provider, session, work_title, native_id):
    """An optional display label must never prevent the first dispatch."""
    if (
        not native_id
        or session["mode"] != "NEW"
        or session.get("native_session_id") not in (None, native_id)
        or not _created_here(session)
    ):
        return None
    work = _title_part(work_title, 28) or "Work"
    member = _title_part(session.get("nickname"), 20) or "Codex"
    title = f"ASG · {work} · {member} · {_title_part(native_id[-8:], 8)}"
    try:
        rpc = provider.rpc
        params = {"threadId": native_id}
        thread = rpc.request(
            "thread/read", {**params, "includeTurns": False}, timeout=3
        ).get("thread")
        if not _matches(thread, native_id, json.loads(session["identity_json"])):
            return None
        if thread.get("name"):
            return title if thread["name"] == title else None
        result = rpc.request("thread/name/set", {**params, "name": title}, timeout=3)
        return title if isinstance(result, dict) else None
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return None


def _local_turns(conn, session):
    """Every dispatched turn must have a final, matching provider receipt."""
    expected = {}
    for work, scope, state, dispatch, turn, result in conn.execute(
        """SELECT work_id,scope_id,state,dispatch_state,native_turn_id,result_json
           FROM work_runs WHERE session_id=? ORDER BY rowid""",
        (session["id"],),
    ):
        if state in ACTIVE:
            raise WorkError(_BUSY)
        if work != session["work_id"] or scope != session["scope_id"]:
            raise WorkError(_CHANGED)
        if (
            dispatch == "NOT_SENT"
            and not turn
            and state in {"CANCELLED", "INTERRUPTED", "FAILED"}
        ):
            continue
        status = {
            "COMPLETED": "completed",
            "FAILED": "failed",
            "CANCELLED": "interrupted",
        }.get(state)
        if not status or not turn or turn in expected or dispatch != "ACCEPTED":
            raise WorkError(_CHANGED)
        # A completed provider turn can still fail Core's desktop delivery checks.
        native_status = json.loads(result or "{}").get("status")
        if state == "FAILED" and native_status == "completed":
            status = native_status
        if native_status and native_status != status:
            raise WorkError(_CHANGED)
        expected[turn] = status
    return expected


def _guard(service, work_id, session_id, command):
    """Check again at the writer boundary, after the slow read-only probes."""
    conn = service.conn
    row = service.one("work_sessions", session_id, work_id)
    metadata = public_thread(row)
    if not metadata["owned"]:
        raise WorkError("CODEX_THREAD_NOT_OWNED")
    if command.expected_thread_id != row["native_session_id"]:
        raise WorkError(_CHANGED)
    if metadata["archive_state"] == "UNAVAILABLE":
        raise WorkError(_UNCERTAIN)
    if row["revision"] != command.expected_revision:
        raise WorkError("SESSION_REVISION_CONFLICT")
    if row["state"] not in {"READY", "DISCONNECTED", "ARCHIVED", "UNAVAILABLE"}:
        raise WorkError(_BUSY)
    if command.archived:
        if metadata["archive_state"] not in {"LOCAL", "RESTORED"}:
            raise WorkError(_CHANGED)
    elif metadata["archive_state"] != "ARCHIVED" or row["state"] != "ARCHIVED":
        raise WorkError(_CHANGED)
    try:
        native_target(service, row)
    except WorkError as error:
        raise WorkError(_CHANGED) from error
    if (
        not conn.execute(
            """SELECT 1 FROM protection_work_links WHERE kind='session' AND object_id=?
               AND work_id=? AND task_id=? AND basis='MANAGED_PROTOCOL'""",
            (row["binding_id"], work_id, row["task_id"] or ""),
        ).fetchone()
        or conn.execute(
            """SELECT 1 FROM work_sessions WHERE id<>? AND source_id='local' AND provider='CODEX'
               AND store_id=? AND native_session_id=? LIMIT 1""",
            (session_id, row["store_id"], row["native_session_id"]),
        ).fetchone()
    ):
        raise WorkError(_CHANGED)
    if (
        service.reserved_team(session_id)
        or conn.execute(
            """SELECT 1 FROM work_pending_instructions WHERE session_id=? AND state IN ('PENDING','HELD')
           UNION ALL SELECT 1 FROM work_stage_steps st JOIN work_stage_plans p ON p.id=st.plan_id
           WHERE st.session_id=? AND p.state IN ('ACTIVE','HELD') LIMIT 1""",
            (session_id, session_id),
        ).fetchone()
    ):
        raise WorkError(_BUSY)
    return row, _local_turns(conn, row)


def _check_native(rpc, identity, native_id, expected):
    """Read metadata and paged turn headers only. No messages or tool output."""
    deadline = time.monotonic() + 12

    def read(method, params):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise WorkError(_FAILED)
        return rpc.request(method, params, timeout=min(5, remaining))

    target = {"threadId": native_id, "includeTurns": False}
    thread = read("thread/read", target).get("thread")
    if not _matches(thread, native_id, identity):
        raise WorkError(_CHANGED)
    if thread.get("status", {}).get("type") not in {"notLoaded", "idle"}:
        raise WorkError(_BUSY)
    params = {
        "threadId": native_id,
        "itemsView": "notLoaded",
        "limit": 100,
        "sortDirection": "asc",
    }
    observed = set()
    cursors = set()
    revision = None
    while True:
        page = read("thread/turns/list", params)
        if not isinstance(page.get("data"), list):
            raise WorkError(_CHANGED)
        if cursors and page.get("itemsRevision") != revision:
            raise WorkError(_CHANGED)
        revision = page.get("itemsRevision")
        for item in page["data"]:
            key = item.get("id")
            if item.get("status") == "inProgress":
                raise WorkError(_BUSY)
            if (
                key in observed
                or key not in expected
                or item.get("status") != expected[key]
            ):
                raise WorkError(_CHANGED)
            observed.add(key)
        cursor = page.get("nextCursor")
        if cursor is None:
            break
        if (
            not isinstance(cursor, str)
            or not cursor
            or cursor in cursors
            or not page["data"]
        ):
            raise WorkError(_CHANGED)
        cursors.add(cursor)
        params = {**params, "cursor": cursor}
    if observed != set(expected):
        raise WorkError(_CHANGED)
    # Refuse a concurrent continuation while paginating, including a newly active turn.
    current = read("thread/read", target).get("thread")
    if not _matches(current, native_id, identity) or any(
        current.get(key) != thread.get(key)
        for key in ("status", "updatedAt", "path", "sessionId")
    ):
        raise WorkError(_CHANGED)


def _replay(receipt):
    if receipt.get("reason_code"):
        raise WorkError(receipt["reason_code"])
    return receipt


def _reserve(service, work_id, session_id, command, expected, identity):
    """Durable intent prevents a retry after a lost RPC answer or Core restart."""
    claimed = False

    def apply(conn, timestamp):
        nonlocal claimed
        current, turns = _guard(service, work_id, session_id, command)
        if expected != turns or json.loads(current["identity_json"]) != identity:
            raise WorkError(_CHANGED)
        capabilities = json.loads(current["capabilities_json"])
        capabilities["codex_archive_state"] = "UNAVAILABLE"
        # Retain the unique native-session reservation until the write returns.
        # ARCHIVING cannot dispatch, reconnect or be resumed after a crash.
        conn.execute(
            """UPDATE work_sessions SET state='ARCHIVING',generation=NULL,reason_code=?,
            capabilities_json=?,revision=revision+1,updated_at=? WHERE id=?""",
            (_UNCERTAIN, encoded(capabilities), timestamp, session_id),
        )
        service.ledger(
            conn,
            session_id,
            EventType.USER_APPROVED,
            "CODEX_ARCHIVE_REQUESTED",
            work_id=work_id,
            archived=command.archived,
            request_id=str(command.request_id),
            authorization_digest=digest(command.model_dump(mode="json")),
        )
        claimed = True
        return {"reason_code": _UNCERTAIN}

    receipt = service.work._command(_OPERATION, [work_id, session_id], command, apply)
    return None if claimed else _replay(receipt)


def _finish(service, work_id, session_id, command, confirmed):
    with service.db.transaction() as conn:
        row = service.one("work_sessions", session_id, work_id)
        if (
            row["native_session_id"] != command.expected_thread_id
            or public_thread(row)["archive_state"] != "UNAVAILABLE"
        ):
            raise WorkError(_UNCERTAIN)
        capabilities = json.loads(row["capabilities_json"])
        state = "ARCHIVED" if command.archived else "RESTORED"
        reason = "CODEX_THREAD_" + state if confirmed else _UNCERTAIN
        if confirmed:
            capabilities["codex_archive_state"] = state
        conn.execute(
            """UPDATE work_sessions SET state='ARCHIVED',generation=NULL,reason_code=?,
            capabilities_json=?,revision=revision+1,updated_at=? WHERE id=?""",
            (reason, encoded(capabilities), now(), session_id),
        )
        service.ledger(
            conn,
            session_id,
            EventType.SESSION_COMPLETED if confirmed else EventType.SESSION_FAILED,
            reason,
            work_id=work_id,
            request_id=str(command.request_id),
        )
        if not confirmed:
            return {"reason_code": _UNCERTAIN}
        current = service.one("work_sessions", session_id, work_id)
        result = {
            "session_id": session_id,
            "revision": current["revision"],
            "state": "ARCHIVED",
            "archived": command.archived,
            "codex_thread": public_thread(current),
        }
        conn.execute(
            "UPDATE work_requests SET response_json=? WHERE request_id=?",
            (encoded(result), str(command.request_id)),
        )
        return result


def manage_thread(runtime, work_id, session_id, command):
    """Archive locally as well. Restoring in Codex never restores Work authority."""
    if not command.confirmed:
        raise WorkError("CODEX_ARCHIVE_CONFIRM_REQUIRED", 422)
    claimed = False
    try:
        with runtime.service() as service:
            previous = service.work.receipt(_OPERATION, [work_id, session_id], command)
            if previous:
                return _replay(previous)
            row, expected = _guard(service, work_id, session_id, command)
            identity = json.loads(row["identity_json"])
            selected = service.validate_selection(
                row["application_id"],
                row["store_id"],
                row["scope_id"],
                expected=identity,
            )
            if selected["source_id"] != "local" or selected["provider"] != "CODEX":
                raise WorkError(_CHANGED)
        prepared = runtime.domains.prepare_execution(identity, "CODEX")
        if not isinstance(prepared, PreparedExecution) or prepared.proof is not None:
            raise WorkError(_CHANGED)
        with RpcProcess(**prepared.launch) as rpc:
            provider = CodexProvider(rpc)
            provider.initialize(timeout=5)
            home = provider.reported_home
            if not isinstance(home, str) or _path_key(home) != _path_key(
                identity["store_path"]
            ):
                raise WorkError(_CHANGED)
            verify_client(provider, row, None)
            _check_native(rpc, identity, command.expected_thread_id, expected)
            with runtime.lock:
                channel = runtime.channels.get(session_id)
                if channel and (
                    channel.get("run_id")
                    or channel.get("native_session_id") != command.expected_thread_id
                    or channel.get("generation") != row["generation"]
                ):
                    raise WorkError(_BUSY)
                with runtime.journal() as service:
                    result = _reserve(
                        service, work_id, session_id, command, expected, identity
                    )
                    if result is not None:
                        return result
                claimed = True
            confirmed = False
            try:
                runtime.close_session(session_id)
                method = "thread/archive" if command.archived else "thread/unarchive"
                answer = rpc.request(
                    method, {"threadId": command.expected_thread_id}, timeout=10
                )
                confirmed = isinstance(answer, dict) and (
                    answer == {}
                    if command.archived
                    else _matches(
                        answer.get("thread"), command.expected_thread_id, identity
                    )
                )
            finally:
                with runtime.journal() as service:
                    result = _finish(service, work_id, session_id, command, confirmed)
            return _replay(result)
    except WorkError:
        raise
    except (
        AttributeError,
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        sqlite3.Error,
    ) as error:
        raise WorkError(_UNCERTAIN if claimed else _FAILED) from error
