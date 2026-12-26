"""Carry checks and outstanding work outside lossy prose excerpts."""

import json
import re

from agentguard.work.service import WorkError

_TAG = re.compile(
    r"^\s*(?:[-*]\s*)?\[?(BLOCKED|CHECK|DECISION|FILE|未解决|阻塞|核验|检查|决定|文件)\]?\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_FIELDS = {
    "check": "checks",
    "核验": "checks",
    "检查": "checks",
    "decision": "decisions",
    "决定": "decisions",
    "file": "files",
    "文件": "files",
    "blocked": "unresolved",
    "未解决": "unresolved",
    "阻塞": "unresolved",
}
# Recognise positive failure reports in plain legacy output. Never treat
# "no failed checks" or "0 failed" as evidence of failure.
_FAILURE = re.compile(
    r"\b(?:FAILED|BLOCKED)\b|(?i:\b[1-9]\d*\s+(?:failed|failures?|errors?)\b|\b(?:test|build|check|verification|requirement)s?\s+failed\b"
    r"|\b(?:required|mandatory)[^\n]{0,72}\b(?:failed|missing|blocked)\b|\bdelivery incomplete\b)"
    r"|(?:必检项|构建|编译|测试|校验|验证|核验|检查|验收)[^\n。；]{0,16}(?:未通过|不通过|未达标|失败)"
    r"|(?:仍未解决|尚未解决|未完成的必检项)"
)
_CLEAR = re.compile(
    r"^(?:(?:无|没有)(?:阻塞项|阻塞|未解决项|未解决问题|待处理项)?|none|no|n/a|nothing|0|no (?:open )?(?:blockers?|issues?))[。.!！ ]*$",
    re.IGNORECASE,
)
_ZERO = re.compile(
    r"\b(?:no|zero|0)\s+(?:tests?\s+)?(?:failed|blocked|skipped|pending|errors?|failures?)\b"
    r"|(?<!\d)0\s*(?:项|个)?\s*(?:失败|未通过|跳过)|(?:无|没有)失败|失败\s*[:：]?\s*0(?!\d)",
    re.IGNORECASE,
)
_LIMIT = 8
_RESOLUTION = re.compile(
    r"^\s*(?:[-*]\s*)?(?:RESOLVED|已复验)\s+(H[0-9a-f]{12}-[1-8])\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_CONFIRMED = re.compile(r"^(?:PASS|通过)\s*[:：,，-]\s*(.{8,})$", re.IGNORECASE)
_UNCHECKED = re.compile(
    r"\b(?:not (?:run|executed|tested|checked|verified|passed)|did not (?:test|pass|check|verify)"
    r"|no (?:checks?|tests?) (?:were )?(?:run|performed|executed)"
    r"|unverified|untested|skipped|fail(?:ed|ure)?|pending|blocked)\b"
    r"|未(?:测试|执行|检查|验证|核验|复验|复查|通过)|跳过|无法确认|失败",
    re.IGNORECASE,
)
# A reviewer may quote a status *label* while describing a prior checkpoint.
# Keep the receipt intact. Ignore only that reference during status detection,
# never the rest of the line (it may report a different, current failure).
_LABEL_REFERENCE = re.compile(
    r"(?P<prefix>(?:初校|原文|此前|上轮|首轮|前一轮|第一轮|引用|记录|标记|标签|字段|字样|一行"
    r"|\b(?:earlier|previous|prior|original|quoted?|label|marker|field|line|reported)\b)"
    r"[\s:：]*[\x60“‘\"'「（(]+)\s*(?:BLOCKED|FAILED)\b"
    r"|\b(?:BLOCKED|FAILED)\b(?=\s*(?:(?:行|标记|标签|字段|字样)(?:存在|完整|已记录|已保留)"
    r"|(?:label|marker|field|line)\s+(?:is present|was recorded|is quoted)\b))",
    re.IGNORECASE,
)


def _status_text(line):
    return _ZERO.sub("", _LABEL_REFERENCE.sub(r"\g<prefix>", line))


def _mark(target, field, value):
    value = value.strip()
    if not value or _CLEAR.fullmatch(value):
        return
    if value in target[field]:
        return
    if len(target[field]) >= _LIMIT:
        if field == "unresolved":
            raise WorkError("TEAM_HANDOFF_INCOMPLETE")
        target["truncated"] = True
        return
    if len(value) > 300:
        target["truncated"] = True
        if field == "unresolved":
            match = _FAILURE.search(value)
            begin = max(0, min((match.start() if match else 0) - 72, len(value) - 286))
            value = ("… " if begin else "") + value[begin : begin + 286] + " …"
        else:
            value = value[:297] + "…"
    target[field].append(value)


def extract(output, *, assigned=()):
    """Inspect the entire terminal item before limiting its display excerpt."""
    note = {
        "summary": output[:480],
        "truncated": len(output) > 480,
        "checks": [],
        "files": [],
        "decisions": [],
        "unresolved": [],
        "resolutions": [],
    }
    for line in output.splitlines():
        resolved = _RESOLUTION.fullmatch(line)
        if resolved:
            key = resolved[1].upper()
            evidence = resolved[2].strip()
            clean = _status_text(evidence)
            if (
                key in assigned
                and _CONFIRMED.fullmatch(evidence)
                and not _FAILURE.search(clean)
                and not _UNCHECKED.search(clean)
            ):
                if len(note["resolutions"]) >= _LIMIT:
                    raise WorkError("TEAM_HANDOFF_INCOMPLETE")
                note["resolutions"].append({"id": key, "evidence": evidence[:300]})
                _mark(note, "checks", line)
                continue
        marked = _TAG.fullmatch(line)
        if marked:
            field = _FIELDS[marked[1].casefold()]
            _mark(note, field, marked[2])
            if field == "unresolved":
                continue
        clean = _status_text(line)
        if _FAILURE.search(clean) or (
            marked and field == "checks" and _UNCHECKED.search(clean)
        ):
            _mark(note, "unresolved", line)
    return note


def recorded(conn, saved, run_id, summary, receipt):
    """Recover v24 facts before truncation without changing an existing checkpoint."""
    if saved:
        return json.loads(saved)
    if not summary or "[… excerpt …]" in summary:
        from .team_protocol import read_output

        try:
            summary, refs = read_output(conn, run_id)
            if not receipt or refs != json.loads(receipt):
                raise WorkError("TEAM_HANDOFF_INCOMPLETE")
        except (WorkError, KeyError, TypeError, ValueError) as error:
            raise WorkError("TEAM_HANDOFF_INCOMPLETE") from error
    return extract(summary)


def outstanding(conn, plan_id):
    """A later silent round does not cure a failed check. Preserve original receipts."""
    open_items = {}
    for task, title, saved, output, run_id, receipt in conn.execute(
        """SELECT n.task_id,t.title,h.handoff_json,n.summary,c.run_id,n.receipt_json FROM work_team_nodes n
           JOIN work_tasks t ON t.id=n.task_id
           JOIN work_stage_completions c ON c.task_id=n.task_id
           LEFT JOIN work_team_handoffs h ON h.task_id=n.task_id
           WHERE n.plan_id=? AND n.kind='EXECUTE' ORDER BY c.rowid""",
        (plan_id,),
    ):
        try:
            note = recorded(conn, saved, run_id, output, receipt)
        except WorkError:
            # Preserve visibility of the history while preventing automatic approval.
            note = {"unresolved": ["旧版交接记录无法完整核验，请复查原始输出。"]}
        for closed in note.get("resolutions", []):
            open_items.pop(closed["id"], None)
        prefix = "H" + task.replace("-", "")[:12].upper()
        for index, problem in enumerate(note["unresolved"], 1):
            key = f"{prefix}-{index}"
            if key in open_items:
                raise WorkError("TEAM_HANDOFF_INCOMPLETE")
            open_items[key] = {"id": key, "title": title, "problem": problem}
    return list(open_items.values())


def for_recipient(note):
    """Keep high-priority facts separate from the ordinary shared-text budget."""
    result = {}
    if note.get("unresolved"):
        result["unresolved"] = note["unresolved"]
    if note.get("resolutions"):
        result["resolutions"] = note["resolutions"]
    for key in ("decisions", "checks", "files"):
        if note.get(key):
            result[key] = [value[:156] for value in note[key][:3]]
    if note["truncated"]:
        result["excerpt"] = True
    return result
