"""Verify team deliverables against protected immutable versions, not model claims."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from agentguard.core.sanitizer import contains_sensitive_data
from agentguard.recovery.protection import ProtectionError, digest
from agentguard.work.service import WorkError

from .file_preview import static_document

_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.IGNORECASE)
_OUTPUT = re.compile(
    r"(?i)(?:交付|写入|写出|新建|制作|保存|生成|输出|产出|导出|创建|转换为|转换成|提交|结果文件|目标文件|文件名|文件包含|必须存在|"
    r"\b(?:supply|deliver|save|write|generate|create|export|produce|output|deliverable|named|must exist)\b)"
)
_NAME = re.compile(
    r"(?<![\w./\\~+-])(?:\./)?"
    r"(\w[\w.-]*(?:/\w[\w.-]*)*"
    r"\.(?:md|txt|html?|css|jsonl?|csv|tsv|ts|tsx|jsx?|py|rs|toml|ya?ml|xml|sql|srt|vtt|tex|rst|pdf|png|svg|docx|xlsx|pptx))"
    r"(?![a-zA-Z0-9_/-]|\.[A-Za-z0-9])",
    re.IGNORECASE,
)
_QUOTED = re.compile(
    r'[\x60“「《"]([^"\x60”」》\n]{1,232}\.[A-Za-z0-9]{1,7})[\x60”」》"]'
)
_PREVIEW_SIZE = 512 * 1024
_FAILURE_PRIORITY = (
    "TEAM_FILE_MISSING",
    "TEAM_FILE_UNCHANGED",
    "TEAM_FILE_EMPTY",
    "TEAM_FILE_CONTENT_MISMATCH",
    "TEAM_FILE_UNAVAILABLE",
)


def valid_path(path):
    if not isinstance(path, str) or not 1 <= len(path) <= 240:
        return False
    if any(c in '\\:*?"<>|' or unicodedata.category(c).startswith("C") for c in path):
        return False
    return all(
        part
        and part == part.strip()
        and not part.endswith(".")
        and not _DEVICE.fullmatch(part)
        for part in path.split("/")
    )


def suggest_files(goal, criteria):
    """Conservative suggestions for conventional output filenames, editable before dispatch."""
    paths = {}
    for clause in re.split(r"[\n。！？；;，,]|(?<=\.)\s+", goal + "\n" + criteria):
        directive = _OUTPUT.search(clause)
        if not directive or re.search(
            r"无需|不要|不必|(?:do not|don't|without)\b", clause, re.IGNORECASE
        ):
            continue
        # Start at the verb so Chinese text does not become part of the
        # filename, and a Unicode basename never turns into only its ASCII tail.
        required_before = re.fullmatch(
            "必须存在|must exist", directive[0], re.IGNORECASE
        )
        text = (
            clause[: directive.start()]
            if required_before
            else clause[directive.end() :]
        )
        text = re.sub(
            r"^\s*(?:(?:文件名为|文件为|为|到|成)(?!\.)|(?:文件名|文件|如下)(?=[：:\s]))?[：:\s]*",
            "",
            text,
        )
        text = re.sub(
            r"(\.[a-zA-Z0-9]{1,7})\s*(?:以及|和|与|及)(?=\s*\w[\w./-]*\.)", r"\1 ", text
        )
        quoted = list(_QUOTED.finditer(text))
        for pattern in (_QUOTED, _NAME):
            for match in pattern.finditer(text):
                prefix = text[: match.start()]
                if re.search(
                    r"读取|根据|参照|参考|依据|\b(?:input|from|using|read|based on)\b",
                    prefix,
                    re.IGNORECASE,
                ):
                    continue
                if pattern is _NAME and any(
                    q.start() <= match.start() < q.end() for q in quoted
                ):
                    continue
                name = match.group(1).removeprefix("./")
                if valid_path(name) and not contains_sensitive_data(name):
                    paths.setdefault(name.casefold(), {"path": name})
    return list(paths.values())


def file_rules(command, members):
    from .service import reject_sensitive

    values = (
        suggest_files(command.goal, command.criteria)
        if command.files is None
        else [item.model_dump(mode="json") for item in command.files]
    )
    if len(values) > 12:
        raise WorkError("TEAM_FILE_LIMIT", 422)
    writers = {
        m["id"]: json.loads(m.get("authorization_json", "{}")).get("desktop")
        for m in members if not m["read_only"] and m["provider"] == "CODEX"
    }
    ids = {m["id"] for m in members}
    result = []
    for v in values:
        path = v["path"]
        sid = v.get("session_id")
        if not valid_path(path):
            raise WorkError("TEAM_FILE_PATH_INVALID", 422)
        if sid and sid not in ids:
            raise WorkError("TEAM_RECIPIENT_NOT_SELECTED", 422)
        if not any((not sid or sid == member) and
                   (not grant or grant.get("output_path") == path)
                   for member, grant in writers.items()):
            raise WorkError("TEAM_FILE_WRITER_REQUIRED", 422)
        if any(p["path"].casefold() == path.casefold() for p in result):
            raise WorkError("TEAM_FILE_DUPLICATE", 422)
        result.append({"path": path, "session_id": sid, "contains": v.get("contains")})
    reject_sensitive(result)
    return result


def _verdict(rule, code="TEAM_FILE_PENDING", run=None, data=None):
    return {
        **rule,
        "session_id": run["session_id"] if run else rule["session_id"],
        "state": "PASSED"
        if data is not None
        else "PENDING"
        if code == "TEAM_FILE_PENDING"
        else "FAILED",
        "reason_code": code,
        "run_id": run["run_id"] if run else None,
        "version_id": run["version_id"] if run else None,
        "bytes": len(data) if data is not None else None,
        "sha256": hashlib.sha256(data).hexdigest() if data is not None else None,
    }


def initialize(conn, plan_id, command, members):
    rules = file_rules(command, members)
    conn.execute(
        "INSERT INTO work_team_controls(plan_id,max_runs,max_parallel,rules_json,checks_json) VALUES(?,?,?,?,?)",
        (
            plan_id,
            command.max_runs or 12 * command.max_rounds,
            min(len(members), command.max_parallel or 4),
            json.dumps(rules, ensure_ascii=False),
            json.dumps([_verdict(r) for r in rules], ensure_ascii=False),
        ),
    )


def controls(conn, plan_id):
    row = conn.execute(
        """SELECT max_runs,max_parallel,checks_json,
              (SELECT count(*) FROM work_stage_steps s WHERE s.plan_id=c.plan_id AND s.run_id IS NOT NULL)
            FROM work_team_controls c WHERE c.plan_id=?""",
        (plan_id,),
    ).fetchone()
    if not row:
        raise WorkError("TEAM_FILES_UNAVAILABLE")
    checks = json.loads(row[2])
    state = (
        "UNSPECIFIED"
        if not checks
        else "FAILED"
        if any(c["state"] == "FAILED" for c in checks)
        else "PASSED"
        if all(c["state"] == "PASSED" for c in checks)
        else "PENDING"
    )
    return {
        "max_runs": row[0],
        "max_parallel": row[1],
        "runs_used": row[3],
        "verification": {"state": state, "checks": checks},
    }


def has_slot(conn, plan_id):
    """Called in the same IMMEDIATE transaction as the WAITING -> STARTING reservation."""
    limit, parallel, used, busy = conn.execute(
        """SELECT c.max_runs,c.max_parallel,
               COUNT(CASE WHEN st.run_id IS NOT NULL OR st.state='STARTING' THEN 1 END),
               COUNT(CASE WHEN st.state IN ('RUNNING','STARTING') THEN 1 END)
           FROM work_team_controls c JOIN work_stage_steps st ON st.plan_id=c.plan_id
           WHERE c.plan_id=? GROUP BY c.plan_id""",
        (plan_id,),
    ).fetchone()
    if busy >= parallel or (used >= limit and busy):
        return False
    if used >= limit:
        raise WorkError("TEAM_RUN_LIMIT")
    return True


def rules_for_prompt(conn, plan_id):
    raw = conn.execute(
        "SELECT rules_json FROM work_team_controls WHERE plan_id=?", (plan_id,)
    ).fetchone()[0]
    aliases = dict(
        conn.execute(
            "SELECT session_id,alias FROM work_team_members WHERE plan_id=?", (plan_id,)
        )
    )
    return [
        {
            "path": r["path"],
            "assignee": aliases.get(r["session_id"]),
            "contains": r["contains"],
        }
        for r in json.loads(raw)
    ]


def _runs(conn, plan_id):
    rows = conn.execute(
        """SELECT r.id, r.session_id, r.scope_id, r.baseline_id, c.snapshot_json,
                  s.provider,s.read_only,n.kind
           FROM work_stage_completions c JOIN work_stage_steps st ON st.task_id=c.task_id AND st.run_id=c.run_id
           JOIN work_team_nodes n ON n.task_id=c.task_id AND n.plan_id=st.plan_id
           JOIN work_runs r ON r.id=c.run_id AND r.work_id=c.work_id AND r.session_id=st.session_id
           JOIN work_sessions s ON s.id=st.session_id AND s.work_id=c.work_id
           WHERE n.plan_id=? AND r.state='COMPLETED' AND st.state='COMPLETED' ORDER BY c.rowid DESC""",
        (plan_id,),
    )
    for run_id, sid, scope, baseline, snapshot, provider, read_only, kind in rows:
        evidence = json.loads(snapshot)["execution"]
        if not evidence or (
            evidence["run_id"],
            evidence["scope_id"],
            evidence["session_id"],
        ) != (run_id, scope, sid):
            raise WorkError("TEAM_CHECKPOINT_INCOMPLETE")
        yield {
            "run_id": run_id,
            "session_id": sid,
            "scope_id": scope,
            "baseline_id": baseline,
            "version_id": evidence["version_id"],
            "digest": evidence["version_digest"],
            "worker": kind == "EXECUTE" and provider == "CODEX" and not read_only,
        }


class _Snapshots:
    """Read only registered manifests and verified blobs. Never trust provider paths."""

    def __init__(self, service, paths):
        self.service = service
        self.paths = paths
        self.index = {}

    def entry(self, run, path, *, before=False):
        version = run["baseline_id" if before else "version_id"]
        if not version:
            raise WorkError("TEAM_FILES_UNAVAILABLE")
        if version not in self.index:
            row = self.service.conn.execute(
                """SELECT scope_id,manifest_json,digest FROM protection_versions
                   WHERE id=? AND available=1 AND metadata_available=1""",
                (version,),
            ).fetchone()
            if not row or row[0] != run["scope_id"]:
                raise WorkError("TEAM_FILES_UNAVAILABLE")
            files = json.loads(row[1])
            if digest(files) != row[2]:
                raise WorkError("TEAM_FILES_UNAVAILABLE")
            selected = {
                e["relative_path"]: e
                for e in files.values()
                if e["relative_path"] in self.paths
            }
            self.index[version] = (row[0], row[2], selected)
        scope, fingerprint, files = self.index[version]
        if scope != run["scope_id"] or (not before and fingerprint != run["digest"]):
            raise WorkError("TEAM_FILES_UNAVAILABLE")
        return files.get(path)

    def content(self, entry):
        sha = entry.get("content_digest")
        if (
            entry.get("category") != "restorable"
            or not sha
            or not self.service.protection
        ):
            raise WorkError("TEAM_FILES_UNAVAILABLE")
        data = self.service.protection._read_blob(sha, relative_path=entry["relative_path"])
        if data is None or hashlib.sha256(data).hexdigest() != sha:
            raise WorkError("TEAM_FILES_UNAVAILABLE")
        return data


def _match(rule, runs, versions):
    name, assignee = rule["path"], rule["session_id"]
    latest_by_scope = {}
    matched = []
    reasons = {"TEAM_FILE_MISSING"}
    for run in runs:
        scope = run["scope_id"]
        latest_by_scope.setdefault(scope, run)
        if not run["worker"] or (assignee and run["session_id"] != assignee):
            continue
        try:
            latest = versions.entry(latest_by_scope[scope], name)
            if latest is None:
                continue
            current = versions.entry(run, name)
            if current is None or current.get("content_digest") != latest.get(
                "content_digest"
            ):
                continue
            if current.get("category") != "restorable":
                reasons.add("TEAM_FILE_UNAVAILABLE")
                continue
            previous = versions.entry(run, name, before=True)
            if previous and previous.get("content_digest") == current.get(
                "content_digest"
            ):
                reasons.add("TEAM_FILE_UNCHANGED")
                continue
            # A later change on this scope supersedes earlier bytes for the same path.
            if any(hit["scope_id"] == scope for hit in matched):
                continue
            matched.append({**run, "entry": current})
        except (ProtectionError, WorkError, OSError, ValueError, KeyError):
            reasons.add("TEAM_FILE_UNAVAILABLE")
    if "TEAM_FILE_UNAVAILABLE" in reasons:
        return _verdict(rule, "TEAM_FILE_UNAVAILABLE")
    if not matched:
        return _verdict(
            rule, next(r for r in reversed(_FAILURE_PRIORITY) if r in reasons)
        )
    if len(matched) > 1:
        return _verdict(rule, "TEAM_FILE_AMBIGUOUS")
    result = matched[0]
    try:
        data = versions.content(result["entry"])
    except (ProtectionError, WorkError, OSError, ValueError):
        return _verdict(rule, "TEAM_FILE_UNAVAILABLE", result)
    try:
        body = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        body = None
    if not data.strip() or (body is not None and not body.strip()):
        return _verdict(rule, "TEAM_FILE_EMPTY", result)
    if rule["contains"] and (body is None or rule["contains"] not in body):
        return _verdict(rule, "TEAM_FILE_CONTENT_MISMATCH", result)
    return _verdict(rule, "TEAM_FILE_VERIFIED", result, data)


def verify(service, plan_id):
    rules = json.loads(
        service.conn.execute(
            "SELECT rules_json FROM work_team_controls WHERE plan_id=?", (plan_id,)
        ).fetchone()[0]
    )
    if not rules:
        return []
    runs = list(_runs(service.conn, plan_id))
    versions = _Snapshots(service, {rule["path"] for rule in rules})
    checks = [_match(rule, runs, versions) for rule in rules]
    service.conn.execute(
        "UPDATE work_team_controls SET checks_json=? WHERE plan_id=?",
        (json.dumps(checks, ensure_ascii=False), plan_id),
    )
    return checks


def file_snapshot(service, work_id, plan_id, path, version_id, run_id):
    service._plan_row(plan_id, work_id)
    checks = controls(service.conn, plan_id)["verification"]["checks"]
    check = next(
        (
            r
            for r in checks
            if r["state"] == "PASSED"
            and (r["path"], r["version_id"], r["run_id"]) == (path, version_id, run_id)
        ),
        None,
    )
    if not check:
        raise WorkError("TEAM_FILE_NOT_FOUND", 404)
    run = next(
        (
            r
            for r in _runs(service.conn, plan_id)
            if r["run_id"] == run_id and r["version_id"] == version_id
        ),
        None,
    )
    if not run:
        raise WorkError("TEAM_FILES_UNAVAILABLE")
    snapshots = _Snapshots(service, {path})
    entry = snapshots.entry(run, path)
    if not entry or check["sha256"] != entry.get("content_digest"):
        raise WorkError("TEAM_FILES_UNAVAILABLE")
    data = snapshots.content(entry)
    text = None
    if len(data) <= _PREVIEW_SIZE and b"\0" not in data:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
    if text and contains_sensitive_data(text):
        raise WorkError("WORK_CONTENT_SENSITIVE", 422)
    html = (
        static_document(text)
        if text and path.lower().endswith((".htm", ".html"))
        else None
    )
    return {**check, "text": text, "html": html}
