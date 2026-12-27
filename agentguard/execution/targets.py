"""Bind a detached session to its original native object before starting a client."""

from __future__ import annotations

import json
import os
from pathlib import Path

from agentguard.work.service import WorkError

from . import dsh, kimi
from .providers import CodexProvider, DshTextProvider, ProviderClient, _path_key
from .service import digest


def _registered(service, session, identity):
    """Check the selected records again without launching a client or waking WSL."""
    app = service.conn.execute(
        """SELECT a.source_id,a.metadata_json,s.source_id,s.identity_digest,a.path
           FROM discovery_applications a JOIN protection_scopes s ON s.id=?
           WHERE a.id=?""",
        (session["scope_id"], session["application_id"]),
    ).fetchone()
    source, provider = session["source_id"], session["provider"]
    entry = json.loads(app[1]) if app else {}
    if (
        not app
        or app[0] != source
        or app[2] != source
        or app[3] != identity["scope"]
        or entry.get("provider") != provider
        or entry.get("identity") != identity["application"]
        # Inventory updates can report a native process with no separate
        # interpreter entry. The registered executable remains authoritative.
        or _path_key(app[4]) != _path_key(identity["entry_path"])
        or any(
            path is not None
            and (
                not isinstance(path, str)
                or _path_key(path) != _path_key(identity["entry_path"])
            )
            for path in (entry.get("entry_path"), entry.get("path"))
        )
    ):
        raise WorkError("EXECUTION_IDENTITY_CHANGED")
    if provider == dsh.PROVIDER:
        if (
            source != "local"
            or not session["read_only"]
            or session["store_id"] != dsh.STORE
            or identity["store"] != dsh.STORE
            or identity["store_path"] != dsh.STORE
        ):
            raise WorkError("DSH_TEXT_REVIEW_ONLY", 422)
        return
    if provider == kimi.PROVIDER and session["store_id"] == kimi.STORE:
        if (identity["store_path"] != kimi.STORE or not session["read_only"]
                or identity["binding"]["kind"] not in ("NATIVE", "WSL")):
            raise WorkError("KIMI_TEXT_REVIEW_ONLY", 422)
        return
    if provider not in {"CODEX", "KIMI_CODE"}:
        raise WorkError("EXECUTION_PROVIDER_UNSUPPORTED", 422)
    store = service.conn.execute(
        """SELECT path,metadata_json FROM discovery_session_stores
           WHERE id=? AND source_id=? AND provider=?""",
        (session["store_id"], source, provider),
    ).fetchone()
    if (
        not store
        or store[0] != identity["store_path"]
        or json.loads(store[1]).get("identity") != identity["store"]
    ):
        raise WorkError("EXECUTION_STORE_IDENTITY_CHANGED")


def native_target(service, session, *, connecting=False):
    identity = json.loads(session["identity_json"])
    grant = json.loads(session["authorization_json"])
    if (
        grant.get("consent") is not True
        or grant.get("identity_digest") != digest(identity)
        or grant.get("read_only") != bool(session["read_only"])
        or identity["binding"]["source_id"] != session["source_id"]
        or (identity["binding"]["kind"] == "NATIVE")
        != (session["source_id"] == "local")
    ):
        raise WorkError("EXECUTION_IDENTITY_CHANGED")
    _registered(service, session, identity)
    native = session["native_session_id"]
    binding = session["binding_id"]
    # A reconnect must not silently switch to another valid thread of the
    # same Work. First CONTINUE and FORK have no prior activation receipt.
    prior = service.conn.execute(
        """SELECT payload_safe_json FROM evidence_ledger_events
           WHERE subject_ref=? AND event_type='SESSION_ACTIVATED' AND result='CONNECTED'
           ORDER BY sequence DESC LIMIT 1""",
        (session["id"],),
    ).fetchone()
    if prior:
        recorded = json.loads(prior[0])
        if (
            recorded.get("binding_id") != binding
            or recorded.get("work_id") != session["work_id"]
        ):
            raise WorkError("EXECUTION_PROVIDER_SESSION_ID_MISMATCH")
    if session["provider"] == kimi.PROVIDER and (
        session["store_id"] != kimi.STORE or session["mode"] != "NEW"
    ):
        raise WorkError("KIMI_REVIEW_NO_RESUME", 422)
    if session["provider"] == dsh.PROVIDER and (
        session["mode"] == "FORK" or (session["mode"] == "CONTINUE" and not prior)
    ):
        raise WorkError("DSH_TEXT_REVIEW_ONLY", 422)
    if connecting and session["mode"] == "NEW":
        if binding or native:
            raise WorkError("SESSION_BINDING_UNEXPECTED")
        return None
    if not binding:
        raise WorkError("SESSION_BINDING_REQUIRED")
    row = service.conn.execute(
        "SELECT source_id,store_id,provider,provider_session_id,metadata_json FROM protection_sessions WHERE id=?",
        (binding,),
    ).fetchone()
    if (
        not row
        or tuple(row[:3])
        != (session["source_id"], session["store_id"], session["provider"])
        or not row[3]
    ):
        raise WorkError("SESSION_BINDING_MISMATCH")
    fork = connecting and session["mode"] == "FORK"
    if (fork and native) or (not fork and row[3] != native):
        raise WorkError("EXECUTION_PROVIDER_SESSION_ID_MISMATCH")
    metadata = json.loads(row[4])
    if metadata.get("verification_status") == "HISTORICAL_UNVERIFIED":
        raise WorkError("SESSION_BINDING_UNVERIFIED")
    if (
        metadata.get("store_id", row[1]) != row[1]
        or metadata.get("provider", row[2]) != row[2]
    ):
        raise WorkError("SESSION_BINDING_MISMATCH")
    if metadata.get("session_id", row[3]) != row[3]:
        raise WorkError("EXECUTION_PROVIDER_SESSION_ID_MISMATCH")
    if not isinstance(metadata.get("cwd"), str) or _path_key(
        metadata["cwd"]
    ) != _path_key(identity["binding"]["root"]):
        raise WorkError("SESSION_WORKSPACE_MISMATCH")
    return row[3]


def _verify_thread(provider, session, identity, thread_id, service):
    # Imported history belongs to the selected user. Compare against our
    # most recent dispatch only once an ASG turn has actually been sent.
    last = None
    if service:
        last = service.conn.execute(
            """SELECT native_turn_id,state,json_extract(result_json,'$.status')
               FROM work_runs WHERE work_id=? AND session_id=?
               AND dispatch_state<>'NOT_SENT' ORDER BY rowid DESC LIMIT 1""",
            (session["work_id"], session["id"]),
        ).fetchone()
    # A new thread may not have a rollout yet. Read the live identity and
    # status for every send, without asking to hydrate an empty history.
    row = provider.rpc.request(
        "thread/read", {"threadId": thread_id, "includeTurns": False}, timeout=10
    ).get("thread")
    if not isinstance(row, dict) or row.get("id") != thread_id:
        raise WorkError("EXECUTION_PROVIDER_SESSION_ID_MISMATCH")
    if not isinstance(row.get("cwd"), str) or _path_key(row["cwd"]) != _path_key(
        identity["binding"]["root"]
    ):
        raise WorkError("SESSION_WORKSPACE_MISMATCH")
    status = row.get("status") or {}
    if not isinstance(status, dict) or status.get("type") not in {"idle", "notLoaded"}:
        raise WorkError("SESSION_BUSY")
    if last is None:
        return
    data = provider.rpc.request(
        "thread/turns/list",
        {
            "threadId": thread_id,
            "itemsView": "notLoaded",
            "limit": 1,
            "sortDirection": "desc",
        },
        timeout=10,
    ).get("data")
    turn = data[0] if isinstance(data, list) and len(data) == 1 else None
    if not isinstance(turn, dict) or not last[0] or turn.get("id") != last[0]:
        raise WorkError("CODEX_THREAD_CHANGED")
    terminal = {
        "COMPLETED": "completed",
        "CANCELLED": "interrupted",
        "FAILED": "failed",
    }
    if turn.get("status") not in terminal.values():
        raise WorkError("SESSION_BUSY")
    # Core can fail a file delivery after the provider completed successfully.
    expected = last[2] or terminal.get(last[1])
    if last[1] != "UNCERTAIN" and expected != turn["status"]:
        raise WorkError("CODEX_THREAD_CHANGED")


def verify_client(provider, session, thread_id, *, service=None, dispatch_run=None):
    """Check the running provider and, on dispatch, its bound session handle."""
    if not isinstance(provider, ProviderClient):
        return
    if provider.provider != session["provider"]:
        raise WorkError("EXECUTION_PROVIDER_UNSUPPORTED", 422)
    identity = json.loads(session["identity_json"])
    if isinstance(provider, kimi.KimiReviewProvider):
        if (session["store_id"] != kimi.STORE or not session["read_only"]
                or provider.rpc.workspace != identity["binding"]["root"]
                or provider.rpc.review_id != identity["store"]):
            raise WorkError("KIMI_TEXT_PROFILE_UNVERIFIED", 422)
        if dispatch_run and (thread_id != session["native_session_id"]
                             or provider._session(thread_id) != {"cwd": "/work", "read_only": True}):
            raise WorkError("EXECUTION_PROVIDER_SESSION_ID_MISMATCH")
        return
    if session["source_id"] == "local" and os.name == "nt":
        import psutil

        try:
            same = Path(psutil.Process(provider.rpc.pid).exe()).samefile(
                identity["entry_path"]
            )
        except (psutil.Error, OSError, ValueError, AttributeError):
            same = False
        if not same:
            raise WorkError("EXECUTION_IDENTITY_CHANGED")
    if dispatch_run:
        if not thread_id or thread_id != session["native_session_id"]:
            raise WorkError("EXECUTION_PROVIDER_SESSION_ID_MISMATCH")
        bound = provider._session(thread_id)
        if _path_key(bound["cwd"]) != _path_key(identity["binding"]["root"]) or bound[
            "read_only"
        ] != bool(session["read_only"]):
            raise WorkError("EXECUTION_PROVIDER_SCOPE_MISMATCH")
    if isinstance(provider, DshTextProvider):
        if (
            session["source_id"] != "local"
            or not session["read_only"]
            or session["store_id"] != dsh.STORE
        ):
            raise WorkError("DSH_TEXT_REVIEW_ONLY", 422)
        return
    if not isinstance(provider, CodexProvider):
        return
    if identity["binding"]["kind"] == "WSL":
        proof = provider._scope_proof
        if (
            not proof
            or not proof.authentic()
            or proof.identity_digest != digest(identity)
        ):
            raise WorkError("EXECUTION_SCOPE_PROOF_INVALID")
    elif session["source_id"] != "local":
        raise WorkError("EXECUTION_PROVIDER_UNSUPPORTED", 422)
    home = getattr(provider, "reported_home", None)
    if not isinstance(home, str) or _path_key(home) != _path_key(
        identity["store_path"]
    ):
        raise WorkError("EXECUTION_STORE_IDENTITY_CHANGED")
    if session["source_id"] == "local" and os.name == "nt":
        try:
            same_home = Path(home).samefile(identity["store_path"])
        except (OSError, ValueError):
            same_home = False
        if not same_home:
            raise WorkError("EXECUTION_STORE_IDENTITY_CHANGED")
    if thread_id:
        _verify_thread(provider, session, identity, thread_id, service)
