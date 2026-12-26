import { useEffect, useState } from 'react';
import type { ApiClient } from '../api/client';
import { inboxCategories, readInbox, type InboxCategory, type InboxEntry, type WorkInbox as Snapshot } from '../api/workInbox';
import { useI18n } from '../i18n/I18nProvider';
import { formatDateTime } from '../i18n/format';
import './WorkInbox.css';
import { desktopFailure } from '../api/agentDesktop';

type Props = { client: ApiClient; visible: boolean; onSelect: (row: InboxEntry) => void };
const pageSize = 50;
const groupNames = {
  ATTENTION: ['需要我处理', 'Needs me'],
  RUNNING: ['正在执行', 'Running'],
  REVIEW: ['可以验收', 'Ready for review'],
};

function describe(row: InboxEntry, zh: boolean) {
  const descriptions: Record<string,string[]> = {
    WAITING_APPROVAL: ['等待你审批', 'Needs approval'],
    WAITING_INPUT: ['有问题等你回答', 'Needs your answer'],
    UNCERTAIN: ['状态待核实', 'Unconfirmed outcome'],
    FAILED: ['执行失败', 'Execution failed'],
    INTERRUPTED: ['执行中断', 'Interrupted'],
    FINALIZING: ['正在收集结果', 'Collecting results'],
    CANCELLING: ['正在停止', 'Stopping'],
    DISPATCHING: ['正在派工', 'Dispatching'],
    QUEUED: ['已排队', 'Queued'],
    PAUSED: ['已暂停派工', 'Dispatch paused'],
    TEAM_ROUND_LIMIT: ['已到轮次上限', 'Round limit reached'],
    TEAM_RUN_LIMIT: ['剩余运行次数不足', 'Insufficient runs remaining'],
    TEAM_FILES_INCOMPLETE: ['交付文件未齐', 'Files missing'],
    TEAM_HANDOFF_UNRESOLVED: ['交接事项未解决', 'Unresolved handoff'],
    TEAM_HANDOFF_INCOMPLETE: ['交接缺少证据', 'Incomplete handoff'],
    TEAM_PLANNING: ['正在分工', 'Planning'],
    TEAM_WORKING: ['正在执行', 'Running'],
    TEAM_REVIEWING: ['正在复核', 'Reviewing'],
    TEAM_RESULT_SAVED: ['成果已保存', 'Result saved'],
    APPROVED: ['复核通过，待验收', 'Reviewed · awaiting acceptance'],
    CHANGES_REQUESTED: ['需要修改', 'Changes requested'],
    SUBMITTED: ['交付待复核', 'Ready for review'],
    WORK_REQUIREMENT_CHANGED: ['要求已变更', 'Requirements changed'],
    WORK_CONTEXT_GRANT_CHANGED: ['资料授权已变更', 'Sharing changed'],
    HELD: ['需要你核对', 'Check before resuming'],
  };
  const index = zh ? 0 : 1;
  const state = (descriptions[row.reason_code || ''] ?? descriptions[row.state] ?? groupNames[row.category])[index];
  const action = row.state === 'WAITING_INPUT' ? ['回答问题', 'Answer'] :
    row.state === 'WAITING_APPROVAL' ? ['处理审批', 'Review request'] :
    row.state === 'UNCERTAIN' ? ['核对状态', 'Verify run'] :
    row.target === 'TEAM' ? ['查看团队', 'Open team'] :
    row.target === 'PLAN' ? ['查看计划', 'Open plan'] :
    row.target === 'DELIVERY' ? ['查看交付', 'Open delivery'] :
    row.target === 'ARTIFACT' ? ['打开成果', 'Open result'] :
    row.category === 'ATTENTION' ? ['查看原因', 'Inspect'] : ['查看进度', 'View progress'];
  return { state: desktopFailure(row.reason_code,zh) || state, action: action[index] };
}

function Marker({kind}: {kind: InboxCategory}) {
  return <svg viewBox="0 0 20 20" width="19" height="19" fill="none" stroke="currentColor" strokeLinecap="round"
    strokeLinejoin="round" strokeWidth="1.65" aria-hidden="true">
    {kind === 'ATTENTION' ? <><path d="M4 2.8h12a1.7 1.7 0 0 1 1.7 1.7v8.2a1.7 1.7 0 0 1-1.7 1.7H9l-4.2 3v-3H4a1.7 1.7 0 0 1-1.7-1.7V4.5A1.7 1.7 0 0 1 4 2.8Z"/><path d="M10 6v3m0 2.4v.15"/></> :
      kind === 'RUNNING' ? <><circle cx="4" cy="5" r="2"/><circle cx="16" cy="5" r="2"/><circle cx="10" cy="15" r="2"/><path d="M4 7v1c0 2 2 2 6 2s6 0 6-2V7m-6 3v3"/></> :
        <><path d="M5 2.3h7l4 4v10.1a1.3 1.3 0 0 1-1.3 1.3H5a1.3 1.3 0 0 1-1.3-1.3V3.6A1.3 1.3 0 0 1 5 2.3Z"/><path d="M11.5 2.8v4H16m-9 5 2 2 4-4"/></>}
  </svg>;
}

export default function WorkInbox({ client, visible, onSelect }: Props) {
  const { locale } = useI18n();
  const zh = locale === 'zh-CN';
  const [category, setCategory] = useState<InboxCategory>();
  const [data, setData] = useState<Snapshot | null>(null);
  const [offset,setOffset] = useState(0);
  const [unfold,setUnfold] = useState(false);
  const [failed,setFailed] = useState(false);
  const [refresh,setRefresh] = useState(0);

  useEffect(() => {
    if (!visible) return;
    let live = true, pending = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const filter = category ? '&category=' + category : '';
    async function read() {
      if (!live || pending || document.hidden) return;
      pending = true;
      try {
        const value = readInbox(await client.get<Snapshot>(
          '/api/v1/works/inbox?limit=' + pageSize + '&offset=' + offset + filter), category);
        if (!live) return;
        if (offset && !value.items.length) { setOffset(0); return; }
        if (category && !inboxCategories.some(k=>value.counts[k])) setCategory(undefined);
        setData(old => JSON.stringify(old) === JSON.stringify(value) ? old : value);
        setFailed(false);
      } catch {
        if (live) setFailed(true);
      } finally {
        pending = false;
        if (live && !document.hidden) timer = setTimeout(read, 5000);
      }
    }
    function visibility() { clearTimeout(timer); void read(); }
    document.addEventListener('visibilitychange',visibility);
    void read();
    return () => { live = false; clearTimeout(timer); document.removeEventListener('visibilitychange',visibility); };
  },[client,visible,category,offset,refresh]);

  function select(next?: InboxCategory, start = 0) {
    setOffset(start); setCategory(next);
    setUnfold(start !== 0); setFailed(false);
    setData(old => old ? {...old, items: [], has_more: false} : old);
  }

  const issue = failed && <div role="status" className="work-inbox-problem">
    {data?.items.length ? (zh ? '更新失败，显示上次的进度。' : 'Update failed. Showing earlier progress.') :
      (zh ? '暂时无法读取各项工作进度。' : 'Work progress unavailable.')}
    <button type="button" onClick={() => setRefresh(value => value+1)}>{zh ? '重新读取' : 'Retry progress'}</button>
  </div>;
  if (!data || !inboxCategories.some(k => data.counts[k])) return issue || null;
  const shown = unfold ? data.items : data.items.slice(0,6);

  return <section className="work-inbox" aria-label={zh ? '全部工作进度' : 'Work activity'}>
    <div className="work-inbox-filter" role="group" aria-label={zh ? '按进度筛选' : 'Filter by status'}>
      {inboxCategories.map(kind => <button key={kind} type="button" data-kind={kind} aria-pressed={category===kind}
        onClick={() => select(category===kind ? undefined : kind)}>
        <Marker kind={kind}/><span>{groupNames[kind][zh?0:1]}</span><strong>{data.counts[kind]}</strong>
      </button>)}
    </div>
    {issue}
    <ul className="work-inbox-list">
      {shown.map(row => {
        const {state,action} = describe(row,zh);
        const owner = row.agent === 'DEEPSEEK_HARNESS' ? 'DSH' : row.agent === 'CODEX' ? 'Codex' : row.agent;
        const key = [action,row.work_title,row.title,owner,state].filter(Boolean).join(' · ');
        return <li key={row.id} data-kind={row.category}>
          <button type="button" aria-label={key} onClick={() => onSelect(row)}>
            <span className="work-inbox-marker"><Marker kind={row.category}/></span>
            <span className="work-inbox-task">
              <strong>{row.title || row.work_title}{row.version && row.target==='ARTIFACT' ? ' · v'+row.version : ''}</strong>
              <span>{row.title && row.work_title!==row.title && <span>{row.work_title}</span>}
                {owner && <bdi>{owner}</bdi>}</span>
            </span>
            <span className="work-inbox-reason">{state}</span>
            {row.updated_at && Number.isFinite(Date.parse(row.updated_at)) &&
              <time dateTime={row.updated_at}>{formatDateTime(row.updated_at,locale)}</time>}
            <span className="work-inbox-go">{action}<span aria-hidden="true">›</span></span>
          </button>
        </li>;
      })}
    </ul>
    {!failed && !shown.length && category && data.counts[category]===0 &&
      <p>{zh ? '该分类下没有工作。' : 'No work in this category.'}</p>}
    {(category || data.items.length>6 || offset || data.has_more) ?
      <div className="work-inbox-options">
        {category && <button type="button" onClick={() => select()}>{zh ? '清除筛选' : 'Clear filter'}</button>}
        {data.items.length>6 && <button type="button" onClick={() => setUnfold(v => !v)}>
          {unfold ? (zh ? '收起进度' : 'Show fewer') : (zh ? '展开其余 '+(data.items.length-6)+' 项' : 'Show '+(data.items.length-6)+' more')}
        </button>}
        {offset>0 && <button type="button" onClick={() => select(category,offset-pageSize)}>{zh?'上一页':'Previous page'}</button>}
        {data.has_more && (unfold || data.items.length<=6) &&
          <button type="button" onClick={() => select(category,offset+pageSize)}>{zh?'下一页':'Next page'}</button>}
      </div> : null}
  </section>;
}
