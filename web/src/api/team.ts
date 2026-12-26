import { ApiRequestError } from './client';
import { canDispatch, type RunStatus, type WorkSession } from './execution';

export interface TeamStep {
  task_id: string;
  session_id: string;
  title: string;
  kind: 'PLAN' | 'EXECUTE' | 'REVIEW';
  round: number;
  state: 'WAITING' | 'STARTING' | 'RUNNING' | 'COMPLETED' | 'HELD' | 'REVOKED' | 'FAILED' | 'SKIPPED';
  reason_code?: string;
  run_id: string | null;
  run_state?: RunStatus | null;
  activated_at?: string | null;
  depends_on: string[];
  completed_at?: string | null;
  summary?: string | null;
}

export interface WorkTeam {
  id: string;
  work_id?: string;
  revision: number;
  state: 'ACTIVE' | 'PAUSED' | 'HELD' | 'STOPPED' | 'COMPLETED';
  phase: 'PLANNING' | 'WORKING' | 'REVIEWING' | 'FINISHED';
  reason_code?: string;
  goal: string;
  criteria: string;
  round: number;
  max_rounds: number;
  requirement_version: number;
  lead_session_id: string;
  session_ids: string[];
  members?: {session_id:string; name:string; provider:string; read_only:boolean}[];
  sharing_enabled: boolean;
  steps: TeamStep[];
  result: { artifact_id: string; version: number; title: string; body: string } | null;
  feedback?: string | null;
  can_resume: boolean;
}

export type TeamSnapshot = { work_revision: number; team: WorkTeam | null };
export type TeamInstruction = Pick<WorkTeam, 'goal'|'criteria'|'session_ids'|'requirement_version'|'max_rounds'> & {
  lead_session_id: string | null;
};
type TeamCommand = { request_id: string; expected_revision: number };
export type TeamRequest = {
  path: string;
  body: TeamCommand | (TeamCommand & TeamInstruction & {consent: true});
};

export function eligibleForTeam(session: WorkSession, workId: string) {
  return session.work_id === workId && !session.task_id && !!session.dispatch_readiness &&
    (session.provider === 'CODEX' || session.provider === 'DEEPSEEK_HARNESS') && canDispatch(session);
}

export function teamInProgress(team?: WorkTeam | null): team is WorkTeam & {state:'ACTIVE'|'HELD'|'PAUSED'} {
  return !!team && !['COMPLETED','STOPPED'].includes(team.state);
}

export function readTeamSnapshot(value: TeamSnapshot, workId: string): TeamSnapshot {
  const invalid = () => new ApiRequestError('Invalid team receipt');
  if (!value || !Number.isSafeInteger(value.work_revision)) throw invalid();
  const team = value.team;
  if (team === null) return value;
  if (!team?.id || (team.work_id && team.work_id !== workId) || !Number.isSafeInteger(team.revision) ||
    !['ACTIVE','PAUSED','HELD','STOPPED','COMPLETED'].includes(team.state) ||
    !Array.isArray(team.session_ids) || !team.session_ids.includes(team.lead_session_id) ||
    !Array.isArray(team.steps) || team.steps.some(step => !step?.task_id || !team.session_ids.includes(step.session_id)) ||
    (team.result && (!team.result.artifact_id || !Number.isSafeInteger(team.result.version) || typeof team.result.body !== 'string'))) {
    throw invalid();
  }
  return value;
}
