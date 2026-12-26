"""An autonomous team extends a Work stage plan and its existing run journal."""

TEAM_SQL = """
CREATE TABLE work_teams (
    plan_id TEXT PRIMARY KEY REFERENCES work_stage_plans(id),
    goal TEXT NOT NULL, criteria TEXT NOT NULL,
    lead_session_id TEXT NOT NULL REFERENCES work_sessions(id),
    round INTEGER NOT NULL DEFAULT 1, max_rounds INTEGER NOT NULL,
    phase TEXT NOT NULL CHECK(phase IN ('PLANNING','WORKING','REVIEWING','FINISHED')),
    feedback TEXT, artifact_id TEXT REFERENCES work_artifacts(id), artifact_version INTEGER,
    CHECK(round BETWEEN 1 AND max_rounds AND max_rounds BETWEEN 1 AND 8)
);
CREATE TABLE work_team_members (
    plan_id TEXT NOT NULL REFERENCES work_teams(plan_id),
    session_id TEXT NOT NULL REFERENCES work_sessions(id),
    alias TEXT NOT NULL, name TEXT NOT NULL, fingerprint TEXT NOT NULL, native_id TEXT,
    PRIMARY KEY(plan_id,session_id), UNIQUE(plan_id,alias)
);
CREATE INDEX work_team_member_session ON work_team_members(session_id);
CREATE TABLE work_team_nodes (
    plan_id TEXT NOT NULL REFERENCES work_teams(plan_id),
    task_id TEXT PRIMARY KEY REFERENCES work_tasks(id),
    kind TEXT NOT NULL CHECK(kind IN ('PLAN','EXECUTE','REVIEW')),
    round INTEGER NOT NULL, repair INTEGER NOT NULL DEFAULT 0,
    summary TEXT, receipt_json TEXT,
    FOREIGN KEY(plan_id,task_id) REFERENCES work_stage_steps(plan_id,task_id)
);
CREATE INDEX work_team_node_round ON work_team_nodes(plan_id,round,kind);
"""

TEAM_DOWN_SQL = """
DROP TABLE work_team_nodes;
DROP TABLE work_team_members;
DROP TABLE work_teams;
"""

# v24 authorizations keep their existing meaning. No files or new budget
# restrictions are inferred from historical natural-language requirements.
TEAM_CHECKS_SQL = """
CREATE TABLE work_team_controls (
    plan_id TEXT PRIMARY KEY REFERENCES work_teams(plan_id),
    max_runs INTEGER NOT NULL CHECK(max_runs BETWEEN 3 AND 96),
    max_parallel INTEGER NOT NULL CHECK(max_parallel BETWEEN 1 AND 8),
    rules_json TEXT NOT NULL,
    checks_json TEXT NOT NULL
);
INSERT INTO work_team_controls(plan_id,max_runs,max_parallel,rules_json,checks_json)
    SELECT plan_id,96,8,'[]','[]' FROM work_teams;
CREATE TABLE work_team_handoffs (
    task_id TEXT PRIMARY KEY REFERENCES work_team_nodes(task_id),
    handoff_json TEXT NOT NULL
);
CREATE INDEX work_stage_plan_session ON work_stage_steps(plan_id,session_id,state);
CREATE INDEX work_teams_artifact ON work_teams(artifact_id,artifact_version);
"""

TEAM_CHECKS_DOWN_SQL = """
DROP INDEX work_teams_artifact;
DROP INDEX work_stage_plan_session;
DROP TABLE work_team_handoffs;
DROP TABLE work_team_controls;
"""
