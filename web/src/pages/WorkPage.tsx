import { lazy, Suspense, useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type FormEvent, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent, type ButtonHTMLAttributes, type ReactNode } from 'react';
import { apiClient, ApiActionError, ApiRequestError, SessionUnavailableError, type ApiClient } from '../api/client';
import { agentProgramName } from '../components/AgentIdentity';
import { WorkMenuBar } from '../components/WorkMenuBar';
import { WorkSidebar, type PageKey } from '../components/AppShell';
import { useI18n } from '../i18n/I18nProvider';
import { workspaceCopy } from './workspaceCopy';
import WorkOverview, { type WorkIndexItem } from './WorkOverview';
import type { InboxEntry } from '../api/workInbox';
import { forgetSelectedCard, lastSelectedCard, recordOpenedWork, recordSelectedCard } from './workRecency';
import WorkSourceReading from './WorkSourceReading';
import type { WorkArtifactEntry, WorkArtifactRef, WorkContentEntry, WorkReview } from './workContentTypes';
import WorkDesk from './WorkDesk';
import type { WorkTeam } from '../api/team';
import WorkDispatch, { DispatchDrafts, type DispatchObject, type Participant } from '../components/WorkDispatch';
import { frameTwoCards } from './workbenchViewport';
import { workExcerpt } from './workExcerpt';
import WorkAgents, { useWorkAgents, type WorkAgent } from './WorkAgents';
import WorkSessions, { createWorkSessionMemory, type SessionSetup, type WorkRunOutput } from '../components/WorkSessions';
import WorkDelivery from '../components/WorkDelivery';
import WorkRecovery from '../components/WorkRecovery';
import type { RunFileTarget } from '../api/recovery';
import WorkEditor from '../components/WorkEditor';
import WorkProtectionLinks from '../components/WorkProtectionLinks';
import WorkBubbleGroup from '../components/WorkBubbleGroup';
import { agentTint } from './workAppearance';
import { useAgentAppearances } from '../components/useAgentAppearances';
import { AgentAppearancePicker } from '../components/AgentAppearancePicker';
import type { ProtectionScopeCommand } from '../api/protection';
import WorkExecutionStatus, { type ExecutionTarget, type WorkRunActivity } from '../components/WorkExecutionStatus';
import WorkTimeline from '../components/WorkTimeline';
import { AgentFilm, Icon, Prose } from './WorkVisuals';
import './work.css';
import './workWindow.css';

type Summary = WorkIndexItem & { revision: number };
type Work = Summary & { requirement: string; tasks: WorkContentEntry[]; artifacts: WorkArtifactEntry[] };
export type Card = { kind: 'requirement' | 'task' | 'artifact' | 'review'; ref_id: string; version: number | null;
  x: number; y: number; width: number; height: number; scroll: number };
type SpaceNode = Pick<Card, 'ref_id' | 'version' | 'x' | 'y'> & { kind: Exclude<Card['kind'], 'review'> };
type ReviewTarget = { kind: 'artifact' | 'requirement'; ref_id: string; version: number };
type Comparison = { workId: string; primary: Card; companion: Card; fromReader: boolean; temporary?: boolean };
type Viewport = { x: number; y: number; zoom: number };
type CardLocation = { id: string; framePair: boolean };
export type Board = { schema_version: 1; viewport: Viewport; cards: Card[];
  surface?: 'space' | 'board'; space?: { viewport: Viewport; nodes: SpaceNode[] } };
type View = { revision: number; state: Board | null };
type Content = { title?: string; body: string; requirement_version?: number; source?: string; source_run_id?: string | null; source_session_id?: string | null; assignee?: string | null; depends_on?: string[]; stage?: WorkContentEntry['stage'] };
type SaveCommand = { request_id: string; expected_revision: number; state: Board; edit: number };
type Session = { id: string; board: Board; revision: number | null; hydrated: boolean; edits: number; saved: number; selectedCard?: string;
  pending: SaveCommand | null; saving: Promise<void> | null; status: 'loading' | 'unavailable' | 'saved' | 'dirty' | 'saving' | 'failed' | 'conflict'; blocked: boolean };
// Share only in-flight reads, scoped to the concrete Core client. Responses
// are still checked against the selected Work before any state is published.
const workReads = new WeakMap<ApiClient, Map<string, Promise<unknown>>>();
function readWorkOnce<T>(client: ApiClient, path: string, scope = path): Promise<T> {
  let pending = workReads.get(client);
  if (!pending) { pending = new Map(); workReads.set(client, pending); }
  const existing = pending.get(scope);
  if (existing) return existing as Promise<T>;
  const request = client.get<T>(path).finally(() => { if (pending!.get(scope) === request) pending!.delete(scope); });
  pending.set(scope, request); return request;
}
const WorkRestScene = lazy(() => import('./WorkRestScene'));
const key = (card: Pick<Card, 'kind' | 'ref_id' | 'version'>) => `${card.kind}:${card.ref_id}:${card.version ?? ''}`;
function hasCardContent(work: Work, card: Card): boolean {
  switch (card.kind) {
    case 'requirement':
      return card.ref_id === work.id && card.version != null &&
        Number.isSafeInteger(card.version) && card.version >= 1 && card.version <= work.requirement_version;
    case 'task':
      return card.version === null && work.tasks.some(task => task.id === card.ref_id);
    case 'review':
      return card.version === null && Boolean(card.ref_id);
    case 'artifact':
      return work.artifacts.some(artifact => artifact.id === card.ref_id && artifact.version === card.version);
  }
}
const bound = (n: number, min: number, max: number) => Math.min(max, Math.max(min, n));
/** Soft S-curve between two space points; reads as a relation, not a wire. */
const curve = (a: { x: number; y: number }, b: { x: number; y: number }) => {
  const mid = (a.x + b.x) / 2;
  return `M${a.x} ${a.y}C${mid} ${a.y} ${mid} ${b.y} ${b.x} ${b.y}`;
};
/** Default seat on a shallow arc beside the core: tasks to the left, artifacts to the right. */
function arc(index: number, count: number, side: -1 | 1) {
  const step = count > 1 ? Math.min(0.42, 2.1 / (count - 1)) : 0, angle = (index - (count - 1) / 2) * step;
  return { x: Math.round(side * (300 + 90 * Math.cos(angle))), y: Math.round(Math.sin(angle) * 430) };
}
function historicalRequirement(workId: string, version: number, index: number): SpaceNode {
  return { kind: 'requirement', ref_id: workId, version, x: 0, y: 220 + index * 120 };
}
function availableNodes(work: Work): SpaceNode[] {
  const olderVersions = [...new Set(work.artifacts.map(artifact => artifact.requirement_version))]
    .filter(version => version !== work.requirement_version);
  return [{ kind: 'requirement' as const, ref_id: work.id, version: work.requirement_version, x: 0, y: 0 },
    ...work.tasks.map((task, index) => ({ kind: 'task' as const, ref_id: task.id, version: null, ...arc(index, work.tasks.length, -1) })),
    ...work.artifacts.map((artifact, index) => ({ kind: 'artifact' as const, ref_id: artifact.id, version: artifact.version, ...arc(index, work.artifacts.length, 1) })),
    ...olderVersions.map((version, index) => historicalRequirement(work.id, version, index)),
  ].slice(0, 1000);
}
function withSpace(state: Board, work: Work): Board {
  const available = availableNodes(work);
  if (!state.space) return { ...state, surface: state.surface ?? 'space', space: { viewport: { x: 0, y: 0, zoom: 1 }, nodes: available } };
  const existing = new Set(state.space.nodes.map(key));
  const nodes = [...state.space.nodes];
  for (const node of available) if (!existing.has(key(node)) && nodes.length < 1000) {
    const occupied = nodes.some(current => Math.abs(current.x - node.x) < 160 && Math.abs(current.y - node.y) < 120);
    const sameKind = nodes.filter(current => current.kind === node.kind);
    nodes.push(occupied ? { ...node, y: bound(Math.max(...sameKind.map(current => current.y), node.y) + 170, -100000, 100000) } : node);
  }
  return { ...state, surface: state.surface ?? 'space', space: { ...state.space, nodes } };
}
const initialBoard = (id: string, version: number): Board => ({ schema_version: 1,
  viewport: { x: 24, y: 24, zoom: 1 }, cards: [{ kind: 'requirement', ref_id: id, version,
    x: 0, y: 0, width: 400, height: 430, scroll: 0 }] });

type WorkPageProps = { client?: ApiClient; onUnsavedChange?: (value: boolean) => void;
  onNavigate?: (page: PageKey) => void; visible?: boolean };
const workClientIds = new WeakMap<ApiClient, number>();
let nextWorkClientId = 0;
export default function WorkPage(props: WorkPageProps) {
  const client = props.client ?? apiClient;
  let id = workClientIds.get(client);
  if (!id) { id = ++nextWorkClientId; workClientIds.set(client, id); }
  return <WorkPageBody key={id} {...props} client={client} />;
}
function WorkPageBody({ client = apiClient, onUnsavedChange, onNavigate, visible = true }: WorkPageProps) {
  const { locale } = useI18n(); const t = workspaceCopy[locale];
  const [items, setItems] = useState<Summary[]>([]); const [more, setMore] = useState(false);
  const [work, setWork] = useState<Work | null>(null); const workRef = useRef<Work | null>(null);
  const [knownReviews, setKnownReviews] = useState<{ workId: string; items: Map<string, WorkReview> } | null>(null);
  const recordReview = useCallback((workId: string, review: WorkReview) => {
    if (workRef.current?.id !== workId) return;
    setKnownReviews(previous => {
      if (previous?.workId === workId && previous.items.get(review.id) === review) return previous;
      const items = previous?.workId === workId ? new Map(previous.items) : new Map<string, WorkReview>();
      items.set(review.id, review);
      return { workId, items };
    });
  }, []);
  useEffect(() => { if (work) recordOpenedWork(work.id, items); }, [work?.id, items]);
  const agents = useWorkAgents(client, work?.id, visible);
  const appearances = useAgentAppearances(client, work?.id, agents.items.map(agent => agent.agent_id).join('\0'));
  const [appearancePanel, setAppearancePanel] = useState<{ selected?: string } | null>(null);
  const appearanceOpener = useRef<HTMLElement | null>(null);
  function closeAppearance() { setAppearancePanel(null); requestAnimationFrame(() => { if (appearanceOpener.current?.isConnected) appearanceOpener.current.focus(); else menuButton.current?.focus(); }); }
  function openAppearance(selected?: string) { appearanceOpener.current = document.activeElement as HTMLElement | null; setAppearancePanel({ selected }); setAgentPanel(null); setRecoveryPanel(false); setSessionPanel(false); setDeliveryPanel(false); setMenuOpen(false); }
  const [agentPanel, setAgentPanel] = useState<{ selected?: string } | null>(null);
  const [sessionPanel, setSessionPanel] = useState(false);
  const [timelineOpen,setTimelineOpen] = useState(false);
  const timelineOpener = useRef<HTMLButtonElement|null>(null);
  function closeTimeline() {
    setTimelineOpen(false);
    requestAnimationFrame(()=>timelineOpener.current?.focus({preventScroll:true}));
  }
  const [executionTarget, setExecutionTarget] = useState<ExecutionTarget | null>(null);
  const [deliveryPanel, setDeliveryPanel] = useState(false);
  const [recoveryPanel, setRecoveryPanel] = useState(false);
  const [runFiles, setRunFiles] = useState<RunFileTarget|null>(null);
  const [editor, setEditor] = useState<{ mode: 'work' | 'requirement' | 'task'; taskId?: string } | null>(null);
  const [linksPanel, setLinksPanel] = useState(false);
  const [deliveryOutput, setDeliveryOutput] = useState<WorkRunOutput | null>(null);
  const [deliveryTarget, setDeliveryTarget] = useState<string | null>(null);
  const inboxTarget = useRef<InboxEntry | null>(null);
  const [planOpener, setPlanOpener] = useState<string | null>(null);
  const deliveryOpener = useRef<HTMLElement | null>(null); const deliveryReturnsToSession = useRef(false);
  const sessionMemory = useRef(createWorkSessionMemory());
  const [workActivity,setWorkActivity] = useState<{id:string;items:WorkRunActivity[]} | null>(null);
  const [roster, setRoster] = useState<{workId:string;items:Participant[]} | null>(null);
  const recordParticipants = useCallback((workId:string, items:Participant[]) => {
    if (workRef.current?.id === workId) setRoster({workId,items});
  }, []);
  const dispatchDrafts = useRef(new DispatchDrafts());
  const [dispatchObject, setDispatchObject] = useState<{ workId:string; value:DispatchObject; nonce:number } | null>(null);
  const [sessionSetup, setSessionSetup] = useState<(SessionSetup & { workId:string }) | null>(null);
  const [teamOpener, setTeamOpener] = useState<{ workId:string; nonce:number } | null>(null);
  const [currentTeam, setCurrentTeam] = useState<{workId:string;team:WorkTeam|null} | null>(null);
  function assignObject(value: DispatchObject) {
    if (work) setDispatchObject(old => ({ workId:work.id, value, nonce:(old?.nonce ?? 0)+1 }));
  }
  const [protectionCommand, setProtectionCommand] = useState<ProtectionScopeCommand | null>(null);
  const sessionOpener = useRef<HTMLElement | null>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  function openTimeline(opener: HTMLButtonElement | null) {
    timelineOpener.current=opener;
    setNavOpen(false);
    setMenuOpen(false);
    setTimelineOpen(true);
  }
  function openSessions(target?: ExecutionTarget, opener?: HTMLElement) {
    sessionOpener.current = opener ?? (target ? document.activeElement as HTMLElement | null : menuButton.current);
    setExecutionTarget(target ?? null);
    setRecoveryPanel(false); setDeliveryPanel(false); setSessionPanel(true); setMenuOpen(false);
  }
  function closeSessions() { setSessionPanel(false); setSessionSetup(null); requestAnimationFrame(() => { if (sessionOpener.current?.isConnected) sessionOpener.current.focus(); else menuButton.current?.focus(); }); }
  function openDelivery(output: WorkRunOutput | null = null, submission?: string | null) {
    setDeliveryTarget(submission ?? null);
    deliveryOpener.current = output ? document.activeElement as HTMLElement | null : menuButton.current;
    deliveryReturnsToSession.current = Boolean(output && sessionPanel);
    setDeliveryOutput(output); setRecoveryPanel(false); setDeliveryPanel(true); setSessionPanel(false); setMenuOpen(false);
  }
  function closeDelivery() {
    setDeliveryPanel(false); if (deliveryReturnsToSession.current) setSessionPanel(true);
    requestAnimationFrame(() => { if (deliveryOpener.current?.isConnected) deliveryOpener.current.focus(); else menuButton.current?.focus(); });
  }
  function openRecovery() {
    setRunFiles(null);
    setRecoveryPanel(true); setSessionPanel(false); setDeliveryPanel(false);
    deliveryReturnsToSession.current = false;
    setAgentPanel(null); setRestOpen(false); setForm(null); setFocus(null); setMenuOpen(false);
  }
  function recoverRunFiles(target:RunFileTarget) {
    if (!sessionPanel || target.work_id!==workRef.current?.id) return;
    setRunFiles(target); setRecoveryPanel(true);
  }
  function closeRecovery() {
    setRecoveryPanel(false);
    if (runFiles && runFiles.work_id===workRef.current?.id) {
      setRunFiles(null);
      return;
    }
    requestAnimationFrame(() => menuButton.current?.focus());
  }
  const agentOpener = useRef<HTMLElement | null>(null);
  function openAgents(selected?: string) { setAppearancePanel(null); agentOpener.current = document.activeElement as HTMLElement | null; setRecoveryPanel(false); setAgentPanel({ selected }); }
  function closeAgents() { setAgentPanel(null); requestAnimationFrame(() => agentOpener.current?.focus()); }
  const [board, setBoard] = useState<Board | null>(null); const boardRef = useRef<Board | null>(null);
  const [status, setStatus] = useState(''); const [error, setError] = useState('');
  const [loading, setLoading] = useState(true); const [busy, setBusy] = useState(false);
  const [form, setForm] = useState<'work' | 'artifact' | 'task' | null>(null);
  const formOpener = useRef<HTMLElement | null>(null);
  const commandBar = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState({ title: '', owner: '', body: '', artifact: '' });
  const [stageParents, setStageParents] = useState<string[]>([]);
  const stageCommand = useRef<{key:string; request_id:string} | null>(null);
  const [focus, setFocus] = useState<string | null>(null); const [requirementVersion, setRequirementVersion] = useState(1);
  const readingOpener = useRef<HTMLElement | null>(null);
  const readerOffsets = useRef(new Map<string, number>());
  const comparisonOpener = useRef<HTMLButtonElement | null>(null);
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const comparisonReturn = useRef<string | null>(null);
  const comparing = comparison && comparison.workId === work?.id && key(comparison.primary) === focus ? comparison : null;
  const readerCovered = sessionPanel || deliveryPanel;
  function leaveReader() {
    setComparison(null);
    if (comparing?.fromReader) return;
    setFocus(null);
  }
  useEffect(() => {
    if (!comparison && focus && comparisonOpener.current) {
      comparisonOpener.current.focus({ preventScroll: true });
    }
    if (!comparison) comparisonOpener.current = null;
  }, [comparison, focus]);
  const overlay = useRef<HTMLDivElement>(null);
  const surfaceOpener = useRef<{ id: string; origin: 'space' | 'desk' } | null>(null);
  const spaceSurface = useRef<HTMLDivElement>(null);
  const spaceScroll = useRef(0);
  const [deskContents, setDeskContents] = useState({ open: true, allTasks: false, allArtifacts: false });
  const surfaceReturn = useRef(false);
  const spaceEntry = useRef<HTMLButtonElement>(null);
  const cardToLocate = useRef<CardLocation | null>(null);
  const [locatedId, setLocatedId] = useState<string | null>(null);
  const libraryButton = useRef<HTMLButtonElement>(null);
  const [navOpen, setNavOpen] = useState(false);
  const navButton = useRef<HTMLButtonElement>(null);
  const sidebarId = useId();
  const [sidebarHidden, setSidebarHidden] = useState(false);
  const [hover, setHover] = useState<string | null>(null);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const [relationshipsOpen, setRelationshipsOpen] = useState(false);
  const relationToggle = useRef<HTMLButtonElement>(null);
  const relationsId = useId();
  const [relationLimit, setRelationLimit] = useState(12);
  const [menuOpen, setMenuOpen] = useState(false);
  const [restOpen, setRestOpen] = useState(false);
  const sessions = useRef(new Map<string, Session>()); const mounted = useRef(true);
  const request = useRef<{ signature: string; id: string } | null>(null);
  const canvas = useRef<HTMLDivElement>(null); const loadSequence = useRef(0);
  const fitOnBoardOpen = useRef(false);
  const message = (err: unknown) => err instanceof ApiActionError ?
    (err.reasonCode === 'WORK_REVISION_CONFLICT' ? t.conflict : err.reasonCode === 'WORK_CONTENT_SENSITIVE' ? t.sensitive : `${t.failed} ${err.reasonCode ?? ''}`) : t.failed;

  const publishStatus = useCallback((session: Session) => {
    if (mounted.current && workRef.current?.id === session.id && sessions.current.get(session.id) === session) setStatus(session.status);
  }, []);
  const saveView = useCallback((session?: Session) => {
    const target = session ?? (workRef.current && sessions.current.get(workRef.current.id));
    if (!target || !target.hydrated || target.saving || target.blocked || target.saved === target.edits) return target?.saving ?? Promise.resolve();
    target.status = 'saving'; publishStatus(target);
    const run = async () => {
      try {
        while (target.saved !== target.edits) {
          if (!target.hydrated || target.revision === null) return;
          const command = target.pending ?? { request_id: crypto.randomUUID(), expected_revision: target.revision,
            state: target.board, edit: target.edits };
          target.pending = command;
          const { edit, ...payload } = command;
          const result = await client.post<{ revision: number }>(`/api/v1/works/${target.id}/view`, payload);
          target.revision = result.revision; target.saved = edit; target.pending = null;
        }
        target.status = 'saved'; publishStatus(target);
      } catch (err) {
        target.status = err instanceof ApiActionError && err.reasonCode === 'WORK_VIEW_CONFLICT' ? 'conflict' : 'failed';
        target.blocked = target.status === 'conflict'; publishStatus(target);
      } finally { target.saving = null; }
    };
    target.saving = run(); return target.saving;
  }, [client, publishStatus]);

  function changeBoard(next: Board) {
    const session = workRef.current && sessions.current.get(workRef.current.id); if (!session?.hydrated) return;
    session.board = next; session.edits += 1; boardRef.current = next; setBoard(next);
    if (!session.blocked) { session.status = 'dirty'; setStatus('dirty'); }
  }
  function updateCard(id: string, values: Partial<Card>) {
    const current = boardRef.current; if (!current) return;
    changeBoard({ ...current, cards: current.cards.map(card => key(card) === id ? { ...card, ...values } : card) });
  }
  async function list(append = false) {
    const result = await client.get<{ items: Summary[] }>(`/api/v1/works?limit=50&offset=${append ? items.length : 0}`);
    if (!Array.isArray(result.items)) throw new Error('WORK_LIST_INVALID');
    setItems(old => append ? [...old, ...result.items] : result.items); setMore(result.items.length === 50);
  }
  async function openWork(id: string, target?: InboxEntry) {
    inboxTarget.current = target ?? null;
    setPlanOpener(null); setTeamOpener(null);
    setLocatedId(null);
    cardToLocate.current = null; surfaceOpener.current = null; surfaceReturn.current = false; comparisonReturn.current = null;
    fitOnBoardOpen.current = false;
    const previous = workRef.current && sessions.current.get(workRef.current.id);
    if (previous && previous.id !== id) void saveView(previous);
    const seq = ++loadSequence.current; setLoading(true); setError('');
    if (workRef.current?.id !== id) {
      spaceScroll.current = 0;
      setDeskContents({ open: true, allTasks: false, allArtifacts: false });
      setAppearancePanel(null); setFocus(null); setLibraryOpen(false); setRelationshipsOpen(false); setRelationLimit(12);
      setMenuOpen(false); setRestOpen(false); setAgentPanel(null); setSessionPanel(false); setDeliveryPanel(false);
      setDeliveryOutput(null); setRecoveryPanel(false); setRunFiles(null); setLinksPanel(false); setEditor(null); setHover(null);
      setExecutionTarget(null); setTimelineOpen(false); deliveryReturnsToSession.current = false;
    }
    const cached = sessions.current.get(id);
    const preserve = cached && (cached.edits !== cached.saved || cached.pending || cached.saving || cached.blocked);
    // Start both reads now. Optional layout latency must not delay Work facts,
    // and a rejected layout read must not become an unhandled promise meanwhile.
    const viewRead = preserve ? null : readWorkOnce<View>(client, `/api/v1/works/${id}/view`)
      .then(value => ({ ok: true as const, value }), () => ({ ok: false as const }));
    try {
      const detail = await readWorkOnce<Work>(client, `/api/v1/works/${id}`);
      if (seq !== loadSequence.current || !mounted.current) return;
      if (detail.id !== id || !Array.isArray(detail.tasks) || !Array.isArray(detail.artifacts)) throw new Error('WORK_DETAIL_INVALID');
      workRef.current = detail; setWork(detail); setRequirementVersion(detail.requirement_version);
      let session = cached;
      if (!session) {
        session = { id, board: withSpace(initialBoard(id, detail.requirement_version), detail), revision: null, hydrated: false,
          edits: 0, saved: 0, pending: null, saving: null, status: 'loading', blocked: false };
        sessions.current.set(id, session);
      } else if (!session.hydrated) session.status = 'loading';
      const startingEdits = session.edits;
      boardRef.current = session.board; setBoard(session.board); setStatus(session.status); setLoading(false);
      const url = new URL(location.href); url.searchParams.set('work', id); history.replaceState(null, '', url);
      if (!viewRead) {
        const selected = session.selectedCard;
        if (session.hydrated && selected && session.board.cards.some(card => key(card) === selected && hasCardContent(detail, card))) {
          setLocatedId(selected);
        }
        return;
      }
      // The caller may finish a confirmed form once Work facts are available;
      // layout hydration continues independently and remains generation-fenced.
      void viewRead.then(result => {
        if (seq !== loadSequence.current || !mounted.current || workRef.current?.id !== id) return;
        const current = sessions.current.get(id);
        if (current !== session || current.edits !== startingEdits || current.pending || current.saving || current.blocked) return;
        if (!result.ok || !Number.isSafeInteger(result.value.revision) || result.value.revision < 0) {
          if (!current.hydrated) { current.status = 'unavailable'; setStatus(current.status); }
          setError(t.failed); return;
        }
        const view = result.value;
        const loadedWork = workRef.current;
        let next: Board;
        try {
          if (view.state && (!Array.isArray(view.state.cards) || !view.state.viewport ||
            ![view.state.viewport.x, view.state.viewport.y, view.state.viewport.zoom].every(Number.isFinite) ||
            view.state.space && !Array.isArray(view.state.space.nodes))) throw new Error('WORK_VIEW_INVALID');
          next = withSpace(view.state ?? initialBoard(id, loadedWork.requirement_version), loadedWork);
        } catch {
          if (!current.hydrated) { current.status = 'unavailable'; setStatus(current.status); }
          setError(t.failed); return;
        }
        // Derived relation nodes are a read projection, not a user edit.
        // Existing saved layouts must not schedule writes merely on opening.
        const dirty = !view.state;
        current.board = next; current.revision = view.revision; current.hydrated = true;
        current.edits = dirty ? startingEdits + 1 : startingEdits; current.status = dirty ? 'dirty' : 'saved';
        boardRef.current = next; setBoard(next); setStatus(current.status);
        const selected = current.selectedCard ?? lastSelectedCard(id);
        if (selected && view.state?.cards.some(card => key(card) === selected && hasCardContent(loadedWork, card))) {
          current.selectedCard = selected;
          setLocatedId(selected);
        }
      }).catch(() => {
        if (seq !== loadSequence.current || !mounted.current || workRef.current?.id !== id) return;
        if (!session.hydrated) { session.status = 'unavailable'; setStatus(session.status); }
        setError(t.failed);
      });
    } catch (err) { if (seq === loadSequence.current && mounted.current) {
      workRef.current = null; boardRef.current = null; setWork(null); setBoard(null); setError(message(err));
      const url = new URL(location.href); url.searchParams.delete('work'); history.replaceState(null, '', url);
      // Only this active Work generation controls the content loading state.
      // Sidebar recovery can finish later, including after another Work opens.
      setLoading(false); void list().catch(() => {});
    } }
  }

  useEffect(() => {
    mounted.current = true;
    const selected = new URLSearchParams(location.search).get('work');
    if (selected) { void openWork(selected); void list().catch(() => {}); }
    else void list().catch(() => setError(t.failed)).finally(() => setLoading(false));
    return () => { mounted.current = false; loadSequence.current += 1; for (const session of sessions.current.values()) void saveView(session); };
  }, [client]); // Locale changes do not discard an active editing session.
  useEffect(() => { if (!board || status !== 'dirty') return; const timer = setTimeout(() => void saveView(), 500); return () => clearTimeout(timer); }, [board, status, saveView]);
  useEffect(() => { if (!visible) setRestOpen(false); }, [visible]);
  useEffect(() => {
    if (!visible || !restOpen || agentPanel || appearancePanel) return;
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.preventDefault(); setRestOpen(false); } };
    document.addEventListener('keydown', escape); return () => document.removeEventListener('keydown', escape);
  }, [visible, restOpen, agentPanel, appearancePanel]);
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => { if ([...sessions.current.values()].some(s => s.saved !== s.edits) || form || editor || linksPanel || appearances.hasPending) { e.preventDefault(); e.returnValue = ''; } };
    window.addEventListener('beforeunload', warn); return () => window.removeEventListener('beforeunload', warn);
  }, [form, editor, linksPanel, appearances.hasPending]);
  useEffect(() => { onUnsavedChange?.([...sessions.current.values()].some(s => s.saved !== s.edits) || form !== null || editor !== null || linksPanel || appearances.hasPending); }, [status, form, editor, linksPanel, onUnsavedChange, appearances.hasPending]);
  useEffect(() => {
    if (!visible || readerCovered || (!form && !focus)) return;
    const keyboard = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) { e.preventDefault(); if (focus) leaveReader(); else closeForm(); }
      if (e.key !== 'Tab' || !overlay.current) return;
      const candidates = overlay.current.querySelectorAll<HTMLElement>(
        'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], summary, [tabindex="0"]',
      );
      const nodes = Array.from(candidates).filter(node => !node.closest('[inert], [hidden]') &&
        (typeof node.checkVisibility !== 'function' || node.checkVisibility({ checkVisibilityCSS: true })));
      const first = nodes[0], last = nodes[nodes.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
      if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
    };
    document.addEventListener('keydown', keyboard);
    return () => { document.removeEventListener('keydown', keyboard); };
  }, [form, focus, busy, visible, comparing, readerCovered]);
  useEffect(() => {
    if (focus) return;
    const opener = readingOpener.current;
    const backToCard = comparisonReturn.current;
    readingOpener.current = null;
    comparisonReturn.current = null;
    if (editor || agentPanel) return;
    if (opener?.isConnected) opener.focus({ preventScroll: true });
    else if (backToCard) {
      const item = Array.from(canvas.current?.querySelectorAll<HTMLElement>('[data-card]') ?? [])
        .find(node => node.dataset.card === backToCard);
      item?.querySelector('button')?.focus({ preventScroll: true });
    }
  }, [focus, editor, agentPanel]);
  function closeLibrary() { setLibraryOpen(false); libraryButton.current?.focus({ preventScroll: true }); }
  function closeNav() { setNavOpen(false); navButton.current?.focus({ preventScroll: true }); }
  useEffect(() => {
    if (!visible || editor || linksPanel || form || focus || restOpen || agentPanel || sessionPanel || timelineOpen || deliveryPanel || recoveryPanel || appearancePanel) return;
    const keyboard = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      if (!work && !navOpen) return;
      e.preventDefault();
      if (navOpen) closeNav();
      else if (libraryOpen) closeLibrary();
      else if (menuOpen) setMenuOpen(false);
      else if (boardRef.current?.surface === 'board') returnToSpace();
      else if (relationshipsOpen) { setRelationshipsOpen(false); setHover(null); relationToggle.current?.focus(); }
      else void back();
    };
    document.addEventListener('keydown', keyboard); return () => document.removeEventListener('keydown', keyboard);
  }, [work, form, focus, visible, restOpen, libraryOpen, menuOpen, navOpen, agentPanel, sessionPanel, timelineOpen, deliveryPanel, recoveryPanel, appearancePanel, editor, linksPanel, relationshipsOpen]);
  function addCard(kind: Card['kind'], ref: string, version: number | null, locate = true) {
    const current = boardRef.current; if (!current) return null;
    const existing = current.cards.find(card => card.kind === kind && card.ref_id === ref && card.version === version);
    if (!existing && current.cards.length >= 40) {
      setError(locale === 'zh-CN' ? '工作台已打开 40 张卡片，请先关闭一张。' : 'The workbench has 40 open cards. Close one to add another.');
      return null;
    }
    const x = current.cards.length ? bound(Math.max(...current.cards.map(card => card.x + card.width)) + 36, -100000, 100000) : 0;
    const y = current.cards.length ? Math.min(...current.cards.map(card => card.y)) : 0;
    const card = existing ?? { kind, ref_id: ref, version, x, y, width: kind === 'task' ? 320 : 400, height: kind === 'task' ? 260 : 430, scroll: 0 };
    if (!existing) changeBoard({ ...current, cards: [...current.cards, card], viewport: current.cards.length ? current.viewport : { x: 24, y: 24, zoom: 1 } });
    if (locate) queueCardLocation(key(card));
    return card;
  }
  function revealCard({ id, framePair }: CardLocation) {
    const b = boardRef.current, el = canvas.current, card = b?.cards.find(item => key(item) === id);
    if (!b || !el || !card) return false;
    const item = Array.from(el.querySelectorAll<HTMLElement>('[data-card]')).find(node => node.dataset.card === id);
    if (!item) return false;
    if (getComputedStyle(el).getPropertyValue('--work-board-stack').trim() === '1') {
      if (item.dataset.current !== 'true') return false;
      el.scrollTop = 0;
    } else {
      const width = el.clientWidth || el.getBoundingClientRect().width;
      const detail = workRef.current;
      const pair = framePair && b.cards.length === 2 && detail && b.cards.every(item => hasCardContent(detail, item))
        ? frameTwoCards(b.cards, width, el.clientHeight || el.getBoundingClientRect().height, b.viewport.zoom)
        : null;
      if (pair) changeBoard({ ...b, viewport: pair });
      else if (width > 0) {
        const zoom = bound(Math.min(b.viewport.zoom, (width - 40) / card.width), .25, 2);
        changeBoard({ ...b, viewport: { zoom, x: bound(width / 2 - (card.x + card.width / 2) * zoom, -100000, 100000), y: bound(20 - card.y * zoom, -100000, 100000) } });
      }
    }
    item.querySelector('button')?.focus({ preventScroll: true });
    return true;
  }
  function selectCard(card: Card) {
    const selected = key(card);
    setLocatedId(selected);
    const workId = workRef.current?.id;
    if (!workId) return;
    const session = sessions.current.get(workId);
    if (session) session.selectedCard = selected;
    recordSelectedCard(workId, selected);
  }
  function queueCardLocation(id: string, framePair = false) {
    const card = boardRef.current?.cards.find(item => key(item) === id);
    if (!card) return;
    selectCard(card);
    const location = { id, framePair };
    cardToLocate.current = location;
    if (revealCard(location)) cardToLocate.current = null;
  }
  function openRelated(kind: Card['kind'], ref: string, version: number | null) {
    if (canvas.current && getComputedStyle(canvas.current).getPropertyValue('--work-board-stack').trim() === '1') setLibraryOpen(false);
    addCard(kind, ref, version);
  }
  function zoom(factor: number, px?: number, py?: number) {
    const b = boardRef.current; if (!b) return;
    const x = px ?? (canvas.current?.clientWidth ?? 900) / 2; const y = py ?? 240;
    const z = bound(b.viewport.zoom * factor, .25, 2); const ratio = z / b.viewport.zoom;
    changeBoard({ ...b, viewport: { x: bound(x - (x - b.viewport.x) * ratio, -100000, 100000),
      y: bound(y - (y - b.viewport.y) * ratio, -100000, 100000), zoom: z } });
  }
  function fit() {
    const b = boardRef.current; if (!b?.cards.length || !canvas.current) return;
    const left = Math.min(...b.cards.map(c => c.x)); const top = Math.min(...b.cards.map(c => c.y));
    const width = Math.max(...b.cards.map(c => c.x + c.width)) - left;
    const height = Math.max(...b.cards.map(c => c.y + c.height)) - top;
    const z = bound(Math.min((canvas.current.clientWidth - 48) / width, (canvas.current.clientHeight - 48) / height, 1), .25, 2);
    changeBoard({ ...b, viewport: { x: 24 - left * z, y: 24 - top * z, zoom: z } });
  }
  useEffect(() => { if (board?.surface === 'board' && fitOnBoardOpen.current && canvas.current) {
    fitOnBoardOpen.current = false; fit();
  } }, [board]);
  useLayoutEffect(() => {
    if (board?.surface === 'board' && cardToLocate.current && revealCard(cardToLocate.current)) cardToLocate.current = null;
  }, [board, locatedId, deliveryPanel, sessionPanel]);
  useEffect(() => {
    if (board?.surface === 'space' && surfaceReturn.current) {
      surfaceReturn.current = false;
      const original = surfaceOpener.current;
      if (spaceSurface.current) spaceSurface.current.scrollTop = spaceScroll.current;
      const opener = original && Array.from(spaceSurface.current?.querySelectorAll<HTMLButtonElement>(original.origin === 'desk' ? '[data-desk-card]' : '[data-node]') ?? [])
        .find(node => (node.dataset.deskCard ?? node.dataset.node) === original.id);
      (opener ?? spaceEntry.current)?.focus({ preventScroll: true });
    }
  }, [board, locatedId, deliveryPanel, sessionPanel]);
  useEffect(() => {
    const el = canvas.current; if (!el) return;
    const wheel = (e: WheelEvent) => {
      if (getComputedStyle(el).getPropertyValue('--work-board-stack').trim() === '1' ||
        (e.target as Element).closest('.work-card') && !e.ctrlKey && !e.metaKey) return;
      e.preventDefault(); const r = el.getBoundingClientRect(); zoom(Math.exp(-e.deltaY * .001), e.clientX - r.left, e.clientY - r.top);
    };
    el.addEventListener('wheel', wheel, { passive: false }); return () => el.removeEventListener('wheel', wheel);
  }, [work, loading, board?.surface]);
  const drag = useRef<{ x: number; y: number; startX: number; startY: number; card?: Card; resize?: boolean } | null>(null);
  function startDrag(e: PointerEvent, card?: Card, resize = false) {
    if (e.button !== 0 || !boardRef.current || !canvas.current ||
      getComputedStyle(canvas.current).getPropertyValue('--work-board-stack').trim() === '1' ||
      (!resize && (e.target as Element).closest('button'))) return;
    if (!card && (e.target as Element).closest('.work-card')) return;
    e.preventDefault(); e.stopPropagation(); e.currentTarget.setPointerCapture(e.pointerId);
    const v = boardRef.current!.viewport;
    drag.current = { x: e.clientX, y: e.clientY, startX: v.x, startY: v.y, card, resize };
  }
  function move(e: PointerEvent) {
    const d = drag.current; const b = boardRef.current; if (!d || !b) return;
    const dx = e.clientX - d.x; const dy = e.clientY - d.y;
    if (d.card) updateCard(key(d.card), d.resize ? { width: bound(d.card.width + dx / b.viewport.zoom, 300, 1400), height: bound(d.card.height + dy / b.viewport.zoom, 220, 1400) } :
      { x: bound(d.card.x + dx / b.viewport.zoom, -100000, 100000), y: bound(d.card.y + dy / b.viewport.zoom, -100000, 100000) });
    else changeBoard({ ...b, viewport: { ...b.viewport, x: bound(d.startX + dx, -100000, 100000), y: bound(d.startY + dy, -100000, 100000) } });
  }
  async function submit(e: FormEvent) {
    e.preventDefault(); if (busy) return; setBusy(true); setError('');
    const submittedWorkId = workRef.current?.id;
    const path = form === 'work' ? '/api/v1/works' : `/api/v1/works/${work!.id}/${form === 'task' ? 'tasks' : 'artifacts'}`;
    const fields = form === 'work' ? { title: draft.title, owner: draft.owner, requirement: draft.body } : form === 'task' ?
      { expected_revision: work!.revision, title: draft.title, body: draft.body, assignee: draft.owner || null,
        ...(stageParents.length ? {depends_on:stageParents} : {}) } :
      { expected_revision: work!.revision, title: draft.title, body: draft.body, requirement_version: work!.requirement_version, artifact_id: draft.artifact || null };
    const signature = JSON.stringify([path, fields]);
    if (request.current?.signature !== signature) request.current = { signature, id: crypto.randomUUID() };
    try {
      const result = await client.post<{ work_id: string; artifact_id?: string; task_id?: string; version?: number }>(path, { ...fields, request_id: request.current.id });
      if (form === 'work') { await openWork(result.work_id); void list().catch(() => {}); }
      else {
        const detail = await client.get<Work>(`/api/v1/works/${result.work_id}`);
        if (workRef.current?.id === submittedWorkId) {
          workRef.current = detail; setWork(detail);
          if (boardRef.current) changeBoard(withSpace(boardRef.current, detail));
          if (result.artifact_id) addCard('artifact', result.artifact_id, result.version!);
          if (result.task_id) addCard('task', result.task_id, null);
        }
      }
      setForm(null); setDraft({ title: '', owner: '', body: '', artifact: '' }); request.current = null;
    } catch (err) { setError(message(err)); }
    finally { setBusy(false); }
  }
  function back() {
    inboxTarget.current = null;
    setTimelineOpen(false);
    const session = workRef.current && sessions.current.get(workRef.current.id);
    if (session) void saveView(session);
    ++loadSequence.current;
    workRef.current = null; setWork(null); setBoard(null); boardRef.current = null;
    setAppearancePanel(null); setFocus(null); setLibraryOpen(false); setMenuOpen(false); setRelationshipsOpen(false); setRestOpen(false); setAgentPanel(null); setSessionPanel(false); setDeliveryPanel(false); setDeliveryOutput(null);
    const url = new URL(location.href); url.searchParams.delete('work'); history.replaceState(null, '', url);
    setLoading(true); void list().catch(() => setError(t.failed)).finally(() => setLoading(false));
  }
  function returnToSpace() {
    const current = boardRef.current; if (!current || current.surface === 'space') return;
    surfaceReturn.current = true; setLibraryOpen(false); setHover(null);
    changeBoard({ ...current, surface: 'space' });
  }
  function continueBoard() {
    const current = boardRef.current; if (!current || !workRef.current) return;
    if (current.surface === 'board' && current.cards.length) return;
    if (spaceSurface.current) spaceScroll.current = spaceSurface.current.scrollTop;
    surfaceOpener.current = null;
    if (!current.cards.length) {
      const detail = workRef.current;
      const latest = [...detail.artifacts].sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? '') || b.version - a.version).slice(0, 1);
      const cards: Card[] = [initialBoard(detail.id, detail.requirement_version).cards[0], ...latest.map((a, index) => ({
        kind: 'artifact' as const, ref_id: a.id, version: a.version, x: 440 + index * 440, y: 0, width: 400, height: 430, scroll: 0 }))];
      fitOnBoardOpen.current = true;
      changeBoard({ ...current, surface: 'board', cards, viewport: { x: 24, y: 24, zoom: 1 } });
    } else changeBoard({ ...current, surface: 'board' });
  }
  const layoutReady = Boolean(work && sessions.current.get(work.id)?.hydrated);
  const active = board?.cards.find(c => key(c) === focus) ?? comparing?.primary;
  const locatedCard = board?.cards.find(card => key(card) === locatedId) ??
    board?.cards.find(card => work && hasCardContent(work, card)) ?? board?.cards[0];
  const locatedKey = locatedCard ? key(locatedCard) : '';
  const space = board?.space; const inSpace = board?.surface !== 'board';
  const taskNodes = space?.nodes.filter(node => node.kind === 'task') ?? [];
  const artifactNodes = space?.nodes.filter(node => node.kind === 'artifact') ?? [];
  const taskLimit = Math.max(relationLimit / 2, relationLimit - artifactNodes.length);
  const artifactLimit = Math.max(relationLimit / 2, relationLimit - taskNodes.length);
  const visibleRelated = relationshipsOpen ? [...taskNodes.slice(0, taskLimit), ...artifactNodes.slice(0, artifactLimit)] : [];
  const requirementByVersion = new Map(space?.nodes.filter(node => node.kind === 'requirement').map(node => [node.version, node]));
  const artifactByKey = new Map(work?.artifacts.map(artifact => [`artifact:${artifact.id}:${artifact.version}`, artifact]));
  const visibleVersions = new Set(visibleRelated.flatMap(node => {
    const artifact = artifactByKey.get(key(node));
    return artifact ? [artifact.requirement_version] : [];
  }));
  if (work) visibleVersions.add(work.requirement_version);
  const visibleRequirements = work && relationshipsOpen ? [...visibleVersions].map((version, index) =>
    requirementByVersion.get(version) ?? historicalRequirement(work.id, version, index)) : [];
  const visibleNodes = [...visibleRequirements, ...visibleRelated];
  const visibleByKey = new Map(visibleNodes.map(node => [key(node), node]));
  // Agents sit just outside the tasks they carry; unlinked agents wait above the core.
  const agentNodes = relationshipsOpen ? agents.items.slice(0, 4).reduce<{ agent: WorkAgent; x: number; y: number }[]>((placed, agent, index) => {
    const linked = visibleRelated.filter(node => node.kind === 'task' && agent.task_ids?.includes(node.ref_id));
    let x = linked.length ? Math.min(...linked.map(node => node.x)) - 330 : (index % 2 ? 1 : -1) * 120;
    let y = linked.length ? linked.reduce((sum, node) => sum + node.y, 0) / linked.length : -360;
    while (placed.some(other => Math.abs(other.x - x) < 150 && Math.abs(other.y - y) < 150)) y += 160;
    return [...placed, { agent, x: Math.round(x), y: Math.round(y) }];
  }, []) : [];
  type MapEdge = { from:string; to:string; kind:'requirement'|'dependency'|'output' };
  const edges: MapEdge[] = [];
  for (const node of visibleRelated) {
    const version = node.kind === 'artifact' ? artifactByKey.get(key(node))?.requirement_version : work?.requirement_version;
    const origin = visibleRequirements.find(other => other.version === version);
    if (origin) edges.push({from:key(origin), to:key(node), kind:'requirement'});
    if (node.kind === 'task') {
      const task = work?.tasks.find(item => item.id === node.ref_id);
      for (const id of task?.depends_on ?? []) {
        const from = `task:${id}:`;
        if (visibleByKey.has(from)) edges.push({from, to:key(node), kind:'dependency'});
      }
    } else {
      const id = artifactByKey.get(key(node))?.source_task_id;
      const from = `task:${id}:`;
      if (id && visibleByKey.has(from)) edges.push({from, to:key(node), kind:'output'});
    }
  }
  const relationLabel = { requirement: t.requirement, dependency: locale === 'zh-CN' ? '前置任务' : 'Prerequisite',
    output: locale === 'zh-CN' ? '任务产出' : 'Task output' };
  const agentEdges = agentNodes.flatMap(node => (node.agent.task_ids ?? []).map(id => [`agent:${node.agent.agent_id}`, `task:${id}:`] as const));
  const highlighted = hover ? new Set([hover, ...[...edges.map(edge => [edge.from,edge.to]), ...agentEdges]
    .flatMap(([a, b]) => a === hover ? [b] : b === hover ? [a] : [])]) : null;
  function showOnBoard(node: Pick<SpaceNode, 'kind' | 'ref_id' | 'version'>, locate = true, origin: 'space' | 'desk' = 'space', opener = key(node)) {
    const enteringBoard = boardRef.current?.surface !== 'board';
    const card = addCard(node.kind, node.ref_id, node.version, false), current = boardRef.current;
    if (!current || !card) return;
    if (locate) queueCardLocation(key(card), enteringBoard);
    if (enteringBoard) {
      if (spaceSurface.current) spaceScroll.current = spaceSurface.current.scrollTop;
      surfaceOpener.current = { id: opener, origin };
      changeBoard({ ...current, surface: 'board' });
    }
    setHover(null);
  }
  // Only consume the selected action after its Work is current. Run and
  // delivery controls must remain usable even when a layout read failed.
  useEffect(() => {
    const row = inboxTarget.current;
    if (!row || !work || loading || !visible || row.work_id !== work.id) return;
    if (row.target === 'RUN' && row.run_id && row.session_id) {
      openSessions({sessionId: row.session_id, runId: row.run_id});
    } else if (row.target === 'DELIVERY') {
      openDelivery(null, row.submission_id);
    } else if (row.target !== 'WORK') {
      if (!layoutReady && status !== 'unavailable') return;
      if (row.target === 'ARTIFACT') {
        if (layoutReady && row.artifact_id && row.version &&
            work.artifacts.some(item => item.id===row.artifact_id && item.version===row.version)) {
          showOnBoard({ kind:'artifact', ref_id:row.artifact_id, version:row.version },true,'desk');
        } else if (layoutReady) {
          setError(locale==='zh-CN' ? '该版本无法打开，请核对当前成果。' : 'That version is unavailable. Check the current work.');
        }
      } else {
        if (!inSpace) returnToSpace();
        if (row.target==='TEAM') setTeamOpener({workId: work.id, nonce:1});
        else setPlanOpener(work.id);
      }
    }
    inboxTarget.current = null;
  }, [work?.id, loading, layoutReady, status, visible]);

  async function refreshDeliveryWork(id: string) {
    const sequence = loadSequence.current;
    try {
      const detail = await readWorkOnce<Work>(client,`/api/v1/works/${id}`);
      if (!mounted.current || workRef.current?.id !== id || detail.id !== id || sequence !== loadSequence.current || detail.revision < workRef.current.revision) return;
      workRef.current = detail; setWork(detail);
      // A background team receipt can add relationship nodes without editing the user's layout.
      const session = sessions.current.get(id);
      if (session?.hydrated && boardRef.current) {
        const next = withSpace(boardRef.current, detail);
        if (next.space?.nodes.length !== boardRef.current.space?.nodes.length) {
          session.board = next; boardRef.current = next; setBoard(next);
        }
      }
    } catch (err) { if (mounted.current && workRef.current?.id === id && sequence === loadSequence.current) setError(message(err)); }
  }
  function compareOnBoard(kind: 'artifact' | 'requirement', refId: string, version: number) {
    if (focus) {
      setComparison(null); setFocus(null); readingOpener.current = null;
    }
    showOnBoard({ kind, ref_id: refId, version }, false);
    const current = boardRef.current, card = current?.cards.find(item => item.kind === kind && item.ref_id === refId && item.version === version);
    const width = (canvas.current ?? spaceSurface.current)?.clientWidth ?? window.innerWidth;
    const panelWidth = document.querySelector('.work-sessions, .work-delivery')?.getBoundingClientRect().width ?? 640;
    const available = width - panelWidth - 32;
    if (!current || !card) return;
    selectCard(card);
    if (available < 300) {
      if (deliveryPanel) { setDeliveryPanel(false); deliveryReturnsToSession.current = false; } else closeSessions();
      cardToLocate.current = { id: key(card), framePair: false };
      return;
    }
    const zoom = bound(Math.min(current.viewport.zoom, available / card.width), .25, 2);
    changeBoard({ ...current, viewport: { x: 12 - card.x * zoom, y: 24 - card.y * zoom, zoom } });
  }
  function compareRequirement(version: number) { compareOnBoard('requirement', work!.id, version); }

  function pairReview(reviewId: string, target: ReviewTarget, fromReader: boolean, opener?: HTMLButtonElement) {
    const current = boardRef.current, detail = workRef.current;
    if (!current || !detail || !sessions.current.get(detail.id)?.hydrated) return false;
    const frame = { x: 0, y: 0, width: 400, height: 430, scroll: 0 };
    const primary: Card = { ...frame, kind: 'review', ref_id: reviewId, version: null };
    const companion: Card = { ...frame, ...target };
    if (!hasCardContent(detail, companion)) return false;

    const existingPrimary = current.cards.find(card => key(card) === key(primary));
    const existingCompanion = current.cards.find(card => key(card) === key(companion));
    const missing = Number(!existingPrimary) + Number(!existingCompanion);
    const temporary = current.cards.length + missing > 40;
    const reviewCard = existingPrimary ?? (temporary ? primary : addCard('review', reviewId, null, false)!);
    const companionCard = existingCompanion ?? (temporary ? companion : addCard(target.kind, target.ref_id, target.version, false)!);

    if (!fromReader) {
      readingOpener.current = opener ?? null;
      if (!opener) comparisonReturn.current = temporary && !existingPrimary ? locatedKey : key(reviewCard);
      const latest = boardRef.current!;
      if (latest.surface !== 'board') {
        if (spaceSurface.current) spaceScroll.current = spaceSurface.current.scrollTop;
        surfaceOpener.current = null;
        changeBoard({ ...latest, surface: 'board' });
      }
      if (!temporary || existingPrimary) queueCardLocation(key(reviewCard), true);
    } else if (opener) comparisonOpener.current = opener;

    setComparison({ workId: detail.id, primary: reviewCard, companion: companionCard, fromReader, temporary });
    setFocus(key(reviewCard));
    return true;
  }

  async function openDeliveryReview(reviewId: string, submissionId: string, artifact: WorkArtifactRef | null, isCurrent: () => boolean) {
    const detail = workRef.current;
    if (!detail) return;
    const review = await readReviewContent(client, detail.id, reviewId);
    if (!isCurrent() || workRef.current?.id !== detail.id) return;
    if (review.submission_id !== submissionId) throw new ApiRequestError('Unexpected review submission');
    if (artifact ? !review.refs.artifacts.some(ref => ref.artifact_id === artifact.artifact_id && ref.version === artifact.version) : review.refs.artifacts.length) {
      throw new ApiRequestError('Review reference unavailable', 404);
    }
    const target: ReviewTarget = artifact
      ? { kind: 'artifact', ref_id: artifact.artifact_id, version: artifact.version }
      : { kind: 'requirement', ref_id: detail.id, version: review.requirement_version };
    if (!pairReview(reviewId, target, false)) throw new ApiRequestError('Review workspace unavailable');
    setDeliveryPanel(false);
    deliveryReturnsToSession.current = false;
  }

  function fitSpace() { const current = boardRef.current, el = spaceCanvas.current; if (!current?.space?.nodes.length || !el) return;
    if (!visibleNodes.length) return;
    const bounds = [...visibleNodes, ...agentNodes].map(node => {
      const kind = 'kind' in node ? node.kind : 'agent';
      const halfWidth = kind === 'requirement' ? 150 : kind === 'task' ? 115 : kind === 'artifact' ? 130 : 75;
      const halfHeight = kind === 'requirement' ? 43 : kind === 'task' ? 21 : kind === 'artifact' ? 18 : 75;
      return { left: node.x - halfWidth, right: node.x + halfWidth, top: node.y - halfHeight, bottom: node.y + halfHeight };
    });
    const left = Math.min(...bounds.map(n => n.left)), right = Math.max(...bounds.map(n => n.right));
    const top = Math.min(...bounds.map(n => n.top)), bottom = Math.max(...bounds.map(n => n.bottom));
    const zoom = bound(Math.min(Math.max(1, el.clientWidth - 32) / (right - left), Math.max(1, el.clientHeight - 32) / (bottom - top), 1.4), .25, 2);
    changeBoard({ ...current, space: { ...current.space, viewport: { x: -(left + right) / 2 * zoom, y: -(top + bottom) / 2 * zoom, zoom } } });
  }
  function spaceZoom(factor: number) { const current = boardRef.current; if (!current?.space) return;
    changeBoard({ ...current, space: { ...current.space, viewport: { ...current.space.viewport, zoom: bound(current.space.viewport.zoom * factor, .25, 2) } } }); }
  // First reveal of relations frames everything once; a viewport the user set is left alone.
  const fitOnReveal = useRef(false);
  useEffect(() => { if (relationshipsOpen && fitOnReveal.current) { fitOnReveal.current = false; fitSpace(); } }, [relationshipsOpen]);
  function toggleRelations() {
    const viewport = boardRef.current?.space?.viewport;
    fitOnReveal.current = !relationshipsOpen && viewport?.x === 0 && viewport.y === 0 && viewport.zoom === 1;
    setRelationshipsOpen(open => !open);
    setHover(null);
    if (!relationshipsOpen) requestAnimationFrame(() => spaceCanvas.current?.scrollIntoView?.({ block: 'nearest' }));
  }
  function moveSpaceByKey(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.target !== event.currentTarget) return;
    const current = boardRef.current;
    if (!current?.space) return;
    const { viewport } = current.space;
    const delta = ({ ArrowLeft: [36, 0], ArrowRight: [-36, 0], ArrowUp: [0, 36], ArrowDown: [0, -36] } as Record<string, number[]>)[event.key];
    if (delta) {
      event.preventDefault();
      changeBoard({ ...current, space: { ...current.space, viewport: { ...viewport, x: bound(viewport.x + delta[0], -100000, 100000), y: bound(viewport.y + delta[1], -100000, 100000) } } });
    } else if (event.key === '+' || event.key === '=') {
      event.preventDefault(); spaceZoom(1.2);
    } else if (event.key === '-') {
      event.preventDefault(); spaceZoom(1 / 1.2);
    } else if (event.key === 'Home') {
      event.preventDefault(); fitSpace();
    }
  }
  const spaceDrag = useRef<{ x: number; y: number; startX: number; startY: number; node?: SpaceNode; moved: boolean } | null>(null);
  const spaceCanvas = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = spaceCanvas.current; if (!el) return;
    const wheel = (e: WheelEvent) => { if (!relationshipsOpen) return; e.preventDefault(); const current = boardRef.current; if (!current?.space) return;
      const rect = el.getBoundingClientRect(), x = e.clientX - rect.left - rect.width / 2, y = e.clientY - rect.top - rect.height / 2;
      const old = current.space.viewport, z = bound(old.zoom * Math.exp(-e.deltaY * .001), .25, 2), ratio = z / old.zoom;
      changeBoard({ ...current, space: { ...current.space, viewport: { x: bound(x - (x - old.x) * ratio, -100000, 100000), y: bound(y - (y - old.y) * ratio, -100000, 100000), zoom: z } } });
    };
    el.addEventListener('wheel', wheel, { passive: false }); return () => el.removeEventListener('wheel', wheel);
  }, [work, board?.surface, relationshipsOpen, loading]);
  function spaceMove(e: PointerEvent) { const d = spaceDrag.current; const current = boardRef.current; if (!d || !current?.space) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y; if (Math.abs(dx) + Math.abs(dy) > 4) d.moved = true;
    if (!d.moved) return;
    const { viewport, nodes } = current.space;
    changeBoard({ ...current, space: d.node ? { viewport, nodes: nodes.map(n => key(n) === key(d.node!) ? { ...n, x: bound(d.startX + dx / viewport.zoom, -100000, 100000), y: bound(d.startY + dy / viewport.zoom, -100000, 100000) } : n) } :
      { nodes, viewport: { ...viewport, x: bound(d.startX + dx, -100000, 100000), y: bound(d.startY + dy, -100000, 100000) } } });
  }
  function spaceStart(e: PointerEvent, node?: SpaceNode) { if (!relationshipsOpen || e.button !== 0 || !boardRef.current?.space) return;
    e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId);
    if (node && e.currentTarget instanceof HTMLElement) e.currentTarget.focus({ preventScroll: true });
    const viewport = boardRef.current.space.viewport;
    spaceDrag.current = { x: e.clientX, y: e.clientY, startX: node?.x ?? viewport.x, startY: node?.y ?? viewport.y, node, moved: false };
  }
  const suppressSpaceClick = useRef(false);
  function spaceEnd(e: PointerEvent) { suppressSpaceClick.current = !!spaceDrag.current?.moved; spaceDrag.current = null; e.stopPropagation(); }
  const renderContent = (card: Card, reading = false, allowCompare = true) => {
    const bookmark = reading && allowCompare
      ? JSON.stringify([work!.id, key(card), card.kind === 'task' ? work!.revision : null])
      : null;
    const scrollPosition = bookmark ? readerOffsets.current.get(bookmark) ?? card.scroll : card.scroll;
    const linked = reading && card.kind === 'task' ? agents.items.filter(agent => agent.task_ids?.includes(card.ref_id)) : [];
    const context = reading && card.kind === 'task' && <div className="work-reader-context">
      <span>{locale === 'zh-CN' ? '关联智能体' : 'Linked agents'}</span>
      {linked.map(agent => <button key={agent.agent_id} className="work-quiet" onClick={() => { setFocus(null); openAgents(agent.agent_id); }}>{agentProgramName(agent)}</button>)}
      {!linked.length && !agents.loading && !agents.failed && <span className="work-reader-muted">{locale === 'zh-CN' ? '尚未关联' : 'None linked'}</span>}
      {!linked.length && (agents.loading || agents.failed) && <button className="work-quiet" onClick={() => { setFocus(null); openAgents(); }}>{t.agents}</button>}
    </div>;
    return <CardContent client={client} work={work!} card={card} reading={reading} readingContext={context} scrollPosition={scrollPosition}
      onOpenRun={(target, opener) => { selectCard(card); openSessions(target, opener); }}
      onCompare={card.kind !== 'artifact' || !allowCompare ? undefined : (version, opener) => {
        if (reading) comparisonOpener.current = opener;
        else readingOpener.current = opener;
        setComparison({ workId: work!.id, primary: card, companion: { ...card, kind: 'requirement', ref_id: work!.id, version, scroll: 0 }, fromReader: reading });
        selectCard(card);
        setFocus(key(card));
      }}
      onReviewRead={card.kind === 'review' ? recordReview : undefined}
      onReviewTarget={card.kind === 'review' && allowCompare ? (target, opener) => {
        if (!pairReview(card.ref_id, target, reading, opener)) setError(t.contentMissing);
      } : undefined}
      onScroll={scroll => {
        if (bookmark) {
          const offsets = readerOffsets.current;
          offsets.delete(bookmark);
          offsets.set(bookmark, scroll);
          if (offsets.size > 64) offsets.delete(offsets.keys().next().value as string);
        } else if (!reading) updateCard(key(card), { scroll });
      }} />;
  };
  const layoutLocked = busy || Boolean(editor || linksPanel || form || active || agentPanel || appearancePanel || restOpen || sessionPanel || timelineOpen || deliveryPanel || recoveryPanel);
  function openForm(kind: NonNullable<typeof form>, opener = document.activeElement as HTMLElement | null) {
    setStageParents([]);
    formOpener.current = opener;
    setForm(kind);
  }
  async function completeStage(taskId:string) {
    if (!work || busy) return;
    const key = [work.id,taskId,work.revision].join('/');
    if (stageCommand.current?.key !== key) stageCommand.current = {key,request_id:crypto.randomUUID()};
    setBusy(true); setError('');
    try {
      await client.post(`/api/v1/works/${work.id}/tasks/${taskId}/complete`, {
        request_id:stageCommand.current.request_id, expected_revision:work.revision,
      });
      await refreshDeliveryWork(work.id);
      stageCommand.current = null;
    } catch (err) { setError(message(err)); } finally { setBusy(false); }
  }
  function closeForm() { setForm(null); setError(''); }
  useEffect(() => {
    if (form || layoutLocked || !formOpener.current) return;
    const opener = formOpener.current;
    formOpener.current = null;
    if (!visible) return;
    const candidates = [opener, menuButton.current, navButton.current, commandBar.current?.querySelector<HTMLElement>('.work-menu-trigger')];
    for (const candidate of candidates) {
      if (!candidate?.isConnected || candidate.matches(':disabled') || !candidate.getClientRects().length) continue;
      candidate.focus({ preventScroll: true });
      if (document.activeElement === candidate) break;
    }
  }, [form, layoutLocked, visible]);
  const currentSurface = locale === 'zh-CN' ? (inSpace ? '关系空间' : '聚合工作台') : (inSpace ? 'Relationship space' : 'Workbench');
  const cardTitle = (card: Card) => card.kind === 'review' ? t.review : card.kind === 'requirement' ? t.requirement : card.kind === 'task' ?
    work?.tasks.find(task => task.id === card.ref_id)?.title ?? t.task : work?.artifacts.find(artifact => artifact.id === card.ref_id && artifact.version === card.version)?.title ?? t.artifact;
  function locatorTitle(card: Card) {
    if (card.kind !== 'review') return cardTitle(card);
    const review = knownReviews?.workId === work?.id ? knownReviews?.items.get(card.ref_id) : undefined;
    if (!review) return t.review;
    const decision = reviewDecisionLabel(review.decision, locale === 'zh-CN');
    const text = Array.from(workExcerpt(review.body)[0] ?? '');
    const excerpt = text.length > 36 ? text.slice(0, 36).join('') + '…' : text.join('');
    return [t.review, review.reviewer, decision, excerpt, reviewTimeLabel(review.created_at, locale)].filter(Boolean).join(' · ');
  }
  return <div className="work-layout" aria-hidden={!visible} data-nav-open={navOpen || undefined} data-sidebar-hidden={sidebarHidden || undefined}>
    <div className="work-command-bar" ref={commandBar}>
    <button type="button" className="work-mobile-works" ref={navButton} aria-expanded={navOpen} aria-controls={sidebarId} disabled={layoutLocked}
      onClick={() => { if (navOpen) closeNav(); else { setNavOpen(true); requestAnimationFrame(() => document.getElementById(sidebarId)?.querySelector('input')?.focus()); } }}><Icon name="library" size={16} />{t.title}</button>
    <button type="button" className="work-sidebar-toggle" aria-controls={sidebarId} aria-expanded={!sidebarHidden} disabled={layoutLocked}
      title={locale === 'zh-CN' ? '显示或隐藏侧栏' : 'Toggle sidebar'} aria-label={locale === 'zh-CN' ? '显示或隐藏侧栏' : 'Toggle sidebar'}
      onClick={() => setSidebarHidden(value => !value)}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65">
        <rect x="2.75" y="4" width="18.5" height="16" rx="3"/><path d="M9 4v16M5.5 8h1m-1 3h1"/></svg></button>
    <WorkMenuBar onNewWork={() => openForm('work')} disabled={layoutLocked}
      onDesktopReady={() => {
        if (!work && !loading && error) void list().then(() => {
          if (!workRef.current) setError('');
        }).catch(() => {});
      }}
      onSave={work && layoutReady && status !== 'conflict' && status !== 'saving' ? () => void saveView() : undefined}
      onAllWork={work ? back : undefined}
      onNewTask={work ? () => openForm('task') : undefined} onNewArtifact={work ? () => openForm('artifact') : undefined}
      onEditWork={work ? () => setEditor({ mode: 'work' }) : undefined}
      onReviseRequirement={work ? () => setEditor({ mode: 'requirement' }) : undefined}
      onEditTask={work?.tasks.length ? () => setEditor({ mode: 'task' }) : undefined}
      onSessions={work ? () => openSessions() : undefined} onDelivery={work ? () => openDelivery() : undefined}
      onRecovery={work ? openRecovery : undefined} onProtectionLinks={work ? () => setLinksPanel(true) : undefined}
      onAgents={work ? () => openAgents() : undefined} onAppearance={work ? () => openAppearance() : undefined}
      onBoard={work && layoutReady ? continueBoard : undefined} onSpace={work && layoutReady ? returnToSpace : undefined} on3d={work ? () => setRestOpen(true) : undefined} />
    </div>
    <div className="work-layout-content">
    {navOpen && <div className="work-mobile-shade" aria-hidden="true" onClick={closeNav} />}
    <WorkSidebar client={client} id={sidebarId} page="work" items={items} activeId={work?.id} onOpen={id => { if (navOpen) closeNav(); if (id !== work?.id) void openWork(id); }}
      onCreate={opener => { openForm('work', navOpen ? navButton.current : opener); setNavOpen(false); }} onNavigate={next => { if (navOpen) closeNav(); if (next === 'work') back(); else onNavigate?.(next); }}
      hasMore={more} onMore={() => void list(true).catch(() => setError(t.failed))}
      navigationLocked={layoutLocked} />
    <main className={`work-page ${restOpen ? 'is-resting' : ''} ${active && !readerCovered ? 'is-reading' : ''} ${agentPanel ? 'is-agents' : ''} ${appearancePanel ? 'is-appearance' : ''}`} aria-hidden={!visible}>
    {error && <div role="alert" className="work-error">{error} <button onClick={() => { if (work) void client.get<Work>(`/api/v1/works/${work.id}`).then(w => { workRef.current = w; setWork(w); setError(''); }).catch(() => setError(t.failed)); else void list().then(() => setError('')).catch(() => setError(t.failed)); }}>{t.reload}</button>{work && !layoutReady && status === 'unavailable' && <button onClick={() => void openWork(work.id)}>{locale === 'zh-CN' ? '重新读取现场' : 'Reload workspace'}</button>}</div>}
    {loading ? <div className="work-loading-state" role="status"><span className="work-loading-spinner" aria-hidden="true" /><p>{t.load}</p></div> : !work ? <>
      <WorkOverview items={items} more={more} onOpen={id => void openWork(id)} onCreate={opener => openForm('work', opener)}
        client={client} visible={visible && !form} onSelect={item => void openWork(item.work_id, item)}
        onMore={() => void list(true).catch(() => setError(t.failed))} />
    </> : <>
      <header className={`work-toolbar${inSpace ? ' is-desk-toolbar' : ''}`}><button className="work-back" onClick={back}><Icon name="back" />{t.back}</button><div className="work-heading"><span>{currentSurface}</span>{!inSpace && <h1 title={work.title}>{work.title}</h1>}</div>
        <WorkExecutionStatus key={work.id} client={client} workId={work.id} visible={visible} onOpen={openSessions}
          onActivity={(id,items)=>setWorkActivity(old => old?.id===id && JSON.stringify(old.items)===JSON.stringify(items) ? old : {id,items})}
          onRequirement={(version, revision) => {
            const current = workRef.current;
            if (current?.id === work.id && (current.requirement_version < version || current.revision < revision)) void refreshDeliveryWork(work.id);
          }} />
        <button ref={menuButton} className="work-icon-button" aria-label={t.actions} title={t.actions} aria-expanded={menuOpen} onClick={() => setMenuOpen(open => !open)}><Icon name="more" /></button>
        {menuOpen && <div className="work-menu" role="group" aria-label={t.actions}>
          <button aria-haspopup="dialog" disabled={layoutLocked} onClick={()=>openTimeline(menuButton.current)}>
            {locale==='zh-CN'?'协作记录':'Collaboration history'}
          </button>
          <button onClick={() => openSessions()}>{t.sessions}</button><button onClick={() => openDelivery()}>{t.delivery}</button><button onClick={openRecovery}>{t.recovery}</button><button onClick={() => { setRecoveryPanel(false); openForm('task', menuButton.current); setMenuOpen(false); }}>{t.newTask}</button><button onClick={() => { setRecoveryPanel(false); openForm('artifact', menuButton.current); setMenuOpen(false); }}>{t.newArtifact}</button></div>}</header>
      {!inSpace && <div className="work-tools"><button className="work-quiet" onClick={returnToSpace}><Icon name="back" />{t.returnSpace}</button><button className="work-quiet" ref={libraryButton} onClick={() => setLibraryOpen(open => !open)} aria-expanded={libraryOpen}><Icon name="library" />{t.addRelated}</button>
        {Boolean(board?.cards.length) && <select className="work-card-locator" aria-label={locale === 'zh-CN' ? '定位已打开的卡片' : 'Locate an open card'} value={locatedKey} onChange={event => queueCardLocation(event.target.value)}>
          <option value="" disabled>{locale === 'zh-CN' ? `${board!.cards.length} 张卡片` : `${board!.cards.length} open ${board!.cards.length === 1 ? 'card' : 'cards'}`}</option>
          {board!.cards.map(card => <option key={key(card)} value={key(card)}>{locatorTitle(card)}{card.version !== null ? ` · v${card.version}` : ''}</option>)}
        </select>}
        {locatedCard && locatedCard.kind !== 'requirement' && !work.tasks.some(t=>t.id===locatedCard.ref_id && t.stage?.team_id) && <button type="button" className="work-quiet" onClick={() => {
          assignObject({kind:locatedCard.kind as DispatchObject['kind'], id:locatedCard.ref_id, version:locatedCard.version ?? undefined, label:locatorTitle(locatedCard)});
          returnToSpace();
        }}>{locale === 'zh-CN' ? '交给 Agent' : 'Assign to an agent'}</button>}
        <div className="work-zoom"><button className="work-icon-button" aria-label={t.zoomOut} onClick={() => zoom(1 / 1.2)}><Icon name="minus" /></button><span>{Math.round((board?.viewport.zoom ?? 1) * 100)}%</span><button className="work-icon-button" aria-label={t.zoomIn} onClick={() => zoom(1.2)}><Icon name="plus" /></button><button className="work-quiet" onClick={fit}><Icon name="fit" />{t.fit}</button></div></div>}
      {inSpace && <div className="work-desk-surface" ref={spaceSurface}>
        <WorkDesk key={work.id} work={work} canOpen={layoutReady} contents={deskContents} onContents={setDeskContents}
          desktopClient={visible && !layoutLocked ? client : undefined}
          onAssign={assignObject}
          onTimeline={openTimeline} timelineDisabled={layoutLocked}
          onTeam={() => setTeamOpener(old=>({workId:work.id,nonce:(old?.nonce ?? 0)+1}))}
          team={currentTeam?.workId === work.id ? currentTeam.team : null}
          onAddStage={id => { openForm('task'); setStageParents([id]); }}
          onCompleteStage={id => void completeStage(id)}
          activity={workActivity?.id === work.id ? workActivity.items : undefined}
          participants={roster?.workId === work.id ? roster.items : undefined}
          outputs={work.artifacts.flatMap(a => a.source_task_id && a.source_run_id ?
            [{task_id:a.source_task_id, artifact_id:a.id, version:a.version, title:a.title, run_id:a.source_run_id}] : [])}
          onOpenRun={openSessions}
          onRelations={() => {
            if (!relationshipsOpen) toggleRelations();
            requestAnimationFrame(() => spaceCanvas.current?.focus());
          }}
          collaboration={<WorkDispatch client={client} workId={work.id} revision={work.revision} version={work.requirement_version}
            requirement={work.requirement} teamOpener={teamOpener?.workId === work.id ? teamOpener.nonce : undefined}
            revealPlan={planOpener===work.id}
            onTeamChange={(workId,team)=>{if (workId===workRef.current?.id)setCurrentTeam({workId,team});}}
            onOpenArtifact={(id,version) => showOnBoard({kind:'artifact',ref_id:id,version},true,'desk','artifact:'+id+':'+version)}
            onNewTask={() => openForm('task')} onParticipants={recordParticipants}
            tasks={work.tasks} artifacts={work.artifacts} visible={visible && !sessionPanel && !agentPanel && !restOpen && !deliveryPanel && !recoveryPanel && !form && !active}
            drafts={dispatchDrafts.current} opener={dispatchObject?.workId === work.id ? dispatchObject : null}
            onOpenRun={openSessions} onAgents={() => openAgents()} onManageSessions={()=>openSessions()} activity={workActivity?.id===work.id?workActivity.items:[]}
            onCreate={(taskId,fromSession,forTeam,forPlan) => { setSessionSetup({ workId:work.id, taskId, forTeam, forPlan, applicationId:fromSession?.application_id,
              storeId:fromSession?.store_id, scopeId:fromSession?.scope_id }); openSessions(undefined, document.activeElement as HTMLElement); }}
            onRevision={revision => { const current=workRef.current; if(current?.id===work.id && current.revision<revision) void refreshDeliveryWork(work.id); }} />}
          previewArtifact={(artifact, mode) => <CardContent client={client} work={work} reading={false} compactPreview excerpt={mode === 'excerpt'}
            card={{ kind: 'artifact', ref_id: artifact.id, version: artifact.version, x: 0, y: 0, width: 0, height: 0, scroll: 0 }}
            onScroll={() => {}} />}
          continueButton={spaceEntry} onContinue={continueBoard}
          onOpen={(node, opener) => showOnBoard(node, true, 'desk', opener)} onCreate={(kind, opener) => openForm(kind, opener)} />
        <section className="desk-map-section" aria-label={currentSurface}>
          <div className="desk-map-rail">
            <h2 className="desk-map-heading"><Icon name="link" size={16} />{locale === 'zh-CN' ? '关系图' : 'Relationship map'}
              <small><span>{t.taskCount(work.tasks.length)}</span><span aria-hidden="true"> · </span><span>{t.artifactCount(work.artifacts.length)}</span></small></h2>
            <button type="button" className="desk-map-toggle" ref={relationToggle} aria-controls={relationsId}
              aria-expanded={relationshipsOpen} onClick={toggleRelations} disabled={!layoutReady}>
              {relationshipsOpen ? t.hideRelations : t.showRelations}<span className="desk-chevron" aria-hidden="true" />
            </button>
          </div>
          <div className="desk-map-body" id={relationsId} hidden={!relationshipsOpen}>
            <div className="desk-map-tools">
              <span id={relationsId + '-hint'}>{locale === 'zh-CN' ? '拖动或用方向键平移，滚轮或 +/- 缩放' : 'Drag or use arrow keys to pan. Wheel or +/- to zoom.'}</span>
              {taskNodes.length + artifactNodes.length > visibleRelated.length && <button type="button" className="desk-map-more" onClick={() => setRelationLimit(n => n + 12)}>{t.moreRelations}</button>}
              <div className="work-zoom">
                <button type="button" className="work-icon-button" aria-label={t.zoomOut} onClick={() => spaceZoom(1 / 1.2)}><Icon name="minus" /></button>
                <span>{Math.round((space?.viewport.zoom ?? 1) * 100)}%</span>
                <button type="button" className="work-icon-button" aria-label={t.zoomIn} onClick={() => spaceZoom(1.2)}><Icon name="plus" /></button>
                <button type="button" className="work-icon-button" aria-label={t.fit} title={t.fit} onClick={fitSpace}><Icon name="fit" /></button>
              </div>
            </div>
            {space && <div className="work-space" ref={spaceCanvas} tabIndex={0} role="region" aria-label={currentSurface} aria-describedby={relationsId + '-hint'}
              onKeyDown={moveSpaceByKey} onPointerDown={e => { if (e.target === e.currentTarget || (e.target as Element).closest('.work-space-world') && !(e.target as Element).closest('button')) spaceStart(e); }}
              onPointerMove={spaceMove} onPointerUp={e => { if (spaceDrag.current && !spaceDrag.current.node) spaceEnd(e); }} onPointerCancel={() => { spaceDrag.current = null; }}>
              <div className="work-space-world" style={{ transform: `translate(calc(50% + ${space.viewport.x}px), calc(50% + ${space.viewport.y}px)) scale(${space.viewport.zoom})` }}>
                <svg className="work-space-links" aria-hidden="true">{edges.map(({from,to,kind}) => {
                  const origin = visibleByKey.get(from)!, node = visibleByKey.get(to)!;
                  const lit = hover === from || hover === to;
                  return <g key={`${kind}:${from}:${to}`}><path data-relation={kind} d={curve(origin, node)}
                    className={hover ? (lit ? 'lit' : 'dim') : ''} />
                    {lit && <text className="work-relation-caption" x={(origin.x+node.x)/2} y={(origin.y+node.y)/2-6}>{relationLabel[kind]}</text>}
                  </g>;
                })}
            {relationshipsOpen && agentNodes.flatMap(node => (node.agent.task_ids ?? []).flatMap(id => {
              const task = visibleNodes.find(item => item.kind === 'task' && item.ref_id === id);
              return task ? <path key={`${node.agent.agent_id}:${id}`} data-agent-task={id} d={curve(node, task)} className={`agent-link ${highlighted ? (highlighted.has(`agent:${node.agent.agent_id}`) && highlighted.has(key(task)) ? 'lit' : 'dim') : ''}`}><title>{locale === 'zh-CN' ? '用户任务关联；执行活动未知' : 'User task link; execution activity unknown'}</title></path> : [];
            }))}</svg>
          {agentNodes.map(({ agent, x, y }, index) => <WorkBubbleGroup key={agent.agent_id}
            label={`${locale === 'zh-CN' ? 'Agent 子项' : 'Agent children'} ${agent.agent_id}`} width={150} height={150} style={{ left: x, top: y }} side={x < 0 ? 1 : -1} verticalSide={y < 0 ? -1 : 1}
            forceClosed={!relationshipsOpen} onHover={open => setHover(open ? `agent:${agent.agent_id}` : null)}
            actions={[{ id: 'details', label: locale === 'zh-CN' ? '管理 Agent' : 'Manage Agent', onSelect: () => openAgents(agent.agent_id) },
              { id: 'color', label: locale === 'zh-CN' ? '设置颜色' : 'Choose color', onSelect: () => openAppearance(agent.agent_id) },
              ...work.tasks.filter(task => agent.task_ids?.includes(task.id)).slice(0, 3).map(task => ({ id: task.id, label: task.title, onSelect: () => showOnBoard({ kind: 'task', ref_id: task.id, version: null }) }))]}
            renderTrigger={triggerProps => <AgentBubble agent={agent} selectedTints={appearances.tints} index={index} size={150} tasks={work.tasks} copy={t} triggerProps={triggerProps}
              className={highlighted && !highlighted.has(`agent:${agent.agent_id}`) ? 'dim' : highlighted ? 'lit' : ''} style={{}} onClick={() => openAgents(agent.agent_id)} />} />)}
          {visibleNodes.map(node => { const item = node.kind === 'task' ? work.tasks.find(x => x.id === node.ref_id) : node.kind === 'artifact' ? work.artifacts.find(x => x.id === node.ref_id && x.version === node.version) : null;
            if (node.kind !== 'requirement' && !item) return null;
            const state = highlighted ? (highlighted.has(key(node)) ? 'lit' : 'dim') : '';
            const trigger = (triggerProps?: ButtonHTMLAttributes<HTMLButtonElement>) => <button key={key(node)} {...triggerProps} data-node={key(node)} data-historical={node.kind === 'requirement' && node.version !== work.requirement_version || undefined} className={`work-space-node ${node.kind} ${state} ${triggerProps?.className ?? ''}`} style={node.kind === 'task' ? {} : { left: node.x, top: node.y }} onPointerDown={e => { e.stopPropagation(); spaceStart(e, node); }} onPointerUp={spaceEnd} onPointerEnter={() => setHover(key(node))} onPointerLeave={() => setHover(null)} onFocus={() => setHover(key(node))} onBlur={() => setHover(null)} onClick={e => { if (!suppressSpaceClick.current || e.detail === 0) showOnBoard(node); suppressSpaceClick.current = false; }} aria-label={`${t.open} ${item?.title ?? (node.version === work.requirement_version ? work.title : t.requirement + ' v' + node.version)}`}>
              {node.kind === 'requirement' ? <><span className="desk-map-hub"><Icon name="requirement" size={15} />{node.version === work.requirement_version ? t.current : t.requirement}<span className="desk-version">v{node.version}</span></span>
                {node.version === work.requirement_version && <strong>{work.title}</strong>}</> :
                <><span className="work-anchor-icon"><Icon name={node.kind} size={16} /></span><strong>{item?.title ?? work.title}</strong>{node.version && <em className="work-version">v{node.version}</em>}</>}
            </button>;
            return node.kind === 'task' ? <WorkBubbleGroup key={key(node)} label={`${locale === 'zh-CN' ? '任务关联' : 'Task links'} ${item?.title ?? node.ref_id}`}
              width={230} height={42} style={{ left: node.x, top: node.y }} side={node.x < 0 ? 1 : -1} verticalSide={node.y < 0 ? -1 : 1} pinOnClick={false} forceClosed={!relationshipsOpen}
              pinLabel={locale === 'zh-CN' ? '固定子项' : 'Pin children'} unpinLabel={locale === 'zh-CN' ? '取消固定' : 'Unpin children'}
              onHover={open => setHover(open ? key(node) : null)} renderTrigger={trigger}
              actions={[{ id: 'open-task', label: `${t.open} ${item?.title ?? node.ref_id}`, onSelect: () => showOnBoard(node) },
                ...agents.items.filter(agent => agent.task_ids?.includes(node.ref_id)).slice(0, 3).map(agent => ({ id: agent.agent_id,
                  label: agent.pid != null ? `${agentProgramName(agent)} · PID ${agent.pid}` : agentProgramName(agent), onSelect: () => openAgents(agent.agent_id) }))]} /> : trigger(); })}
              </div>
            </div>}
          </div>
        </section>
      </div>}
      {!inSpace && <div className="work-area">{libraryOpen && <aside className="work-library"><div className="work-library-head"><h2>{t.library}</h2><button className="work-icon-button" onClick={closeLibrary} aria-label={locale === 'zh-CN' ? '关闭关联内容' : 'Close related content'}><Icon name="close" size={16} /></button></div>
        <label>{t.requirement}<input aria-label={t.showRequirement} type="number" min={1} max={work.requirement_version} value={requirementVersion} onChange={e => setRequirementVersion(bound(Number(e.target.value), 1, work.requirement_version))} /></label>
        <button onClick={() => openRelated('requirement', work.id, requirementVersion)}>{t.open} · {t.requirement} v{requirementVersion}</button>
        <h3>{t.task} · {work.tasks.length}</h3>{work.tasks.map(task => <button key={task.id} onClick={() => openRelated('task', task.id, null)}>{task.title}</button>)}
        <h3>{t.artifact} · {work.artifacts.length}</h3>{!work.artifacts.length && <p>{t.none}</p>}
        {work.artifacts.map(a => <button key={`${a.id}:${a.version}`} onClick={() => openRelated('artifact', a.id, a.version)}>{a.title}<small>v{a.version} · {t.basedOn} v{a.requirement_version}{a.created_at ? ` · ${new Date(a.created_at).toLocaleString(locale)}` : ''}</small></button>)}
      </aside>}<div className="work-canvas" ref={canvas} onPointerDown={e => startDrag(e)} onPointerMove={move} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}>
        {!board?.cards.length && <div className="work-canvas-empty"><p>{t.noCards}</p><button onClick={() => addCard('requirement', work.id, work.requirement_version)}>{t.showRequirement}</button><button onClick={() => setLibraryOpen(true)}>{t.addRelated}</button></div>}
        <div className="work-world" style={{ transform: `translate(${board?.viewport.x}px, ${board?.viewport.y}px) scale(${board?.viewport.zoom})` }}>
          <svg className="work-links" width="1" height="1" aria-hidden="true">{board?.cards.filter(c => c.kind === 'artifact').map(a => {
            const version = work.artifacts.find(item => item.id === a.ref_id && item.version === a.version)?.requirement_version;
            const from = board.cards.find(c => c.kind === 'requirement' && c.version === version);
            return from ? <path key={key(a)} d={`M${from.x + from.width},${from.y + 80} C${from.x + from.width + 50},${from.y + 80} ${a.x - 50},${a.y + 80} ${a.x},${a.y + 80}`} /> : null;
          })}</svg>
          {board?.cards.map(card => <article className={`work-card work-card-${card.kind}${card.kind === 'artifact' ? '' : ' work-paper-note'}`} key={key(card)} data-card={key(card)} data-current={key(card) === locatedKey} aria-label={cardTitle(card)} style={{ left: card.x, top: card.y, width: card.width, height: card.height }}>
            <header onPointerDown={e => startDrag(e, card)}>
              <span className="work-card-kind"><Icon name={card.kind} size={16} />{card.version ? <em className="work-version">v{card.version}</em> : null}</span>
              <button className="work-icon-button" title={t.focus} aria-label={`${t.focus} ${t[card.kind]} ${card.version ?? ''}`.trim()} onClick={e => {
                readingOpener.current = e.currentTarget;
                selectCard(card);
                setFocus(key(card));
              }}><Icon name="expand" size={16} /></button>
              <button className="work-icon-button" title={t.close} aria-label={`${t.close} ${t[card.kind]} ${card.version ?? ''}`.trim()} onClick={() => {
                const closed = key(card);
                forgetSelectedCard(work.id, closed);
                const session = sessions.current.get(work.id);
                if (session?.selectedCard === closed) delete session.selectedCard;
                if (locatedId === closed) setLocatedId(null);
                if (cardToLocate.current?.id === closed) cardToLocate.current = null;
                changeBoard({ ...boardRef.current!, cards: boardRef.current!.cards.filter(c => key(c) !== closed) });
                libraryButton.current?.focus();
              }}><Icon name="close" size={16} /></button>
            </header>
            {renderContent(card)}<button className="work-resize" title={t.resize(t[card.kind])} aria-label={t.resize(t[card.kind])} onPointerDown={e => startDrag(e, card, true)} onKeyDown={event => {
              const delta = ({ ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24] } as Record<string, number[]>)[event.key];
              if (!delta) return;
              event.preventDefault();
              updateCard(key(card), { width: bound(card.width + delta[0], 300, 1400), height: bound(card.height + delta[1], 240, 1600) });
            }} />
          </article>)}
        </div></div></div>}
      <nav className="work-dock" aria-label={t.workspaceControls}>
        <div className="work-dock-group">
          <span role="status" className={`work-save is-${status}`} title={status === 'conflict' ? t.viewConflict : undefined}>{status === 'loading' ? t.load : status === 'unavailable' ? (locale === 'zh-CN' ? '现场尚未载入' : 'Workspace not loaded') : status === 'saved' ? t.saved : status === 'saving' ? t.saving : status === 'failed' ? t.saveFailed : status === 'conflict' ? t.viewConflict : t.dirty}</span>
          {status === 'failed' ?
            <button className="work-primary" disabled={!layoutReady} onClick={() => void saveView()}>{t.retrySave}</button> :
            <button className="work-icon-button" title={t.saveView} aria-label={t.saveView} disabled={!layoutReady || status === 'saving' || status === 'conflict'} onClick={() => void saveView()}><Icon name="save" /></button>}
          {(status === 'failed' || status === 'conflict') && <button className="work-quiet" onClick={() => { sessions.current.delete(work.id); void openWork(work.id); }}>{t.discardView}</button>}
        </div>
        <div className="work-dock-group">
          <button className="work-quiet work-dock-agents" title={agents.loading ? (locale === 'zh-CN' ? '正在读取 Agent 记录…' : 'Reading Agent records…') : t.agents} aria-label={t.agents} onClick={() => openAgents()}><Icon name="agents" /><span className="work-count">{agents.failed ? '!' : agents.loading ? '…' : agents.items.length}</span></button>
          <button className="work-icon-button" title={locale === 'zh-CN' ? 'Agent 颜色' : 'Agent colors'} aria-label={locale === 'zh-CN' ? 'Agent 颜色' : 'Agent colors'} onClick={() => openAppearance()}><Icon name="palette" /></button>
          <button className="work-icon-button" title={t.restScene} aria-label={t.restScene} onClick={() => setRestOpen(true)}><Icon name="orbit" /></button>
        </div></nav>
    </>}
    {work && visible && editor && <WorkEditor key={`${work.id}:${editor.mode}:${editor.taskId ?? ''}`} client={client} work={work} mode={editor.mode} taskId={editor.taskId}
      onClose={() => setEditor(null)} onChanged={async () => {
        const id = work.id;
        const detail = await client.get<Work>(`/api/v1/works/${id}`);
        if (workRef.current?.id !== id) return;
        workRef.current = detail; setWork(detail);
        if (boardRef.current) changeBoard(withSpace(boardRef.current, detail));
        await list();
      }} />}
    {work && <WorkProtectionLinks key={`protection-links:${work.id}`} client={client} workId={work.id} visible={visible && linksPanel}
      onClose={() => setLinksPanel(false)} onChanged={() => void refreshDeliveryWork(work.id)} />}
    <WorkRecovery target={work && runFiles?.work_id===work.id ? runFiles : null} workTitle={work?.title}
      protectionCommand={protectionCommand} onProtectionCommandChange={setProtectionCommand} client={client} visible={recoveryPanel && visible && Boolean(work) && !loading && !restOpen && !agentPanel && !form && !active} onClose={closeRecovery} />
    {work && timelineOpen && <WorkTimeline workId={work.id} client={client} title={work.title}
      visible={visible && !loading && !sessionPanel && !deliveryPanel && !restOpen && !agentPanel && !form && !active && !recoveryPanel && !editor && !linksPanel && !appearancePanel}
      onClose={closeTimeline} onOpenRun={openSessions}
      onOpenArtifact={layoutReady ? (id,version)=>{
        if (workRef.current?.id!==work.id) return;
        setTimelineOpen(false);
        showOnBoard({kind:'artifact',ref_id:id,version},true,'desk','timeline');
      } : undefined}/>}
    {work && <WorkSessions team={currentTeam?.workId===work.id ? currentTeam.team : null}
      onRecoverFiles={recoverRunFiles}
      onObserved={openAgents} setup={sessionSetup?.workId===work.id ? sessionSetup : null} protectionCommand={protectionCommand} onProtectionCommandChange={setProtectionCommand} key={`sessions:${work.id}`} client={client} workId={work.id} revision={work.revision} requirementVersion={work.requirement_version} artifacts={work.artifacts} target={executionTarget} tasks={work.tasks} visible={sessionPanel && !deliveryPanel && !recoveryPanel && visible && !restOpen && !agentPanel && !form} memory={sessionMemory.current} onClose={closeSessions} onOpenRequirement={compareRequirement} onDelivery={openDelivery} onRevision={revision => {
      const current = workRef.current; if (current?.id === work.id) { const next = { ...current, revision }; workRef.current = next; setWork(next); }
    }} />}
    {work && <WorkDelivery key={`delivery:${work.id}`} client={client} workId={work.id} revision={work.revision} requirementVersion={work.requirement_version} owner={work.owner} artifacts={work.artifacts} output={deliveryOutput} initialSubmission={deliveryTarget} visible={deliveryPanel && !recoveryPanel && visible && !restOpen && !agentPanel && !form} memory={sessionMemory.current} onClose={closeDelivery} onOpenRequirement={compareRequirement} onChanged={() => refreshDeliveryWork(work.id)} onShowReview={openDeliveryReview} onShowArtifact={(id, version) => {
      if (workRef.current?.id !== work.id) return;
      compareOnBoard('artifact', id, version);
    }} onRevision={revision => {
      const current = workRef.current; if (current?.id === work.id) { const next = { ...current, revision: Math.max(current.revision, revision) }; workRef.current = next; setWork(next); }
    }} />}
    {restOpen && work && visible && <div className="work-rest-layer"><Suspense fallback={<div className="work-rest-loading"><button autoFocus onClick={() => setRestOpen(false)}>← {t.returnBoard}</button><p role="status">{t.load}</p></div>}><WorkRestScene title={work.title} requirementVersion={work.requirement_version} taskCount={work.tasks.length} artifactCount={work.artifacts.length} updatedAt={work.updated_at} agentTints={appearances.tints} agents={agents.items} tasks={work.tasks.map(task => ({ ...task, assignee_agent_ids: agents.items.filter(agent => agent.task_ids?.includes(task.id)).map(agent => agent.agent_id) }))} onTaskSelect={id => { setRestOpen(false); showOnBoard({ kind: 'task', ref_id: id, version: null }); }} onAgentSelect={openAgents} onManageAgents={() => openAgents()} onReturn={() => setRestOpen(false)} /></Suspense></div>}
    {agentPanel && work && <WorkAgents key={`agents:${work.id}`} client={client} workId={work.id} revision={work.revision} linked={agents.items} tasks={work.tasks} initialAgentId={agentPanel.selected} visible={visible} onClose={closeAgents} onLinkedChanged={agents.replace} onRevision={revision => {
      const current = workRef.current; if (current?.id === work.id) { const next = { ...current, revision }; workRef.current = next; setWork(next); }
    }} />}
    {appearancePanel && work && <AgentAppearancePicker agents={agents.items} state={appearances} selected={appearancePanel.selected} onClose={closeAppearance} />}
    {active && work && <div className="work-overlay work-reading-overlay" style={readerCovered ? { display: 'none' } : undefined} ref={overlay} role="dialog" aria-modal="true" aria-label={t.focus}>
      <section className={`work-reader${comparing ? ' is-comparing' : ''}`}>
        <header>
          <button className="work-quiet" autoFocus onClick={leaveReader}><Icon name="back" />{comparing?.fromReader ? (active.kind === 'review' ? (locale === 'zh-CN' ? '返回复核' : 'Back to review') : (locale === 'zh-CN' ? '返回成果' : 'Back to artifact')) : t.returnBoard}</button>
          <span className="work-reader-project" title={work.title}>{work.title}</span>
          <div className="work-reader-actions">
            {active.kind === 'task' && !work.tasks.some(t=>t.id===active.ref_id && t.stage?.team_id) && <button className="work-quiet" onClick={() => { setFocus(null); setEditor({ mode: 'task', taskId: active.ref_id }); }}>{locale === 'zh-CN' ? '编辑任务' : 'Edit task'}</button>}
            {active.kind === 'requirement' && <button className="work-quiet" onClick={() => { setFocus(null); setEditor({ mode: 'requirement' }); }}>{locale === 'zh-CN' ? '修订要求' : 'Revise requirement'}</button>}
          </div>
        </header>
        {(!comparing || comparing.fromReader) && <div className="work-reader-document" hidden={!!comparing}>{renderContent(active, true)}</div>}
        {comparing?.temporary && <p className="work-comparison-notice" role="status">{locale === 'zh-CN' ? '工作台最多容纳 40 张卡片。本次对照中放不下的文稿仅供阅读。' : 'The workbench limit is 40 cards. Any documents over that limit are available for this comparison.'}</p>}
        {comparing && <WorkSourceReading key={key(active) + '|' + key(comparing.companion)}
          initialSide={active.kind === 'review' ? 'review' : 'requirement'}
          left={{ side: active.kind === 'review' ? 'review' : 'artifact',
            label: active.kind === 'review' ? t.review : t.artifact + ' v' + active.version,
            content: renderContent(active, true, false) }}
          right={{ side: comparing.companion.kind === 'artifact' ? 'artifact' : 'requirement',
            label: (comparing.companion.kind === 'artifact' ? t.artifact : (locale === 'zh-CN' ? '对应要求' : 'Original requirement')) + ' v' + comparing.companion.version,
            content: <CardContent client={client} work={work} card={comparing.companion} reading={false} onScroll={() => {}} /> }} />}
      </section>
    </div>}
    {form && <div className="work-overlay" ref={overlay} role="dialog" aria-modal="true" aria-label={form === 'work' ? t.create : form === 'task' ? t.newTask : t.newArtifact}><form className="work-form" onSubmit={submit}>
      <h2>{form === 'work' ? t.create : form === 'task' ? t.newTask : t.newArtifact}</h2>
      {error && <p role="alert">{error}</p>}
      <label>{form === 'work' ? t.name : t.titleField}<input autoFocus required maxLength={200} value={draft.title} onChange={e => setDraft({ ...draft, title: e.target.value })} /></label>
      {form !== 'artifact' && <label>{form === 'work' ? t.owner : t.assignee}<input required={form === 'work'} maxLength={120} value={draft.owner} onChange={e => setDraft({ ...draft, owner: e.target.value })} /></label>}
      {form === 'task' && Boolean(work?.tasks.length) && <details open={stageParents.length>0 || undefined} className="work-stage-parents">
        <summary>{locale === 'zh-CN' ? '前置阶段' : 'Preceding stages'}{stageParents.length ? ` · ${stageParents.length}` : ''}</summary>
        <p>{locale === 'zh-CN' ? '勾选的阶段全部完成后，此卡可以开始。留空表示从主任务直接分支。' : 'This stage opens after all selected predecessors finish. Leave empty to branch from the main task.'}</p>
        {work!.tasks.map(task=><label key={task.id}><input type="checkbox" checked={stageParents.includes(task.id)} onChange={event=>
          setStageParents(old=>event.target.checked ? [...old,task.id] : old.filter(id=>id!==task.id))}/>{task.title}</label>)}
      </details>}
      {form === 'artifact' && <label>{t.versionOf}<select value={draft.artifact} onChange={e => setDraft({ ...draft, artifact: e.target.value })}><option value="">{t.standalone}</option>{work?.artifacts.filter((a, i, all) => all.findIndex(x => x.id === a.id) === i).map(a => <option value={a.id} key={a.id}>{a.title}</option>)}</select></label>}
      <label>{form === 'work' ? t.requirement : t.body}<textarea required={form !== 'task'} maxLength={100000} rows={12} value={draft.body} onChange={e => setDraft({ ...draft, body: e.target.value })} /></label>
      {form === 'artifact' && <small>{t.manual} · {t.basedOn} v{work?.requirement_version}</small>}
      <footer><button type="button" disabled={busy} onClick={closeForm}>{t.cancel}</button><button className="work-primary" disabled={busy}>{busy ? t.load : t.save}</button></footer>
    </form></div>}
  </main></div></div>;
}

const contentReads = new WeakMap<ApiClient, Map<string, Promise<Content>>>();
function readCardContent(client: ApiClient, path: string, scope: string, validate?: (value: Content) => Content): Promise<Content> {
  let cache = contentReads.get(client);
  if (!cache) { cache = new Map(); contentReads.set(client, cache); }
  const existing = cache.get(scope);
  if (existing) return existing;
  const request = readWorkOnce<Content>(client, path, scope).then(value => {
    if (!value || typeof value.body !== 'string') throw new Error('Invalid content');
    return validate ? validate(value) : value;
  }).catch(error => { if (cache!.get(scope) === request) cache!.delete(scope); throw error; });
  cache.set(scope, request);
  if (cache.size > 64) cache.delete(cache.keys().next().value as string);
  return request;
}
function reviewRoute(workId: string, reviewId: string) {
  return '/api/v1/works/' + encodeURIComponent(workId) + '/reviews/' + encodeURIComponent(reviewId);
}

function asReview(value: Content, id: string): WorkReview {
  const review = value as Partial<WorkReview>;
  if (review.id !== id || typeof review.submission_id !== 'string' || !Number.isSafeInteger(review.requirement_version) ||
      !review.requirement_version || review.requirement_version < 1 || typeof review.reviewer !== 'string' ||
      typeof review.created_at !== 'string' || (review.decision !== 'APPROVED' && review.decision !== 'CHANGES_REQUESTED') ||
      !Array.isArray(review.refs?.artifacts) || !Array.isArray(review.refs?.files) ||
      !review.refs.artifacts.every(ref => ref && typeof ref.artifact_id === 'string' && !!ref.artifact_id && Number.isSafeInteger(ref.version) && ref.version > 0)) {
    throw new ApiRequestError('Invalid review record');
  }
  return review as WorkReview;
}

async function readReviewContent(client: ApiClient, workId: string, reviewId: string): Promise<WorkReview> {
  const route = reviewRoute(workId, reviewId);
  return await readCardContent(client, route, route, value => asReview(value, reviewId)) as WorkReview;
}

function reviewDecisionLabel(decision: WorkReview['decision'], zh: boolean) {
  if (decision === 'APPROVED') return zh ? '复核通过' : 'Review approved';
  return zh ? '要求修改' : 'Changes requested';
}

function reviewTimeLabel(value: string, locale: string) {
  return Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString(locale) : value;
}

function CardContent({ client, work, card, reading, readingContext, onScroll, onCompare, onReviewRead, onReviewTarget, onOpenRun, compactPreview = false, excerpt = false, scrollPosition = card.scroll }: {
  client: ApiClient; work: Work; card: Card; reading: boolean; readingContext?: ReactNode; onScroll: (scroll: number) => void;
  onCompare?: (version: number, opener: HTMLButtonElement) => void;
  onReviewRead?: (workId: string, review: WorkReview) => void;
  onReviewTarget?: (target: ReviewTarget, opener: HTMLButtonElement) => void;
  onOpenRun?: (target: ExecutionTarget, opener: HTMLButtonElement) => void;
  compactPreview?: boolean;
  excerpt?: boolean;
  scrollPosition?: number;
}) {
  const { locale } = useI18n(); const t = workspaceCopy[locale];
  const [content, setContent] = useState<Content | null>(null); const [error, setError] = useState<'contentBusy' | 'contentMissing' | 'contentConnection' | 'contentFailed' | null>(null); const [retry, setRetry] = useState(0);
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let live = true; setContent(null); setError(null);
    const path = card.kind === 'requirement' ? `requirements/${card.version}` : card.kind === 'task' ? `tasks/${card.ref_id}` : `artifacts/${card.ref_id}/${card.version}`;
    const route = `/api/v1/works/${work.id}/${path}`;
    const request = card.kind === 'review' ? readReviewContent(client, work.id, card.ref_id)
      : readCardContent(client, route, `${route}:${card.kind === 'task' ? work.revision : ''}`);
    void request.then(value => {
      if (!live) return;
      setContent(value);
      if (card.kind === 'review') onReviewRead?.(work.id, value as WorkReview);
    }).catch(err => {
      if (!live) return;
      setError(err instanceof ApiRequestError && err.status === 503 ? 'contentBusy' :
        err instanceof ApiRequestError && err.status === 404 ? 'contentMissing' :
          err instanceof SessionUnavailableError || err instanceof ApiRequestError && (err.status === null || err.status === 401) ? 'contentConnection' : 'contentFailed');
    });
    return () => { live = false; };
  }, [client, work.id, card.kind, card.ref_id, card.version, retry, onReviewRead, card.kind === 'task' ? work.revision : 0]);
  useEffect(() => { if (body.current && content && Math.abs(body.current.scrollTop - scrollPosition) > 1) body.current.scrollTop = scrollPosition; }, [content, scrollPosition]);
  if (excerpt && content) {
    const lines = workExcerpt(content.body, content.title);
    return <div className="work-card-body">{lines.length
      ? lines.map((line, index) => <p key={index}>{line}</p>)
      : <p>{locale === 'zh-CN' ? '暂无正文节选' : 'No excerpt available'}</p>}</div>;
  }
  const review = content && card.kind === 'review' ? content as WorkReview : null;
  return <div className="work-card-body" ref={body} tabIndex={0} role="region" aria-label={t[card.kind]} onScroll={e => {
    if (content && (reading || Math.abs(e.currentTarget.scrollTop - scrollPosition) > 1)) onScroll(e.currentTarget.scrollTop);
  }}>
    {error ? <p role="alert">{t[error]} <button onClick={() => setRetry(n => n + 1)}>{t.retry}</button></p> : content ? <>
      {reading && <div className="work-reader-kind"><Icon name={card.kind} size={16} />{t[card.kind]}{card.version ? <em className="work-version">v{card.version}</em> : null}</div>}
      {!compactPreview && <h2>{review ? t.review : content.title ?? `${work.title} · ${t.requirement}`}</h2>}
      {review && <>
        <dl className="work-provenance work-review-provenance">
          <div><dt>{locale === 'zh-CN' ? '复核人' : 'Reviewer'}</dt><dd>{review.reviewer}</dd></div>
          <div><dt>{locale === 'zh-CN' ? '复核决定' : 'Review decision'}</dt><dd>
            {reviewDecisionLabel(review.decision, locale === 'zh-CN')}
          </dd></div>
          <div><dt>{locale === 'zh-CN' ? '复核时间' : 'Reviewed at'}</dt><dd><time dateTime={review.created_at}>
            {reviewTimeLabel(review.created_at, locale)}
          </time></dd></div>
        </dl>
        {onReviewTarget && <div className="work-origin-line" role="group" aria-label={locale === 'zh-CN' ? '复核相关文稿' : 'Review references'}>
          <button className="work-compare-source" type="button"
            onClick={event => onReviewTarget({ kind: 'requirement', ref_id: work.id, version: review.requirement_version }, event.currentTarget)}>
            <Icon name="link" size={14} />{locale === 'zh-CN' ? '对照要求' : 'Compare requirement'} v{review.requirement_version}
          </button>
          {review.refs.artifacts.map(ref => <button key={ref.artifact_id + ':' + ref.version} className="work-compare-source" type="button"
            onClick={event => onReviewTarget({ kind: 'artifact', ref_id: ref.artifact_id, version: ref.version }, event.currentTarget)}>
            <Icon name="link" size={14} />{locale === 'zh-CN' ? '对照' : 'Compare'} {work.artifacts.find(artifact => artifact.id === ref.artifact_id && artifact.version === ref.version)?.title ?? t.artifact} v{ref.version}
          </button>)}
        </div>}
      </>}
      {card.kind === 'artifact' && !compactPreview && <div className="work-origin-line">
        {content.source && <small>{content.source === 'AGENT_RUN' ? t.runOutput : content.source === 'USER_EDITED_RUN_OUTPUT' ? t.editedRunOutput : content.source === 'MANUAL' ? t.manual : content.source}</small>}
        {Number.isSafeInteger(content.requirement_version) && content.requirement_version! > 0 && (onCompare ?
          <button type="button" className="work-compare-source" onClick={e => onCompare(content.requirement_version!, e.currentTarget)}>
            <Icon name="link" size={14} />{locale === 'zh-CN' ? '对照要求' : 'Compare requirement'} v{content.requirement_version}
          </button> : <small>{t.basedOn} v{content.requirement_version}</small>)}
        {content.source_run_id && (onOpenRun && content.source_session_id && (content.source === 'AGENT_RUN' || content.source === 'USER_EDITED_RUN_OUTPUT') ?
          <button type="button" className="work-compare-source" onClick={e => onOpenRun({ sessionId: content.source_session_id!, runId: content.source_run_id! }, e.currentTarget)}>
            <Icon name="agents" size={14} />{locale === 'zh-CN' ? '查看来源运行' : 'View source run'}
          </button> : <details><summary>{locale === 'zh-CN' ? '来源运行' : 'Source run'}</summary><code>{content.source_run_id}</code></details>)}
      </div>}
      {card.kind === 'task' && <dl className="work-provenance">
        {content.stage?.team_id && <div><dt>{locale === 'zh-CN' ? '派工方式' : 'Dispatch'}</dt><dd>
          {locale === 'zh-CN' ? '自主协作' : 'Autonomous team'}
          {content.stage.plan_run_id && content.stage.planned_session_id && onOpenRun &&
            <button type="button" className="work-compare-source" onClick={event=>onOpenRun({
              sessionId:content.stage!.planned_session_id!,runId:content.stage!.plan_run_id!
            },event.currentTarget)}>{locale === 'zh-CN' ? '查看运行' : 'Open run'} ↗</button>}
        </dd></div>}
        <div><dt>{t.assignee}</dt><dd>{content.assignee === undefined ? (locale === 'zh-CN' ? '未知' : 'Unknown') : content.assignee || (locale === 'zh-CN' ? '尚未指定' : 'Not assigned')}</dd></div>
        <div><dt>{locale === 'zh-CN' ? '前置任务' : 'Dependencies'}</dt><dd>{Array.isArray(content.depends_on) && content.depends_on.length
          ? content.depends_on.map(id => work.tasks.find(task => task.id === id)?.title ?? id).join(' · ')
          : Array.isArray(content.depends_on) ? (locale === 'zh-CN' ? '无' : 'None') : (locale === 'zh-CN' ? '未知' : 'Unknown')}</dd></div>
      </dl>}
      {readingContext}
      <div className="work-prose"><Prose text={content.body} /></div>
    </> : <p>{t.load}</p>}
    {!content && readingContext}
  </div>;
}

type Copy = (typeof workspaceCopy)['en-US'];
/** Display names for known identities; anything else is shown verbatim. */
/**
 * Agent as a replaceable tool: a tinted film with only facts the Core reports.
 * Presence comes from discovery; execution activity stays explicitly unknown.
 */
function AgentBubble({ agent, selectedTints, index, size, tasks, copy, className = '', style, onClick, onPointerDown, onPointerEnter, onPointerLeave, triggerProps }: {
  agent: WorkAgent; selectedTints?: Record<string, string>; index: number; size: number; tasks: { id: string; title: string }[]; copy: Copy; className?: string;
  triggerProps?: ButtonHTMLAttributes<HTMLButtonElement>;
  style: CSSProperties; onClick: () => void; onPointerDown?: (event: PointerEvent) => void; onPointerEnter?: () => void; onPointerLeave?: () => void;
}) {
  const state = agent.presence === 'CURRENT' ? 'current' : agent.presence === 'NOT_CURRENT' ? 'absent' : 'unknown';
  const linked = tasks.filter(task => agent.task_ids?.includes(task.id));
  return <button style={{ ...style, width: size, height: size }} onClick={onClick}
    onPointerDown={onPointerDown} onPointerEnter={onPointerEnter} onPointerLeave={onPointerLeave} {...triggerProps} className={`work-agent-bubble is-${state} ${className} ${triggerProps?.className ?? ''}`}>
    <AgentFilm seed={agent.agent_id} size={size} tint={agentTint(agent.agent_id, selectedTints)} state={state} />
    <span className="work-agent-text">
      <strong>{agentProgramName(agent)}</strong>
      <span className="work-agent-state"><i aria-hidden="true" />{state === 'current' ? copy.presentNow : state === 'absent' ? copy.presentAbsent : copy.presentUnknown}</span>
      <span className="work-agent-load">{copy.carries(linked.length)}</span>
      {linked[0] && size > 140 && <span className="work-agent-task">{linked[0].title}</span>}
    </span>
  </button>;
}
