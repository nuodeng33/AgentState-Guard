export type WorkContentEntry = { id: string; title: string; assignee?: string | null; depends_on?: string[];
  stage?: { state:'WAITING'|'ACTIVE'|'COMPLETED'; team_id?:string; completed_at?:string|null; assignee?:string|null;
    source?:'MANUAL'|'AUTHORIZED_RUN'|null; requirement_version?:number|null;
    run_id?:string|null; session_id?:string|null; agent_name?:string|null; provider?:string|null; native_id_suffix?:string|null;
    plan_state?:'WAITING'|'STARTING'|'RUNNING'|'COMPLETED'|'HELD'|'REVOKED'|'FAILED'|'SKIPPED';
    planned_agent?:string|null; plan_run_id?:string|null; planned_session_id?:string|null };
};
export type WorkArtifactEntry = WorkContentEntry & {
  version: number; requirement_version: number; created_at?: string;
  source_run_id?: string; source_task_id?: string;
};

export type WorkArtifactRef = { artifact_id: string; version: number };
export type WorkReview = {
  id: string; submission_id: string; requirement_version: number; reviewer: string;
  decision: 'APPROVED' | 'CHANGES_REQUESTED'; created_at: string; body: string;
  refs: { artifacts: WorkArtifactRef[]; files: unknown[] };
};
