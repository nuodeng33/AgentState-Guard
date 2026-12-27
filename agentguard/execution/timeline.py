"""Read the work's actual exchanges without starting, resuming or messaging a client.

A planned assignment and a handoff are different facts. The former is in the
approved graph, the latter only exists if the recipient's frozen input contains
the source checkpoint. Neither is a human read receipt.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re

from agentguard.work.service import WorkError

from .providers import MESSAGE_PHASES, public_text
from .service import ACTIVE, TERMINAL, digest

_PREVIEW = 640
_HIDDEN_BLOCK = re.compile(
    r"<(think|thinking|reasoning)\b[^>]*>.*?(?:</\1>|$)", re.IGNORECASE | re.DOTALL
)


def _preview(value):
    """Recheck joined public chunks before making a work-wide excerpt."""
    return public_text(_HIDDEN_BLOCK.sub("", value or "")).strip()


def _cursor(work, member, row):
    data = json.dumps(
        [work, member, row["at"], row["id"]], separators=(",", ":")
    ).encode()
    return base64.urlsafe_b64encode(data).decode("ascii")


def _boundary(work, member, cursor):
    if not cursor:
        return None
    try:
        w, m, at, key = json.loads(
            base64.b64decode(cursor, altchars=b"-_", validate=True)
        )
        if (
            (w, m) == (work, member)
            and isinstance(at, str)
            and isinstance(key, str)
            and cursor == _cursor(work, member, {"at": at, "id": key})
        ):
            return at, key
    except (TypeError, ValueError):
        pass
    raise WorkError("TIMELINE_CURSOR_INVALID", 422)


def _link(run, seq=None):
    return {"session_id": run["session_id"], "run_id": run["id"], "event_seq": seq}


def _row(
    base,
    key,
    at,
    kind,
    state,
    sender,
    recipient,
    text="",
    *,
    origin=None,
    destination=None,
    reason=None,
    truncated=False,
    artifact=None,
    version=None,
):
    text = _preview(text)
    return {
        "id": key,
        "at": at,
        "kind": kind,
        "state": state,
        "from": sender,
        "to": recipient,
        "task_id": base.get("task_id"),
        "task_title": _preview(base.get("title")) or None,
        "team_id": base.get("team_id"),
        "round": base.get("round"),
        "text": text[:_PREVIEW],
        "truncated": truncated or len(text) > _PREVIEW,
        "origin": origin,
        "destination": destination,
        "reason_code": reason
        if reason and re.fullmatch("[A-Z0-9_]{1,96}", reason)
        else None,
        "artifact_id": artifact,
        "version": version,
    }


def _records(cursor):
    keys = [col[0] for col in cursor.description]
    for values in cursor:
        yield dict(zip(keys, values))


def _members(conn, work):
    return list(
        _records(
            conn.execute(
                """SELECT id AS session_id,COALESCE(NULLIF(nickname,''),provider) AS name,
                  provider,source_id,substr(native_session_id,-8) AS native_id_suffix,state AS archived
             FROM work_sessions WHERE work_id=? ORDER BY created_at,id""",
                (work,),
            )
        )
    )


def _steps(conn, work):
    rows = _records(
        conn.execute(
            """SELECT st.task_id,st.session_id,st.state,st.run_id,st.reason_code,
                  p.id AS plan_id,p.state AS plan_state,p.reason_code AS plan_reason,
                  t.title,t.created_at,st.activated_at,n.plan_id AS team_id,n.kind,n.round,n.repair,
                  substr(n.summary,1,641) AS summary,n.receipt_json,
                  w.lead_session_id,c.completed_at,r.updated_at AS run_updated_at
             FROM work_stage_plans p
             JOIN work_stage_steps st ON st.plan_id=p.id
             JOIN work_tasks t ON t.id=st.task_id AND t.work_id=p.work_id
             JOIN work_sessions s ON s.id=st.session_id AND s.work_id=p.work_id
             LEFT JOIN work_runs r ON r.id=st.run_id AND r.session_id=s.id AND r.work_id=p.work_id
             LEFT JOIN work_team_nodes n ON n.task_id=t.id AND n.plan_id=p.id
             LEFT JOIN work_teams w ON w.plan_id=n.plan_id
             LEFT JOIN work_stage_completions c ON c.task_id=t.id AND c.run_id=st.run_id
                  AND c.work_id=p.work_id
            WHERE p.work_id=? ORDER BY st.rowid""",
            (work,),
        )
    )
    return {step["task_id"]: step for step in rows}


def _checkpoint(conn, work, step):
    """A link to a verified terminal message, or to the run if only a summary remains."""
    if not step or not step["run_id"] or not step["completed_at"]:
        return None
    rid = step["run_id"]
    first = (json.loads(step["receipt_json"] or "[]") or [{}])[0]
    found = conn.execute(
        """SELECT r.id,e.seq FROM work_runs r LEFT JOIN work_run_events e
                ON e.run_id=r.id AND e.seq=? AND e.type='TEXT' AND e.payload_digest=?
            WHERE r.id=? AND r.session_id=? AND r.work_id=? AND r.state='COMPLETED'""",
        (first.get("seq"), first.get("digest"), rid, step["session_id"], work),
    ).fetchone()
    return (
        {"session_id": step["session_id"], "run_id": rid, "event_seq": found[1]}
        if found
        else None
    )


def _dispatch(run, receipts):
    for kind in ("DISPATCH_ACCEPTED", "DISPATCH_INTENT", "INPUT"):
        if kind in receipts:
            seq, at = receipts[kind]
            break
    else:
        seq, at = None, run["created_at"]
    if "DISPATCH_ACCEPTED" in receipts and run["dispatch_state"] == "ACCEPTED":
        state = "ACCEPTED"
    elif run["state"] == "CANCELLED":
        state = "CANCELLED"
    elif run["state"] in {"UNCERTAIN", "FAILED", "INTERRUPTED"}:
        state = (
            "UNCERTAIN"
            if run["state"] == "UNCERTAIN" or run["dispatch_state"] != "NOT_SENT"
            else "FAILED"
        )
    elif run["state"] in TERMINAL:
        state = "RECORDED"
    else:
        state = "SENDING" if "DISPATCH_INTENT" in receipts else "QUEUED"
    return state, at, _link(run, seq)


def _incoming(conn, work, run, step, tasks, plans, receipts):
    sender, sid, rid = None, run["session_id"], run["id"]
    state, at, destination = _dispatch(run, receipts)
    if not step:
        if "INPUT" in receipts:
            yield _row(
                run,
                "input/" + rid,
                at,
                "INSTRUCTION",
                state,
                None,
                sid,
                run["input_summary"],
                destination=destination,
                truncated=len(run["input_summary"]) >= 200,
            )
        return
    if run["history_status"] == "SUMMARY_ONLY":
        return
    raw = conn.execute(
        "SELECT input_json FROM work_runs WHERE id=? AND work_id=?", (rid, work)
    ).fetchone()[0]
    snapshot = json.loads(raw)
    stamp = snapshot.get("stage_plan") or {}
    team = snapshot.get("team") or {}
    if (
        digest(snapshot) != run["input_digest"]
        or stamp.get("plan_id") != step["plan_id"]
        or stamp.get("task_id") != step["task_id"]
        or team.get("id") != step["team_id"]
        or team.get("kind") != step["kind"]
        or team.get("round") != step["round"]
    ):
        return
    if step["kind"] == "EXECUTE":
        sender = step["lead_session_id"]
        prior = plans.get((step["team_id"], step["round"]))
        yield _row(
            step,
            "assign/" + step["task_id"],
            at,
            "ASSIGNMENT",
            state,
            sender,
            sid,
            snapshot.get("input"),
            origin=_checkpoint(conn, work, prior),
            destination=destination,
        )
    elif not team or (
        step["kind"] == "PLAN" and step["round"] == 1 and not step["repair"]
    ):
        yield _row(
            step,
            "input/" + rid,
            at,
            "INSTRUCTION",
            state,
            None,
            sid,
            team.get("goal") or snapshot.get("input"),
            destination=destination,
        )

    # Only the embedded payload was shared. A graph edge alone grants no access.
    sources = team.get("handoffs", []) if team else stamp.get("predecessors", [])
    for source in sources:
        if not team and not source.get("excerpts"):
            continue
        source_id = source.get("run_id")
        origin = tasks.get(source.get("task_id"))
        if not origin and not team:
            # Manual predecessors from an older plan have no team node.
            linked = conn.execute(
                """SELECT r.id AS run_id,r.session_id,c.completed_at
                FROM work_stage_completions c JOIN work_runs r ON r.id=c.run_id AND r.work_id=c.work_id
                WHERE c.work_id=? AND c.task_id=? AND c.run_id=?""",
                (work, source.get("task_id"), source_id),
            ).fetchone()
            if linked:
                origin = {
                    "run_id": linked[0],
                    "session_id": linked[1],
                    "completed_at": linked[2],
                    "receipt_json": None,
                }
        if (
            not origin
            or origin["run_id"] != source_id
            or origin["session_id"] == sid
            or (
                team
                and (origin["team_id"] != team["id"] or origin["kind"] != "EXECUTE")
            )
        ):
            continue
        link = _checkpoint(conn, work, origin)
        if not link:
            continue
        if team:
            body = source.get("summary") or ""
        else:
            parts = source["excerpts"]
            link["event_seq"] = parts[0]["seq"]
            body = "".join(p["text"] for p in parts)
        yield _row(
            step,
            "handoff/" + rid + "/" + source_id,
            at,
            "HANDOFF",
            state,
            origin["session_id"],
            sid,
            body,
            origin=link,
            destination=destination,
            truncated=bool(source.get("excerpt")) or "[… excerpt …]" in body,
        )


def _public_events(conn, run, base, receipts, transfers_only):
    """Coalesce streamed text by native item within one run. Never echo user answers."""
    sid, rid = run["session_id"], run["id"]
    messages, phases, questions, responses = {}, {}, {}, {}
    guidance, confirmations = {}, {}
    rows = conn.execute(
        """SELECT seq,type,observed_at,payload_json,payload_digest,action_ref,response_to
             FROM work_run_events WHERE run_id=? AND type IN (
                 'INPUT','DISPATCH_INTENT','DISPATCH_ACCEPTED','QUESTION','APPROVAL',
                 'RESPONSE_INTENT','RESPONSE_DISPATCH_INTENT','RESPONSE_SENT','STATUS','TEXT',
                 'STEER_INTENT','STEER_ACCEPTED','STEER_REJECTED','STEER_UNCERTAIN',
                 'RUN_FAILED','RUN_UNCERTAIN','RUN_CANCELLED','RUN_COMPLETED','RECONCILIATION')
              AND (?=0 OR type IN ('INPUT','DISPATCH_INTENT','DISPATCH_ACCEPTED'))
             ORDER BY seq""",
        (rid, transfers_only),
    )
    for seq, kind, at, raw, sha, ref, reply_to in rows:
        if hashlib.sha256(raw.encode("utf-8")).hexdigest() != sha:
            raise WorkError("TIMELINE_RECORD_INVALID")
        receipts[kind] = seq, at
        if kind.startswith("STEER_"):
            payload = json.loads(raw)
            request = payload.get("request_id")
            if kind == "STEER_INTENT":
                guidance[seq] = (request, at, payload.get("input", ""))
            elif reply_to and request:
                confirmations[reply_to, request] = (
                    seq,
                    kind.removeprefix("STEER_"),
                    payload.get("reason_code"),
                )
            continue
        if kind not in {
            "TEXT",
            "STATUS",
            "QUESTION",
            "APPROVAL",
            "RESPONSE_INTENT",
            "RESPONSE_DISPATCH_INTENT",
            "RESPONSE_SENT",
        }:
            continue
        payload = json.loads(raw)
        if kind in {"STATUS", "TEXT"}:
            key = payload.get("item_id")
            if type(key) not in (str, int):
                key = None
            if kind == "STATUS" and payload.get("kind") != "message.phase":
                continue
            if (
                any(
                    payload.get(field) is True
                    for field in ("secret", "private", "replay")
                )
                or payload.get("kind") == "reasoning"
                or payload.get("item_type") == "reasoning"
                or (
                    payload.get("phase") is not None
                    and payload["phase"] not in MESSAGE_PHASES
                )
            ):
                continue
            if payload.get("phase") in MESSAGE_PHASES:
                phases[key] = payload["phase"]
            if kind == "TEXT" and isinstance(payload.get("text"), str):
                record = messages.setdefault(key, [seq, at, ""])
                if len(record[2]) <= _PREVIEW:
                    record[2] = (record[2] + payload["text"])[: _PREVIEW + 1]
            continue
        if kind in {"APPROVAL", "QUESTION"}:
            fields = payload.get("questions", [])
            # Questions may solicit secrets. Keep all answers, command and path
            # fields out of the work-wide feed, even if the request is closed.
            text = " ".join(
                str(q.get("question") or q.get("header") or "")
                for q in fields
                if isinstance(q, dict) and not q.get("secret")
            )
            if not fields:
                text = payload.get("title") or ""
            questions[ref] = (kind, seq, at, text)
        else:
            responses[payload.get("action_ref")] = (kind, seq, at, reply_to)
    for seq, (request, at, body) in guidance.items():
        ack, state, reason = confirmations.get(
            (seq, request),
            (None, "SENDING" if run["state"] == "RUNNING" else "UNCERTAIN", None),
        )
        yield _row(
            base,
            f"guidance/{rid}/{seq}",
            at,
            "GUIDANCE",
            state,
            None,
            sid,
            body,
            origin=_link(run, seq),
            destination=_link(run, ack) if ack else None,
            reason=reason,
        )
    for key, (seq, at, body) in messages.items():
        phase = phases.get(key)
        progress = phase in ("commentary", "partial_answer")
        if not body.strip() or (
            base.get("kind") in {"PLAN", "REVIEW"} and not progress
        ):
            continue
        row = _row(
            base,
            f"message/{rid}/{seq}",
            at,
            "PROGRESS" if progress else "REPORT",
            "RECORDED",
            sid,
            None,
            body,
            origin=_link(run, seq),
            truncated=bool(run["output_truncated"]),
        )
        # A partial lead response may contain valid-looking assignments or a
        # PASS. Only the team controller can make those decisions effective.
        if phase == "partial_answer" and base.get("kind") in {"PLAN", "REVIEW"}:
            row["draft_role"] = base["kind"]
        yield row
    for ref, (kind, seq, at, text) in questions.items():
        response = responses.get(ref)
        state = "RECORDED"
        if not response and run["state"] in ("WAITING_APPROVAL", "WAITING_INPUT"):
            state = "WAITING"
        yield _row(
            base,
            f"request/{rid}/{seq}",
            at,
            kind,
            state,
            sid,
            None,
            text,
            origin=_link(run, seq),
        )
        if response:
            event, index, when, _ = response
            state = (
                "SENT"
                if event == "RESPONSE_SENT"
                else (
                    "UNCERTAIN"
                    if run["state"] == "UNCERTAIN" or run["state"] in TERMINAL
                    else "SENDING"
                    if event == "RESPONSE_DISPATCH_INTENT"
                    else "QUEUED"
                )
            )
            yield _row(
                base,
                f"response/{rid}/{seq}",
                when,
                "RESPONSE",
                state,
                None,
                sid,
                origin=_link(run, seq),
                destination=_link(run, index),
            )

    if run["state"] in ("FAILED", "INTERRUPTED", "CANCELLED", "UNCERTAIN"):
        seq, at = max(
            (
                receipts[k]
                for k in (
                    "RUN_COMPLETED",
                    "RUN_FAILED",
                    "RUN_CANCELLED",
                    "RUN_UNCERTAIN",
                    "RECONCILIATION",
                )
                if k in receipts
            ),
            default=(None, run["updated_at"]),
        )
        yield _row(
            base,
            "interrupt/" + rid,
            at,
            "INTERRUPTION",
            "FAILED" if run["state"] == "INTERRUPTED" else run["state"],
            None,
            sid,
            destination=_link(run, seq),
            reason=run["reason_code"],
        )


def _stage_items(conn, work, tasks, plans):
    for step in tasks.values():
        kind, tid, sid = step["kind"], step["task_id"], step["session_id"]
        if not step["run_id"] and kind == "EXECUTE":
            state = "QUEUED"
            if (
                step["state"] in {"REVOKED", "SKIPPED"}
                or step["plan_state"] == "REVOKED"
            ):
                state = "CANCELLED"
            elif step["state"] == "HELD" or step["plan_state"] == "HELD":
                state = "HELD"
            prior = plans.get((step["team_id"], step["round"]))
            yield _row(
                step,
                "assign/" + tid,
                step["created_at"],
                "ASSIGNMENT",
                state,
                step["lead_session_id"],
                sid,
                step["title"],
                origin=_checkpoint(conn, work, prior),
                reason=step["plan_reason"] if state == "HELD" else None,
            )
        if kind == "REVIEW" and step["completed_at"] and step["summary"]:
            yield _row(
                step,
                "review/" + tid,
                step["completed_at"],
                "REVIEW",
                "COMPLETED",
                sid,
                None,
                step["summary"],
                origin=_checkpoint(conn, work, step),
            )
        if step["state"] == "HELD" and step["plan_state"] == "HELD":
            yield _row(
                step,
                "hold/" + tid,
                step["run_updated_at"] or step["activated_at"] or step["created_at"],
                "INTERRUPTION",
                "HELD",
                None,
                sid,
                destination=_link({"id": step["run_id"], "session_id": sid})
                if step["run_updated_at"]
                else None,
                reason=step["reason_code"],
            )
    artifacts = conn.execute(
        """SELECT v.artifact_id,v.version,v.created_at,v.title,r.session_id,r.id,st.task_id
             FROM work_artifacts a JOIN work_artifact_versions v ON v.artifact_id=a.id
             JOIN work_runs r ON r.id=v.source_run_id AND r.work_id=a.work_id
             LEFT JOIN work_stage_steps st ON st.run_id=r.id AND st.session_id=r.session_id
            WHERE a.work_id=? AND v.source='AGENT_RUN'""",
        (work,),
    )
    for aid, version, at, title, sid, rid, task in artifacts:
        step = tasks.get(task)
        origin = _checkpoint(conn, work, step) or _link({"session_id": sid, "id": rid})
        yield _row(
            step or {},
            f"submission/{aid}/{version}",
            at,
            "DELIVERY",
            "COMPLETED",
            sid,
            None,
            title,
            origin=origin,
            artifact=aid,
            version=version,
        )


def timeline(conn, work, member, before, limit, transfers_only=False):
    """Keyset pagination on persisted dates and deterministic IDs in one snapshot."""
    scope = [member, "transfers"] if transfers_only else member
    boundary = _boundary(work, scope, before)
    members = _members(conn, work)
    for m in members:
        m["archived"] = m["archived"] == "ARCHIVED"
    allowed = {m["session_id"] for m in members}
    tasks = _steps(conn, work)
    plans = {
        (s["team_id"], s["round"]): s
        for s in tasks.values()
        if s["kind"] == "PLAN" and s["completed_at"]
    }
    page = []

    def order(item):
        return item["at"], item["id"]

    def add(rows):
        for row in rows:
            if transfers_only and row["kind"] not in {"ASSIGNMENT", "HANDOFF"}:
                continue
            if member and member not in (row["from"], row["to"]):
                continue
            if boundary and order(row) >= boundary:
                continue
            if any(sid and sid not in allowed for sid in (row["from"], row["to"])):
                continue
            page.append(row)
        if len(page) > limit:
            page.sort(key=order, reverse=True)
            del page[limit + 1 :]

    add(_stage_items(conn, work, tasks, plans))
    runs = _records(
        conn.execute(
            """SELECT r.id,r.state,r.input_summary,r.session_id,r.created_at,r.updated_at,
                  r.reason_code,r.dispatch_state,r.history_status,r.output_truncated,r.input_digest,
                  coalesce(st.task_id,s.task_id) AS task_id,t.title
             FROM work_runs r JOIN work_sessions s ON s.id=r.session_id AND s.work_id=r.work_id
             LEFT JOIN work_stage_steps st ON st.run_id=r.id AND st.session_id=r.session_id
             LEFT JOIN work_tasks t ON t.id=coalesce(st.task_id,s.task_id) AND t.work_id=r.work_id
            WHERE r.work_id=? AND r.created_at<=? ORDER BY r.updated_at DESC,r.id""",
            (work, boundary[0] if boundary else "9999"),
        )
    )
    for run in runs:
        if len(page) > limit and run["updated_at"] < page[-1]["at"]:
            break
        step = tasks.get(run["task_id"])
        if step and step["run_id"] != run["id"]:
            step = None
        if not step and (transfers_only or (member and run["session_id"] != member)):
            continue
        receipts = {}
        add(_public_events(conn, run, step or run, receipts, transfers_only))
        add(_incoming(conn, work, run, step, tasks, plans, receipts))
    page.sort(key=order, reverse=True)
    more = len(page) > limit
    active = any(t["plan_state"] == "ACTIVE" for t in tasks.values()) or bool(
        conn.execute(
            "SELECT 1 FROM work_runs WHERE work_id=? AND state IN ("
            + ",".join("?" * len(ACTIVE))
            + ") LIMIT 1",
            (work, *ACTIVE),
        ).fetchone()
    )
    return {
        "work_id": work,
        "members": members,
        "items": page[:limit],
        "active": active,
        "has_more": more,
        "next_cursor": _cursor(work, scope, page[limit - 1]) if more else None,
    }
