"""Advance owner-defined stages or constrained steps proposed by a selected team lead."""

import json
from uuid import uuid4

from agentguard.work.service import WorkError

from .models import StartRun


class StagePlanMixin:
    def _plan_row(self, plan_id, work_id):
        cur = self.conn.execute(
            "SELECT * FROM work_stage_plans WHERE id=? AND work_id=?",
            (plan_id, work_id),
        )
        row = cur.fetchone()
        if not row:
            raise WorkError("STAGE_PLAN_NOT_FOUND", 404)
        return dict(zip((c[0] for c in cur.description), row))

    def stage_plan(self, work_id):
        work = self.work._work(self.conn, work_id)
        latest = self.conn.execute(
            "SELECT id FROM work_stage_plans WHERE work_id=? ORDER BY rowid DESC LIMIT 1",
            (work_id,),
        ).fetchone()
        plan = None
        if latest:
            plan = self._plan_row(latest[0], work_id)
            if self._team_data(latest[0]):
                plan["mode"] = "TEAM"
            plan.pop("sharing_json")
            cur = self.conn.execute(
                """SELECT task_id,session_id,instruction,deps_json,state,reason_code,
                activated_at,run_id FROM work_stage_steps WHERE plan_id=? ORDER BY rowid""",
                latest,
            )
            plan["steps"] = []
            for row in cur:
                item = dict(zip((c[0] for c in cur.description), row))
                item["depends_on"] = json.loads(item.pop("deps_json"))
                plan["steps"].append(item)
        return {"work_revision": work["revision"], "plan": plan}

    def _stage_selection(self, work_id, task_id, session_id):
        from .service import digest

        task = self.conn.execute(
            "SELECT title,body,assignee,dependencies_json,updated_at FROM work_tasks WHERE work_id=? AND id=?",
            (work_id, task_id),
        ).fetchone()
        if not task:
            raise WorkError("WORK_TASK_NOT_FOUND", 404)
        session = self.one("work_sessions", session_id, work_id)
        if session["provider"] == "KIMI_CODE":
            raise WorkError("KIMI_REVIEW_AGENT_UNSUPPORTED", 422)
        if session["task_id"] not in (None, task_id) or session["state"] == "ARCHIVED":
            raise WorkError("STAGE_PLAN_TASK_MISMATCH")
        identity = json.loads(session["identity_json"])
        identity["binding"].pop(
            "epoch", None
        )  # Reconnect validates the original physical identity.
        grant = json.loads(session["authorization_json"])
        if not grant.get("consent") or not (session["native_session_id"] or self._deferred_session(session)):
            raise WorkError("SESSION_RECONCILIATION_REQUIRED")
        frozen = digest(
            [
                list(task),
                session["id"],
                grant["request_id"] if grant.get("on_demand") else session["native_session_id"],
                session["read_only"],
                identity,
            ]
        )
        return session, json.loads(task[3]), frozen

    def authorize_stages(self, work_id, command):
        from .service import encoded, reject_sensitive

        def apply(conn, timestamp):
            work = self.work._work(conn, work_id, command.expected_revision)
            if work["requirement_version"] != command.requirement_version:
                raise WorkError("WORK_REQUIREMENT_CHANGED")
            if conn.execute(
                "SELECT 1 FROM work_stage_plans WHERE work_id=? AND state IN ('ACTIVE','HELD')",
                (work_id,),
            ).fetchone():
                raise WorkError("STAGE_PLAN_ALREADY_ACTIVE")
            included = {str(step.task_id) for step in command.steps}
            if len(included) != len(command.steps):
                raise WorkError("STAGE_PLAN_DUPLICATE_TASK", 422)
            completed = {
                x[0]
                for x in conn.execute(
                    "SELECT task_id FROM work_stage_completions WHERE work_id=?",
                    (work_id,),
                )
            }
            plan_id = str(uuid4())
            conn.execute(
                """INSERT INTO work_stage_plans(id,work_id,requirement_version,sharing_json,state,reason_code,created_at)
                VALUES (?,?,?,?,'ACTIVE','STAGE_PLAN_AUTHORIZED',?)""",
                (
                    plan_id,
                    work_id,
                    command.requirement_version,
                    encoded(self.context_sharing(work_id)),
                    timestamp,
                ),
            )
            for step in command.steps:
                task_id, sid = str(step.task_id), str(step.session_id)
                self.work.require_manual_task(conn, task_id)
                reject_sensitive(step.instruction)
                session, deps, fingerprint = self._stage_selection(
                    work_id, task_id, sid
                )
                # Serialize both reservation directions under the same writer
                # transaction as pending.enqueue_pending. Steering adds no run.
                if conn.execute(
                    "SELECT 1 FROM work_pending_instructions WHERE session_id=? AND state IN ('PENDING','HELD')",
                    (sid,),
                ).fetchone():
                    raise WorkError("PENDING_INSTRUCTION_SLOT_OCCUPIED")
                if self.dispatch_readiness(session)["state"] not in (
                    "READY",
                    "CAN_START",
                ):
                    raise WorkError("SESSION_NOT_READY")
                if task_id in completed:
                    raise WorkError("STAGE_ALREADY_COMPLETED")
                if conn.execute("SELECT 1 FROM work_stage_steps WHERE task_id=? AND state='RUNNING'", (task_id,)).fetchone():
                    raise WorkError("WORK_STAGE_RUN_ACTIVE")
                if not set(deps) <= included | completed:
                    raise WorkError("STAGE_PLAN_DEPENDENCY_MISSING")
                conn.execute(
                    """INSERT INTO work_stage_steps(plan_id,task_id,session_id,instruction,deps_json,approval_digest,
                    request_id,state,reason_code) VALUES (?,?,?,?,?,?,?,'WAITING','STAGE_PLANNED')""",
                    (
                        plan_id,
                        task_id,
                        sid,
                        step.instruction,
                        encoded(deps),
                        fingerprint,
                        str(uuid4()),
                    ),
                )
            self.work._bump(conn, work_id, timestamp)
            return self.stage_plan(work_id)

        return self.work._command("stage-plan-authorize", work_id, command, apply)

    def revoke_stage_plan(self, work_id, plan_id, command):
        def apply(conn, timestamp):
            plan = self._plan_row(plan_id, work_id)
            if self._team_data(plan_id):
                raise WorkError("TEAM_CONTROL_REQUIRED")
            if plan["revision"] != command.expected_revision:
                raise WorkError("STAGE_PLAN_REVISION_CONFLICT")
            if plan["state"] not in ("ACTIVE", "HELD"):
                raise WorkError("STAGE_PLAN_NOT_ACTIVE")
            conn.execute(
                "UPDATE work_stage_plans SET state='REVOKED',reason_code='STAGE_PLAN_REVOKED',revision=revision+1 WHERE id=?",
                (plan_id,),
            )
            conn.execute(
                """UPDATE work_stage_steps SET state='REVOKED',reason_code='STAGE_PLAN_REVOKED'
                WHERE plan_id=? AND state IN ('WAITING','STARTING','HELD')""",
                (plan_id,),
            )
            self.work._bump(conn, work_id, timestamp)
            return self.stage_plan(work_id)

        return self.work._command(
            "stage-plan-revoke", [work_id, plan_id], command, apply
        )

    def _stage_guard(self, work_id, plan_id, task_id):
        plan = self._plan_row(plan_id, work_id)
        if plan["state"] != "ACTIVE":
            raise WorkError("STAGE_PLAN_" + plan["state"])
        if (
            self.work._work(self.conn, work_id)["requirement_version"]
            != plan["requirement_version"]
        ):
            raise WorkError("WORK_REQUIREMENT_CHANGED")
        if json.loads(plan["sharing_json"]) != self.context_sharing(work_id):
            raise WorkError("WORK_CONTEXT_GRANT_CHANGED")
        cur = self.conn.execute(
            "SELECT * FROM work_stage_steps WHERE plan_id=? AND task_id=?",
            (plan_id, task_id),
        )
        step = dict(zip((c[0] for c in cur.description), cur.fetchone()))
        session, _, fingerprint = self._stage_selection(
            work_id, task_id, step["session_id"]
        )
        if self._team_data(plan_id):
            self._check_team_member(plan_id,session)
        if fingerprint != step["approval_digest"]:
            raise WorkError("STAGE_PLAN_INPUT_CHANGED")
        if self.conn.execute(
            "SELECT 1 FROM work_stage_completions WHERE task_id=?", (task_id,)
        ).fetchone():
            raise WorkError("STAGE_ALREADY_COMPLETED")
        return plan, step, session

    def _stage_dependencies_met(self, work_id, plan, step):
        for dep in json.loads(step["deps_json"]):
            planned = self.conn.execute(
                "SELECT state FROM work_stage_steps WHERE plan_id=? AND task_id=?",
                (plan["id"], dep),
            ).fetchone()
            if planned and planned[0] != "COMPLETED":
                return False
            if not self.conn.execute(
                "SELECT 1 FROM work_stage_completions WHERE work_id=? AND task_id=?",
                (work_id, dep),
            ).fetchone():
                return False
        return True

    def check_planned_send(self, work_id, run_id):
        row = self.conn.execute(
            "SELECT plan_id,task_id FROM work_stage_steps WHERE run_id=?", (run_id,)
        ).fetchone()
        if row:
            plan, step, _ = self._stage_guard(work_id, *row)
            if step["state"] != "RUNNING" or not self._stage_dependencies_met(
                work_id, plan, step
            ):
                raise WorkError("STAGE_PLAN_INPUT_CHANGED")

    def stage_handoff(self, conn, work_id, plan_id, task_id, *, share):
        """Keep exact predecessor receipts; share their bounded text only with Work sharing enabled."""
        prior = []
        row = conn.execute(
            "SELECT deps_json FROM work_stage_steps WHERE plan_id=? AND task_id=?",
            (plan_id, task_id),
        ).fetchone()
        dependencies = json.loads(row[0])
        for dep in dependencies:
            finished = conn.execute(
                """SELECT c.run_id,c.requirement_version,r.output_truncated
                FROM work_stage_completions c
                LEFT JOIN work_runs r ON r.id=c.run_id AND r.work_id=c.work_id
                WHERE c.work_id=? AND c.task_id=?""",
                (work_id, dep),
            ).fetchone()
            if not finished:
                raise WorkError("STAGE_PLAN_DEPENDENCY_MISSING")
            ref = {"task_id": dep, "run_id": finished[0], "requirement_version": finished[1]}
            if share and finished[0] and len(prior) < 32:
                if finished[2]:
                    raise WorkError("STAGE_PLAN_OUTPUT_INCOMPLETE")
                # Last text chunks retain their original sequence and digests.
                budget = min(2400, 6000 // len(dependencies))
                from .team_protocol import answer_events
                text = answer_events(conn, finished[0])[-64:]
                chunks = []
                for seq, raw, sha in reversed(text):
                    if budget <= 0:
                        break
                    payload = json.loads(raw)
                    item, body = payload.get("item_id"), payload["text"]
                    part = body[-budget:]
                    chunks.append({"seq": seq, "item_id": item, "text": part, "digest": sha})
                    budget -= len(part)
                ref["excerpts"] = list(reversed(chunks))
            prior.append(ref)
        return {"plan_id": plan_id, "task_id": task_id, "predecessors": prior}

    def _stage_change(self, conn, work_id, plan_id, task_id, state, reason, timestamp):
        conn.execute(
            "UPDATE work_stage_steps SET state=?,reason_code=? WHERE plan_id=? AND task_id=?",
            (state, reason, plan_id, task_id),
        )
        conn.execute(
            "UPDATE work_stage_plans SET revision=revision+1 WHERE id=?", (plan_id,)
        )
        self.work._bump(conn, work_id, timestamp)

    def advance_stage(self, work_id, plan_id, task_id):
        from .service import ACTIVE, TERMINAL, now

        key = (plan_id, task_id)
        with self.db.transaction() as conn:
            state, run_id = conn.execute(
                "SELECT state,run_id FROM work_stage_steps WHERE plan_id=? AND task_id=?",
                key,
            ).fetchone()
            team = self._team_data(plan_id)
            if team and self._plan_row(plan_id,work_id)["state"] != "ACTIVE":
                return
            if state == "RUNNING":
                run = self.one("work_runs", run_id, work_id)
                if team and run["dispatch_state"] == "NOT_SENT" and run["reason_code"] == "RUN_NOT_DISPATCHED":
                    self.reset_unsent_step(plan_id,task_id)
                    return
                if run["state"] == "COMPLETED":
                    if team:
                        self._stage_guard(work_id,plan_id,task_id)
                    timestamp = now()
                    self.work.complete_stage(
                        conn, work_id, task_id, timestamp, run_id=run_id
                    )
                    conn.execute(
                        "UPDATE work_stage_steps SET state='COMPLETED',reason_code='STAGE_COMPLETED' WHERE plan_id=? AND task_id=?",
                        key,
                    )
                    conn.execute(
                        "UPDATE work_stage_plans SET revision=revision+1 WHERE id=?",
                        (plan_id,),
                    )
                    if team:
                        self.finish_team_step(work_id,plan_id,task_id,run,timestamp)
                        return
                    if not conn.execute(
                        "SELECT 1 FROM work_stage_steps WHERE plan_id=? AND state<>'COMPLETED'",
                        (plan_id,),
                    ).fetchone():
                        conn.execute(
                            "UPDATE work_stage_plans SET state='COMPLETED',reason_code='STAGE_PLAN_COMPLETED' WHERE id=? AND state='ACTIVE'",
                            (plan_id,),
                        )
                elif team and run["state"] == "FAILED":
                    self.record_failed_worker(work_id, plan_id, task_id, run, now())
                elif run["state"] in (*TERMINAL, "UNCERTAIN"):
                    raise WorkError(run["reason_code"])
                return
            if state not in ("WAITING", "STARTING"):
                return
            plan, step, session = self._stage_guard(work_id, *key)
            if not self._stage_dependencies_met(work_id, plan, step):
                return
            if state == "WAITING":
                if team:
                    from .team_files import has_slot
                    if not has_slot(conn,plan_id):
                        return
                busy = conn.execute(
                    """SELECT 1 FROM work_runs r JOIN work_sessions s ON s.id=r.session_id
                    LEFT JOIN work_stage_steps st ON st.run_id=r.id
                    WHERE r.work_id=? AND (r.session_id=? OR COALESCE(st.task_id,s.task_id)=?) AND r.state IN ("""
                    + ", ".join("?" for _ in ACTIVE)
                    + ")",
                    (work_id, step["session_id"], task_id, *ACTIVE),
                ).fetchone()
                if (
                    busy
                    or conn.execute(
                        """SELECT 1 FROM work_stage_steps st JOIN work_sessions s ON s.id=st.session_id
                           WHERE st.plan_id=? AND s.scope_id=? AND st.state IN ('STARTING','RUNNING')""",
                        (plan_id, session["scope_id"]),
                    ).fetchone()
                ):
                    return
                if self.dispatch_readiness(session)["state"] not in (
                    "READY",
                    "CAN_START",
                ):
                    raise WorkError(session["reason_code"])
                step["session_revision"] = session["revision"]
                conn.execute(
                    "UPDATE work_stage_steps SET activated_at=?,session_revision=? WHERE plan_id=? AND task_id=?",
                    (now(), session["revision"], *key),
                )
                self._stage_change(
                    conn, work_id, *key, "STARTING", "STAGE_DISPATCH_PREPARING", now()
                )
        command = StartRun(
            request_id=step["request_id"],
            expected_revision=step["session_revision"],
            requirement_version=plan["requirement_version"],
            input=step["instruction"],
        )
        wake = self.prepare_dispatch(work_id, step["session_id"], command, plan_step=key)
        current = self.one("work_sessions", step["session_id"], work_id)
        if current["state"] == "CONNECTING":
            return
        if current["state"] != "READY":
            raise WorkError(current["reason_code"])
        self.start_run(
            work_id,
            step["session_id"],
            command,
            _ready_revision=wake["ready_revision"] if wake else None,
            _plan_step=key,
        )

    def hold_stage(self, work_id, plan_id, task_id, reason):
        from .service import now

        with self.db.transaction() as conn:
            if self._team_data(plan_id) and self._plan_row(plan_id,work_id)["state"] != "ACTIVE":
                return
            step = conn.execute(
                "SELECT state FROM work_stage_steps WHERE plan_id=? AND task_id=?",
                (plan_id, task_id),
            ).fetchone()
            if not step or step[0] not in ("WAITING", "STARTING", "RUNNING"):
                return
            self._stage_change(conn, work_id, plan_id, task_id, "HELD", reason, now())
            conn.execute(
                "UPDATE work_stage_plans SET state='HELD',reason_code=? WHERE id=? AND state='ACTIVE'",
                (reason, plan_id),
            )
