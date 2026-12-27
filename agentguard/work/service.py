"""Work mutations and retry receipts commit together in the existing state DB."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from agentguard.api.r4_projection import R4ReadProjectionService
from agentguard.core.sanitizer import contains_sensitive_data
from agentguard.evidence.ledger import verify_ledger
from agentguard.storage.db import StateDB

from .models import (
    AssignAgentTasks,
    AttachAgent,
    CompleteTask,
    CreateWork,
    DetachAgent,
    EditWork,
    ReviseRequirement,
    SaveArtifact,
    SaveView,
    WriteTask,
)


class WorkError(ValueError):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


class WorkService:
    def __init__(self, database: StateDB):
        self.db = database

    @staticmethod
    def _command_digest(operation, target, command):
        payload = command.model_dump(mode="json", exclude={"request_id"})
        # Pre-versioned output receipts omitted this optional field entirely.
        if operation == "run-artifact" and payload.get("artifact_id") is None:
            payload.pop("artifact_id", None)
        if operation == "session-create":
            for key in ("defer_start", "nickname", "desktop", "kimi_profile_id"):
                if not payload.get(key):
                    payload.pop(key, None)
        if operation == "team-start":
            for key in ("files", "max_runs", "max_parallel"):
                if payload.get(key) is None:
                    payload.pop(key, None)
        if any(
            contains_sensitive_data(value)
            for value in payload.values()
            if isinstance(value, str)
        ):
            raise WorkError("WORK_CONTENT_SENSITIVE", 422)
        return hashlib.sha256(
            json.dumps(
                [operation, target, payload],
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        ).hexdigest()

    def receipt(self, operation, target, command):
        digest = self._command_digest(operation, target, command)
        previous = self.db._conn.execute(
            "SELECT request_digest,response_json FROM work_requests WHERE request_id=?",
            (str(command.request_id),),
        ).fetchone()
        if previous:
            if previous[0] != digest:
                raise WorkError("WORK_REQUEST_REUSED")
            return json.loads(previous[1])
        return None

    def _command(self, operation, target, command, apply):
        digest = self._command_digest(operation, target, command)
        with self.db.transaction() as conn:
            previous = conn.execute(
                "SELECT request_digest, response_json FROM work_requests WHERE request_id=?",
                (str(command.request_id),),
            ).fetchone()
            if previous:
                if previous[0] != digest:
                    raise WorkError("WORK_REQUEST_REUSED")
                return json.loads(previous[1])
            now = datetime.now(UTC).isoformat()
            result = apply(conn, now)
            conn.execute(
                "INSERT INTO work_requests VALUES (?, ?, ?, ?)",
                (
                    str(command.request_id),
                    digest,
                    json.dumps(result),
                    now,
                ),
            )
            return result

    @staticmethod
    def _work(conn, work_id, expected=None):
        cursor = conn.execute("SELECT * FROM works WHERE id=?", (work_id,))
        row = cursor.fetchone()
        if row is None:
            raise WorkError("WORK_NOT_FOUND", 404)
        work = dict(zip((col[0] for col in cursor.description), row))
        if expected is not None and work["revision"] != expected:
            raise WorkError("WORK_REVISION_CONFLICT")
        return work

    @staticmethod
    def _bump(conn, work_id, now):
        conn.execute(
            "UPDATE works SET revision=revision+1, updated_at=? WHERE id=?",
            (now, work_id),
        )
        revision = conn.execute(
            "SELECT revision FROM works WHERE id=?", (work_id,)
        ).fetchone()[0]
        return {"work_id": work_id, "revision": revision}

    def _current_agents(self):
        # The projection verifies the evidence ledger and selects only the latest discovery.
        return R4ReadProjectionService(self.db, None).agents()

    def agents(self, work_id: str, *, view: str = "observed"):
        with self.db.transaction(immediate=False) as conn:
            self._work(conn, work_id)
            # No relationship exists to enrich. Do not rescan discovery merely
            # to establish an empty local link set; UNKNOWN makes no discovery claim.
            if conn.execute("SELECT 1 FROM work_agent_links WHERE work_id=? LIMIT 1", (work_id,)).fetchone() is None:
                return {"items": [], "discovery_status": "UNKNOWN"}
            projection = {"items": [], "status": "UNKNOWN"} if view == "links" else self._current_agents()
            current = {
                item["agent_id"]: item
                for item in projection["items"]
                if item.get("agent_id") is not None
            }
            task_ids: dict[str, list[str]] = {}
            for agent_id, task_id in conn.execute(
                """SELECT agent_id, task_id FROM work_agent_tasks
                   WHERE work_id=? ORDER BY task_id""",
                (work_id,),
            ):
                task_ids.setdefault(agent_id, []).append(task_id)
            items = []
            for row in conn.execute(
                """SELECT agent_id, detected_identity, role, execution_domain_id,
                          observed_at, evidence_ref, linked_at
                   FROM work_agent_links WHERE work_id=? ORDER BY linked_at, agent_id""",
                (work_id,),
            ):
                agent_id = row[0]
                if agent_id in current:
                    item = {**current[agent_id], "association": "USER_LINKED"}
                else:
                    item = {
                        "agent_id": agent_id,
                        "detected_identity": row[1],
                        "role": row[2],
                        "execution_domain_id": row[3],
                        "lifecycle": "UNKNOWN",
                        "workspace": {"status": "UNKNOWN", "binding_ref": None},
                        "confidence": 0,
                        "reason_code": "WORK_AGENT_OBSERVATION_PENDING" if view == "links" else "WORK_AGENT_NOT_CURRENT",
                        "observed_at": row[4],
                        "evidence_refs": [row[5]],
                        "uncertainty": True,
                        "association": "USER_LINKED",
                        "activity": "UNKNOWN",
                        "presence": "UNKNOWN" if view == "links" else "NOT_CURRENT",
                    }
                item["linked_at"] = row[6]
                item["task_ids"] = task_ids.get(agent_id, [])
                items.append(item)
            return {"items": items, "discovery_status": projection["status"]}

    def attach_agent(self, work_id: str, command: AttachAgent):
        def apply(conn, now):
            self._work(conn, work_id, command.expected_revision)
            # Attaching grants a durable relationship: its write transaction must
            # run the full validator even when read-only projections are warm.
            if verify_ledger(conn):
                raise WorkError("WORK_AGENT_EVIDENCE_INVALID", 409)
            projection = self._current_agents()
            if projection["reason_code"] == "R4_LEDGER_INVALID":
                raise WorkError("WORK_AGENT_EVIDENCE_INVALID", 409)
            agent = next(
                (
                    item for item in projection["items"]
                    if item.get("agent_id") == command.agent_id
                    and item.get("lifecycle") != "UNKNOWN"
                    and item.get("presence") == "CURRENT"
                ),
                None,
            )
            if agent is None:
                raise WorkError("WORK_AGENT_NOT_CURRENT", 422)
            if conn.execute(
                "SELECT 1 FROM work_agent_links WHERE work_id=? AND agent_id=?",
                (work_id, command.agent_id),
            ).fetchone():
                raise WorkError("WORK_AGENT_ALREADY_LINKED")
            conn.execute(
                """INSERT INTO work_agent_links VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    work_id,
                    command.agent_id,
                    agent["detected_identity"],
                    agent["role"],
                    agent["execution_domain_id"],
                    agent["observed_at"],
                    agent["evidence_refs"][0],
                    now,
                ),
            )
            return self._bump(conn, work_id, now)

        return self._command("attach_agent", work_id, command, apply)

    def detach_agent(self, work_id: str, agent_id: str, command: DetachAgent):
        def apply(conn, now):
            self._work(conn, work_id, command.expected_revision)
            conn.execute(
                "DELETE FROM work_agent_tasks WHERE work_id=? AND agent_id=?",
                (work_id, agent_id),
            )
            deleted = conn.execute(
                "DELETE FROM work_agent_links WHERE work_id=? AND agent_id=?",
                (work_id, agent_id),
            )
            if deleted.rowcount != 1:
                raise WorkError("WORK_AGENT_LINK_NOT_FOUND", 404)
            return self._bump(conn, work_id, now)

        return self._command("detach_agent", [work_id, agent_id], command, apply)

    def assign_agent_tasks(
        self, work_id: str, agent_id: str, command: AssignAgentTasks
    ):
        def apply(conn, now):
            self._work(conn, work_id, command.expected_revision)
            if not conn.execute(
                "SELECT 1 FROM work_agent_links WHERE work_id=? AND agent_id=?",
                (work_id, agent_id),
            ).fetchone():
                raise WorkError("WORK_AGENT_LINK_NOT_FOUND", 404)
            task_ids = [str(task_id) for task_id in command.task_ids]
            if len(set(task_ids)) != len(task_ids):
                raise WorkError("WORK_AGENT_TASK_DUPLICATE", 422)
            owned = {
                row[0]
                for row in conn.execute(
                    "SELECT id FROM work_tasks WHERE work_id=?", (work_id,)
                )
            }
            if any(task_id not in owned for task_id in task_ids):
                raise WorkError("WORK_AGENT_TASK_NOT_IN_WORK", 422)
            conn.execute(
                "DELETE FROM work_agent_tasks WHERE work_id=? AND agent_id=?",
                (work_id, agent_id),
            )
            conn.executemany(
                "INSERT INTO work_agent_tasks VALUES (?, ?, ?)",
                ((work_id, agent_id, task_id) for task_id in task_ids),
            )
            return {**self._bump(conn, work_id, now), "task_ids": task_ids}

        return self._command("assign_agent_tasks", [work_id, agent_id], command, apply)

    def create(self, command: CreateWork):
        def apply(conn, now):
            work_id = str(uuid4())
            conn.execute(
                "INSERT INTO works VALUES (?, ?, ?, 1, 1, ?, ?)",
                (
                    work_id,
                    command.title,
                    command.owner,
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO work_requirements VALUES (?, 1, ?, ?)",
                (
                    work_id,
                    command.requirement,
                    now,
                ),
            )
            return {"work_id": work_id, "revision": 1}

        return self._command("create", None, command, apply)

    def edit(self, work_id: str, command: EditWork):
        def apply(conn, now):
            self._work(conn, work_id, command.expected_revision)
            conn.execute(
                "UPDATE works SET title=?, owner=? WHERE id=?",
                (
                    command.title,
                    command.owner,
                    work_id,
                ),
            )
            return self._bump(conn, work_id, now)

        return self._command("edit", work_id, command, apply)

    def revise(self, work_id: str, command: ReviseRequirement):
        def apply(conn, now):
            work = self._work(conn, work_id, command.expected_revision)
            version = work["requirement_version"] + 1
            conn.execute(
                "INSERT INTO work_requirements VALUES (?, ?, ?, ?)",
                (
                    work_id,
                    version,
                    command.body,
                    now,
                ),
            )
            conn.execute(
                "UPDATE works SET requirement_version=? WHERE id=?", (version, work_id)
            )
            return {**self._bump(conn, work_id, now), "requirement_version": version}

        return self._command("requirement", work_id, command, apply)

    def write_task(self, work_id: str, command: WriteTask, task_id: str | None = None):
        def apply(conn, now):
            self._work(conn, work_id, command.expected_revision)
            graph = {
                row[0]: json.loads(row[1])
                for row in conn.execute(
                    "SELECT id, dependencies_json FROM work_tasks WHERE work_id=?",
                    (work_id,),
                )
            }
            if task_id is not None and task_id not in graph:
                raise WorkError("WORK_TASK_NOT_FOUND", 404)
            if task_id:
                self.require_manual_task(conn, task_id)
            if task_id and conn.execute("SELECT 1 FROM work_stage_completions WHERE task_id=?", (task_id,)).fetchone():
                raise WorkError("WORK_STAGE_ALREADY_COMPLETED")
            if task_id is None and len(graph) >= 500:
                raise WorkError("WORK_TASK_LIMIT", 422)
            current_id = task_id or str(uuid4())
            dependencies = [str(value) for value in command.depends_on]
            if len(set(dependencies)) != len(dependencies):
                raise WorkError("WORK_DEPENDENCY_DUPLICATE", 422)
            if current_id in dependencies:
                raise WorkError("WORK_DEPENDENCY_CYCLE", 422)
            if any(dependency not in graph for dependency in dependencies):
                raise WorkError("WORK_DEPENDENCY_NOT_IN_WORK", 422)
            graph[current_id] = dependencies
            # Iterative traversal also handles long chains without recursion limits.
            pending, visited = list(dependencies), set()
            while pending:
                node = pending.pop()
                if node == current_id:
                    raise WorkError("WORK_DEPENDENCY_CYCLE", 422)
                if node not in visited:
                    visited.add(node)
                    pending.extend(graph[node])
            if task_id is None:
                conn.execute(
                    "INSERT INTO work_tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        current_id,
                        work_id,
                        command.title,
                        command.body,
                        command.assignee,
                        json.dumps(dependencies),
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """UPDATE work_tasks SET title=?, body=?, assignee=?,
                    dependencies_json=?, updated_at=? WHERE id=? AND work_id=?""",
                    (
                        command.title,
                        command.body,
                        command.assignee,
                        json.dumps(dependencies),
                        now,
                        current_id,
                        work_id,
                    ),
                )
            return {**self._bump(conn, work_id, now), "task_id": current_id}

        return self._command("task", [work_id, task_id], command, apply)

    @staticmethod
    def _completions(conn, work_id):
        rows = conn.execute("""SELECT c.task_id,c.completed_at,c.requirement_version,c.assignee,c.source,c.run_id,
            r.session_id,s.provider,COALESCE(json_extract(c.snapshot_json,'$.execution.agent_name'),NULLIF(s.nickname,''),s.provider),
            COALESCE(json_extract(c.snapshot_json,'$.execution.native_id_suffix'),substr(s.native_session_id,-8))
            FROM work_stage_completions c LEFT JOIN work_runs r ON r.id=c.run_id AND r.work_id=c.work_id
            LEFT JOIN work_sessions s ON s.id=r.session_id AND s.work_id=c.work_id WHERE c.work_id=?""", (work_id,))
        fields = ('completed_at','requirement_version','assignee','source','run_id','session_id','provider','agent_name')
        completed = {}
        for row in rows:
            stage = dict(zip(fields, row[1:-1]))
            if row[-1]:
                stage['native_id_suffix'] = row[-1]
            completed[row[0]] = stage
        return completed

    @staticmethod
    def _stage(task_id, depends_on, completions):
        if task_id in completions:
            return {'state': 'COMPLETED', 'blocked_by': [], **completions[task_id]}
        blocked = [parent for parent in depends_on if parent not in completions]
        return {'state': 'WAITING' if blocked else 'ACTIVE', 'blocked_by': blocked,
                'completed_at': None, 'requirement_version': None, 'assignee': None, 'source': None, 'run_id': None}

    @classmethod
    def require_stage_active(cls, conn, work_id, task_id, depends_on=None):
        if depends_on is None:
            row = conn.execute("SELECT dependencies_json FROM work_tasks WHERE work_id=? AND id=?", (work_id, task_id)).fetchone()
            if not row:
                raise WorkError('WORK_TASK_NOT_FOUND', 404)
            depends_on = json.loads(row[0])
        state = cls._stage(task_id, depends_on, cls._completions(conn, work_id))['state']
        if state == 'WAITING':
            raise WorkError('WORK_STAGE_DEPENDENCIES_INCOMPLETE')
        if state == 'COMPLETED':
            raise WorkError('WORK_STAGE_ALREADY_COMPLETED')

    @staticmethod
    def _stage_run_evidence(conn, work_id, task, requirement_version, run_id):
        row = conn.execute("""SELECT r.state,r.result_json,r.file_result_json,r.session_id,r.scope_id,
            r.requirement_version,r.input_json,r.input_digest,r.completed_at,s.task_id,r.baseline_id,
            COALESCE(NULLIF(s.nickname,''),s.provider),s.provider,substr(s.native_session_id,-8)
            FROM work_runs r JOIN work_sessions s ON s.id=r.session_id AND s.work_id=r.work_id
            WHERE r.work_id=? AND r.id=?""", (work_id, run_id)).fetchone()
        if not row:
            raise WorkError('WORK_STAGE_RUN_NOT_IN_WORK', 422)
        snapshot, files = json.loads(row[6]), json.loads(row[2])
        bound_task = snapshot.get('task')
        if (bound_task.get('id') if isinstance(bound_task, dict) else row[9]) != task['id']:
            raise WorkError('WORK_STAGE_RUN_TASK_MISMATCH')
        if row[5] != requirement_version:
            raise WorkError('WORK_REQUIREMENT_CHANGED')
        if isinstance(bound_task, dict) and bound_task.get('updated_at') and bound_task['updated_at'] != task['updated_at']:
            raise WorkError('WORK_STAGE_TASK_CHANGED')
        if row[0] != 'COMPLETED' or json.loads(row[1]).get('status') != 'completed' or not row[8]:
            raise WorkError('WORK_STAGE_RUN_NOT_COMPLETED')
        if files.get('status') != 'AVAILABLE' or files.get('baseline_id') != row[10]:
            raise WorkError('WORK_STAGE_FILE_RESULT_UNAVAILABLE')
        version = conn.execute("""SELECT digest FROM protection_versions WHERE id=? AND scope_id=?
            AND available=1 AND metadata_available=1""", (files.get('version_id'), row[4])).fetchone()
        if not version:
            raise WorkError('WORK_STAGE_FILE_RESULT_UNAVAILABLE')
        return {'run_id': run_id, 'session_id': row[3], 'scope_id': row[4], 'input_digest': row[7],
                'agent_name': row[11], 'provider': row[12], 'native_id_suffix': row[13],
                'completed_at': row[8], 'baseline_id': row[10], 'version_id': files['version_id'], 'version_digest': version[0]}

    @classmethod
    def complete_stage(cls, conn, work_id, task_id, timestamp, *, run_id):
        """Record the decision inside the manual command or authorized plan transaction."""
        work = cls._work(conn, work_id)
        cursor = conn.execute("SELECT * FROM work_tasks WHERE work_id=? AND id=?", (work_id, task_id))
        row = cursor.fetchone()
        if row is None:
            raise WorkError('WORK_TASK_NOT_FOUND', 404)
        task = dict(zip((col[0] for col in cursor.description), row))
        depends_on = json.loads(task.pop('dependencies_json'))
        task['depends_on'] = depends_on
        cls.require_stage_active(conn, work_id, task_id, depends_on)
        version = work['requirement_version']
        evidence = cls._stage_run_evidence(conn, work_id, task, version, run_id) if run_id is not None else None
        source = 'AUTHORIZED_RUN' if evidence else 'MANUAL'
        snapshot = {'task': task, 'work_owner': work['owner'], 'execution': evidence}
        conn.execute("""INSERT INTO work_stage_completions
            (task_id,work_id,completed_at,requirement_version,assignee,source,run_id,snapshot_json)
            VALUES(?,?,?,?,?,?,?,?)""", (task_id, work_id, timestamp, version, task['assignee'], source,
                                         run_id, json.dumps(snapshot, ensure_ascii=False)))
        stage = {'state': 'COMPLETED', 'blocked_by': [], 'completed_at': timestamp,
                 'requirement_version': version, 'assignee': task['assignee'], 'source': source, 'run_id': run_id,
                 'session_id': (evidence or {}).get('session_id'), 'agent_name': (evidence or {}).get('agent_name'),
                 'provider': (evidence or {}).get('provider')}
        if evidence and evidence['native_id_suffix']:
            stage['native_id_suffix'] = evidence['native_id_suffix']
        return {**cls._bump(conn, work_id, timestamp), 'task_id': task_id, 'stage': stage}

    @staticmethod
    def require_manual_task(conn, task_id):
        # Keep the timeline and the reviewed evidence immutable, even after a stop.
        if conn.execute("SELECT 1 FROM work_team_nodes WHERE task_id=?", (task_id,)).fetchone():
            raise WorkError("STAGE_PLAN_CONTROLS_TASK")

    def complete_task(self, work_id, task_id, command: CompleteTask):
        def apply(conn, timestamp):
            self._work(conn, work_id, command.expected_revision)
            self.require_manual_task(conn, task_id)
            if conn.execute("""SELECT 1 FROM work_stage_steps st JOIN work_stage_plans p ON p.id=st.plan_id
                WHERE p.work_id=? AND p.state IN ('ACTIVE','HELD') AND st.task_id=?
                AND st.state<>'COMPLETED'""", (work_id,task_id)).fetchone():
                raise WorkError('STAGE_PLAN_CONTROLS_TASK')
            if conn.execute("""SELECT 1 FROM work_runs r JOIN work_sessions s ON s.id=r.session_id
                LEFT JOIN work_stage_steps st ON st.run_id=r.id
                WHERE r.work_id=? AND COALESCE(st.task_id,s.task_id)=?
                AND r.state NOT IN ('COMPLETED','CANCELLED','FAILED','INTERRUPTED')""", (work_id,task_id)).fetchone():
                raise WorkError('WORK_STAGE_RUN_ACTIVE')
            return self.complete_stage(conn, work_id, task_id, timestamp, run_id=None)
        return self._command('stage-complete', [work_id, task_id], command, apply)

    def inbox(self, limit=50, offset=0, category=None):
        from .inbox import inbox

        with self.db.transaction(immediate=False) as conn:
            return inbox(conn, limit, offset, category)

    def list(self, limit=50, offset=0, *, q: str | None = None):
        term = (q or "").strip().casefold()
        with self.db.transaction(immediate=False) as conn:
            sql = """SELECT id, title, owner, revision, requirement_version,
                     created_at, updated_at FROM works"""
            if term:
                # SQLite's lower() only folds ASCII. instr() treats the query as literal text.
                conn.create_function("work_title_casefold", 1, str.casefold, deterministic=True)
                sql += " WHERE instr(work_title_casefold(title), ?) > 0"
            sql += " ORDER BY created_at DESC, id LIMIT ? OFFSET ?"
            params = (term, limit, offset) if term else (limit, offset)
            cursor = conn.execute(sql, params)
            names = [col[0] for col in cursor.description]
            return [dict(zip(names, row)) for row in cursor]

    def get(self, work_id: str):
        with self.db.transaction(immediate=False) as conn:
            work = self._work(conn, work_id)
            work["requirement"] = conn.execute(
                "SELECT body FROM work_requirements WHERE work_id=? AND version=?",
                (work_id, work["requirement_version"]),
            ).fetchone()[0]
            # Task bodies have a separate detail endpoint to keep this projection bounded.
            cursor = conn.execute(
                """SELECT id, title, assignee, dependencies_json
                FROM work_tasks WHERE work_id=? ORDER BY created_at, id""",
                (work_id,),
            )
            work["tasks"] = [
                {
                    "id": row[0],
                    "title": row[1],
                    "assignee": row[2],
                    "depends_on": json.loads(row[3]),
                }
                for row in cursor
            ]
            completions = self._completions(conn, work_id)
            planned = self._planned_tasks(conn, work_id)
            for task in work["tasks"]:
                task["stage"] = self._stage(task["id"], task["depends_on"], completions)
                if task["id"] in planned:
                    task["stage"].update(planned[task["id"]])
            work["artifacts"] = [
                {
                    "id": row[0],
                    "version": row[1],
                    "title": row[2],
                    "requirement_version": row[3],
                    "created_at": row[4],
                    **({"source_run_id": row[5], "source_task_id": row[6]} if row[6] else {}),
                }
                for row in conn.execute(
                    """SELECT a.id, v.version, v.title,
                    v.requirement_version, v.created_at, r.id, t.id FROM work_artifacts a
                    JOIN work_artifact_versions v ON v.artifact_id=a.id
                    LEFT JOIN work_runs r ON r.id=v.source_run_id AND r.work_id=a.work_id
                        AND v.source IN ('AGENT_RUN', 'USER_EDITED_RUN_OUTPUT')
                    LEFT JOIN work_sessions s ON s.id=r.session_id AND s.work_id=a.work_id
                    LEFT JOIN work_stage_steps st ON st.run_id=r.id
                    LEFT JOIN work_tasks t ON t.id=COALESCE(st.task_id,s.task_id) AND t.work_id=a.work_id
                    WHERE a.work_id=? ORDER BY a.created_at, v.version""",
                    (work_id,),
                )
            ]
            return work

    @staticmethod
    def _store_artifact(conn, work_id, artifact_id, title, body, requirement_version, now,
                        *, source='MANUAL', source_run_id=None, source_events=()):
        existing = artifact_id is not None
        artifact_id = str(artifact_id or uuid4())
        if existing:
            row = conn.execute('SELECT latest_version FROM work_artifacts WHERE id=? AND work_id=?',
                               (artifact_id, work_id)).fetchone()
            if row is None:
                raise WorkError('WORK_ARTIFACT_NOT_FOUND', 404)
            version = row[0] + 1
            conn.execute('UPDATE work_artifacts SET latest_version=? WHERE id=?', (version, artifact_id))
        else:
            version = 1
            conn.execute('INSERT INTO work_artifacts VALUES (?,?,?,?)', (artifact_id, work_id, version, now))
        conn.execute('''INSERT INTO work_artifact_versions(artifact_id,version,title,body,requirement_version,
            created_at,source,source_run_id,source_events_json) VALUES (?,?,?,?,?,?,?,?,?)''',
            (artifact_id, version, title, body, requirement_version, now, source, source_run_id, json.dumps(source_events)))
        return artifact_id, version

    def save_artifact(self, work_id: str, command: SaveArtifact):
        def apply(conn, now):
            self._work(conn, work_id, command.expected_revision)
            if not conn.execute(
                'SELECT 1 FROM work_requirements WHERE work_id=? AND version=?',
                (work_id, command.requirement_version),
            ).fetchone():
                raise WorkError('WORK_REQUIREMENT_NOT_FOUND', 404)
            artifact_id, version = self._store_artifact(conn, work_id, command.artifact_id,
                command.title, command.body, command.requirement_version, now)
            return {
                **self._bump(conn, work_id, now),
                "artifact_id": artifact_id,
                "version": version,
            }

        return self._command("artifact", work_id, command, apply)

    def artifact(self, work_id: str, artifact_id: str, version: int):
        with self.db.transaction(immediate=False) as conn:
            row = conn.execute(
                """SELECT v.title, v.body, v.requirement_version, v.created_at,
                       v.source, v.source_run_id, v.source_events_json, s.id
                FROM work_artifact_versions v JOIN work_artifacts a ON a.id=v.artifact_id
                LEFT JOIN work_runs r ON r.id=v.source_run_id AND r.work_id=a.work_id
                    AND v.source IN ('AGENT_RUN', 'USER_EDITED_RUN_OUTPUT')
                LEFT JOIN work_sessions s ON s.id=r.session_id AND s.work_id=a.work_id
                WHERE a.work_id=? AND a.id=? AND v.version=?""",
                (work_id, artifact_id, version),
            ).fetchone()
            if row is None:
                raise WorkError("WORK_ARTIFACT_NOT_FOUND", 404)
            return {
                "id": artifact_id,
                "version": version,
                "title": row[0],
                "body": row[1],
                "requirement_version": row[2],
                "created_at": row[3],
                "source": row[4],
                "source_run_id": row[5],
                "source_events": json.loads(row[6]),
                "source_session_id": row[7],
            }

    @staticmethod
    def _review_record(conn, work_id: str, review_id: str):
        cursor = conn.execute(
            """SELECT r.id, r.submission_id, s.requirement_version, r.reviewer,
                      r.decision, r.created_at, r.body, s.refs_json
               FROM work_reviews r
               JOIN work_submissions s ON s.id=r.submission_id AND s.work_id=r.work_id
               WHERE r.work_id=? AND r.id=?""",
            (work_id, review_id),
        )
        row = cursor.fetchone()
        return dict(zip((col[0] for col in cursor.description), row)) if row else None

    def review(self, work_id: str, review_id: str):
        with self.db.transaction(immediate=False) as conn:
            record = self._review_record(conn, work_id, review_id)
            if record is None:
                raise WorkError("WORK_REVIEW_NOT_FOUND", 404)
            record["refs"] = json.loads(record.pop("refs_json"))
            return record

    def view(self, work_id: str):
        with self.db.transaction(immediate=False) as conn:
            self._work(conn, work_id)
            row = conn.execute(
                "SELECT revision, state_json FROM work_views WHERE work_id=?",
                (work_id,),
            ).fetchone()
            return (
                {"revision": row[0], "state": json.loads(row[1])}
                if row
                else {"revision": 0, "state": None}
            )

    def save_view(self, work_id: str, command: SaveView):
        def apply(conn, now):
            self._work(conn, work_id)
            row = conn.execute(
                "SELECT revision FROM work_views WHERE work_id=?", (work_id,)
            ).fetchone()
            revision = row[0] if row else 0
            if revision != command.expected_revision:
                raise WorkError("WORK_VIEW_CONFLICT")
            space_nodes = command.state.space.nodes if command.state.space is not None else ()
            groups = (command.state.cards, space_nodes)
            for references in groups:
                seen = set()
                for card in references:
                    key = (card.kind, str(card.ref_id), card.version)
                    if key in seen:
                        raise WorkError("WORK_VIEW_DUPLICATE", 422)
                    seen.add(key)
                    if card.kind == "requirement":
                        valid = (
                            str(card.ref_id) == work_id
                            and conn.execute(
                                "SELECT 1 FROM work_requirements WHERE work_id=? AND version=?",
                                (work_id, card.version),
                            ).fetchone()
                        )
                    elif card.kind == "artifact":
                        valid = conn.execute(
                            """SELECT 1 FROM work_artifacts a JOIN work_artifact_versions v
                            ON a.id=v.artifact_id WHERE a.work_id=? AND a.id=? AND v.version=?""",
                            (work_id, str(card.ref_id), card.version),
                        ).fetchone()
                    elif card.kind == "review":
                        valid = (
                            card.version is None
                            and self._review_record(conn, work_id, str(card.ref_id)) is not None
                        )
                    else:
                        valid = (
                            card.version is None
                            and conn.execute(
                                "SELECT 1 FROM work_tasks WHERE work_id=? AND id=?",
                                (work_id, str(card.ref_id)),
                            ).fetchone()
                        )
                    if not valid:
                        raise WorkError("WORK_VIEW_REFERENCE_INVALID", 422)
            conn.execute(
                """INSERT INTO work_views VALUES (?, ?, ?, ?)
                ON CONFLICT(work_id) DO UPDATE SET revision=excluded.revision,
                state_json=excluded.state_json, updated_at=excluded.updated_at""",
                (work_id, revision + 1, command.state.model_dump_json(), now),
            )
            return {"revision": revision + 1}

        return self._command("view", work_id, command, apply)

    def requirement(self, work_id: str, version: int):
        with self.db.transaction(immediate=False) as conn:
            self._work(conn, work_id)
            row = conn.execute(
                "SELECT body, created_at FROM work_requirements WHERE work_id=? AND version=?",
                (work_id, version),
            ).fetchone()
            if row is None:
                raise WorkError("WORK_REQUIREMENT_NOT_FOUND", 404)
            return {
                "work_id": work_id,
                "version": version,
                "body": row[0],
                "created_at": row[1],
            }

    @staticmethod
    def _planned_tasks(conn, work_id, *, team_task_id=None):
        rows = conn.execute("""
            SELECT st.task_id,st.state,st.activated_at,COALESCE(m.name,NULLIF(s.nickname,''),s.provider),
                   st.run_id,s.id,m.plan_id
            FROM work_stage_steps st JOIN work_sessions s ON s.id=st.session_id AND s.work_id=?
            LEFT JOIN work_team_members m ON m.plan_id=st.plan_id AND m.session_id=s.id
            WHERE (m.plan_id IS NOT NULL AND (? IS NULL OR st.task_id=?))
               OR (? IS NULL AND st.plan_id=(
                SELECT id FROM work_stage_plans WHERE work_id=? ORDER BY rowid DESC LIMIT 1))
            """, (work_id, team_task_id, team_task_id, team_task_id, work_id))
        planned = {}
        for task_id, state, when, agent, run_id, session_id, team_id in rows:
            planned[task_id] = {
                "plan_state": state, "activated_at": when, "planned_agent": agent,
                "plan_run_id": run_id, "planned_session_id": session_id,
            }
            if team_id:
                planned[task_id]['team_id'] = team_id
        return planned

    def task(self, work_id: str, task_id: str):
        with self.db.transaction(immediate=False) as conn:
            self._work(conn, work_id)
            cursor = conn.execute(
                "SELECT * FROM work_tasks WHERE work_id=? AND id=?", (work_id, task_id)
            )
            row = cursor.fetchone()
            if row is None:
                raise WorkError("WORK_TASK_NOT_FOUND", 404)
            task = dict(zip((col[0] for col in cursor.description), row))
            task["depends_on"] = json.loads(task.pop("dependencies_json"))
            task["stage"] = self._stage(task_id, task["depends_on"], self._completions(conn, work_id))
            task["stage"].update(self._planned_tasks(conn, work_id, team_task_id=task_id).get(task_id, {}))
            if task["stage"]["state"] == "COMPLETED":
                saved = conn.execute("SELECT snapshot_json FROM work_stage_completions WHERE task_id=?", (task_id,)).fetchone()
                task["stage"]["snapshot"] = json.loads(saved[0])
            return task
