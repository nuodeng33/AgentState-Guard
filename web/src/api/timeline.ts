import { ApiRequestError } from './client';
import { executionBase } from './execution';

const kinds = ['INSTRUCTION', 'GUIDANCE', 'ASSIGNMENT', 'HANDOFF', 'PROGRESS', 'REPORT', 'REVIEW', 'QUESTION',
  'APPROVAL', 'RESPONSE', 'INTERRUPTION', 'DELIVERY'] as const;
const states = ['RECORDED', 'QUEUED', 'SENDING', 'ACCEPTED', 'REJECTED', 'WAITING', 'SENT', 'COMPLETED',
  'FAILED', 'CANCELLED', 'UNCERTAIN', 'HELD'] as const;

export type TimelineMember = {
  session_id: string; name: string; provider: string; source_id: string;
  native_id_suffix: string | null; archived: boolean;
};
export type TimelineLink = { session_id: string; run_id: string; event_seq: number | null };
export type TimelineItem = {
  id: string; at: string; kind: typeof kinds[number]; state: typeof states[number];
  from: string | null; to: string | null; task_id: string | null; task_title: string | null;
  team_id: string | null; round: number | null; text: string; truncated: boolean; reason_code: string | null;
  draft_role?: 'PLAN' | 'REVIEW';
  origin: TimelineLink | null; destination: TimelineLink | null; artifact_id: string | null; version: number | null;
};
export type TimelinePage = {
  work_id: string; members: TimelineMember[]; items: TimelineItem[];
  next_cursor: string | null; has_more: boolean; active: boolean;
};

export function timelinePath(workId: string, member: string, cursor?: string, transfersOnly = false) {
  const query = new URLSearchParams({limit: '40'});
  if (cursor) query.set('before', cursor);
  if (member) query.set('session_id', member);
  if (transfersOnly) query.set('transfers_only', 'true');
  return executionBase(workId) + '/timeline?' + query;
}

function id(value: unknown): value is string {
  return typeof value === 'string' && /^[a-zA-Z0-9_-]+$/.test(value);
}
const positive = (v: number | null) => v === null || Number.isSafeInteger(v) && v > 0;
const optional = (v: unknown) => v === null || typeof v === 'string';

export function readTimeline(data: TimelinePage, workId: string, member: string, before?: string): TimelinePage {
  const invalid = () => new ApiRequestError('Invalid collaboration history');
  if (!data || data.work_id !== workId || !Array.isArray(data.members) || !Array.isArray(data.items) ||
      typeof data.active !== 'boolean' || typeof data.has_more !== 'boolean' ||
      !optional(data.next_cursor) || data.has_more && (!data.next_cursor || data.next_cursor === before || !data.items.length) ||
      data.members.some(m => !m || !id(m.session_id) || typeof m.name !== 'string' ||
        typeof m.provider !== 'string' || typeof m.source_id !== 'string' ||
        !optional(m.native_id_suffix) || typeof m.archived !== 'boolean')) throw invalid();
  const members = new Set(data.members.map(m => m.session_id));
  const link = (v: TimelineLink | null, owner: string | null) => v === null || v &&
    v.session_id === owner && members.has(v.session_id) && id(v.run_id) && positive(v.event_seq);
  if (members.size !== data.members.length || member && !members.has(member) ||
      data.items.some(row => !row || typeof row.id !== 'string' || !row.id ||
        typeof row.at !== 'string' || !Number.isFinite(Date.parse(row.at)) ||
        !kinds.includes(row.kind) || !states.includes(row.state) ||
        row.from !== null && !members.has(row.from) || row.to !== null && !members.has(row.to) ||
        member && row.from !== member && row.to !== member ||
        !optional(row.task_id) || !optional(row.task_title) || !optional(row.team_id) || !positive(row.round) ||
        row.draft_role !== undefined && (row.kind !== 'PROGRESS' || !row.team_id ||
          !['PLAN','REVIEW'].includes(row.draft_role)) ||
        typeof row.text !== 'string' || typeof row.truncated !== 'boolean' || !optional(row.reason_code) ||
        !link(row.origin, row.kind === 'RESPONSE' || row.kind==='GUIDANCE' ? row.to : row.from) ||
        !link(row.destination, row.to) || !positive(row.version) ||
        row.artifact_id !== null && !id(row.artifact_id)) ||
      new Set(data.items.map(row => row.id)).size !== data.items.length) throw invalid();
  return data;
}

// Rows on the leading page may gain an acknowledgement or a run link. Prefer
// the leading page for the same id and keep an older tail only across overlap.
export function mergeTimeline(current: TimelinePage | null, page: TimelinePage, older: boolean): TimelinePage {
  if (!current || current.work_id !== page.work_id) return page;
  if (older) {
    const seen = new Set(current.items.map(item => item.id));
    return {...page, items:[...current.items,...page.items.filter(item => !seen.has(item.id))]};
  }
  if (!page.has_more) return page;
  const head = new Set(page.items.map(item => item.id));
  const last = current.items.findIndex(item => item.id === page.items[page.items.length - 1]?.id);
  if (last < 0) return page;
  const tail = current.items.slice(last + 1).filter(item => !head.has(item.id));
  if (!tail.length) return page;
  return {...page, items:[...page.items,...tail], has_more:current.has_more, next_cursor:current.next_cursor};
}
