import { ApiRequestError } from './client';
import { readDesktop, type AgentDesktop } from './agentDesktop';
import { canDispatch, type RunStatus, type WorkSession } from './execution';

export type TeamFileRule = { path:string; session_id?:string|null; contains?:string };
export type TeamFileCheck = {
  path:string; session_id:string|null; contains:string|null; state:'PENDING'|'PASSED'|'FAILED';
  reason_code?: string | null; run_id:string|null; version_id:string|null; bytes:number|null; sha256:string|null;
};
export type TeamHandoff = {
  summary:string; unresolved:string[]; checks:string[]; decisions:string[]; files:string[]; truncated:boolean;
  resolutions?: {id:string; evidence:string}[];
};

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
  handoff?: TeamHandoff | null;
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
  max_runs?: number;
  max_parallel?: number;
  runs_used?: number;
  open_issues?: {id:string; title:string; problem:string}[];
  verification?: { state:'UNSPECIFIED'|'PENDING'|'PASSED'|'FAILED'; checks:TeamFileCheck[] };
  requirement_version: number;
  lead_session_id: string;
  session_ids: string[];
  members?: {session_id:string; name:string; provider:string; read_only:boolean;
    desktop?:AgentDesktop | null; native_id_suffix?:string | null}[];
  sharing_enabled: boolean;
  steps: TeamStep[];
  result: { artifact_id: string; version: number; title: string; body: string } | null;
  feedback?: string | null;
  can_resume: boolean;
}

export type TeamSnapshot = { work_revision: number; team: WorkTeam | null };
export type TeamInstruction = Pick<WorkTeam, 'goal'|'criteria'|'session_ids'|'requirement_version'|'max_rounds'> & {
  lead_session_id: string | null;
  files?: TeamFileRule[];
  max_runs?: number;
  max_parallel?: number;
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

function validHandoff(note: TeamHandoff) {
  return typeof note.summary === 'string' && typeof note.truncated === 'boolean' &&
    (note.resolutions == null || Array.isArray(note.resolutions) &&
      note.resolutions.every(entry=>typeof entry?.id==='string' && typeof entry.evidence==='string')) &&
    [note.unresolved,note.checks,note.decisions,note.files].every(field =>
      Array.isArray(field) && field.every(entry => typeof entry === 'string'));
}

function validChecks(team: WorkTeam) {
  const verification = team.verification;
  if (verification == null) return true;
  return ['UNSPECIFIED','PENDING','PASSED','FAILED'].includes(verification.state) &&
    Array.isArray(verification.checks) && verification.checks.every(check =>
      check && typeof check.path === 'string' && ['PENDING','PASSED','FAILED'].includes(check.state) &&
      (check.session_id == null || team.session_ids.includes(check.session_id)) &&
      (check.bytes == null || Number.isSafeInteger(check.bytes)) &&
      [check.contains,check.run_id,check.version_id,check.sha256].every(field => field == null || typeof field === 'string'));
}

export function readTeamSnapshot(value: TeamSnapshot, workId: string): TeamSnapshot {
  const invalid = () => new ApiRequestError('Invalid team receipt');
  if (!value || !Number.isSafeInteger(value.work_revision)) throw invalid();
  const team = value.team;
  if (team === null) return value;
  if (!team?.id || (team.work_id && team.work_id !== workId) || !Number.isSafeInteger(team.revision) ||
    !['ACTIVE','PAUSED','HELD','STOPPED','COMPLETED'].includes(team.state) ||
    !Array.isArray(team.session_ids) || !team.session_ids.includes(team.lead_session_id) ||
    (team.members != null && (!Array.isArray(team.members) || team.members.some(member =>
      !member || !team.session_ids.includes(member.session_id) || typeof member.name !== 'string' ||
      (member.native_id_suffix != null && typeof member.native_id_suffix !== 'string') ||
      (member.desktop != null && (member.provider!=='CODEX' || !readDesktop(member.desktop)))))) ||
    !Array.isArray(team.steps) || team.steps.some(step => !step?.task_id || !team.session_ids.includes(step.session_id) ||
      (step.handoff != null && !validHandoff(step.handoff))) ||
    !validChecks(team) || (team.feedback != null && typeof team.feedback !== 'string') ||
    (team.open_issues != null && (!Array.isArray(team.open_issues) || team.open_issues.some(issue=>
      typeof issue?.id!=='string' || typeof issue.title!=='string' || typeof issue.problem!=='string'))) ||
    [team.runs_used,team.max_runs,team.max_parallel].some(n => n != null && !Number.isSafeInteger(n)) ||
    (team.result && (!team.result.artifact_id || !Number.isSafeInteger(team.result.version) || typeof team.result.body !== 'string'))) {
    throw invalid();
  }
  // The planner freezes duplicate names with an internal ID prefix before
  // waking deferred members. Display the same suffix as the session list and
  // the private application once a real conversation has been assigned.
  const members=team.members;
  if(!members)return value;
  return {...value,team:{...team,members:members.map(member=>{
    const tag=' · '+member.session_id.slice(0,8);
    if(!member.name.endsWith(tag))return member;
    const base=member.name.slice(0,-tag.length);
    if(!members.some(other=>other.session_id!==member.session_id &&
      other.name===base+' · '+other.session_id.slice(0,8)))return member;
    return {...member,name:base+' · '+(member.native_id_suffix || member.session_id.slice(-8))};
  })}};
}
