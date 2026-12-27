import { ApiRequestError } from './client';

export const inboxCategories = ['ATTENTION', 'RUNNING', 'REVIEW'] as const;
export type InboxCategory = typeof inboxCategories[number];
const targets = ['RUN', 'TEAM', 'PLAN', 'ARTIFACT', 'DELIVERY', 'WORK'] as const;

export type InboxEntry = {
  id: string; category: InboxCategory; target: typeof targets[number];
  work_id: string; work_title: string; title: string; agent: string | null;
  state: string; reason_code: string | null; updated_at: string;
  task_id: string | null; team_id: string | null;
  run_id: string | null; session_id: string | null;
  artifact_id: string | null; version: number | null;
  submission_id?: string | null;
};
export type WorkInbox = { items: InboxEntry[]; counts: Record<InboxCategory, number>; has_more: boolean };

export function readInbox(data: WorkInbox, filter?: InboxCategory): WorkInbox {
  const id = (value: unknown) => typeof value === 'string' && !!value.trim() && /^[A-Za-z0-9_-]+$/.test(value);
  if (!data || !Array.isArray(data.items) || typeof data.has_more !== 'boolean' ||
      !data.counts || inboxCategories.some(k => !Number.isSafeInteger(data.counts[k]) || data.counts[k] < 0) ||
      data.items.some(item => !item || typeof item.id !== 'string' || !item.id || !id(item.work_id) ||
        typeof item.title !== 'string' || typeof item.work_title !== 'string' || typeof item.state !== 'string' ||
        (item.agent != null && typeof item.agent !== 'string') ||
        (item.reason_code != null && typeof item.reason_code !== 'string') ||
        !inboxCategories.includes(item.category) || filter && item.category !== filter ||
        !targets.includes(item.target) ||
        item.target === 'RUN' && (!id(item.session_id) || !id(item.run_id)) ||
        item.target === 'DELIVERY' && item.submission_id != null && !id(item.submission_id) ||
        item.target === 'ARTIFACT' && (!id(item.artifact_id) || !Number.isSafeInteger(item.version) || item.version! < 1)) ||
      new Set(data.items.map(row => row.id)).size !== data.items.length) {
    throw new ApiRequestError('Invalid work inbox');
  }
  return data;
}
