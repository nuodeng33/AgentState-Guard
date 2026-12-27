"""Exact before/after file facts for a single managed run.

The caller identifies the run, not the versions to write. Both endpoints of
the comparison come from that run, even when other captures happened between.
"""

from __future__ import annotations

import hashlib
import json

from .protection import ProtectionError, same_entry
from .protection_helper import sensitive_path


def verified_legacy_handoff(conn, run_id, row, result):
    """Older owner handoffs omitted the scope. Require the exact saved receipt."""
    if (
        "scope_id" in result
        or row["state"] != "INTERRUPTED"
        or row["reason_code"] != "RUN_HANDOFF_CONFIRMED"
        or row["history_status"] == "SUMMARY_ONLY"
        or result.get("status") != "AVAILABLE"
        or result.get("baseline_id") != row["baseline_id"]
        or not result.get("version_id")
        or result.get("reason_code") != "RUN_HANDOFF_SNAPSHOT"
    ):
        return False
    event = conn.execute(
        """SELECT payload_json,payload_digest FROM work_run_events
           WHERE run_id=? AND type='RECONCILIATION' ORDER BY seq DESC LIMIT 1""",
        (run_id,),
    ).fetchone()
    if not event or hashlib.sha256(event[0].encode()).hexdigest() != event[1]:
        return False
    receipt = json.loads(event[0])
    return (
        receipt.get("reason_code") == row["reason_code"]
        and receipt.get("baseline_id") == row["baseline_id"]
        and receipt.get("version_id") == result["version_id"]
    )


def load_run_changes(service, scope_id, work_id, session_id, run_id):
    row = service._one(
        """SELECT r.baseline_id,r.file_result_json,r.state,r.history_status,r.reason_code,
                  s.source_id,p.status AS scope_status,p.binding_json
             FROM work_runs r
             JOIN work_sessions s ON s.id=r.session_id AND s.work_id=r.work_id AND s.scope_id=r.scope_id
             JOIN protection_scopes p ON p.id=r.scope_id AND p.source_id=s.source_id
            WHERE r.id=? AND r.work_id=? AND r.session_id=? AND r.scope_id=?""",
        (run_id, work_id, session_id, scope_id),
        missing="PROTECTION_RUN_NOT_FOUND",
    )
    if row["state"] not in {"COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED"}:
        raise ProtectionError("PROTECTION_RUN_BUSY")
    result = json.loads(row["file_result_json"] or "{}")
    if (
        row["history_status"] == "SUMMARY_ONLY"
        or result.get("status") != "AVAILABLE"
        or result.get("baseline_id") != row["baseline_id"]
        or not result.get("version_id")
        or (
            result.get("scope_id") != scope_id
            and not verified_legacy_handoff(service.conn, run_id, row, result)
        )
    ):
        raise ProtectionError("PROTECTION_RUN_CAPTURE_UNAVAILABLE", 410)
    before_id, after_id = row["baseline_id"], result["version_id"]
    versions = {
        r["id"]: r
        for r in service._rows(
            """SELECT id,created_at,available,metadata_available FROM protection_versions
              WHERE scope_id=? AND id IN (?,?)""",
            (scope_id, before_id, after_id),
        )
    }
    if set(versions) != {before_id, after_id} or any(
        not v["available"] or not v["metadata_available"] for v in versions.values()
    ):
        raise ProtectionError("PROTECTION_VERSION_EXPIRED", 410)
    before = service._manifest(before_id)
    after = service._manifest(after_id) if after_id != before_id else before
    files = []
    for file_id in before.keys() | after.keys():
        original, final = before.get(file_id), after.get(file_id)
        if same_entry(original, final):
            continue
        entries = [e for e in (original, final) if e is not None]
        if all(e["category"] == "excluded" for e in entries):
            continue
        path = entries[0]["relative_path"]
        if any(e["file_id"] != file_id or e["relative_path"] != path for e in entries):
            raise ProtectionError("PROTECTION_MANIFEST_INVALID")
        can_recover = not sensitive_path(path) and all(
            e["category"] == "restorable" for e in entries
        )
        change = (
            "ADDED" if original is None else "REMOVED" if final is None else "MODIFIED"
        )
        permissions_changed = False
        if can_recover and original and final:
            permissions_changed = not same_entry(
                original,
                {**original, "permission_proof": final.get("permission_proof")},
            )
            if (
                permissions_changed
                and original["content_digest"] == final["content_digest"]
            ):
                change = "PERMISSIONS"
        files.append(
            {
                "file_id": file_id,
                "relative_path": path,
                "category": "restorable" if can_recover else "unavailable",
                "change": change,
                "permissions_changed": permissions_changed,
            }
        )
    files.sort(key=lambda f: f["relative_path"])
    facts = {
        "work_id": work_id,
        "session_id": session_id,
        "run_id": run_id,
        "scope_id": scope_id,
        "source_id": row["source_id"],
        "environment": json.loads(row["binding_json"])["kind"],
        "scope_status": row["scope_status"],
        "attribution": "UNATTRIBUTED",
        "baseline_id": before_id,
        "version_id": after_id,
        "baseline_at": versions[before_id]["created_at"],
        "captured_at": versions[after_id]["created_at"],
        "coverage": service._manifest_summary(after)["coverage"],
        "files": files,
    }
    return facts, before, after
