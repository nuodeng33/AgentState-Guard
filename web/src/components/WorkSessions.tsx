import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { ApiActionError, ApiRequestError, SessionUnavailableError, type ApiClient } from '../api/client';
import {
  canDispatch, dispatchEndpoint, executionBase, KIMI_TEXT_STORE, normalizeRun, normalizeSession, readRunEvents, runIsActive,
  type ChangeReference, type ExecutionPage, type ExecutionRun, type ProtectionScope,
  type RunEvent, type WorkSession,
} from '../api/execution';
import type { DiscoveryApplication, DiscoveryPage, DiscoverySession, DiscoverySessionStore, DiscoverySessionsPage } from '../api/types';
import { useI18n } from '../i18n/I18nProvider';
import { formatDateTime } from '../i18n/format';
import './WorkSessions.css';
import ProtectionScopeManager from './ProtectionScopeManager';
import ProjectConnectionCatalog from './ProjectConnectionCatalog';
import type { ProtectionScopeCommand } from '../api/protection';
import WorkPendingInstructionPanel, { pendingContextKey, type PendingInstructionMemory, type PendingInstructionBlock } from './WorkPendingInstructionPanel';
import SessionNicknameEditor from './SessionNicknameEditor';
import WorkSharedContext from './WorkSharedContext';
import DispatchWakeStatus, { dispatchFailure, wakeLabel, type WakeKind } from './DispatchWakeStatus';
import WorkJoinCatalog, {applicationName, canRequestManagedSession, DSH_TEXT_STORE, hasKimiProfile, KimiReviewInfo} from './WorkJoinCatalog';
import type {ConnectionSource} from '../pages/EnvironmentSourceControls';
import WorkRunContext, { type RunContextChoice } from './WorkRunContext';
import type { ExecutionTarget } from './WorkExecutionStatus';
import { teamInProgress, type WorkTeam } from '../api/team';
import WorkRunRecovery from './WorkRunRecovery';
import AgentDesktopSetup from './AgentDesktopSetup';
import AgentDesktopView from './AgentDesktopView';
import RunJournal from './RunJournal';
import { readRunFiles, type RunFileTarget, type RunFiles } from '../api/recovery';
import WorkRunSteer, { type SteerDraft } from './WorkRunSteer';
import { appendRunEvent, historyLimit, publicText, readRunWindow, runSummary, type RunHistory } from './runJournalRows';
import CodexThreadActions from './CodexThreadActions';
import { desktopAccess, desktopFailure, desktopIssue, desktopLabel, type AgentDesktop } from '../api/agentDesktop';

type PendingCommand = { signature: string; payload: Record<string, unknown>; path?: string };
export type WorkSessionMemory = {
  drafts: Map<string, string>;
  commands: Map<string, PendingCommand>;
  contexts: Map<string, RunContextChoice[]>;
  requirements: Map<string, number>;
  pendingInstructions: PendingInstructionMemory;
  steering: Map<string,SteerDraft>;
};
export const createWorkSessionMemory = (): WorkSessionMemory => ({ drafts: new Map(), commands: new Map(), contexts: new Map(), requirements: new Map(), pendingInstructions: new Map(), steering:new Map() });

export type SessionSetup = { taskId?: string; applicationId?: string; scopeId?: string; storeId?: string; forTeam?: boolean; forPlan?: boolean };

type Props = {
  client: ApiClient; workId: string; revision: number; requirementVersion: number;
  tasks: { id: string; title: string; stage?:{team_id?:string} }[]; visible?: boolean; memory: WorkSessionMemory;
  onClose: () => void; onRevision: (revision: number) => void;
  onOpenRequirement: (version: number) => void;
  onDelivery?: (output: WorkRunOutput) => void;
  onRecoverFiles?: (target:RunFileTarget) => void;
  target?: ExecutionTarget | null;
  team?: WorkTeam | null;
  onObserved?: (agentId?:string)=>void;
  setup?: SessionSetup | null;
  artifacts?: { id: string; title: string; version: number }[];
  protectionCommand?: ProtectionScopeCommand | null;
  onProtectionCommandChange?: (command: ProtectionScopeCommand | null) => void;
};

export type WorkRunOutput = { sessionId: string; run: ExecutionRun; events: RunEvent[]; omitted: number };
type CreateDraft = { application_id: string; store_id: string; scope_id: string; task_id: string; nickname: string; defer_start: boolean;
  desktop?: AgentDesktop;
  mode: 'NEW' | 'CONTINUE'; binding_id: string; read_only: boolean; control_consent: boolean };
const emptyCreate: CreateDraft = { application_id: '', store_id: '', scope_id: '', task_id: '',
  mode: 'NEW', binding_id: '', read_only: true, control_consent: false, nickname:'', defer_start:false };
type Question = { id: string; header: string; question: string; secret: boolean;
  options: { label: string; description: string }[] };
const displayCode = (value: unknown) => typeof value === 'string' && /^[A-Z0-9_]{1,64}$/.test(value) ? value : '';
const sessionReason = (code:string,zh:boolean) => code.startsWith('KIMI_') ? dispatchFailure(displayCode(code),zh) :
  desktopFailure(code,zh) || displayCode(code);
const eventText = (event: { payload: Record<string, unknown> }) =>
  typeof event.payload.text === 'string' ? event.payload.text :
    typeof event.payload.question === 'string' ? event.payload.question :
      typeof event.payload.summary === 'string' ? event.payload.summary :
        typeof event.payload.title === 'string' ? event.payload.title : '';
function questionsFor(payload: Record<string, unknown>): Question[] {
  if (!Array.isArray(payload.questions)) return [];
  return payload.questions.filter((item): item is Question => Boolean(item && typeof item === 'object' &&
    typeof item.id === 'string' && typeof item.question === 'string')).map(item => ({ ...item,
    secret: item.secret === true, options: Array.isArray(item.options) ? item.options.filter(option => typeof option?.label === 'string') : [] }));
}

export default function WorkSessions({ client, workId, revision, requirementVersion, tasks, visible = true,
  memory, onClose, onRevision, onOpenRequirement, onDelivery, onRecoverFiles, target, setup, team, onObserved, artifacts = [], protectionCommand, onProtectionCommandChange }: Props) {
  const { locale } = useI18n(); const zh = locale === 'zh-CN';
  const label = (en: string, cn: string) => zh ? cn : en;
  const [items, setItems] = useState<WorkSession[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [session, setSession] = useState<WorkSession | null>(null);
  const teamReserved = !!session && teamInProgress(team) && team.session_ids.includes(session.id);
  const [runs, setRuns] = useState<ExecutionRun[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [journalTarget,setJournalTarget]=useState<ExecutionTarget|null>(null);
  const [run, setRun] = useState<ExecutionRun | null>(null);
  const [fileFacts,setFileFacts]=useState<RunFiles|null>(null);
  const detailRefresh=useRef<(()=>Promise<void>)|null>(null);
  const outcome=run?.file_result;
  const runFiles:RunFileTarget|null = session && run && run.id===runId && session.id===selected &&
    run.session_id===session.id && run.history_status!=='SUMMARY_ONLY' &&
    outcome?.status==='AVAILABLE' && outcome.scope_id===session.scope_id &&
    outcome.baseline_id && outcome.version_id && !runIsActive(run.status) ? {
      work_id:workId,session_id:session.id,run_id:run.id,scope_id:outcome.scope_id,
      baseline_id:outcome.baseline_id,version_id:outcome.version_id
    } : null;
  const [history, setHistory] = useState<RunHistory>({ after: 0, events: [], omitted: 0 });
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false); const busyRef = useRef(false);
  const [waking, setWaking] = useState<{sessionId: string; kind: WakeKind} | null>(null);
  const [error, setError] = useState(''); const [streamState, setStreamState] = useState('');
  const [refresh, setRefresh] = useState(0); const [hasMore, setHasMore] = useState(false);
  const [runsMore, setRunsMore] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [creation, setCreation] = useState<CreateDraft>(emptyCreate);
  const [desktopReady,setDesktopReady]=useState(false);
  const lastSetup = useRef<typeof setup>(null);
  useEffect(() => {
    if (!visible || !setup || setup===lastSetup.current) return;
    lastSetup.current=setup;
    setSelected(null); setSession(null); setRunId(null); setRun(null); setCreateOpen(true);
    setCreation({...emptyCreate, task_id:setup.taskId || '', application_id:setup.applicationId || '',
      scope_id:setup.scopeId || '', store_id:setup.storeId || '', defer_start:Boolean(setup.forTeam)});
  }, [visible, setup]);
  const [applications, setApplications] = useState<DiscoveryApplication[]>([]);
  const [sources,setSources] = useState<ConnectionSource[]>([]);
  const [sourceReadFailed,setSourceReadFailed] = useState(false);
  const [stores, setStores] = useState<DiscoverySessionStore[]>([]);
  const [scopes, setScopes] = useState<ProtectionScope[]>([]);
  const [localProtectionCommand, setLocalProtectionCommand] = useState<ProtectionScopeCommand | null>(null);
  const scopeCommand = protectionCommand === undefined ? localProtectionCommand : protectionCommand;
  const changeScopeCommand = onProtectionCommandChange ?? setLocalProtectionCommand;
  const [bindings, setBindings] = useState<DiscoverySession[]>([]);
  const [catalogBusy, setCatalogBusy] = useState(false);
  const [catalogError, setCatalogError] = useState('');
  const [appMore, setAppMore] = useState(false);
  const [storeMore, setStoreMore] = useState(false);
  const [bindingMore, setBindingMore] = useState(false);
  const [queueBlock, setQueueBlock] = useState<PendingInstructionBlock>({ occupied: false, uncertain: false, unavailable: true });
  const [input, setInput] = useState(''); const [answers, setAnswers] = useState<Record<string, string>>({});
  const [contexts, setContexts] = useState<RunContextChoice[]>([]);
  const [inputRequirement, setInputRequirement] = useState(requirementVersion);
  const [diff, setDiff] = useState<{ title: string; body: string; error: string; loading: boolean; truncated?: boolean } | null>(null);
  const [observedChanges, setObservedChanges] = useState<ChangeReference[]>([]);
  const [changesBusy, setChangesBusy] = useState(false); const [changesError, setChangesError] = useState('');
  const [changesLoaded, setChangesLoaded] = useState(false);
  const root = useRef<HTMLElement>(null); const live = useRef(true);
  const loadSequence = useRef(0); const diffSequence = useRef(0);
  const changesSequence = useRef(0);
  const histories = useRef(new Map<string, RunHistory>());
  const revealedRun = useRef<string | null>(null);
  const revealedAction = useRef<string | null>(null);
  const openedTarget = useRef<ExecutionTarget | null>(null);
  const rememberedRuns = useRef(new Map<string, string>());
  const handledPromotions = useRef(new Set<string>());
  const selection = useRef({ selected, runId }); selection.current = { selected, runId };
  const currentRevision = useRef(revision); currentRevision.current = revision;
  const creationRef = useRef(creation); creationRef.current = creation;
  const catalogOffsets = useRef({ applications: 0, stores: 0, bindings: 0 });
  const callbacks = useRef({ onClose, onRevision, onOpenRequirement });
  callbacks.current = { onClose, onRevision, onOpenRequirement };
  const draftKey = `${workId}:${selected ?? ''}`;
  const safeError = (err: unknown) => {
    const reason = err instanceof ApiActionError || err instanceof ApiRequestError ? displayCode(err.reasonCode) : '';
    if (reason === 'TEAM_MEMBER_RESERVED') return dispatchFailure(reason,zh);
    if (reason === 'SESSION_REVISION_CONFLICT')
      return label('The session changed. Reload it and check the member before trying again.', '会话状态已变化。请用右上角的刷新按钮更新记录，核对成员后再操作。');
    const desktopMessage=desktopFailure(reason,zh);
    if (desktopMessage) return desktopMessage;
    return `${label('The action was not confirmed. Retry the same action.', '操作尚未确认，可重试同一操作。')}${reason ? ` ${reason}` : ''}`;
  };
  const statusLabel = (status: string) => ({
    CREATING: label('Preparing session', '正在准备会话'), READY: label('Ready', '可用'),
    CONNECTING: label('Connecting', '正在连接'), DISCONNECTED: label('Disconnected', '已断开'),
    UNAVAILABLE: label('Unavailable', '不可用'), ARCHIVED: label('Archived', '已归档'),
    PREPARING: label('Preparing', '正在准备'), RUNNING: label('Running', '执行中'),
    QUEUED: label('Queued', '排队中'), DISPATCHING: label('Dispatching', '正在发送'),
    FINALIZING: label('Collecting file results', '正在收集文件结果'), INTERRUPTED: label('Interrupted', '已中断'),
    WAITING_APPROVAL: label('Needs approval', '等待审批'), WAITING_INPUT: label('Needs input', '等待输入'),
    CANCELLING: label('Stopping', '正在停止'), COMPLETED: label('Execution ended', '执行已结束'),
    FAILED: label('Failed', '执行失败'), CANCELLED: label('Stopped', '已停止'), UNCERTAIN: label('State unknown', '状态待确认'),
  }[status] ?? label('State unknown', '状态待确认'));

  const pending = run && ['WAITING_APPROVAL','WAITING_INPUT'].includes(run.status) ? run.pending_responses : [];
  useEffect(() => {
    if (!visible) { revealedAction.current = null; return; }
    const action = pending.find(item=>journalTarget?.runId===run?.id && item.event_seq===journalTarget?.eventSeq) || pending[0];
    const id = action && `${run!.id}:${action.action_ref}`;
    if (!id) { revealedAction.current = null; return; }
    if (id === revealedAction.current) return;
    const editing = root.current?.contains(document.activeElement) && document.activeElement?.matches('input,textarea,select');
    if (!editing) {
      root.current?.querySelector('.work-run-response[data-seq="'+action.event_seq+'"]')?.scrollIntoView?.({ block: 'center' });
      revealedAction.current = id;
    }
  }, [visible,run?.id,run?.status,run?.pending_responses,journalTarget]);

  useEffect(() => {
    if (!visible) { revealedRun.current = null; return; }
    if (pending.length || run?.status === 'UNCERTAIN' || journalTarget?.eventSeq && journalTarget.runId===run?.id) return;
    if (run && revealedRun.current !== run.id && (journalTarget?.runId===run.id ||
        history.events.some(event=>['TEXT','TOOL','DESKTOP','MESSAGE'].includes(event.kind)))) {
      if (root.current?.contains(document.activeElement) && document.activeElement?.matches('input,textarea,select')) return;
      root.current?.querySelector('.work-run-detail')?.scrollIntoView?.({ block: 'start' });
      revealedRun.current = run.id;
    }
  }, [visible,run?.id,history.events,journalTarget]);

  useEffect(() => { live.current = true; return () => { live.current = false; loadSequence.current++; diffSequence.current++; changesSequence.current++; }; }, []);
  useEffect(() => {
    if (!visible) return;
    const keyboard = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); callbacks.current.onClose(); }
    };
    document.addEventListener('keydown', keyboard);
    return () => document.removeEventListener('keydown', keyboard);
  }, [visible]);

  const loadSessions = useCallback(async (append = false) => {
    const sequence = ++loadSequence.current;
    setLoading(true); setError('');
    try {
      const read = () => client.get<ExecutionPage<unknown>>(`${executionBase(workId)}/sessions?limit=50&offset=${append ? items.length : 0}`);
      // Retry a timed-out list read once, never a command or a superseded request.
      const page = await read().catch(err => {
        if (live.current && sequence === loadSequence.current &&
          err instanceof ApiRequestError && err.reasonCode==='API_REQUEST_TIMEOUT') return read();
        throw err;
      });
      const next = page.items.map(normalizeSession);
      if (next.some(item => item.work_id && item.work_id !== workId)) throw new ApiRequestError('Invalid session record');
      if (!live.current || sequence !== loadSequence.current) return;
      setItems(old => append ? [...old, ...next.filter(item => !old.some(previous => previous.id === item.id))] : next);
      setHasMore(page.has_more); setLoading(false);
    } catch (err) {
      if (live.current && sequence === loadSequence.current) {
        setError(err instanceof ApiRequestError && err.reasonCode==='API_REQUEST_TIMEOUT'
          ? label('Loading sessions timed out. Reload the list to try again.', '读取会话超时，请点击右上角刷新会话。') : safeError(err));
        setLoading(false);
      }
    }
  }, [client, workId, items.length, zh]);
  useEffect(() => {
    if (visible) void loadSessions();
    return () => { loadSequence.current++; };
  }, [client, workId, visible, refresh]);

  useEffect(() => {
    setInput(memory.drafts.get(draftKey) ?? ''); setAnswers({}); setDiff(null); diffSequence.current++;
    setContexts(memory.contexts.get(draftKey) ?? []);
    const version = memory.requirements.get(draftKey) ?? requirementVersion;
    memory.requirements.set(draftKey, version); setInputRequirement(version);
  }, [draftKey, memory]);
  useEffect(() => {
    if (visible && target && target !== openedTarget.current) {
      openedTarget.current=target;
      rememberedRuns.current.set(target.sessionId,target.runId);
      setJournalTarget(target);setSelected(target.sessionId);setRunId(target.runId);
      if (target.sessionId!==selected || target.runId!==runId) setRun(null);
    }
  }, [target, visible]);
  useEffect(() => {
    if (!visible || !selected) return;
    let active = true; setLoading(true); setError(''); setSession(null); setRuns([]); setRun(null);
    const load = async () => {
      try {
        const [detail, page] = await Promise.all([
          client.get<unknown>(`${executionBase(workId)}/sessions/${encodeURIComponent(selected)}`),
          client.get<ExecutionPage<unknown>>(`${executionBase(workId)}/sessions/${encodeURIComponent(selected)}/runs?limit=50&offset=0`),
        ]);
        const next = normalizeSession(detail), executions = page.items.map(value=>normalizeRun(value,next.provider));
        if (next.id !== selected || (next.work_id && next.work_id !== workId) || executions.some(item => item.session_id !== selected)) {
          throw new ApiRequestError('Invalid execution record');
        }
        if (!active || !live.current) return;
        setSession(next); setRuns(executions); setRunsMore(page.has_more);
        const remembered = rememberedRuns.current.get(selected);
        setRunId(remembered ?? executions[0]?.id ?? null);
      } catch (err) { if (active && live.current) setError(safeError(err)); }
      finally { if (active && live.current) setLoading(false); }
    };
    void load(); return () => { active = false; };
  }, [client, workId, selected, visible, refresh]);

  useEffect(() => {
    if (!visible || !selected || !session || !['CREATING', 'CONNECTING'].includes(session.status)) return;
    let active = true;
    const timer = setTimeout(() => {
      void client.get<unknown>(`${executionBase(workId)}/sessions/${encodeURIComponent(selected)}`).then(value => {
        const next = normalizeSession(value);
        if (next.id !== selected || next.work_id && next.work_id !== workId) throw new ApiRequestError('Invalid session record');
        if (active && live.current) { setSession(next); setItems(old => old.map(item => item.id === next.id ? next : item)); }
      }).catch(err => { if (active && live.current) setError(safeError(err)); });
    }, 2000);
    return () => { active = false; clearTimeout(timer); };
  }, [client, workId, selected, session, visible]);

  useEffect(() => {
    if (!visible || !selected || !runId || !session || session.id!==selected) return;
    const controller = new AbortController(); let timer: ReturnType<typeof setTimeout> | undefined;
    const cacheKey = `${workId}:${runId}`;
    setStreamState('');
    const current:RunHistory=histories.current.get(cacheKey) ?? { after: 0, events: [], omitted: 0 };
    histories.current.set(cacheKey, current); setHistory({ ...current }); setRun(null); setDiff(null); diffSequence.current++;
    let stalled = false, failures = 0, detailInFlight = false, detailQueued = false;
    const timedOut = (err: unknown) => err instanceof ApiRequestError && err.status===null && err.reasonCode==='API_REQUEST_TIMEOUT';
    const readError = (err: unknown) => timedOut(err)
      ? label('Loading execution details timed out. Reload the sessions to try again.', '读取执行详情超时，请点击右上角刷新会话。')
      : safeError(err);
    const readDetail = async () => {
      const read = () => client.get<unknown>(`${executionBase(workId)}/runs/${encodeURIComponent(runId)}`);
      try { return await read(); }
      catch (err) {
        const { signal } = controller;
        if (!timedOut(err) || signal.aborted || !live.current) throw err;
        // One delayed read of the same run, including after a live receipt.
        await new Promise<void>(resolve => {
          const retry = setTimeout(done, 600);
          function done() { clearTimeout(retry); signal.removeEventListener('abort', done); resolve(); }
          signal.addEventListener('abort', done);
        });
        if (signal.aborted || !live.current) throw err;
        return read();
      }
    };
    const refreshDetail = async () => {
      if (detailInFlight) { detailQueued = true; return; }
      detailInFlight = true;
      try {
        do {
          detailQueued = false;
          const detail = normalizeRun(await readDetail(),session.provider);
          if (controller.signal.aborted || !live.current) return;
          if (detail.id !== runId || detail.session_id !== selected) throw new ApiRequestError('Invalid execution record');
          setRun(detail); setRuns(old => old.map(item => item.id === detail.id ? detail : item));
        } while (detailQueued && !controller.signal.aborted);
      } catch (err) {
        if (!controller.signal.aborted && live.current) setError(readError(err));
      } finally { detailInFlight = false; }
    };
    const monitor = async () => {
      try {
        const detail = normalizeRun(await readDetail(),session.provider);
        if (controller.signal.aborted || !live.current) return;
        if (detail.id !== runId || detail.session_id !== selected) throw new ApiRequestError('Invalid execution record');
        setRun(detail); setRuns(old => old.map(item => item.id === detail.id ? detail : item));
        if (detail.history_status==='SUMMARY_ONLY') {
          current.events=[];current.after=detail.last_seq;current.omitted=0;current.plan=undefined;
          setHistory({...current});setStreamState('CURRENT');return;
        }
        // Earlier records are paged on demand. Start at the recent tail on long runs.
        if (detail.last_seq-current.after>historyLimit) {
          current.after=detail.last_seq-historyLimit;
          current.omitted=current.after;current.events=[];
          setHistory({...current});
        }
        const before=current.after;
        function receive(event:RunEvent){
          if (controller.signal.aborted || !live.current || event.seq<=current.after)return;
          appendRunEvent(current,event);
          setHistory({...current,events:[...current.events]});
          if (['APPROVAL','QUESTION','FILE_CHANGE','RESPONSE_SENT','PROVIDER_RESULT','DISPATCH_ACCEPTED',
              'STEER_ACCEPTED','STEER_REJECTED','STEER_UNCERTAIN',
              'RUN_COMPLETED','RUN_FAILED','RUN_CANCELLED','RUN_UNCERTAIN'].includes(event.kind) ||
             event.kind==='STATUS' && !['plan.updated','message.phase'].includes(String(event.payload.kind)))
            void refreshDetail();
        }
        if (session.capabilities.stream && client.stream) {
          setStreamState(stalled ? 'RECONNECTING' : 'CONNECTED');
          await readRunEvents(client,workId,runId,current.after,receive,controller.signal);
        } else if(current.after<detail.last_seq) {
          const page=await readRunWindow(client,workId,runId,current.after);
          if(controller.signal.aborted)return;
          for(const event of page.events)appendRunEvent(current,event);
          setHistory({...current,events:[...current.events]});
        }
        if(controller.signal.aborted)return;
        stalled=false;failures=0;
        const catchingUp=current.after<detail.last_seq && current.after>before;
        if(runIsActive(detail.status)||catchingUp) {
          if(!session.capabilities.stream || !client.stream)setStreamState('UNAVAILABLE');
          timer=setTimeout(()=>void monitor(),catchingUp ? 0 : 2000);
        } else setStreamState('CURRENT');
      } catch (err) {
        if (controller.signal.aborted || !live.current) return;
        stalled = true; setStreamState('DISCONNECTED');
        if (timedOut(err) || err instanceof SessionUnavailableError || err instanceof ApiRequestError &&
          (err.status !== null && err.status < 500 || err.status === null && err.message !== 'API unreachable')) setError(readError(err));
        else { failures++; timer = setTimeout(() => void monitor(), Math.min(30000, 2000 * 2 ** Math.min(failures, 4))); }
      }
    };
    detailRefresh.current=refreshDetail;
    void monitor();
    return () => { detailRefresh.current=null; controller.abort(); if (timer) clearTimeout(timer); };
  }, [client, workId, selected, runId, session?.id, session?.provider, session?.capabilities.stream, visible, refresh]);
  useEffect(() => {
    changesSequence.current++; setObservedChanges([]); setChangesBusy(false); setChangesError(''); setChangesLoaded(false);setFileFacts(null);
  }, [runId, run?.file_result?.baseline_id, run?.file_result?.version_id]);

  const automatic=Boolean(setup?.forTeam || setup?.forPlan);
  const candidates=applications.filter(item=>canRequestManagedSession(item,sources,automatic));
  const application = candidates.find(item => item.id === creation.application_id);
  const kimi = application?.provider === 'KIMI_CODE';
  const textReview = kimi || application?.provider === 'DEEPSEEK_HARNESS';
  useEffect(()=>{
    if(kimi)setCreation(old=>old.control_consent ? {...old,control_consent:false}:old);
  },[kimi,application?.managed_execution?.model,application?.managed_execution?.base_url,application?.managed_execution?.profile_id]);
  const desktopAllowed=application?.provider==='CODEX' && application.source_id==='local' && creation.mode==='NEW';
  const validDesktop=!creation.desktop || (desktopAllowed && desktopReady && !desktopIssue(creation.desktop,creation.read_only,zh));
  const store = stores.find(item => item.id === creation.store_id);
  const selectedStoreId = kimi ? KIMI_TEXT_STORE : textReview ? DSH_TEXT_STORE : store?.id;
  const validStore = kimi ? hasKimiProfile(application) : textReview ||
    Boolean(store && store.source_id === application?.source_id && ['AVAILABLE','EMPTY','DEGRADED'].includes(store.status));
  const scope = scopes.find(item => item.id === creation.scope_id);
  useEffect(() => {
    if (!visible || !createOpen) return;
    let active = true; setCatalogBusy(true); setCatalogError('');
    void client.get<{items:ConnectionSource[]}>('/api/v1/discovery/sources').then(value=>{
      if (!Array.isArray(value.items)) throw new Error('Invalid sources');
      if (active) { setSources(value.items); setSourceReadFailed(false); }
    }).catch(()=>{if(active){setSources([]);setSourceReadFailed(true);}});
    void Promise.all([
      client.get<DiscoveryPage<DiscoveryApplication>>('/api/v1/discovery/applications?limit=50&offset=0'),
      client.get<{ items: ProtectionScope[] }>('/api/v1/protection/scopes'),
    ]).then(([apps, protection]) => {
      if (!active || !live.current) return;
      setApplications(apps.items); setScopes(protection.items); setAppMore(apps.has_more);
      catalogOffsets.current.applications = apps.next_offset ?? apps.items.length;
    }).catch(err => { if (active && live.current) setCatalogError(safeError(err)); })
      .finally(() => { if (active && live.current) setCatalogBusy(false); });
    return () => { active = false; };
  }, [client, visible, createOpen, refresh]);
  useEffect(() => {
    setStores([]); setBindings([]); setStoreMore(false); setBindingMore(false);
    catalogOffsets.current.stores = 0; catalogOffsets.current.bindings = 0;
    if (!visible || !createOpen || !application || textReview) return;
    let active = true; setCatalogBusy(true);
    void client.get<DiscoveryPage<DiscoverySessionStore>>(`/api/v1/discovery/sources/${encodeURIComponent(application.source_id)}/session-stores?limit=50&offset=0`)
      .then(page => { if (active && live.current) { setStores(page.items.filter(item => item.provider === application.provider && item.source_id === application.source_id)); setStoreMore(page.has_more); catalogOffsets.current.stores = page.next_offset ?? page.items.length; } })
      .catch(err => { if (active && live.current) setCatalogError(safeError(err)); })
      .finally(() => { if (active && live.current) setCatalogBusy(false); });
    return () => { active = false; };
  }, [client, visible, createOpen, application?.id, application?.source_id, application?.provider, refresh]);
  useEffect(() => {
    setBindings([]); setBindingMore(false);
    catalogOffsets.current.bindings = 0;
    if (!visible || !createOpen || creation.mode !== 'CONTINUE' || !application || textReview || !store) return;
    let active = true; setCatalogBusy(true);
    void client.get<DiscoverySessionsPage>(`/api/v1/discovery/sources/${encodeURIComponent(application.source_id)}/sessions?store_id=${encodeURIComponent(store.id)}&limit=50&offset=0`)
      .then(page => { if (active && live.current) { setBindings(page.sessions.filter(item => item.binding_id && (!item.store_id || item.store_id === store.id))); setBindingMore(page.has_more); catalogOffsets.current.bindings = page.next_offset ?? page.sessions.length; } })
      .catch(err => { if (active && live.current) setCatalogError(safeError(err)); })
      .finally(() => { if (active && live.current) setCatalogBusy(false); });
    return () => { active = false; };
  }, [client, visible, createOpen, application?.source_id, store?.id, creation.mode, refresh]);

  async function loadMoreCatalog(kind: 'applications' | 'stores' | 'bindings') {
    if (catalogBusy || kind !== 'applications' && !application || kind === 'bindings' && !store) return;
    const selectedApp = application?.id, selectedStore = store?.id;
    const offset = catalogOffsets.current[kind];
    setCatalogBusy(true); setCatalogError('');
    try {
      if (kind === 'applications') {
        const page = await client.get<DiscoveryPage<DiscoveryApplication>>(`/api/v1/discovery/applications?limit=50&offset=${offset}`);
        if (live.current) { setApplications(old => [...old, ...page.items.filter(item => !old.some(previous => previous.id === item.id))]); setAppMore(page.has_more); catalogOffsets.current.applications = page.next_offset ?? offset + page.items.length; }
      } else if (kind === 'stores') {
        const page = await client.get<DiscoveryPage<DiscoverySessionStore>>(`/api/v1/discovery/sources/${encodeURIComponent(application!.source_id)}/session-stores?limit=50&offset=${offset}`);
        if (live.current && creationRef.current.application_id === selectedApp) {
          setStores(old => [...old, ...page.items.filter(item => item.provider === application!.provider && !old.some(previous => previous.id === item.id))]); setStoreMore(page.has_more);
          catalogOffsets.current.stores = page.next_offset ?? offset + page.items.length;
        }
      } else {
        const page = await client.get<DiscoverySessionsPage>(`/api/v1/discovery/sources/${encodeURIComponent(application!.source_id)}/sessions?store_id=${encodeURIComponent(store!.id)}&limit=50&offset=${offset}`);
        if (live.current && creationRef.current.application_id === selectedApp && creationRef.current.store_id === selectedStore) {
          setBindings(old => [...old, ...page.sessions.filter(item => item.binding_id && (!item.store_id || item.store_id === selectedStore) && !old.some(previous => previous.binding_id === item.binding_id))]); setBindingMore(page.has_more);
          catalogOffsets.current.bindings = page.next_offset ?? offset + page.sessions.length;
        }
      }
    } catch (err) { if (live.current) setCatalogError(safeError(err)); }
    finally { if (live.current) setCatalogBusy(false); }
  }

  async function perform(key: string, fields: Record<string, unknown>, path: string,
    completed: (result: Record<string, unknown>) => Promise<void> | void) {
    if (busyRef.current) return;
    busyRef.current = true; setBusy(true); setError('');
    const signature = JSON.stringify(Object.fromEntries(Object.entries(fields).filter(([name]) => name !== 'expected_revision')));
    let command = memory.commands.get(key);
    if (!command || command.signature !== signature) {
      command = { signature, path, payload: { ...fields, request_id: crypto.randomUUID() } };
      memory.commands.set(key, command);
    }
    try {
      const result = await client.post<Record<string, unknown>>(command.path ?? path, command.payload);
      memory.commands.delete(key);
      if (live.current) await completed(result);
    } catch (err) {
      if (err instanceof ApiActionError && err.reasonCode?.endsWith('REVISION_CONFLICT')) memory.commands.delete(key);
      if (live.current) setError(err instanceof ApiActionError && err.reasonCode && (path.endsWith('/dispatch') || /^(DSH|KIMI)_/.test(err.reasonCode) ||
        ['DISCOVERY_SOURCE_NOT_CURRENT','EXECUTION_RUNTIME_UNAVAILABLE'].includes(err.reasonCode))
        ? dispatchFailure(err.reasonCode, zh) : safeError(err));
    } finally { busyRef.current = false; if (live.current) setBusy(false); }
  }
  async function createSession(event: FormEvent) {
    event.preventDefault();
    if (scopeCommand || !application || textReview && creation.mode!=='NEW' ||
      !validStore || !selectedStoreId || !validDesktop ||
      !scope || scope.source_id !== application.source_id || !scope.enabled || scope.status === 'RETIRED' || !creation.control_consent ||
      (creation.mode === 'CONTINUE' && !bindings.some(item => item.binding_id === creation.binding_id))) return;
    const fields = { expected_revision: currentRevision.current, application_id: application.id, store_id: selectedStoreId,
      scope_id: scope.id, task_id: creation.task_id || null, mode: creation.mode,
      binding_id: creation.mode === 'CONTINUE' ? creation.binding_id : null,
      ...(creation.nickname.trim() ? {nickname:creation.nickname.trim()} : {}),
      ...(creation.desktop ? {desktop:creation.desktop} : {}),
      ...(kimi ? {kimi_profile_id:application.managed_execution?.profile_id} : {}),
      ...(!kimi && creation.mode === 'NEW' && !creation.task_id && creation.defer_start ? {defer_start:true} : {}),
      read_only: textReview || creation.read_only, control_consent: true };
    await perform(`${workId}:create`, fields, `${executionBase(workId)}/sessions`, result => {
      if (typeof result.revision === 'number') callbacks.current.onRevision(result.revision);
      setCreateOpen(false); setCreation(emptyCreate);
      if (setup?.forTeam) { onClose(); return; }
      if (typeof result.session_id === 'string') setSelected(result.session_id);
      setRefresh(value => value + 1);
    });
  }
  async function startRun(event: FormEvent) {
    event.preventDefault();
    if (!session || teamReserved || !canDispatch(session) || !input.trim() ||
      inputRequirement !== requirementVersion || queueBlock.occupied || queueBlock.uncertain || queueBlock.unavailable || runs.some(item => runIsActive(item.status)) || run && runIsActive(run.status)) return;
    const target = session.id;
    const wake = session.dispatch_readiness?.state === 'CAN_START' && session.dispatch_readiness.source_kind;
    if (wake) setWaking({sessionId:target,kind:wake});
    await perform(`${workId}:${target}:run`, { expected_revision: session.revision,
      requirement_version: inputRequirement, input, context_refs: contexts.map(choice => choice.ref) },
    dispatchEndpoint(workId, session), result => {
      memory.drafts.delete(`${workId}:${target}`);
      if (selection.current.selected === target) {
        setInput('');
        if (typeof result.run_id === 'string') rememberedRuns.current.set(target, result.run_id);
        setRefresh(value => value + 1);
      }
    });
    if (live.current) setWaking(null);
  }
  async function cancelRun() {
    if (!run || !session?.capabilities.cancel || !runIsActive(run.status) || run.status === 'UNCERTAIN') return;
    const target = run.id;
    await perform(`${workId}:${target}:cancel`, {}, `${executionBase(workId)}/runs/${encodeURIComponent(target)}/cancel`, () => {
      if (selection.current.runId === target) setRefresh(value => value + 1);
    });
  }
  async function respond(eventSeq: number, actionRef: string, response: Record<string, unknown>) {
    if (!run || session?.capabilities.responses === false) return;
    const target = run.id;
    await perform(`${workId}:${target}:response:${eventSeq}`, { event_seq: eventSeq, action_ref: actionRef, response },
      `${executionBase(workId)}/runs/${encodeURIComponent(target)}/responses`, () => {
        for (const key of memory.drafts.keys()) if (key.startsWith(`${workId}:${target}:${eventSeq}:`)) memory.drafts.delete(key);
        if (selection.current.runId === target) { setAnswers(old => Object.fromEntries(Object.entries(old).filter(([key]) => !key.startsWith(`${workId}:${target}:${eventSeq}:`)))); setRefresh(value => value + 1); }
    });
  }
  async function loadObservedChanges() {
    if (!runFiles || changesBusy) return;
    const seq = ++changesSequence.current;
    setChangesBusy(true); setChangesError('');
    try {
      const facts=await readRunFiles(client,runFiles);
      if (!live.current || seq !== changesSequence.current) return;
      setFileFacts(facts);
      const references=facts.files.map(entry=>({scope_id:facts.scope_id,file_id:entry.file_id,before_id:facts.baseline_id,
        after_id:facts.version_id,path:entry.relative_path,content_available:entry.category==='restorable'}));
      if (live.current && seq === changesSequence.current) { setObservedChanges(references); setChangesLoaded(true); }
    } catch (err) { if (live.current && seq === changesSequence.current) setChangesError(safeError(err)); }
    finally { if (live.current && seq === changesSequence.current) setChangesBusy(false); }
  }
  async function openDiff(reference: ChangeReference) {
    const seq = ++diffSequence.current;
    const title = reference.path || reference.file_id || label('Recorded change', '已记录差异');
    setDiff({ title, body: '', error: '', loading: true });
    try {
      const value = await client.get<{ text_diff: string | null; binary?: boolean; truncated?: boolean }>(
        `/api/v1/protection/scopes/${encodeURIComponent(reference.scope_id || session!.scope_id)}/files/${encodeURIComponent(reference.file_id!)}/diff?before=${encodeURIComponent(reference.before_id!)}&after=${encodeURIComponent(reference.after_id!)}`);
      if (live.current && seq === diffSequence.current) setDiff({ title, body: value.text_diff ?? label('Text diff unavailable', '无可用文本差异'), error: '', loading: false, truncated: value.truncated });
    } catch (err) { if (live.current && seq === diffSequence.current) setDiff({ title, body: '', error: safeError(err), loading: false }); }
  }
  async function loadMoreRuns() {
    if (!selected || busy) return;
    const target = selected; setLoading(true);
    try {
      const page = await client.get<ExecutionPage<unknown>>(`${executionBase(workId)}/sessions/${encodeURIComponent(target)}/runs?limit=50&offset=${runs.length}`);
      const next = page.items.map(value=>normalizeRun(value,session?.provider));
      if (next.some(item => item.session_id !== target)) throw new ApiRequestError('Invalid execution record');
      if (live.current && selection.current.selected === target) { setRuns(old => [...old, ...next.filter(item => !old.some(previous => previous.id === item.id))]); setRunsMore(page.has_more); }
    } catch (err) { if (live.current && selection.current.selected === target) setError(safeError(err)); }
    finally { if (live.current) setLoading(false); }
  }

  if (!visible) return null;
  const sourceScopes = scopes.filter(item => item.source_id === application?.source_id);
  const sourceLabel = (id:string) => id==='local' ? label('Local','本机') :
    sources.find(item=>item.source_id===id)?.label || id;
  const createReady = !scopeCommand && application && (!textReview || creation.mode==='NEW') && validStore && selectedStoreId && validDesktop &&
    scope && scope.source_id === application.source_id && Boolean(scope.enabled) && scope.status !== 'RETIRED' && creation.control_consent &&
    (creation.mode === 'NEW' || bindings.some(item => item.binding_id === creation.binding_id));
  const active = runs.some(item => runIsActive(item.status)) || Boolean(run && runIsActive(run.status));
  const predecessor = run && runIsActive(run.status) ? run : runs.find(item => runIsActive(item.status));
  const canGuide = session?.capabilities.steer && session.status==='READY' && run?.status==='RUNNING' && run.steer_ready && run.id===runId &&
    run.session_id===session.id && run.requirement_version===requirementVersion;
  function focusGuidance() {
    const toggle=root.current?.querySelector<HTMLButtonElement>('.run-steer-toggle');
    if (!toggle) return;
    if (toggle.getAttribute('aria-expanded')==='false') toggle.click();
    requestAnimationFrame(()=>{
      if (!toggle.isConnected) return;
      const field = toggle.closest('.run-steer')?.querySelector<HTMLTextAreaElement>('textarea:not(:disabled)') ?? toggle;
      field.focus({preventScroll:true});
      field.scrollIntoView?.({block:'center'});
    });
  }
  const queueUncertain = queueBlock.uncertain || Boolean(session && memory.pendingInstructions.has(`${workId}:${session.id}`));
  const archivedThread=session?.status==='ARCHIVED' && session.codex_thread?.owned;
  const stepFor=(id:string)=>team?.steps.find(step=>step.run_id===id && step.session_id===selected);
  const teamStep=run && stepFor(run.id);
  const currentRun=run && run.id===runId && session?.id===selected && run.session_id===selected;
  const runDesktop=(!teamStep || teamStep.kind==='EXECUTE') && session?.desktop && run?.desktop!==null ?
    run?.desktop || session.desktop : undefined;
  const coverage = typeof run?.coverage === 'string' ? displayCode(run.coverage) :
    run?.coverage && typeof run.coverage === 'object' ? displayCode((run.coverage as { status?: unknown }).status) : '';
  return <section className="work-sessions" ref={root} role="region" aria-label={label('Session management', '会话管理')}>
    <header className="work-sessions-header">
      {selected && <button type="button" title={label('Session list', '会话列表')} aria-label={label('Session list', '会话列表')}
        onClick={() => { setSelected(null); setRunId(null); setSession(null); setRun(null); setError(''); }}>←</button>}
      <div className="work-session-title">
        <h2>{currentRun ? label('Execution detail','执行详情') : label('Session management','会话管理')}
          {currentRun && session?.nickname && <span> · {session.nickname}</span>}</h2>
        {target?.eventSeq!=null && <button type="button" className="run-back-link" onClick={onClose}>
          {label('Back to collaboration history','返回协作记录')}</button>}
      </div>
      <button type="button" title={label('Reload sessions', '刷新会话')} aria-label={label('Reload sessions', '刷新会话')} onClick={() => setRefresh(value => value + 1)}>↻</button>
      <button type="button" autoFocus title={label('Close session management', '关闭会话管理')} aria-label={label('Close session management', '关闭会话管理')} onClick={onClose}>×</button>
    </header>
    <div className="work-sessions-content">
      {error && <p role="alert" className="work-sessions-error">{error}</p>}
      {loading && <p role="status">{label('Loading records', '正在读取记录')}</p>}
      {!selected && <>
        {!setup?.forTeam && <div className="work-sessions-actions"><button type="button" onClick={() => setCreateOpen(value => !value)} aria-expanded={createOpen}>{label('Create session', '创建会话')}</button></div>}
        {createOpen && <form className="work-session-create" onSubmit={createSession}>
          <h3>{setup?.forTeam ? label('Connect a team member', '接入团队成员') : label('Create session', '创建会话')}</h3>
          {catalogError && <p role="alert">{catalogError}</p>}
          <WorkJoinCatalog client={client} apps={applications} sources={sources} automatic={automatic} busy={busy || Boolean(scopeCommand)}
            onChanged={()=>setRefresh(value=>value+1)} onObserved={onObserved}/>
          {sourceReadFailed && <small>{label('Source state unavailable. Reload to check environment connections.', '环境状态暂不可用，可刷新后检查连接。')}</small>}
          <h4>{label('Managed connection candidates', '可申请受管的程序')}</h4>
          <label>{label('Application', '应用')}<select required disabled={busy || Boolean(scopeCommand)} value={creation.application_id} onChange={event => setCreation(old => ({ ...emptyCreate, task_id: old.task_id, application_id: event.target.value, nickname:old.nickname, defer_start:old.defer_start }))}>
            <option value="">{label('Select application', '选择应用')}</option>
            {candidates.map(item => <option key={item.id} value={item.id}>{applicationName(item)} · {item.provider === 'DEEPSEEK_HARNESS' || item.provider==='KIMI_CODE' ? label('Text review','文本复核')+' · ' : ''}{sourceLabel(item.source_id)} · {item.path}</option>)}
          </select></label>
          {appMore && <button type="button" disabled={catalogBusy} onClick={() => void loadMoreCatalog('applications')}>{label('Load more applications', '加载更多应用')}</button>}
          {application && <small className="work-session-identity">{application.path}
            {application.reason_code && application.reason_code!=='ENTRY_OBSERVED' && <><br />{displayCode(application.reason_code)}</>}</small>}
          {kimi ? <KimiReviewInfo app={application}/> :
          textReview ? <p className="work-session-identity">{label('ASG text review uses the local DSH account. The agent receives the instruction and attached material. File, terminal and MCP tools are disabled.', 'ASG 文本复核会使用本机 DSH 账户。它可以阅读指令和随附资料，文件、终端与 MCP 工具均已关闭。')}</p> :
          <label>{label('Session store', '会话库')}<select required disabled={busy || Boolean(scopeCommand)} value={creation.store_id} onChange={event => setCreation(old => ({ ...old, store_id: event.target.value, binding_id: '' }))}>
            <option value="">{label('Select session store', '选择会话库')}</option>
            {stores.map(item => <option key={item.id} value={item.id}>{item.path} · {item.status}</option>)}
          </select></label>}
          {storeMore && <button type="button" disabled={catalogBusy} onClick={() => void loadMoreCatalog('stores')}>{label('Load more stores', '加载更多会话库')}</button>}
          {store && <small>{displayCode(store.reason_code)}</small>}
          <label>{label('Protected directory', '保护目录')}<select required disabled={busy || Boolean(scopeCommand)} value={creation.scope_id} onChange={event => setCreation(old => ({ ...old, scope_id: event.target.value,control_consent:false }))}>
            <option value="">{label('Select protected directory', '选择保护目录')}</option>
            {sourceScopes.map(item => <option key={item.id} value={item.id}>{item.root} · {item.status==='PROTECTED' ? label('Protected','已保护') : item.status}</option>)}
          </select></label>
          {scope?.reason_code && scope.reason_code!=='PROTECTION_UNCHANGED' && <small>{displayCode(scope.reason_code)}</small>}
          {(application || scopeCommand) && <ProtectionScopeManager client={client} sourceId={application?.source_id}
            scopes={scopes} selectedScopeId={creation.scope_id} pending={scopeCommand} onPendingChange={changeScopeCommand}
            disabled={busy || catalogBusy} onScopesChanged={(items, selectedId) => {
              setScopes(items);
              if (selectedId) setCreation(old => ({ ...old, scope_id: selectedId,control_consent:false }));
            }} />}

          <label>{label('Agent name (optional)', '成员名称（可选）')}<input type="text" value={creation.nickname} maxLength={120}
            placeholder={label('e.g. Caption editor', '如 字幕校对')} onChange={event => setCreation(old => ({...old,nickname:event.target.value}))}/></label>
          {setup?.forTeam ? <small>{label('Creates a new session for this entire work. Choose it on the team before starting.', '为整个工作新建会话。加入后，在自主协作中勾选本次成员。')}</small> :
          <label>{label('Task (optional)', '任务（可选）')}<select value={creation.task_id} onChange={event => setCreation(old => ({ ...old, task_id: event.target.value }))}>
            <option value="">{label('Whole work', '整个工作')}</option>{tasks.filter(task=>!task.stage?.team_id).map(task => <option key={task.id} value={task.id}>{task.title}</option>)}
          </select></label>}
          {!textReview && !setup?.forTeam && <fieldset className="work-session-modes"><legend>{label('Context', '上下文')}</legend>
            {(['NEW', 'CONTINUE'] as const).map(mode => <label key={mode}><input type="radio" name={`session-mode-${workId}`} checked={creation.mode === mode}
              onChange={() => setCreation(old => ({ ...old, mode, binding_id: '',desktop:undefined,control_consent:false }))} />{mode === 'NEW' ? label('New', '全新') : label('Continue existing', '继续已有会话')}</label>)}
          </fieldset>}
          {creation.mode === 'CONTINUE' && <label>{label('Existing session', '已有会话')}<select required value={creation.binding_id} onChange={event => setCreation(old => ({ ...old, binding_id: event.target.value }))}>
            <option value="">{label('Select exact session', '选择具体会话')}</option>
            {bindings.map(binding => <option key={binding.binding_id} value={binding.binding_id}>{binding.title || binding.provider || ''} · {binding.native_session_id || binding.session_id} · {binding.cwd || ''}</option>)}
          </select></label>}
          {creation.mode === 'CONTINUE' && bindingMore && <button type="button" disabled={catalogBusy} onClick={() => void loadMoreCatalog('bindings')}>{label('Load more existing sessions', '加载更多已有会话')}</button>}
          <label className="work-session-check"><input type="checkbox" disabled={textReview || busy} checked={textReview || creation.read_only}
            onChange={event => setCreation(old => ({ ...old, read_only:event.target.checked,control_consent:false,
              desktop:old.desktop && event.target.checked ? {...old.desktop,output_path:undefined} : old.desktop }))} />{label('Read only', '只读')}</label>
          {desktopAllowed && <AgentDesktopSetup client={client} workId={workId} readOnly={creation.read_only}
            disabled={busy || !!scopeCommand} onReady={setDesktopReady} value={creation.desktop}
            onChange={desktop=>setCreation(old=>({...old,desktop,control_consent:false}))}/>}
          {!kimi && creation.mode === 'NEW' && !creation.task_id && <label className="work-session-check">
            <input type="checkbox" checked={creation.defer_start} onChange={event => setCreation(old => ({...old,defer_start:event.target.checked,control_consent:false}))}/>
            {label('Start on first dispatch', '首次派工时再启动')}</label>}
          <label className="work-session-check"><input type="checkbox" required checked={creation.control_consent} onChange={event => setCreation(old => ({ ...old, control_consent: event.target.checked }))} />{label('Allow ASG to manage this session', '允许 ASG 管理此会话')}</label>
          <footer><button type="button" onClick={() => setup?.forTeam ? onClose() : setCreateOpen(false)}>{label('Close', '关闭')}</button><button disabled={busy || catalogBusy || !createReady}>{label('Create', '创建')}</button></footer>
        </form>}
        {createOpen && <ProjectConnectionCatalog client={client} disabled={busy || Boolean(scopeCommand)} onRegistered={() => setRefresh(value => value + 1)} />}
        {!setup?.forTeam && <>
        {!loading && !error && !items.length && <p>{label('No managed sessions', '暂无受管会话')}</p>}
        <div className="work-session-list">{items.map(item => <button type="button" key={item.id} onClick={() => { setSelected(item.id); setCreateOpen(false); setRunId(null); }}>
          <strong>{item.nickname || `${item.provider} · ${item.native_session_id || item.id}`}
            {item.nickname && (item.desktop || item.codex_thread?.owned || items.some(s=>s.id!==item.id && s.nickname===item.nickname)) &&
              ' · '+(item.native_session_id || item.id).slice(-8)}</strong>
          <span>{statusLabel(item.status)}{item.read_only ? ` · ${label('Read only', '只读')}` : ''}</span>
          {item.desktop && <small>{desktopLabel(item.desktop,zh)}</small>}
          {item.codex_thread?.owned && <small>{item.codex_thread.archive_state==='ARCHIVED' ?
            label('Archived in Codex','已在 Codex 归档') : item.codex_thread.archive_state==='RESTORED' ?
              label('Restored in Codex','已恢复到 Codex') : 'Codex'}{item.codex_thread.title && ' · '+item.codex_thread.title}</small>}
          {item.dispatch_readiness?.state === 'CAN_START' && item.dispatch_readiness.source_kind &&
            <small>{wakeLabel(item.dispatch_readiness.source_kind, zh)}</small>}
          {item.reason_code && !['CODEX_THREAD_ARCHIVED','CODEX_THREAD_RESTORED'].includes(item.reason_code) &&
            <small>{sessionReason(item.reason_code,zh)}</small>}
        </button>)}</div>
        {hasMore && <button type="button" disabled={loading} onClick={() => void loadSessions(true)}>{label('Load more sessions', '加载更多会话')}</button>}
        </>}
      </>}
      {selected && session && selected===session.id && <>
        <div className="work-session-meta"><SessionNicknameEditor client={client} workId={workId} sessionId={session.id} disabled={busy} onChanged={() => { setRefresh(value => value + 1); }} /><strong>{session.provider}</strong><span>{statusLabel(session.status)}</span><span>{session.desktop ? desktopAccess(session.desktop,zh) : session.read_only ? label('Read only', '只读') : session.capabilities.write ? label('Writes allowed by policy', '写入受策略控制') : label('Writes unavailable', '写入不可用')}</span>
          {session.connection_state && <span>{displayCode(session.connection_state)}</span>}
          <code>{session.native_session_id || session.id}</code>
          {session.reason_code && !['CODEX_THREAD_ARCHIVED','CODEX_THREAD_RESTORED'].includes(session.reason_code) &&
            <small>{sessionReason(session.reason_code,zh)}</small>}
          {session.status === 'DISCONNECTED' && session.provider!=='KIMI_CODE' && <button type="button" disabled={busy} onClick={() => void perform(`${workId}:${session.id}:connect`, { expected_revision: session.revision, control_consent: true }, `${executionBase(workId)}/sessions/${encodeURIComponent(session.id)}/connect`, () => { setRefresh(value => value + 1); })}>{label('Connect session', '连接会话')}</button>}
          <button type="button" disabled={busy || active || teamReserved || session.status === 'ARCHIVED'} onClick={() => void perform(`${workId}:${session.id}:archive`, { expected_revision: session.revision }, `${executionBase(workId)}/sessions/${encodeURIComponent(session.id)}/archive`, () => { setSelected(null); setRunId(null); setRefresh(value => value + 1); })}>{session.codex_thread?.owned ? label('Archive in ASG only','仅在 ASG 归档') : label('Archive session', '归档会话')}</button>
        </div>
        <CodexThreadActions client={client} session={session} key={session.id} workId={workId} memory={memory}
          occupied={active || teamReserved || (!archivedThread && (queueUncertain || queueBlock.occupied))} disabled={busy || loading}
          onChanged={()=>{if(live.current && selection.current.selected===session.id)setRefresh(value=>value+1);}}/>
        {session.desktop && !archivedThread && <small className="agent-desktop-summary">
          {label('Authorized background desktop','已授权后台桌面')} · {desktopLabel(session.desktop,zh)}
          {label(' · Text and controls are sent to this member.',' · 文字和控件信息会传给该成员。')}
        </small>}
        {archivedThread ? <p>{label('ASG dispatch is disabled. Past runs remain available below.',
          'ASG 派工权限已关闭。仍可查阅下方执行记录。')}</p> :
        teamReserved ? <p role="status">{label('Assigned to the team. New tasks come from the lead until this team ends.',
          '该成员正参与自主协作。协作结束前，后续任务由带队人分配。')}</p> : <>
        <form className="work-run-input" onSubmit={startRun}>
          <div className="work-run-input-heading"><label htmlFor={`run-input-${session.id}`}>{label('Execution input', '本次输入')}</label><button type="button" onClick={() => onOpenRequirement(inputRequirement)}>{label('Requirement', '要求')} v{inputRequirement}</button></div>
          {inputRequirement !== requirementVersion && <div className="work-requirement-warning" role="status">
            {label(`Requirement changed: this draft uses v${inputRequirement}; current is v${requirementVersion}.`, `要求已变更：草稿依据 v${inputRequirement}，当前为 v${requirementVersion}。`)}
            <button type="button" disabled={busy || queueUncertain} onClick={() => { setInputRequirement(requirementVersion); memory.requirements.set(draftKey, requirementVersion); }}>{label('Use current requirement for next execution', '下一次执行采用当前要求')}</button>
          </div>}
          {run && runIsActive(run.status) && run.requirement_version !== requirementVersion && <p role="status">{label(`The active execution still uses requirement v${run.requirement_version}. Stop and confirm its end before restarting with new requirements.`, `正在执行的运行仍依据要求 v${run.requirement_version}。如需按新要求重做，先请求停止并确认结束。`)}</p>}
          <p className="work-run-send-scope">{session.provider==='KIMI_CODE' ? 'Kimi Code' : session.provider} · {session.source_id} · {tasks.find(task => task.id === session.task_id)?.title || label('Entire work', '整个工作')} · {label('Protected directory', '保护目录')} {session.scope_root || session.scope_id} · {session.desktop ? desktopAccess(session.desktop,zh) : session.provider==='KIMI_CODE' || session.provider==='DEEPSEEK_HARNESS' ? label('Text review only','仅文本复核') : session.read_only ? label('Read only', '只读') : label('Writes within the selected scope', '所选范围内写入')}</p>
          <WorkRunContext key={draftKey} client={client} workId={workId} artifacts={artifacts} fileResult={run?.file_result} selected={contexts} disabled={busy || queueUncertain}
            onChange={choices => { setContexts(choices); memory.contexts.set(draftKey, choices); }} />
          <textarea id={`run-input-${session.id}`} value={input} disabled={queueUncertain} maxLength={100000} rows={4} onChange={event => { setInput(event.target.value); memory.drafts.set(draftKey, event.target.value); }} />
          {session.dispatch_readiness?.state === 'CAN_START' && session.dispatch_readiness.source_kind &&
            <small>{wakeLabel(session.dispatch_readiness.source_kind, zh)}</small>}
          <button disabled={busy || loading || queueBlock.occupied || queueBlock.unavailable || queueUncertain || active || inputRequirement !== requirementVersion || !canDispatch(session) || !input.trim()}>{label('Start execution', '开始执行')}</button>
          {waking?.sessionId===session.id && <DispatchWakeStatus client={client} workId={workId} sessionId={session.id} kind={waking.kind}/>}
          {canGuide ? <div className="work-guide-shortcut">
            <small>{label('This input is for the next turn. To change the current task, use guidance.', '上面的输入留给下一轮。要修改正在执行的任务，请使用本轮引导。')}</small>
            <button type="button" className="work-quiet" onClick={focusGuidance}>{label('Go to guidance','去引导本轮')}</button>
          </div> : active && <small>{label('This draft has not been sent. Send it after the current execution ends.', '上面的输入尚未发送，可在当前执行结束后发送。')}</small>}
          {!canDispatch(session) && <small>{label('Input unavailable', '输入不可用')} {dispatchFailure(session.dispatch_readiness?.reason_code ?? session.reason_code,zh)}</small>}
        </form>
        <WorkPendingInstructionPanel key={`${workId}:${session.id}`} client={client} workId={workId} sessionId={session.id}
          sessionRevision={session.revision} predecessorRunId={predecessor?.id} visible={visible} disabled={busy}
          canEnqueue={Boolean(session.provider !== 'KIMI_CODE' && predecessor && !['CANCELLING', 'UNCERTAIN'].includes(predecessor.status) &&
            session.status === 'READY' && session.capabilities.send && inputRequirement === requirementVersion)}
          draft={{ input, requirement_version: inputRequirement, context_refs: contexts.map(choice => choice.ref) }}
          memory={memory.pendingInstructions} onBlockChange={setQueueBlock}
          onEnqueued={snapshot => {
            const currentKey = `${workId}:${session.id}`;
            if (memory.drafts.get(currentKey) === snapshot.input &&
              memory.requirements.get(currentKey) === snapshot.requirement_version &&
              pendingContextKey((memory.contexts.get(currentKey) ?? []).map(choice => choice.ref)) === pendingContextKey(snapshot.context_refs)) {
              memory.drafts.delete(currentKey); setInput('');
            }
          }}
          onPromoted={nextRunId => {
            const promotionKey = `${workId}:${session.id}:${nextRunId}`;
            if (handledPromotions.current.has(promotionKey)) return;
            handledPromotions.current.add(promotionKey);
            rememberedRuns.current.set(session.id, nextRunId); setRefresh(value => value + 1);
          }} />
        </>}
        <h3>{label('Execution records', '执行记录')}</h3>
        {!runs.length && !loading && !error && <p>{label('No executions', '暂无执行')}</p>}
        <div className="work-run-list">{runs.map(item =>
          <button type="button" key={item.id} aria-pressed={runId === item.id} onClick={() => {
            rememberedRuns.current.set(session.id,item.id);setJournalTarget(null);
            if(runId!==item.id){ setRunId(item.id);setRun(null); }
            else root.current?.querySelector('.work-run-detail')?.scrollIntoView?.({block:'start'});
          }}>
            <span>{statusLabel(item.status)} · {item.requirement_version ? label('Requirement','要求')+' v'+item.requirement_version : item.id}
              <time dateTime={item.created_at}>{formatDateTime(item.created_at,locale)}</time>
            </span>
            <small>{runSummary(item,stepFor(item.id),zh)}</small>
          </button>)}</div>
        {runsMore && <button type="button" disabled={loading} onClick={() => void loadMoreRuns()}>{label('Load more executions', '加载更多执行')}</button>}
        {run && run.id===runId && session.id===selected && run.session_id===selected && <section className="work-run-detail" aria-label={label('Execution detail', '执行详情')}>
          <header>
            <strong>{statusLabel(run.status)}</strong>
            <span>{streamState === 'DISCONNECTED' ? label('Connection interrupted', '连接中断') :
              streamState === 'RECONNECTING' ? label('Reconnecting', '正在重连') :
              streamState === 'UNAVAILABLE' ? label('Live output unavailable', '实时输出不可用') : ''}</span>
            {runIsActive(run.status) && run.status !== 'UNCERTAIN' &&
              <button type="button" disabled={busy || !session.capabilities.cancel || run.status === 'CANCELLING'}
                onClick={() => void cancelRun()}>{label('Stop execution','停止执行')}</button>}
            {onDelivery && !runIsActive(run.status) &&
              <button type="button" className="run-deliver" onClick={() => onDelivery({
                sessionId:session.id,run,events:[...history.events],omitted:history.omitted,
              })}>{label('Prepare delivery','准备交付')}</button>}
          </header>
          <div className="run-current">
            <strong>{session.nickname || session.provider} · {(session.native_session_id || session.id).slice(-8)}</strong>
            {teamStep && <span>{teamStep.title}</span>}
            {run.requirement_version>0 && <button type="button" onClick={()=>onOpenRequirement(run.requirement_version)}>
              {label('Requirement','要求')} v{run.requirement_version}</button>}
          </div>
          <div className="run-protection">
            <div>
              <strong>{label('Directory protection','目录保护')}</strong>
              <span title={session.source_id}>{sourceLabel(session.source_id)}</span>
              <span>{run.history_status==='SUMMARY_ONLY' ? label('Only the summary remains','仅保留摘要') :
                runFiles ? runFiles.baseline_id===runFiles.version_id ?
                label('No version change','版本无变化') : label('Both versions recorded','已记录前后版本') :
                runIsActive(run.status) && run.baseline_id ? label('Baseline recorded','已留存执行前版本') :
                label('Recovery not confirmed','恢复条件未确认')}</span>
            </div>
            {session.scope_root && <small>{session.scope_root}</small>}
            {runFiles && runFiles.baseline_id!==runFiles.version_id && onRecoverFiles &&
              <button type="button" className="run-recover-files" disabled={busy} onClick={()=>onRecoverFiles(runFiles)}>
                {label('Review changes and roll back','查看改动与回滚')}</button>}
          </div>
          <WorkRunSteer client={client} workId={workId} session={session} run={run} visible={visible}
            disabled={busy} memory={memory.steering} events={history.events} onChanged={()=>void detailRefresh.current?.()}/>
          {runDesktop && run.id===runId && run.session_id===session.id && session.id===selected &&
            <AgentDesktopView client={client} workId={workId} sessionId={session.id} runId={run.id}
              name={session.nickname || session.provider} suffix={(session.native_session_id || session.id).slice(-8)}
              grant={runDesktop} active={runIsActive(run.status)}/>}
          {run.sharedContext && <WorkSharedContext value={run.sharedContext} frozen />}
          {run.reason_code && !['RUN_COMPLETED','RUN_ACCEPTED','RUN_QUEUED','RUN_DISPATCHING','RUN_FILES_PENDING'].includes(run.reason_code) && <p>{run.reason_code==='RUN_HANDOFF_CONFIRMED'
            ? label('Manually taken over. The original outcome is unknown. Directory version saved.', '已人工接管，原执行结果未知，已保存目录版本。')
            : run.reason_code==='RUN_RECOVERY_DISCONNECT'
              ? label('Disconnect requested. Verify the original run before taking over.', '已请求关闭原执行通道，核实后可接管。')
              : sessionReason(run.reason_code,zh)}</p>}
          {run.status === 'UNCERTAIN' && session.provider==='CODEX' && <button type="button" disabled={busy} onClick={() => void perform(`${workId}:${run.id}:reconcile`, {}, `${executionBase(workId)}/runs/${encodeURIComponent(run.id)}/reconcile`, () => { setRefresh(value => value + 1); })}>{label('Reconcile execution', '核对执行结果')}</button>}
          {run.status === 'UNCERTAIN' && <WorkRunRecovery key={run.id} client={client} workId={workId} runId={run.id}
            onRecovered={() => setRefresh(value => value + 1)} />}
          {pending.map(action => {
            const approval = action.kind === 'APPROVAL' || action.kind === 'TOOL_APPROVAL';
            const responseKey = `${workId}:${run.id}:${action.event_seq}`;
            const questions = questionsFor(action.payload);
            const answersFor = (question: Question) => answers[`${responseKey}:${question.id}`] ?? memory.drafts.get(`${responseKey}:${question.id}`) ?? '';
            const ready = questions.length > 0 && questions.every(question => answersFor(question).trim());
            const allowed = Array.isArray(action.payload.allowed_decisions) ? action.payload.allowed_decisions : [];
            return <form key={`${run.id}:${action.event_seq}`} className="work-run-response" data-seq={action.event_seq} onSubmit={event => { event.preventDefault(); if (ready) void respond(action.event_seq, action.action_ref,
              { answers: Object.fromEntries(questions.map(question => [question.id, { answers: [answersFor(question)] }])) }); }}>
              <strong>{approval ? label('Operation approval', '操作审批') : label('Question', '问题')}</strong>{eventText(action) && <p>{publicText(eventText(action))}</p>}
              {approval ? <div className="work-sessions-actions">{(['ALLOW_ONCE', 'DENY', 'CANCEL'] as const).map(decision => <button type="button" key={decision} disabled={busy || session.capabilities.responses === false || !allowed.includes(decision)} onClick={() => void respond(action.event_seq, action.action_ref, { decision })}>{decision === 'ALLOW_ONCE' ? label('Allow once', '允许本次') : decision === 'DENY' ? label('Deny', '拒绝') : label('Cancel operation', '取消操作')}</button>)}</div> : <>
                {questions.map(question => {
                  const value = answersFor(question), key = `${responseKey}:${question.id}`;
                  const update = (value: string) => { setAnswers(old => ({ ...old, [key]: value })); memory.drafts.set(key, value); };
                  return <fieldset className="work-run-question" key={question.id}><legend>{question.header || question.question}</legend><p>{question.question}</p>
                    {!question.secret && question.options.length > 0 && <select aria-label={question.header || question.question} value={question.options.some(option => option.label === value) ? value : ''} onChange={event => update(event.target.value)}><option value="">{label('Select answer', '选择回答')}</option>{question.options.map(option => <option key={option.label} value={option.label}>{option.label}{option.description ? ` · ${option.description}` : ''}</option>)}</select>}
                    <input type={question.secret ? 'password' : 'text'} aria-label={question.options.length > 0 && !question.secret ? label('Custom answer', '自定义回答') : question.question} autoComplete="off" required maxLength={10000} value={value} onChange={event => update(event.target.value)} />
                  </fieldset>;
                })}<button disabled={busy || session.capabilities.responses === false || !ready}>{label('Submit answer', '提交回答')}</button>
              </>}
            </form>;
          })}
          <RunJournal key={workId+':'+run.id} client={client} workId={workId} run={run} history={history}
            target={journalTarget} role={teamStep?.kind || run.teamRole}/>
          <h4>{label('Observed changes','观察到的差异')}</h4>
          {fileFacts && fileFacts.run_id===run.id ?
            <small>{label('Captured files','已采集文件')} · {label('Restorable','可恢复')} {fileFacts.coverage.restorable} · {label('Audit only','仅审计')} {fileFacts.coverage.audit_only} · {label('Excluded','已排除')} {fileFacts.coverage.excluded}</small> :
            <small>{label('Coverage','覆盖范围')} · {coverage==='PARTIAL' ? label('Partial','部分记录') :
              coverage==='FULL' ? label('Full','完整记录') : coverage || label('Unknown','未知')}</small>}
          {run.file_result && <p>{run.file_result.status==='AVAILABLE' ?
            label('Folder version saved. Attribution unconfirmed.','已保存目录版本，改动归属尚未确认。') :
            label('The folder version could not be confirmed.','尚未确认目录版本。')}
            {run.file_result.reason_code && ' '+(desktopFailure(run.file_result.reason_code,zh) || displayCode(run.file_result.reason_code))}</p>}
          {runFiles && <button type="button" disabled={changesBusy} onClick={() => void loadObservedChanges()}>{changesBusy ? label('Loading changes', '正在读取差异') : label('View recorded changes', '查看已记录差异')}</button>}
          {changesError && <p role="alert">{changesError}</p>}
          {!run.change_refs.length && !observedChanges.length && <p>{changesLoaded ? label('No observed content changes', '未观察到内容差异') : label('No change references loaded', '尚未读取差异引用')}</p>}
          {[...run.change_refs, ...observedChanges].map((reference, index) => typeof reference === 'string' ? <code className="work-change-ref" key={reference}>{reference}</code> :
            <button className="work-change-ref" type="button" key={`${reference.scope_id}:${reference.file_id}:${index}`} disabled={!reference.file_id || !reference.before_id || !reference.after_id || reference.content_available === false} onClick={() => void openDiff(reference)}>{reference.path || reference.file_id || reference.change_id || label('Recorded change', '已记录差异')}</button>)}
          {diff && <div className="work-run-diff"><header><strong>{diff.title}</strong><button type="button" title={label('Close diff', '关闭差异')} aria-label={label('Close diff', '关闭差异')} onClick={() => { diffSequence.current++; setDiff(null); }}>×</button></header>{diff.loading ? <p role="status">{label('Loading diff', '正在读取差异')}</p> : diff.error ? <p role="alert">{diff.error}</p> : <pre>{diff.body}</pre>}{diff.truncated && <small>{label('Diff truncated', '差异已截断')}</small>}</div>}
        </section>}
      </>}
    </div>
  </section>;
}
