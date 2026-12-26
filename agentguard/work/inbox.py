"""Cross-work action index. Keep run prompts, files and review bodies out of polling."""

from __future__ import annotations

# Each row points at one concrete decision or a unit of work. A team gets a
# fallback row between runs, and when held without an actionable provider event.
# A review row transfers to its exact submitted version on submission.
_ACTIVITY = """
WITH runs AS (
    SELECT r.id,r.work_id,r.session_id,s.provider,s.nickname,
           COALESCE(st.task_id,s.task_id) task_id,st.plan_id,st.state step_state,
           r.state,r.reason_code,r.updated_at,r.created_at,r.rowid seq
    FROM work_runs r JOIN work_sessions s ON s.id=r.session_id AND s.work_id=r.work_id
    LEFT JOIN work_stage_steps st ON st.run_id=r.id
    WHERE r.state IN ('QUEUED','DISPATCHING','RUNNING','WAITING_APPROVAL','WAITING_INPUT',
                      'CANCELLING','FINALIZING','UNCERTAIN')
      OR (r.state IN ('FAILED','INTERRUPTED') AND r.reason_code NOT IN
             ('RUN_HANDOFF_CONFIRMED','RUN_NOT_DISPATCHED') AND st.plan_id IS NULL
          AND s.state<>'ARCHIVED' AND NOT EXISTS (
             SELECT 1 FROM work_runs newer WHERE newer.session_id=r.session_id AND newer.rowid>r.rowid))
),
pending AS (
    SELECT p.id,p.work_id,p.session_id,p.predecessor_run_id,p.updated_at,p.reason_code
    FROM work_pending_instructions p WHERE p.state='HELD'
),
deliveries AS (
    SELECT d.id, d.work_id,d.responsibility,d.run_id,d.created_at,
           (SELECT decision FROM work_reviews v WHERE v.submission_id=d.id
            ORDER BY v.rowid DESC LIMIT 1) decision
    FROM work_submissions d JOIN works work ON work.id=d.work_id
    WHERE d.requirement_version=work.requirement_version
      AND NOT EXISTS(SELECT 1 FROM work_acceptances a WHERE a.submission_id=d.id)
),
cards (id,category,work_id,task_id,title,agent,state,reason_code,updated_at,
       team_id,run_id,session_id,artifact_id,version,submission_id,target) AS (
    SELECT 'run/'||r.id,
           CASE WHEN r.state IN ('WAITING_APPROVAL','WAITING_INPUT','UNCERTAIN','FAILED','INTERRUPTED')
                THEN 'ATTENTION' ELSE 'RUNNING' END,
           r.work_id,r.task_id,t.title,COALESCE(m.name,NULLIF(r.nickname,''),r.provider),r.state,r.reason_code,
           r.updated_at,m.plan_id,r.id,r.session_id,NULL,NULL,NULL,'RUN'
    FROM runs r LEFT JOIN work_tasks t ON t.id=r.task_id AND t.work_id=r.work_id
    LEFT JOIN work_team_members m ON m.plan_id=r.plan_id AND m.session_id=r.session_id
    WHERE NOT (r.state IN ('FAILED','INTERRUPTED') AND EXISTS (
        SELECT 1 FROM pending q WHERE q.predecessor_run_id=r.id))
    UNION ALL
    SELECT 'queue/'||q.id,'ATTENTION',q.work_id,s.task_id,t.title,COALESCE(NULLIF(s.nickname,''),s.provider),
           'HELD',q.reason_code,q.updated_at,NULL,q.predecessor_run_id,q.session_id,NULL,NULL,NULL,'RUN'
    FROM pending q JOIN work_sessions s ON s.id=q.session_id
    LEFT JOIN work_tasks t ON t.id=s.task_id AND t.work_id=q.work_id
    WHERE NOT EXISTS (SELECT 1 FROM runs r WHERE r.id=q.predecessor_run_id AND r.state='UNCERTAIN')
    UNION ALL
    SELECT 'plan/'||p.id,CASE p.state WHEN 'HELD' THEN 'ATTENTION' ELSE 'RUNNING' END,
           p.work_id,NULL,substr(team.goal,1,128),m.name,
           CASE p.reason_code WHEN 'TEAM_PAUSED' THEN 'PAUSED' ELSE p.state END,
           CASE WHEN p.state='ACTIVE' AND team.plan_id IS NOT NULL THEN 'TEAM_'||team.phase
                ELSE p.reason_code END,
           COALESCE((SELECT MAX(r.updated_at) FROM work_stage_steps st JOIN work_runs r ON r.id=st.run_id
                     WHERE st.plan_id=p.id),p.created_at),
           team.plan_id,NULL,team.lead_session_id,NULL,NULL,NULL,
           CASE WHEN team.plan_id IS NULL THEN 'PLAN' ELSE 'TEAM' END
    FROM work_stage_plans p LEFT JOIN work_teams team ON team.plan_id=p.id
    LEFT JOIN work_team_members m ON m.plan_id=p.id AND m.session_id=team.lead_session_id
    WHERE p.state IN ('ACTIVE','HELD') AND NOT EXISTS (
        SELECT 1 FROM runs r WHERE r.plan_id=p.id AND (p.state='ACTIVE'
            OR r.state IN ('WAITING_APPROVAL','WAITING_INPUT','UNCERTAIN')))
    UNION ALL
    SELECT 'result/'||team.plan_id,'REVIEW',p.work_id,NULL,v.title,m.name,'COMPLETED','TEAM_RESULT_SAVED',
           v.created_at,p.id,v.source_run_id,team.lead_session_id,v.artifact_id,v.version,NULL,'ARTIFACT'
    FROM work_teams team JOIN work_stage_plans p ON p.id=team.plan_id
    JOIN works w ON w.id=p.work_id AND w.requirement_version=p.requirement_version
    JOIN work_team_members m ON m.plan_id=p.id AND m.session_id=team.lead_session_id
    JOIN work_artifact_versions v ON v.artifact_id=team.artifact_id AND v.version=team.artifact_version
    WHERE p.state='COMPLETED' AND NOT EXISTS (
        SELECT 1 FROM work_submissions d, json_each(d.refs_json,'$.artifacts') a
        WHERE d.work_id=p.work_id AND json_extract(a.value,'$.artifact_id')=v.artifact_id
          AND json_extract(a.value,'$.version')=v.version)
    UNION ALL
    SELECT 'delivery/'||d.id,
           CASE WHEN d.decision='CHANGES_REQUESTED' THEN 'ATTENTION' ELSE 'REVIEW' END,
           d.work_id,NULL,NULL,d.responsibility,coalesce(d.decision,'SUBMITTED'),
           'DELIVERY_'||coalesce(d.decision,'SUBMITTED'),d.created_at,NULL,d.run_id,NULL,NULL,NULL,d.id,'DELIVERY'
    FROM deliveries d
)
"""


def inbox(conn, limit, offset, category):
    """Caller owns one deferred SQLite snapshot across counts, page and close policy."""
    counts = dict.fromkeys(("ATTENTION", "RUNNING", "REVIEW"), 0)
    counts.update(
        conn.execute(
            _ACTIVITY + "SELECT category,count(*) FROM cards GROUP BY category"
        )
    )
    cursor = conn.execute(
        _ACTIVITY
        + """
        SELECT c.*,w.title work_title FROM cards c JOIN works w ON w.id=c.work_id
        WHERE ? IS NULL OR c.category=?
        ORDER BY CASE c.category WHEN 'ATTENTION' THEN 0 WHEN 'RUNNING' THEN 1 ELSE 2 END,
            CASE WHEN c.state IN ('WAITING_APPROVAL','WAITING_INPUT','UNCERTAIN') THEN 0 ELSE 1 END,
            c.updated_at DESC,c.id LIMIT ? OFFSET ?""",
        (category, category, limit + 1, offset),
    )
    fields = [col[0] for col in cursor.description]
    rows = cursor.fetchall()
    items = []
    for row in rows[:limit]:
        item = dict(zip(fields, row))
        item["title"] = item["title"] or item["work_title"]
        items.append(item)
    # Do not treat an unread result or resolved historical error as live work.
    background = conn.execute("""
        SELECT count(*) FROM (
            SELECT work_id FROM work_stage_plans WHERE state IN ('ACTIVE','HELD')
            UNION SELECT work_id FROM work_runs WHERE state IN (
                'QUEUED','DISPATCHING','RUNNING','WAITING_APPROVAL','WAITING_INPUT','CANCELLING','FINALIZING','UNCERTAIN')
            UNION SELECT work_id FROM work_pending_instructions WHERE state IN ('HELD','PENDING')
            UNION SELECT work_id FROM work_sessions WHERE state='CONNECTING'
        )""").fetchone()[0]
    return {
        "counts": counts,
        "items": items,
        "has_more": len(rows) > limit,
        "background_count": background,
    }
