"""Work-scoped teams. Only the local scheduler can materialize agent proposals."""

from __future__ import annotations

import json
from uuid import uuid4

from agentguard.evidence.models import EventType
from agentguard.work.service import WorkError
from agentguard.work.vector_index import purge_team_vectors

from . import handoff, team_files, team_protocol


def _rows(cursor):
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _fingerprint(session):
    from .service import digest

    identity = json.loads(session["identity_json"])
    identity["binding"].pop("epoch", None)
    desktop = json.loads(session["authorization_json"]).get("desktop")
    return digest(
        [
            session[key]
            for key in (
                "work_id",
                "id",
                "provider",
                "application_id",
                "source_id",
                "store_id",
                "scope_id",
                "read_only",
            )
        ]
        + [identity]
        + ([desktop] if desktop else [])
    )


def _validate_member(session):
    from .service import digest

    authorization = json.loads(session["authorization_json"])
    if (
        session["task_id"]
        or session["provider"] not in {"CODEX", "DEEPSEEK_HARNESS"}
        or session["state"] == "ARCHIVED"
        or authorization.get("consent") is not True
        or authorization.get("read_only") != bool(session["read_only"])
        or authorization.get("identity_digest")
        != digest(json.loads(session["identity_json"]))
    ):
        raise WorkError("TEAM_MEMBER_NOT_AUTHORIZED")


def _shorten(text, limit):
    if len(text) <= limit:
        return text
    return text[: limit // 2] + "\n[… excerpt …]\n" + text[-limit // 2 :]


class TeamMixin:
    def reserved_team(self, session_id):
        return self.conn.execute(
            """
            SELECT p.id,p.state,p.reason_code FROM work_team_members m JOIN work_stage_plans p ON p.id=m.plan_id
            WHERE m.session_id=? AND p.state IN ('ACTIVE','HELD')""",
            (session_id,),
        ).fetchone()

    def ensure_session_free(self, session_id):
        if self.reserved_team(session_id):
            raise WorkError("TEAM_MEMBER_RESERVED")

    def _team_data(self, plan_id):
        rows = _rows(
            self.conn.execute("SELECT * FROM work_teams WHERE plan_id=?", (plan_id,))
        )
        return rows[0] if rows else None

    def team_wake_owner(self, session):
        """Recheck the reservation immediately before launching any process."""
        row = self.conn.execute(
            """SELECT st.plan_id,st.task_id,p.state FROM work_stage_steps st
            JOIN work_stage_plans p ON st.plan_id=p.id JOIN work_teams t ON t.plan_id=p.id
            WHERE st.session_id=? AND st.state='STARTING' AND p.work_id=?""",
            (session["id"], session["work_id"]),
        ).fetchone()
        if not row:
            raise WorkError("TEAM_STOPPED")
        if row[2] == "HELD":
            return None
        self._stage_guard(session["work_id"], row[0], row[1])
        return row[0]

    def release_team_session(
        self, session_id, generation, plan_id, *, resumable=False, demand=False
    ):
        """Release an owned connection without relinquishing the authorized native identity."""
        from .service import ACTIVE, now

        # Cheap screen first. Re-check both ownership and current use under the writer lock.
        state = self.conn.execute(
            "SELECT state FROM work_stage_plans WHERE id=?", (plan_id,)
        ).fetchone()
        if not state or (
            state[0] in ("ACTIVE", "HELD")
            and (not resumable or (state[0] == "ACTIVE" and not demand))
        ):
            return False
        with self.db.transaction() as conn:
            reserved = self.reserved_team(session_id)
            if reserved and (not resumable or (reserved[1] == "ACTIVE" and not demand)):
                return False
            active = conn.execute(
                """SELECT r.id,st.plan_id,st.task_id,r.state,r.dispatch_state,r.generation
                   FROM work_runs r LEFT JOIN work_stage_steps st ON st.run_id=r.id
                   WHERE r.session_id=? AND r.state IN ("""
                + ",".join("?" for _ in ACTIVE)
                + ")",
                (session_id, *ACTIVE),
            ).fetchall()
            for run_id, plan, _, state, sent, owner in active:
                if (
                    not reserved
                    or reserved[0] != plan
                    or reserved[1] != "HELD"
                    or state != "QUEUED"
                    or sent != "NOT_SENT"
                    or owner != generation
                    or conn.execute(
                        "SELECT 1 FROM work_run_events WHERE run_id=? AND type='DISPATCH_INTENT'",
                        (run_id,),
                    ).fetchone()
                ):
                    return False
            if conn.execute(
                """SELECT 1 FROM work_pending_instructions
                   WHERE session_id=? AND state IN ('PENDING','HELD') LIMIT 1""",
                (session_id,),
            ).fetchone():
                return False
            # A paused step can still say RUNNING after its run has finished.
            # The active-run test above is authoritative. Never modify that receipt.
            preparing = conn.execute(
                """SELECT plan_id,task_id,run_id FROM work_stage_steps
                   WHERE session_id=? AND state='STARTING'""",
                (session_id,),
            ).fetchall()
            if any(
                run or not reserved or plan != reserved[0] or reserved[1] != "HELD"
                for plan, _, run in preparing
            ):
                return False
            released = (
                conn.execute(
                    """UPDATE work_sessions SET state='DISCONNECTED',generation=NULL,
                reason_code='TEAM_SESSION_RELEASED',revision=revision+1,updated_at=?
                WHERE id=? AND generation=? AND state='READY'""",
                    (now(), session_id, generation),
                ).rowcount
                == 1
            )
            if released:
                # The provider send must first commit DISPATCH_INTENT under the
                # same writer lock. A paused, unsent queue entry can be retired.
                for run_id, plan, task, *_ in active:
                    timestamp = now()
                    self.append(
                        conn,
                        run_id,
                        "RECONCILIATION",
                        {
                            "reason_code": "TEAM_SESSION_RELEASED",
                            "dispatch_state": "NOT_SENT",
                            "previous_state": "QUEUED",
                        },
                    )
                    conn.execute(
                        """UPDATE work_runs SET state='INTERRUPTED',reason_code='RUN_NOT_DISPATCHED',
                        revision=revision+1,updated_at=?,completed_at=? WHERE id=?""",
                        (timestamp, timestamp, run_id),
                    )
                    self.reset_unsent_step(plan, task)
                # No run exists for these reservations. A later resume must
                # obtain a new wake receipt instead of using a stale revision.
                for plan, task, _ in preparing:
                    self.reset_unsent_step(plan, task)
            return released

    def _team_members(self, plan_id):
        return _rows(
            self.conn.execute(
                """
            SELECT m.*,s.provider,s.read_only,s.scope_id,s.authorization_json FROM work_team_members m
            JOIN work_sessions s ON s.id=m.session_id WHERE plan_id=? ORDER BY m.alias""",
                (plan_id,),
            )
        )

    def _check_team_member(self, plan_id, session):
        member = self.conn.execute(
            "SELECT fingerprint,native_id FROM work_team_members WHERE plan_id=? AND session_id=?",
            (plan_id, session["id"]),
        ).fetchone()
        if not member:
            raise WorkError("TEAM_RECIPIENT_NOT_SELECTED")
        _validate_member(session)
        if (
            member[0] != _fingerprint(session)
            or member[1] != session["native_session_id"]
        ):
            raise WorkError("TEAM_MEMBER_CHANGED")

    def _team_status(self, work_id, plan_id):
        revision = self.work._work(self.conn, work_id)["revision"]
        if not plan_id:
            return {"work_revision": revision, "team": None}
        plan = self._plan_row(plan_id, work_id)
        team = self._team_data(plan_id)
        if not team:
            raise WorkError("TEAM_NOT_FOUND", 404)
        members = self._team_members(plan_id)
        policy = team_files.controls(self.conn, plan_id)
        steps = _rows(
            self.conn.execute(
                """
            SELECT st.task_id,st.session_id,t.title,n.kind,n.round,st.state,st.reason_code,st.run_id,
                   st.deps_json,st.activated_at,c.completed_at,substr(n.summary,1,480) AS summary,
                   r.state AS run_state,h.handoff_json
            FROM work_team_nodes n JOIN work_stage_steps st ON st.task_id=n.task_id AND st.plan_id=n.plan_id
            JOIN work_tasks t ON t.id=n.task_id
            LEFT JOIN work_team_handoffs h ON h.task_id=n.task_id
            LEFT JOIN work_stage_completions c ON c.task_id=n.task_id
            LEFT JOIN work_runs r ON r.id=st.run_id WHERE n.plan_id=? ORDER BY n.rowid""",
                (plan_id,),
            )
        )
        for step in steps:
            step["depends_on"] = json.loads(step.pop("deps_json"))
            saved_note = step.pop("handoff_json")
            if saved_note:
                step["handoff"] = json.loads(saved_note)
        state, reason = plan["state"], plan["reason_code"]
        if state == "REVOKED":
            state = "STOPPED"
        if state == "HELD" and reason == "TEAM_PAUSED":
            state = "PAUSED"
        result = None
        if team["artifact_id"]:
            artifact = self.conn.execute(
                """SELECT v.title,v.body FROM work_artifact_versions v
                JOIN work_artifacts a ON a.id=v.artifact_id
                WHERE a.work_id=? AND a.id=? AND v.version=?""",
                (work_id, team["artifact_id"], team["artifact_version"]),
            ).fetchone()
            if artifact:
                result = {
                    "artifact_id": team["artifact_id"],
                    "version": team["artifact_version"],
                    "title": artifact[0],
                    "body": artifact[1],
                }
        can_resume = state == "PAUSED" or (
            state == "HELD"
            and (
                (reason == "TEAM_ROUND_LIMIT" and team["round"] < 8)
                or self._held_steps_recoverable(plan_id)
            )
        )
        if can_resume:
            try:
                self._check_team_authority(work_id, plan)
            except WorkError as error:
                state, reason, can_resume = "HELD", error.code, False
        return {
            "work_revision": revision,
            "team": {
                "id": plan_id,
                "work_id": work_id,
                "state": state,
                "reason_code": reason,
                "revision": plan["revision"],
                "requirement_version": plan["requirement_version"],
                "sharing_enabled": json.loads(plan["sharing_json"])["enabled"],
                "session_ids": [m["session_id"] for m in members],
                "members": [
                    {
                        "session_id": m["session_id"],
                        "name": m["name"],
                        "provider": m["provider"],
                        "read_only": bool(m["read_only"]),
                        "desktop": json.loads(m["authorization_json"]).get("desktop"),
                        "native_id_suffix": m["native_id"][-8:]
                        if m["native_id"]
                        else None,
                    }
                    for m in members
                ],
                "open_issues": handoff.outstanding(self.conn, plan_id),
                "steps": steps,
                "result": result,
                "can_resume": can_resume,
                **policy,
                **{
                    k: team[k]
                    for k in (
                        "lead_session_id",
                        "goal",
                        "criteria",
                        "round",
                        "max_rounds",
                        "phase",
                        "feedback",
                    )
                },
            },
        }

    def team_status(self, work_id):
        with self.db.transaction(immediate=False) as conn:
            row = conn.execute(
                """SELECT p.id FROM work_stage_plans p JOIN work_teams t ON t.plan_id=p.id
                 WHERE p.work_id=? ORDER BY p.rowid DESC LIMIT 1""",
                (work_id,),
            ).fetchone()
            return self._team_status(work_id, row[0] if row else None)

    def team_files_preview(self, work_id, command):
        self.work._work(self.conn, work_id)
        return {"files": team_files.suggest_files(command.goal, command.criteria)}

    def team_file(self, work_id, plan_id, path, version_id, run_id):
        with self.db.transaction(immediate=False):
            return team_files.file_snapshot(
                self, work_id, plan_id, path, version_id, run_id
            )

    def start_team(self, work_id, command):
        from .service import ACTIVE, digest, encoded, reject_sensitive

        def apply(conn, timestamp):
            work = self.work._work(conn, work_id, command.expected_revision)
            if work["requirement_version"] != command.requirement_version:
                raise WorkError("WORK_REQUIREMENT_CHANGED")
            if conn.execute(
                "SELECT 1 FROM work_stage_plans WHERE work_id=? AND state IN ('ACTIVE','HELD')",
                (work_id,),
            ).fetchone():
                raise WorkError("STAGE_PLAN_ALREADY_ACTIVE")
            ids = [str(member) for member in command.session_ids]
            if len(ids) != len(set(ids)):
                raise WorkError("TEAM_DUPLICATE_MEMBER", 422)
            if command.lead_session_id and str(command.lead_session_id) not in ids:
                raise WorkError("TEAM_RECIPIENT_NOT_SELECTED", 422)
            members = [self.one("work_sessions", sid, work_id) for sid in ids]
            for session in members:
                _validate_member(session)
                if session["native_session_id"]:
                    self.require_distinct_session(
                        session, session["native_session_id"], starting=True
                    )
                if self.dispatch_readiness(session)["state"] not in {
                    "READY",
                    "CAN_START",
                }:
                    raise WorkError("SESSION_NOT_READY")
                if (
                    conn.execute(
                        "SELECT 1 FROM work_runs WHERE session_id=? AND state IN ("
                        + ",".join("?" for _ in ACTIVE)
                        + ")",
                        (session["id"], *ACTIVE),
                    ).fetchone()
                    or conn.execute(
                        "SELECT 1 FROM work_pending_instructions WHERE session_id=? AND state IN ('PENDING','HELD')",
                        (session["id"],),
                    ).fetchone()
                ):
                    raise WorkError("TEAM_MEMBER_BUSY")
            lead = (
                str(command.lead_session_id)
                if command.lead_session_id
                else min(
                    members,
                    key=lambda m: (
                        m["provider"] != "DEEPSEEK_HARNESS",
                        not m["read_only"],
                    ),
                )["id"]
            )
            plan_id = str(uuid4())
            grant = self.context_sharing(work_id)
            reject_sensitive({"goal": command.goal, "criteria": command.criteria})
            conn.execute(
                """INSERT INTO work_stage_plans(id,work_id,requirement_version,sharing_json,state,reason_code,created_at)
                 VALUES (?,?,?,?,'ACTIVE','TEAM_AUTHORIZED',?)""",
                (
                    plan_id,
                    work_id,
                    command.requirement_version,
                    encoded(grant),
                    timestamp,
                ),
            )
            conn.execute(
                """INSERT INTO work_teams(plan_id,goal,criteria,lead_session_id,max_rounds,phase)
                        VALUES (?,?,?,?,?,'PLANNING')""",
                (plan_id, command.goal, command.criteria, lead, command.max_rounds),
            )
            labels = [
                m["nickname"] or ("Codex" if m["provider"] == "CODEX" else "DSH")
                for m in members
            ]
            for index, (session, label) in enumerate(zip(members, labels), 1):
                if labels.count(label) > 1:
                    label = label[:108] + " · " + session["id"][:8]
                conn.execute(
                    """INSERT INTO work_team_members(plan_id,session_id,alias,name,fingerprint,native_id)
                    VALUES(?,?,?,?,?,?)""",
                    (
                        plan_id,
                        session["id"],
                        f"A{index}",
                        label,
                        _fingerprint(session),
                        session["native_session_id"],
                    ),
                )
            team_files.initialize(conn, plan_id, command, members)
            self._add_plan_step(work_id, plan_id, timestamp, [])
            self.ledger(
                conn,
                plan_id,
                EventType.USER_APPROVED,
                "TEAM_AUTHORIZED",
                work_id=work_id,
                authorization_digest=digest(command.model_dump(mode="json")),
                member_count=len(ids),
            )
            self.work._bump(conn, work_id, timestamp)
            return self._team_status(work_id, plan_id)

        return self.work._command("team-start", work_id, command, apply)

    def require_distinct_session(self, session, native_id, *, starting=False):
        """Two ASG cards for one provider thread cannot become separate team members."""
        reserved = starting or self.reserved_team(session["id"])
        other = self.conn.execute(
            """SELECT 1 FROM work_sessions s WHERE s.id<>? AND s.store_id=? AND s.provider=?
               AND s.native_session_id=? AND s.state<>'ARCHIVED'
               AND (? OR EXISTS (SELECT 1 FROM work_team_members m
                    JOIN work_stage_plans p ON m.plan_id=p.id
                    WHERE m.session_id=s.id AND p.state IN ('ACTIVE','HELD')))""",
            (
                session["id"],
                session["store_id"],
                session["provider"],
                native_id,
                bool(reserved),
            ),
        ).fetchone()
        if other:
            raise WorkError("TEAM_DUPLICATE_MEMBER")

    def _add_team_node(
        self,
        work_id,
        plan_id,
        timestamp,
        kind,
        session_id,
        title,
        instruction,
        parents,
        *,
        repair=0,
    ):
        from .service import encoded, reject_sensitive

        conn = self.conn
        reject_sensitive([title, instruction])
        session = self.one("work_sessions", session_id, work_id)
        self._check_team_member(plan_id, session)
        if (
            conn.execute(
                "SELECT count(*) FROM work_tasks WHERE work_id=?", (work_id,)
            ).fetchone()[0]
            >= 500
        ):
            raise WorkError("WORK_TASK_LIMIT", 422)
        task_id = str(uuid4())
        name = conn.execute(
            "SELECT name FROM work_team_members WHERE plan_id=? AND session_id=?",
            (plan_id, session_id),
        ).fetchone()[0]
        team = self._team_data(plan_id)
        body = (
            instruction
            if kind == "EXECUTE"
            else (team["goal"] if kind == "PLAN" else team["criteria"])
        )
        conn.execute(
            "INSERT INTO work_tasks VALUES (?,?,?,?,?,?,?,?)",
            (
                task_id,
                work_id,
                title,
                body,
                name,
                encoded(parents),
                timestamp,
                timestamp,
            ),
        )
        _, _, fingerprint = self._stage_selection(work_id, task_id, session_id)
        conn.execute(
            """INSERT INTO work_stage_steps(plan_id,task_id,session_id,instruction,deps_json,approval_digest,
            request_id,state,reason_code) VALUES(?,?,?,?,?,?,?,'WAITING','STAGE_PLANNED')""",
            (
                plan_id,
                task_id,
                session_id,
                instruction,
                encoded(parents),
                fingerprint,
                str(uuid4()),
            ),
        )
        conn.execute(
            """INSERT INTO work_team_nodes(plan_id,task_id,kind,round,repair) VALUES (?,?,?,?,?)""",
            (plan_id, task_id, kind, team["round"], repair),
        )
        return task_id

    def _add_plan_step(self, work_id, plan_id, timestamp, parents):
        team = self._team_data(plan_id)
        members = self._team_members(plan_id)
        lead = team["lead_session_id"]
        # Reveal which members share a scope without sending local directory names.
        locations = list(dict.fromkeys(m["scope_id"] for m in members))
        roster = [
            {
                "agent": m["alias"],
                "name": m["name"],
                "provider": m["provider"],
                "workspace": "W" + str(locations.index(m["scope_id"]) + 1),
                "capability": "text only"
                if m["provider"] == "DEEPSEEK_HARNESS"
                else "read only"
                if m["read_only"]
                else "scoped writer",
            }
            for m in members
        ]
        for row, member in zip(roster, members):
            desktop = json.loads(member["authorization_json"]).get("desktop")
            if desktop:
                row["private_application"] = desktop["app"]
                if desktop.get("output_path"):
                    row["output_path"] = desktop["output_path"]
                row["capability"] = (
                    "Only the private application, no shell. Use asg_desktop. "
                    + (
                        "Can create exactly the authorized output file."
                        if desktop.get("output_path")
                        else "Cannot write files."
                    )
                )
        lead_alias = next(m["alias"] for m in members if m["session_id"] == lead)
        instruction = team_protocol.plan_instruction(
            roster, lead_alias, team["feedback"]
        )
        title = (
            "拆分工作与分派"
            if team["round"] == 1
            else "重新分工 · 第 " + str(team["round"]) + " 轮"
        )
        self._add_team_node(
            work_id, plan_id, timestamp, "PLAN", lead, title, instruction, parents
        )

    def _assign_team_work(self, work_id, plan_id, timestamp, task_id, division):
        members = {m["alias"]: m["session_id"] for m in self._team_members(plan_id)}
        tasks = {}
        for job in division.assignments:
            parents = [tasks[key] for key in job.after] or [task_id]
            tasks[job.id] = self._add_team_node(
                work_id,
                plan_id,
                timestamp,
                "EXECUTE",
                members[job.agent],
                job.title,
                job.instruction,
                parents,
            )
        self.conn.execute(
            "UPDATE work_teams SET phase='WORKING' WHERE plan_id=?", (plan_id,)
        )

    def _next_round(self, work_id, plan_id, timestamp, *, extend=False):
        team = self._team_data(plan_id)
        budget = team_files.controls(self.conn, plan_id)
        if budget["runs_used"] + 3 > budget["max_runs"]:
            if extend:
                raise WorkError("TEAM_RUN_LIMIT")
            self.conn.execute(
                "UPDATE work_stage_plans SET state='HELD',reason_code='TEAM_RUN_LIMIT' WHERE id=?",
                (plan_id,),
            )
            return
        if team["round"] >= team["max_rounds"] and not extend:
            self.conn.execute(
                """UPDATE work_stage_plans SET state='HELD',reason_code='TEAM_ROUND_LIMIT'
                   WHERE id=?""",
                (plan_id,),
            )
            return
        # A failed branch has no completion receipt. Anchor the next round only to verified work.
        completed = self.conn.execute(
            """SELECT n.task_id,n.kind FROM work_team_nodes n
               JOIN work_stage_completions c ON c.task_id=n.task_id
               WHERE n.plan_id=? AND n.round=? ORDER BY n.rowid DESC""",
            (plan_id, team["round"]),
        ).fetchall()
        if not completed or team["round"] >= 8:
            raise WorkError("TEAM_ROUND_LIMIT")
        parents = (
            [completed[0][0]]
            if completed[0][1] == "REVIEW"
            else [task for task, kind in completed if kind == "EXECUTE"]
            or [completed[0][0]]
        )
        self.conn.execute(
            """UPDATE work_teams SET phase='PLANNING',round=round+1,max_rounds=max_rounds+?
                           WHERE plan_id=?""",
            (int(extend), plan_id),
        )
        self._add_plan_step(work_id, plan_id, timestamp, parents)

    def record_failed_worker(self, work_id, plan_id, task_id, run, timestamp):
        """Let the lead replan only a confirmed failure without a recorded file change."""
        from .service import digest, encoded

        conn = self.conn
        node = conn.execute(
            "SELECT kind,round FROM work_team_nodes WHERE plan_id=? AND task_id=?",
            (plan_id, task_id),
        ).fetchone()
        if (
            not node
            or node[0] != "EXECUTE"
            or node[1] != self._team_data(plan_id)["round"]
        ):
            raise WorkError(run["reason_code"])
        self._stage_guard(work_id, plan_id, task_id)
        result = json.loads(run["result_json"])
        receipt = conn.execute(
            """SELECT seq,payload_digest FROM work_run_events WHERE run_id=? AND type='PROVIDER_RESULT'
               AND NOT EXISTS (SELECT 1 FROM work_run_events WHERE run_id=? AND type IN
                   ('CANCEL_REQUESTED','APPROVAL','QUESTION','RECONCILIATION'))""",
            (run["id"], run["id"]),
        ).fetchone()
        if (
            run["dispatch_state"] != "ACCEPTED"
            or not receipt
            or result.get("status") != "failed"
            or receipt[1] != digest(result)
        ):
            raise WorkError(run["reason_code"])
        files = json.loads(run["file_result_json"])
        if (
            files.get("status") != "AVAILABLE"
            or not run["baseline_id"]
            or files.get("baseline_id") != run["baseline_id"]
            or files.get("version_id") != run["baseline_id"]
        ):
            raise WorkError("TEAM_FAILED_WORKSPACE_UNCERTAIN")
        self._stage_change(
            conn,
            work_id,
            plan_id,
            task_id,
            "FAILED",
            "TEAM_EXECUTION_FAILED",
            timestamp,
        )
        conn.execute(
            "UPDATE work_team_nodes SET summary=?,receipt_json=? WHERE task_id=?",
            (
                "执行失败，目录未变。",
                encoded([{"seq": receipt[0], "digest": receipt[1]}]),
                task_id,
            ),
        )
        # The plan parser only accepts edges to earlier assignments. One pass is enough.
        blocked = {task_id}
        for child, deps in conn.execute(
            """SELECT task_id,deps_json FROM work_stage_steps WHERE plan_id=? AND state='WAITING'
               ORDER BY rowid""",
            (plan_id,),
        ).fetchall():
            if blocked.intersection(json.loads(deps)):
                blocked.add(child)
                conn.execute(
                    """UPDATE work_stage_steps SET state='SKIPPED',reason_code='TEAM_DEPENDENCY_SKIPPED'
                       WHERE plan_id=? AND task_id=?""",
                    (plan_id, child),
                )
        self._finish_workers(work_id, plan_id, timestamp)

    def _finish_workers(self, work_id, plan_id, timestamp):
        """Join independent branches once. Reuse completed work when a different branch fails."""
        team = self._team_data(plan_id)
        jobs = self.conn.execute(
            """SELECT st.task_id,st.state,m.alias,t.title FROM work_stage_steps st JOIN work_team_nodes n
               ON n.task_id=st.task_id AND n.plan_id=st.plan_id
               JOIN work_team_members m ON m.plan_id=st.plan_id AND m.session_id=st.session_id
               JOIN work_tasks t ON t.id=st.task_id
               WHERE st.plan_id=? AND n.round=? AND n.kind='EXECUTE' ORDER BY n.rowid""",
            (plan_id, team["round"]),
        ).fetchall()
        if not jobs or any(
            state not in {"COMPLETED", "FAILED", "SKIPPED"} for _, state, _, _ in jobs
        ):
            return
        missing = [
            f"{alias} · {title}（{'失败' if state == 'FAILED' else '未派发'}）"
            for _, state, alias, title in jobs
            if state != "COMPLETED"
        ]
        # An independent sibling may have changed a previously verified file
        # even when a different branch failed. Never carry its old verdict forward.
        team_files.verify(self, plan_id)
        if missing:
            feedback = (
                "保留已完成的成果，重新安排以下未完成工作，优先改派给其他有能力的成员。\n"
                + "\n".join(missing)
            )
            self.conn.execute(
                "UPDATE work_teams SET feedback=? WHERE plan_id=?", (feedback, plan_id)
            )
            self._next_round(work_id, plan_id, timestamp)
            return
        self._add_team_node(
            work_id,
            plan_id,
            timestamp,
            "REVIEW",
            team["lead_session_id"],
            "核对与汇总 · 第 " + str(team["round"]) + " 轮",
            team_protocol.REVIEW_INSTRUCTION,
            [job[0] for job in jobs],
        )
        self.conn.execute(
            "UPDATE work_teams SET phase='REVIEWING' WHERE plan_id=?",
            (plan_id,),
        )

    def _publish_team_result(self, work_id, plan_id, run, timestamp, decision, refs):
        if len(decision.result.encode("utf-8")) > 100000:
            raise WorkError("TEAM_OUTPUT_TOO_LARGE")
        artifact, version = self.work._store_artifact(
            self.conn,
            work_id,
            None,
            decision.title,
            decision.result,
            run["requirement_version"],
            timestamp,
            source="AGENT_RUN",
            source_run_id=run["id"],
            source_events=refs,
        )
        self.conn.execute(
            """UPDATE work_teams SET phase='FINISHED',artifact_id=?,artifact_version=? WHERE plan_id=?""",
            (artifact, version, plan_id),
        )
        self.conn.execute(
            """UPDATE work_stage_plans SET state='COMPLETED',reason_code='TEAM_RESULT_SAVED' WHERE id=?""",
            (plan_id,),
        )
        purge_team_vectors(self.conn, plan_id)

    def team_input(self, plan_id, task_id):
        """Only the selected recipient gets the directly authorized checkpoint material."""
        team = self._team_data(plan_id)
        if not team:
            return None
        kind, number = self.conn.execute(
            "SELECT kind,round FROM work_team_nodes WHERE plan_id=? AND task_id=?",
            (plan_id, task_id),
        ).fetchone()
        sources = _rows(
            self.conn.execute(
                """
            SELECT n.task_id,n.round,st.run_id,t.title,m.alias AS agent,n.summary,c.snapshot_json,
                   h.handoff_json,n.receipt_json FROM work_team_nodes n
            JOIN work_tasks t ON t.id=n.task_id
            JOIN work_stage_steps st ON st.task_id=n.task_id AND st.plan_id=n.plan_id
            JOIN work_team_members m ON m.plan_id=n.plan_id AND m.session_id=st.session_id
            JOIN work_stage_completions c ON c.run_id=st.run_id AND c.task_id=n.task_id
            LEFT JOIN work_team_handoffs h ON h.task_id=n.task_id
            WHERE n.plan_id=? AND n.kind='EXECUTE' AND st.state='COMPLETED' AND
              (n.task_id IN (SELECT value FROM json_each(
                  (SELECT deps_json FROM work_stage_steps WHERE plan_id=? AND task_id=?)))
               OR (?='REVIEW' AND n.round<=?) OR (?='PLAN' AND n.round<?)
               OR (?='EXECUTE' AND n.round=?-1))
            ORDER BY n.rowid""",
                (plan_id, plan_id, task_id, kind, number, kind, number, kind, number),
            )
        )
        policy = team_files.controls(self.conn, plan_id)
        for source in sources:
            evidence = json.loads(source.pop("snapshot_json"))["execution"]
            source["version_id"] = evidence["version_id"]
            saved = source.pop("handoff_json")
            note = handoff.recorded(
                self.conn,
                saved,
                source["run_id"],
                source["summary"],
                source.pop("receipt_json"),
            )
            source.update(handoff.for_recipient(note))
            source["summary"] = _shorten(source["summary"], 14000 // len(sources))
        # Avoid a partial set of warnings if a very long chain exceeds the event budget.
        if len(json.dumps(sources, ensure_ascii=True)) > 162000:
            raise WorkError("TEAM_HANDOFF_INCOMPLETE")
        verified = [
            {"path": r["path"], "state": r["state"], "reason": r["reason_code"]}
            for r in policy["verification"]["checks"]
            if r["state"] != "PENDING"
        ]
        return {
            "id": plan_id,
            "kind": kind,
            "round": number,
            "goal": team["goal"],
            "criteria": team["criteria"],
            "feedback": team["feedback"],
            "handoffs": sources,
            "required_files": team_files.rules_for_prompt(self.conn, plan_id),
            "max_jobs": min(8, max(1, policy["max_runs"] - policy["runs_used"] - 2)),
            "verification": verified,
            "open_issues": handoff.outstanding(self.conn, plan_id),
        }

    def _hold_at_run_limit(self, plan_id, task_id, summary, receipts):
        self.conn.execute(
            "UPDATE work_teams SET feedback=? WHERE plan_id=?", (summary, plan_id)
        )
        self.conn.execute(
            "UPDATE work_stage_plans SET state='HELD',reason_code='TEAM_RUN_LIMIT' WHERE id=?",
            (plan_id,),
        )
        self.conn.execute(
            "UPDATE work_team_nodes SET summary=?,receipt_json=? WHERE task_id=?",
            (summary, receipts, task_id),
        )

    def finish_team_step(self, work_id, plan_id, task_id, run, timestamp):
        """Seal output, decide the next stage and persist it in the same transaction."""
        from .service import encoded, reject_sensitive

        conn = self.conn
        team = self._team_data(plan_id)
        node = conn.execute(
            "SELECT kind,round,repair FROM work_team_nodes WHERE plan_id=? AND task_id=?",
            (plan_id, task_id),
        ).fetchone()
        if (
            not node
            or node[1] != team["round"]
            or run["output_truncated"]
            or json.loads(run["result_json"]).get("source")
            == "NATIVE_STATUS_RECONCILIATION"
        ):
            raise WorkError("TEAM_CHECKPOINT_INCOMPLETE")
        kind, _number, repair = node
        lead = team["lead_session_id"]
        output, refs = team_protocol.read_output(conn, run["id"])
        summary = _shorten(output, 12000)
        if kind == "EXECUTE":
            observed = json.loads(run["input_json"])["team"].get("open_issues", [])
            note = handoff.extract(output, assigned={item["id"] for item in observed})
            conn.execute(
                "INSERT INTO work_team_handoffs(task_id,handoff_json) VALUES(?,?)",
                (task_id, encoded(note)),
            )
            self._finish_workers(work_id, plan_id, timestamp)
        else:
            members = self._team_members(plan_id)
            lead_alias = next(m["alias"] for m in members if m["session_id"] == lead)
            limits = team_files.controls(conn, plan_id)
            remaining = limits["max_runs"] - limits["runs_used"]
            try:
                data = team_protocol.parse_lead_output(
                    output, kind, members, lead_alias
                )
                if kind == "PLAN" and len(data.assignments) + 1 > remaining:
                    # Leave room for the review. A shorter proposal is possible
                    # only if correction + one worker + review still fit.
                    if not repair and remaining >= 3:
                        raise WorkError("TEAM_PLAN_TOO_LARGE")
                    summary = f"剩余 {remaining} 次，本次分工需要 {len(data.assignments)} 次执行和 1 次复核。"
                    self._hold_at_run_limit(plan_id, task_id, summary, encoded(refs))
                    return
            except WorkError as error:
                # One format repair, never a repeated worker turn or an expanded roster.
                if repair or error.code not in {
                    "TEAM_INVALID_PLAN",
                    "TEAM_INVALID_REVIEW",
                    "TEAM_PLAN_TOO_LARGE",
                }:
                    raise
                if remaining < (3 if kind == "PLAN" else 1):
                    why = (
                        "校正分工、执行和复核至少需要 3 次"
                        if kind == "PLAN"
                        else "校正复核需要 1 次"
                    )
                    self._hold_at_run_limit(
                        plan_id, task_id, f"剩余 {remaining} 次，{why}。", encoded(refs)
                    )
                    return
                original = conn.execute(
                    "SELECT instruction FROM work_stage_steps WHERE plan_id=? AND task_id=?",
                    (plan_id, task_id),
                ).fetchone()[0]
                too_large = error.code == "TEAM_PLAN_TOO_LARGE"
                self._add_team_node(
                    work_id,
                    plan_id,
                    timestamp,
                    kind,
                    lead,
                    "精简分工并预留复核"
                    if too_large
                    else "校正分工格式"
                    if kind == "PLAN"
                    else "校正复核格式",
                    (
                        "The previous plan exceeded the run limit. Combine related work without dropping any requirement.\n"
                        if too_large
                        else "Your previous response failed format validation. Return only a valid JSON object.\n"
                    )
                    + original,
                    [task_id],
                    repair=1,
                )
                summary = (
                    "已请带队人合并任务并预留复核次数。"
                    if too_large
                    else "格式需校正，已请带队人重新提交。"
                )
            else:
                reject_sensitive(data.model_dump())
                if kind == "PLAN":
                    self._assign_team_work(work_id, plan_id, timestamp, task_id, data)
                    summary = " · ".join(job.title for job in data.assignments)
                else:
                    reasons = self._review_blockers(plan_id)
                    summary = "\n".join(reasons) if reasons else data.feedback
                    if reasons and data.decision == "REVISE":
                        summary += "\n" + data.feedback
                    conn.execute(
                        "UPDATE work_teams SET feedback=? WHERE plan_id=?",
                        (summary, plan_id),
                    )
                    if data.decision == "PASS" and not reasons:
                        self._publish_team_result(
                            work_id, plan_id, run, timestamp, data, refs
                        )
                    else:
                        self._next_round(work_id, plan_id, timestamp)
        conn.execute(
            "UPDATE work_team_nodes SET summary=?,receipt_json=? WHERE task_id=?",
            (summary, encoded(refs), task_id),
        )

    def _review_blockers(self, plan_id):
        """The lead cannot waive mandatory checks or unaddressed blockers from any round."""
        reasons = []
        for check in team_files.verify(self, plan_id):
            if check["state"] != "PASSED":
                reasons.append(
                    "文件核验未通过 · " + check["path"] + " · " + check["reason_code"]
                )
        for item in handoff.outstanding(self.conn, plan_id):
            reasons.append(
                f"未解决 · {item['id']} · {item['title']} · {item['problem']}"
            )
        if sum(map(len, reasons)) > 8000:
            raise WorkError("TEAM_HANDOFF_INCOMPLETE")
        return reasons

    def _held_steps_recoverable(self, plan_id):
        rows = self.conn.execute(
            """SELECT r.state,r.dispatch_state,st.reason_code,r.result_json FROM work_stage_steps st
            LEFT JOIN work_runs r ON st.run_id=r.id WHERE st.plan_id=? AND st.state='HELD'""",
            (plan_id,),
        ).fetchall()
        return bool(rows) and all(
            reason
            not in {
                "TEAM_RECIPIENT_NOT_SELECTED",
                "TEAM_INVALID_PLAN",
                "TEAM_INVALID_REVIEW",
                "WORK_REQUIREMENT_CHANGED",
                "WORK_CONTEXT_GRANT_CHANGED",
                "TEAM_MEMBER_CHANGED",
                "STAGE_PLAN_INPUT_CHANGED",
                "WORK_CONTENT_SENSITIVE",
                "TEAM_CHECKPOINT_INCOMPLETE",
                "TEAM_OUTPUT_MISSING",
                "TEAM_OUTPUT_TOO_LARGE",
                "TEAM_RUN_LIMIT",
                "TEAM_HANDOFF_INCOMPLETE",
                "TEAM_HANDOFF_UNRESOLVED",
                "TEAM_MEMBER_NOT_AUTHORIZED",
                "TEAM_DUPLICATE_MEMBER",
                "TEAM_FAILED_WORKSPACE_UNCERTAIN",
                "WORK_STAGE_FILE_RESULT_UNAVAILABLE",
                "WORK_STAGE_RUN_TASK_MISMATCH",
                "WORK_STAGE_TASK_CHANGED",
                "WORK_TASK_LIMIT",
                "EXECUTION_CONTEXT_TOO_LARGE",
                "EXECUTION_IDENTITY_CHANGED",
            }
            and (
                not state
                or dispatch == "NOT_SENT"
                or (
                    state == "COMPLETED"
                    and json.loads(result).get("source")
                    != "NATIVE_STATUS_RECONCILIATION"
                )
            )
            for state, dispatch, reason, result in rows
        )

    def _check_team_authority(self, work_id, plan):
        plan_id = plan["id"]
        if (
            self.work._work(self.conn, work_id)["requirement_version"]
            != plan["requirement_version"]
        ):
            raise WorkError("WORK_REQUIREMENT_CHANGED")
        if self.context_sharing(work_id) != json.loads(plan["sharing_json"]):
            raise WorkError("WORK_CONTEXT_GRANT_CHANGED")
        for member in self._team_members(plan_id):
            self._check_team_member(
                plan_id, self.one("work_sessions", member["session_id"], work_id)
            )

    def _resume_team(self, work_id, plan, team, timestamp):
        plan_id = plan["id"]
        conn = self.conn
        self._check_team_authority(work_id, plan)
        if plan["reason_code"] == "TEAM_ROUND_LIMIT":
            self._next_round(work_id, plan_id, timestamp, extend=True)
        elif plan["reason_code"] != "TEAM_PAUSED":
            if not self._held_steps_recoverable(plan_id):
                raise WorkError("TEAM_RECONCILIATION_REQUIRED")
            for task_id, run_id, state in conn.execute(
                """SELECT st.task_id,st.run_id,r.state FROM work_stage_steps st
                LEFT JOIN work_runs r ON r.id=st.run_id WHERE st.plan_id=? AND st.state='HELD'""",
                (plan_id,),
            ).fetchall():
                if run_id and state == "COMPLETED":
                    conn.execute(
                        "UPDATE work_stage_steps SET state='RUNNING' WHERE plan_id=? AND task_id=?",
                        (plan_id, task_id),
                    )
                else:
                    self.reset_unsent_step(plan_id, task_id)
        conn.execute(
            "UPDATE work_stage_plans SET state='ACTIVE',reason_code='TEAM_RESUMED' WHERE id=?",
            (plan_id,),
        )

    def reset_unsent_step(self, plan_id, task_id):
        self.conn.execute(
            """UPDATE work_stage_steps SET state='WAITING',request_id=?,run_id=NULL,session_revision=NULL,
                            reason_code='TEAM_RESTORE_CHECKPOINT' WHERE plan_id=? AND task_id=?""",
            (str(uuid4()), plan_id, task_id),
        )

    def _stop_team(self, plan_id, timestamp):
        conn = self.conn
        conn.execute(
            "UPDATE work_stage_plans SET state='REVOKED',reason_code='TEAM_STOPPED' WHERE id=?",
            (plan_id,),
        )
        runs = conn.execute(
            """SELECT st.run_id FROM work_stage_steps st JOIN work_runs r ON r.id=st.run_id
            WHERE st.plan_id=? AND r.state IN ('QUEUED','DISPATCHING','RUNNING','WAITING_APPROVAL','WAITING_INPUT')""",
            (plan_id,),
        ).fetchall()
        for (run_id,) in runs:
            self.append(
                conn, run_id, "CANCEL_REQUESTED", {"reason_code": "TEAM_STOPPED"}
            )
            conn.execute(
                """UPDATE work_runs SET state='CANCELLING',revision=revision+1,reason_code='RUN_CANCEL_REQUESTED',
                            updated_at=? WHERE id=?""",
                (timestamp, run_id),
            )
        conn.execute(
            """UPDATE work_stage_steps SET state='REVOKED',reason_code='TEAM_STOPPED'
                        WHERE plan_id=? AND state NOT IN ('COMPLETED','FAILED','SKIPPED')""",
            (plan_id,),
        )
        purge_team_vectors(conn, plan_id)

    def team_action(self, work_id, plan_id, action, command):
        def apply(conn, timestamp):
            plan = self._plan_row(plan_id, work_id)
            team = self._team_data(plan_id)
            if not team:
                raise WorkError("TEAM_NOT_FOUND", 404)
            if plan["revision"] != command.expected_revision:
                raise WorkError("STAGE_PLAN_REVISION_CONFLICT")
            if action == "pause" and plan["state"] == "ACTIVE":
                conn.execute(
                    "UPDATE work_stage_plans SET state='HELD',reason_code='TEAM_PAUSED' WHERE id=?",
                    (plan_id,),
                )
            elif action == "stop" and plan["state"] in {"HELD", "ACTIVE"}:
                self._stop_team(plan_id, timestamp)
            elif action == "resume" and plan["state"] == "HELD":
                self._resume_team(work_id, plan, team, timestamp)
            else:
                raise WorkError("TEAM_INVALID_ACTION")
            conn.execute(
                "UPDATE work_stage_plans SET revision=revision+1 WHERE id=?", (plan_id,)
            )
            self.ledger(
                conn,
                plan_id,
                EventType.USER_APPROVED,
                "TEAM_" + action.upper(),
                work_id=work_id,
                request_id=str(command.request_id),
            )
            self.work._bump(conn, work_id, timestamp)
            return self._team_status(work_id, plan_id)

        return self.work._command("team-" + action, [work_id, plan_id], command, apply)
