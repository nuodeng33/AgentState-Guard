import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {ApiActionError, ApiRequestError, type ApiClient} from '../api/client';
import type { ExecutionRun, WorkSession } from '../api/execution';
import type { WorkTeam } from '../api/team';
import { I18nProvider } from '../i18n/I18nProvider';
import WorkSessions, { createWorkSessionMemory } from './WorkSessions';
import WorkPage from '../pages/WorkPage';

const session = (id: string): WorkSession => ({ id, work_id: 'work-a', provider: 'CODEX', source_id: 'local',
  application_id: 'app', store_id: 'store', scope_id: 'scope', task_id: null,
  status: 'READY', connection_state: 'CONNECTED', native_session_id: `native-${id}`, read_only: true, revision: 2,
  capabilities: { create: true, continue: true, send: true, stream: true, cancel: true, fork: false, write: false } });
const execution = (status: ExecutionRun['status'] = 'COMPLETED'): ExecutionRun => ({ id: 'run-a', session_id: 'a',
  requirement_version: 3, status, input_summary: 'Fix the issue', last_seq: 0, coverage: 'PARTIAL', change_refs: [],
  pending_responses: [], created_at: '2026-09-30T00:00:00Z' });
function eventResponse(text = '') {
  return new Response(text, { headers: { 'Content-Type': 'text/event-stream' } });
}
function fixture(initialRun?: ExecutionRun) {
  let executions = initialRun ? [initialRun] : [];
  const post = vi.fn(async (path: string, _body: unknown): Promise<Record<string, unknown>> => {
    if (path.endsWith('/sessions')) return { session_id: 'a', revision: 8 };
    if (path.endsWith('/runs')) { executions = [execution()]; return { run_id: 'run-a', session_id: 'a', revision: 3 }; }
    return { revision: 3 };
  });
  const get = vi.fn(async (path: string): Promise<unknown> => {
    if (path.endsWith('/execution-summary')) return { work_id: 'work-a', requirement_version: 3, work_revision: 5, counts: {}, items: [], has_more: false };
    if (path.startsWith('/api/v1/discovery/applications')) return { items: [{ id: 'app', provider: 'CODEX', source_id: 'local',
      path: '/tools/codex', status: 'AVAILABLE', control_capabilities: { create: false, continue: false }, reason_code: 'APPLICATION_OBSERVED' }], has_more: false };
    if (path === '/api/v1/protection/scopes') return { items: [{ id: 'scope', source_id: 'local', root: '/work/repo', status: 'PROTECTED', enabled: true }] };
    if (path.includes('/session-stores')) return { items: [{ id: 'store', source_id: 'local', provider: 'CODEX', path: '/stores/one', status: 'AVAILABLE' }], has_more: false };
    if (path.startsWith('/api/v1/discovery/sources/local/sessions?')) return { sessions: [{ session_id: 'external-native', binding_id: 'exact-binding', store_id: 'store', provider: 'CODEX', native_session_id: 'native-external', title: 'Existing', cwd: '/work/repo' }], has_more: false };
    if (/\/sessions\?/.test(path)) return { items: [session('a'), session('b')], has_more: false };
    if (/\/sessions\/[ab]\/runs/.test(path)) return { items: path.includes('/a/') ? executions : [], has_more: false };
    if (path.includes('/pending-instruction')) return { item: null };
    if (path.endsWith('/sessions/a')) return session('a');
    if (path.endsWith('/sessions/b')) return session('b');
    if (path.endsWith('/runs/run-a')) return executions[0];
    throw new Error(`Unexpected path ${path}`);
  });
  const stream = vi.fn(async (_path: string, _signal?: AbortSignal) => eventResponse());
  const client = { bootstrap: vi.fn(), get, post, stream } as unknown as ApiClient;
  const props = { client, workId: 'work-a', revision: 5, requirementVersion: 3, tasks: [{ id: 'task', title: 'Implementation' }],
    memory: createWorkSessionMemory(), onClose: vi.fn(), onRevision: vi.fn(), onOpenRequirement: vi.fn() };
  return { props, get, post, stream, setRun: (run: ExecutionRun) => { executions = [run]; } };
}
function promotionFixture() {
  const f = fixture(execution('RUNNING'));
  const original = f.get.getMockImplementation()!;
  let promotedRunId: string | null = null, reads = 0, allowedReads = 4;
  const promotedRuns = new Map<string, ExecutionRun>();
  f.get.mockImplementation(async path => {
    if (path.endsWith('/sessions/a')) {
      reads++;
      // Each mounted selection reads both its detail and its nickname.
      // Bound an erroneous refresh loop so the causal regression fails rather
      // than hanging the test process in an unbounded microtask chain.
      if (reads > allowedReads) return new Promise(() => {});
    }
    if (path.includes('/pending-instruction')) return { item: promotedRunId ? {
      id: `pending-${promotedRunId}`, work_id: 'work-a', session_id: 'a', request_id: `enqueue-${promotedRunId}`,
      predecessor_run_id: 'run-a', state: 'PROMOTED', input: `Queued ${promotedRunId}`,
      requirement_version: 3, context_refs: [], reason_code: null, revision: 2,
      promoted_run_id: promotedRunId, created_at: '', updated_at: '',
    } : null };
    if (promotedRunId && /\/sessions\/a\/runs\?/.test(path)) return {
      items: [...promotedRuns.values()].reverse().concat(execution('COMPLETED')), has_more: false,
    };
    if (promotedRunId && path.endsWith('/runs/run-a')) return execution('COMPLETED');
    for (const [id, run] of promotedRuns) if (path.endsWith('/runs/' + id)) return run;
    return original(path);
  });
  return { ...f, sessionReads: () => reads, allowReads: (count: number) => { allowedReads = count; },
    promote: (id: string) => {
      promotedRunId = id;
      promotedRuns.set(id, { ...execution('COMPLETED'), id, input_summary: `Queued ${id}` });
    } };
}

async function openSession(id = 'a') { fireEvent.click(await screen.findByRole('button', { name: new RegExp(`CODEX.*native-${id}`) })); await screen.findByLabelText('Execution input'); }
afterEach(() => { cleanup(); history.replaceState(null, '', '/'); });

describe('Kimi text review',()=>{
  const app={id:'kimi',provider:'KIMI_CODE',source_id:'ubuntu',path:'/opt/kimi',status:'AVAILABLE',
    managed_execution:{state:'CANDIDATE',model:'review-model',base_url:'http://127.0.0.1:8091/v1',profile_id:'d'.repeat(64)}};
  const review={...session('a'),provider:app.provider,source_id:'ubuntu',store_id:'ASG_KIMI_TEXT_REVIEW',
    capabilities:{...session('a').capabilities,steer:true,steer_protocol:'KIMI_ACP',scope_enforcement:'NO_TOOLS',write:false}};
  function catalog(source='ubuntu',connected=true) {
    const f=fixture(), original=f.get.getMockImplementation()!;
    const entry={...app,source_id:source,managed_execution:{...app.managed_execution}};
    f.get.mockImplementation(async path=>{
      if(path.endsWith('/discovery/sources'))return {items:[{source_id:source,label:'Ubuntu',kind:'WSL',protection:{connected}}]};
      if(path.includes('/discovery/applications'))return {items:[entry],has_more:false};
      if(path==='/api/v1/protection/scopes')return {items:[{id:'scope',source_id:source,root:'/review',status:'PROTECTED',enabled:true}]};
      return original(path);
    });
    return {...f,entry};
  }

  it.each(['en-US','zh-CN'])('confirms the Kimi model and endpoint before creating a new read-only session (%s)',async locale=>{
    const zh=locale==='zh-CN';
    const {props,get,post}=catalog(zh?'local':'ubuntu');
    render(<I18nProvider systemLanguage={locale}><WorkSessions {...props} setup={{}}/></I18nProvider>);
    await screen.findByRole('option',{name:zh?/Kimi Code.*文本复核/:/Kimi Code.*Text review/});
    fireEvent.change(screen.getByLabelText(zh?'应用':'Application'),{target:{value:app.id}});
    expect(await screen.findByText(app.managed_execution.model)).toBeTruthy();
    expect(screen.getByText(app.managed_execution.base_url)).toBeTruthy();
    expect(screen.getByText(zh?/仅支持单独派工/:/Direct assignments only/)).toBeTruthy();
    expect(screen.queryByLabelText(zh?'会话库':'Session store')).toBeNull();
    expect(screen.queryByRole('radio')).toBeNull();
    expect(screen.queryByLabelText(zh?'首次派工时再启动':'Start on first dispatch')).toBeNull();
    const readOnly=screen.getByLabelText(zh?'只读':'Read only') as HTMLInputElement;
    expect(readOnly.disabled && readOnly.checked).toBe(true);
    fireEvent.change(screen.getByLabelText(zh?'保护目录':'Protected directory'),{target:{value:'scope'}});
    const create=screen.getByRole('button',{name:zh?'创建':'Create'}) as HTMLButtonElement;
    expect(create.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(zh?'允许 ASG 管理此会话':'Allow ASG to manage this session'));
    fireEvent.click(create);
    await waitFor(()=>expect(post).toHaveBeenCalledOnce());
    expect(post.mock.calls[0]).toEqual(['/api/v1/works/work-a/sessions',{
      application_id:app.id,store_id:'ASG_KIMI_TEXT_REVIEW',mode:'NEW',scope_id:'scope',task_id:null,
      kimi_profile_id:app.managed_execution.profile_id,
      binding_id:null,read_only:true,control_consent:true,request_id:expect.any(String),expected_revision:5,
    }]);
    expect(get.mock.calls.some(([path])=>path.includes('/session-stores') || path.includes('/desktop-capabilities'))).toBe(false);
  });

  it('clears approval if a refresh changes the model or service and hides unsafe endpoint text',async()=>{
    const {props,entry,post}=catalog();
    render(<WorkSessions {...props} setup={{applicationId:'kimi',scopeId:'scope'}}/>);
    await screen.findByText('review-model');
    const consent=screen.getByLabelText('Allow ASG to manage this session') as HTMLInputElement;
    fireEvent.click(consent);
    expect(consent.checked).toBe(true);
    entry.managed_execution={...entry.managed_execution,model:'changed-model',base_url:'https://api.moonshot.cn/v1'};
    fireEvent.click(screen.getByRole('button',{name:'Reload sessions'}));
    await screen.findByText('changed-model');
    expect(screen.getByText('https://api.moonshot.cn/v1')).toBeTruthy();
    await waitFor(()=>expect(consent.checked).toBe(false));
    entry.managed_execution={...entry.managed_execution,base_url:'https://example.test/v1?token=mock-password'};
    fireEvent.click(screen.getByRole('button',{name:'Reload sessions'}));
    await screen.findByText(/Could not verify the model or endpoint/);
    fireEvent.click(consent);
    expect((screen.getByRole('button',{name:'Create'}) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByText(/mock-password/)).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it.each([{forTeam:true},{forPlan:true}])('excludes Kimi from the automatic setup picker (%o)',async setup=>{
    const {props,post}=catalog();
    render(<WorkSessions {...props} setup={{...setup,applicationId:app.id,scopeId:'scope'}}/>);
    await screen.findByText(/Kimi is available for direct text review/);
    expect(screen.queryByRole('option',{name:/Kimi Code/})).toBeNull();
    expect(screen.queryByText('review-model')).toBeNull();
    expect((screen.getByRole('button',{name:'Create'}) as HTMLButtonElement).disabled).toBe(true);
    expect(post).not.toHaveBeenCalled();
  });

  it('requires a connected WSL source even when a previously verified program is cached',async()=>{
    const {props,post}=catalog('ubuntu',false);
    render(<WorkSessions {...props} setup={{}}/>);
    await screen.findByText(/Connect this WSL environment/);
    expect(screen.queryByRole('option',{name:/Kimi Code/})).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it.each(['en-US','zh-CN'])('explains Linux profile setup without a credential form (%s)',async locale=>{
    const {props,entry,post}=catalog('local');
    Object.assign(entry.managed_execution,{state:'OBSERVATION_ONLY',reason_code:'KIMI_REVIEW_CONFIG_REQUIRED'});
    render(<I18nProvider systemLanguage={locale}><WorkSessions {...props} setup={{}}/></I18nProvider>);
    const tip=await screen.findByText(/ASG_KIMI_REVIEW_CONFIG/);
    expect(tip.textContent).toContain('2.11.1');
    expect(tip.textContent).toContain(locale==='zh-CN'?'指定':'configuration file');
    expect(tip.textContent).not.toMatch(/key|password|密钥|令牌/i);
    expect(screen.queryByRole('option',{name:/Kimi Code/})).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it('opens guidance only for a confirmed Kimi prompt, without sending the next draft',async()=>{
    const {props,get,post}=fixture(execution('RUNNING'));
    const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>{
      if(path.endsWith('/sessions/a'))return review;
      if(path.endsWith('/runs/run-a'))return {...execution('RUNNING'),revision:9,steer_ready:true,dispatch_state:'ACCEPTED'};
      return original(path);
    });
    render(<WorkSessions {...props} target={{sessionId:'a',runId:'run-a'}}/>);
    const field=await screen.findByLabelText('Execution input') as HTMLTextAreaElement;
    fireEvent.change(field,{target:{value:'Separate next turn'}});
    fireEvent.click(await screen.findByRole('button',{name:'Go to guidance'}));
    const guide=await screen.findByLabelText('Additional instructions') as HTMLTextAreaElement;
    expect(guide.disabled).toBe(false);
    expect(guide.value).toBe('');
    expect(field.value).toBe('Separate next turn');
    expect(screen.queryByRole('button',{name:'Queue next instruction'})).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it('keeps Kimi history readable but cannot resume or wake a disconnected session',async()=>{
    const {props,get,post}=fixture(execution());
    const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>path.endsWith('/sessions/a') ?
      {...review,status:'DISCONNECTED',dispatch_readiness:{state:'CAN_START',source_kind:'WSL'}} : original(path));
    render(<WorkSessions {...props} target={{sessionId:'a',runId:'run-a'}}/>);
    expect(await screen.findByText(/Create a new session to continue/)).toBeTruthy();
    expect(await screen.findByLabelText('Execution detail')).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Connect session'})).toBeNull();
    expect(screen.queryByText('Start WSL on dispatch')).toBeNull();
    fireEvent.change(screen.getByLabelText('Execution input'),{target:{value:'Never delivered'}});
    expect((screen.getByRole('button',{name:'Start execution'}) as HTMLButtonElement).disabled).toBe(true);
    expect(post).not.toHaveBeenCalled();
  });
});

describe('optional local desktop grants',()=>{
  async function setup(fail=false) {
    const {get,post,props}=fixture();
    const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>{
      if(path.endsWith('/desktop-capabilities')){
        if(fail)throw Error('not installed');
        return {apps:[{app:'NOTEPAD',available:true},{app:'BROWSER',available:true}],max_screens:4,max_actions:32};
      }
      return original(path);
    });
    render(<WorkSessions {...props}/>);
    fireEvent.click(screen.getByRole('button',{name:'Create session'}));
    await screen.findByRole('option',{name:/tools\/codex/});
    fireEvent.change(screen.getByLabelText('Application'),{target:{value:'app'}});
    await screen.findByRole('option',{name:/\/stores\/one/});
    fireEvent.change(screen.getByLabelText('Session store'),{target:{value:'store'}});
    fireEvent.change(screen.getByLabelText('Protected directory'),{target:{value:'scope'}});
    expect(get.mock.calls.some(([path])=>path.endsWith('/desktop-capabilities'))).toBe(false);
    await act(async()=>{fireEvent.click(screen.getByRole('button',{name:/Background desktop/}));});
    return {get,post};
  }
  const approve=()=>fireEvent.click(screen.getByLabelText('Allow ASG to manage this session'));
  const create=()=>screen.getByRole('button',{name:'Create'}) as HTMLButtonElement;
  it('keeps desktop detection optional even if the host cannot be queried',async()=>{
    const {post}=await setup(true);
    await screen.findByText(/Check unavailable/);
    approve();
    fireEvent.click(create());
    await waitFor(()=>expect(post).toHaveBeenCalledOnce());
    expect(post.mock.calls[0][1]).not.toHaveProperty('desktop');
  });
  it('can authorize a text file with a new output, requiring renewed consent after edits',async()=>{
    const {post}=await setup();
    fireEvent.click(await screen.findByRole('button',{name:'Notepad'}));
    expect(screen.queryByLabelText(/Save as/)).toBeNull();
    fireEvent.click(screen.getByLabelText('Read only'));
    const save=screen.getByLabelText(/Save as/);
    fireEvent.change(screen.getByLabelText('Open text (optional)'),{target:{value:'notes/input.md'}});
    for(const value of ['../x.txt','elsewhere/a.txt','output.html','C:/other.md','LPT1.txt']){
      fireEvent.change(save,{target:{value}});
      approve();
      expect(create().disabled).toBe(true);
      fireEvent.submit(create().closest('form')!);
      expect(post).not.toHaveBeenCalled();
    }
    fireEvent.change(save,{target:{value:'result.md'}});
    expect(create().disabled).toBe(true);
    approve();
    fireEvent.click(create());
    await waitFor(()=>expect(post).toHaveBeenCalledOnce());
    expect(post.mock.calls[0][1]).toMatchObject({read_only:false,mode:'NEW',
      desktop:{app:'NOTEPAD',input_path:'notes/input.md',output_path:'result.md'}});
  });
  it('requires a protected local HTML page and never carries a previous text output into a browser',async()=>{
    const {post}=await setup();
    fireEvent.click(await screen.findByRole('button',{name:'Notepad'}));
    fireEvent.click(screen.getByLabelText('Read only'));
    fireEvent.change(screen.getByLabelText(/Save as/),{target:{value:'notes.txt'}});
    fireEvent.click(screen.getByRole('button',{name:'Offline browser'}));
    expect(screen.queryByLabelText(/Save as/)).toBeNull();
    for(const value of ['https://outside.invalid/x.htm','../index.html','notes.txt']){
      fireEvent.change(screen.getByLabelText('Local HTML page'),{target:{value}});
      approve();
      expect(create().disabled).toBe(true);
    }
    fireEvent.change(screen.getByLabelText('Local HTML page'),{target:{value:'report/index.html'}});
    approve();
    fireEvent.click(create());
    await waitFor(()=>expect(post).toHaveBeenCalledOnce());
    expect((post.mock.calls[0][1] as {desktop:unknown}).desktop).toEqual({app:'BROWSER',input_path:'report/index.html'});
  });
  it('clears the desktop grant when switching from a new Codex member to an existing thread',async()=>{
    const {post}=await setup();
    fireEvent.click(await screen.findByRole('button',{name:'Notepad'}));
    fireEvent.click(screen.getByLabelText('Continue existing'));
    await screen.findByRole('option',{name:/Existing · native-external/});
    expect(screen.queryByRole('button',{name:/Background desktop/})).toBeNull();
    fireEvent.change(screen.getByLabelText('Existing session'),{target:{value:'exact-binding'}});
    approve();
    fireEvent.click(create());
    await waitFor(()=>expect(post).toHaveBeenCalledOnce());
    expect(post.mock.calls[0][1]).not.toHaveProperty('desktop');
  });
});

describe('Codex thread archive and restore',()=>{
  function threadFixture(run?:ExecutionRun,initial:Partial<WorkSession>={}){
    const f=fixture(run);
    const original=f.get.getMockImplementation()!;
    const value:WorkSession={...session('a'),scope_root:'/work/episode',
      codex_thread:{owned:true,title:'Edit captions',archive_state:'LOCAL'},...initial};
    f.get.mockImplementation(async path=>{
      if(path.endsWith('/sessions/a'))return value;
      if(path.includes('/sessions?'))return {items:[value],has_more:false};
      return original(path);
    });
    f.post.mockImplementation(async (_path,body)=>{
      const {archived}=body as {archived:boolean};
      value.status='ARCHIVED';
      value.revision++;
      value.codex_thread!.archive_state=archived?'ARCHIVED':'RESTORED';
      return {session_id:'a',state:'ARCHIVED',revision:value.revision,archived};
    });
    return f;
  }
  it('archives the owned source after checking its exact target and can restore only that conversation',async()=>{
    const {props,post}=threadFixture();
    render(<WorkSessions {...props}/>);
    await openSession();
    expect(screen.getByRole('button',{name:'Archive in ASG only'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Archive in Codex too'}));
    const dialog=screen.getByRole('dialog');
    expect(dialog.textContent).toContain('Edit captions · native-a');
    expect(dialog.textContent).toContain('/work/episode');
    expect(dialog.textContent).toContain('child threads');
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Confirm archive'}));
    fireEvent.click(await screen.findByRole('button',{name:'Restore in Codex'}));
    expect(screen.getByRole('dialog').textContent).toContain('dispatch disabled');
    fireEvent.click(screen.getByRole('button',{name:'Confirm restore'}));
    await screen.findByText(/Restored in Codex/);
    expect(post.mock.calls).toEqual([true,false].map((archived,i)=>['/api/v1/works/work-a/sessions/a/codex-archive',
      {archived,confirmed:true,expected_revision:2+i,expected_thread_id:'native-a',request_id:expect.any(String)}]));
    expect((screen.getByRole('button',{name:'Archive in ASG only'}) as HTMLButtonElement).disabled).toBe(true);
  });
  it('handles an old ASG archive without trusting an unmatched source receipt',async()=>{
    const {props,post}=threadFixture(undefined,{status:'ARCHIVED'});
    post.mockResolvedValueOnce({session_id:'different',archived:true,revision:6,state:'ARCHIVED'});
    render(<WorkSessions {...props}/>);
    fireEvent.click(await screen.findByRole('button',{name:/CODEX.*native-a/}));
    fireEvent.click(await screen.findByRole('button',{name:'Archive in Codex too'}));
    expect(screen.queryByLabelText('Execution input')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Confirm archive'}));
    await screen.findByText(/No matching receipt/);
    expect(screen.queryByRole('button',{name:'Restore in Codex'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Confirm archive'}));
    await screen.findByRole('button',{name:'Restore in Codex'});
    expect(post.mock.calls[0]).toEqual(post.mock.calls[1]);
  });
  it('offers a read-only refresh after Codex reports uncertainty, without repeating an archive',async()=>{
    const {props,post}=threadFixture();
    post.mockRejectedValueOnce(new ApiActionError(409,'CODEX_ARCHIVE_UNCERTAIN'));
    render(<WorkSessions {...props}/>);
    await openSession();
    fireEvent.click(screen.getByRole('button',{name:'Archive in Codex too'}));
    fireEvent.click(screen.getByRole('button',{name:'Confirm archive'}));
    await screen.findByText(/Could not confirm the Codex change/);
    expect(screen.queryByRole('button',{name:'Confirm archive'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Reload session'}));
    await screen.findByRole('button',{name:'Archive in Codex too'});
    expect(post).toHaveBeenCalledOnce();
  });
  it.each([{owned:false,archive_state:'LOCAL' as const},{owned:true,archive_state:'UNAVAILABLE' as const}])(
    'withholds source actions for unowned or unavailable threads %#',async flags=>{
      const {props}=threadFixture(undefined,{codex_thread:{title:'Notes',...flags}});
      render(<WorkSessions {...props}/>);
      await openSession();
      expect(screen.queryByRole('button',{name:/Archive in Codex too|Restore in Codex/})).toBeNull();
    });
  it('blocks source archive during a run and exposes the desktop only on an explicit request',async()=>{
    const {props,get,post}=threadFixture(execution('RUNNING'),{desktop:{app:'NOTEPAD',input_path:'notes.md'}});
    render(<WorkSessions {...props}/>);
    await openSession();
    await screen.findByRole('button',{name:/View desktop.*Notepad.*notes.md.*native-a/});
    expect((screen.getByRole('button',{name:'Archive in Codex too'}) as HTMLButtonElement).disabled).toBe(true);
    expect(get.mock.calls.some(([path])=>path.endsWith('/desktop'))).toBe(false);
    expect(post).not.toHaveBeenCalled();
  });
  it('uses only sanitized desktop activity and hides desktop access during lead planning',async()=>{
    const {props,stream}=threadFixture({...execution(),input:{team:{kind:'PLAN'},authorization:{desktop:{app:'NOTEPAD'}}}} as ExecutionRun,
      {desktop:{app:'NOTEPAD',input_path:'notes.md'}});
    stream.mockResolvedValueOnce(eventResponse('data: '+JSON.stringify({kind:'DESKTOP',seq:1,created_at:'now',payload:{
      app:'NOTEPAD',step:3,last_action:'append',text:'private-input-not-for-display'}})+'\n\n'));
    render(<WorkSessions {...props}/>);
    await openSession();
    await screen.findByText('Notepad · Step 3 · Appended text');
    expect(screen.queryByRole('button',{name:/View desktop/})).toBeNull();
    expect(screen.queryByText('private-input-not-for-display')).toBeNull();
  });
});

describe('work session management', () => {
  it.each(['recover', 'timeout', 'hide', 'switch'])('bounds the first detail timeout and only rereads the selected run (%s)', async mode => {
    vi.useFakeTimers();
    try {
      const { props, get, post, stream } = fixture(execution());
      const original = get.getMockImplementation()!;
      let attempts = 0;
      get.mockImplementation(async path => {
        if (path.endsWith('/runs/run-a') && (++attempts === 1 || mode === 'timeout'))
          throw new ApiRequestError('API request timed out', null, 'API_REQUEST_TIMEOUT');
        if (path.endsWith('/runs/another')) return { ...execution(), id:'another' };
        return original(path);
      });
      const target = { sessionId:'a', runId:'run-a' };
      const view = render(<WorkSessions {...props} target={target}/>);
      await act(async () => {});
      await act(async () => { await vi.advanceTimersByTimeAsync(599); });
      expect(attempts).toBe(1);
      expect(view.container.querySelector('.work-sessions-error')).toBeNull();
      if (mode === 'hide') view.rerender(<WorkSessions {...props} target={target} visible={false}/>);
      if (mode === 'switch') view.rerender(<WorkSessions {...props} target={{ ...target, runId:'another' }}/>);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      if (mode === 'recover') expect(screen.getByLabelText('Execution detail')).toBeTruthy();
      if (mode === 'timeout') expect(screen.getByText(/Loading execution details timed out/)).toBeTruthy();
      if (mode === 'switch') expect(stream.mock.calls[0][0]).toContain('/runs/another/events');
      await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
      expect(attempts).toBe(mode === 'hide' || mode === 'switch' ? 1 : 2);
      expect(stream).toHaveBeenCalledTimes(mode === 'recover' || mode === 'switch' ? 1 : 0);
      expect(post).not.toHaveBeenCalled();
    } finally { vi.useRealTimers(); }
  });
  it('recovers a timed-out receipt refresh without restarting the stream or sending guidance', async () => {
    vi.useFakeTimers();
    try {
      const { props, get, post, stream } = fixture(execution('RUNNING'));
      const original = get.getMockImplementation()!;
      let attempts = 0;
      get.mockImplementation(async path => {
        if (path.endsWith('/runs/run-a') && ++attempts === 2)
          throw new ApiRequestError('API request timed out', null, 'API_REQUEST_TIMEOUT');
        return original(path);
      });
      stream.mockImplementationOnce(async () => new Response(new ReadableStream<Uint8Array>({ start(controller) {
        controller.enqueue(new TextEncoder().encode('id: 1\ndata: {"seq":1,"type":"STEER_ACCEPTED","payload":{"request_id":"already-sent"},"observed_at":"now"}\n\n'));
      } }), { headers: { 'Content-Type':'text/event-stream' } }));
      const view = render(<WorkSessions {...props} target={{ sessionId:'a', runId:'run-a' }}/>);
      await act(async () => {});
      expect(attempts).toBe(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(600); });
      expect(attempts).toBe(3);
      expect(view.container.querySelector('.work-sessions-error')).toBeNull();
      expect(stream).toHaveBeenCalledOnce();
      expect(post).not.toHaveBeenCalled();
    } finally { vi.useRealTimers(); }
  });
  it('retries a list timeout once without suggesting the roster is empty or sending a command',async()=>{
    const {props,get,post}=fixture();
    const original=get.getMockImplementation()!;
    let attempts=0;
    get.mockImplementation(async path=>{
      if(path.includes('/sessions?') && ++attempts<=2)throw new ApiRequestError('Timeout',null,'API_REQUEST_TIMEOUT');
      return original(path);
    });
    render(<WorkSessions {...props} visible/>);
    await screen.findByText(/Loading sessions timed out/);
    expect(screen.queryByText('No managed sessions')).toBeNull();
    expect(attempts).toBe(2);
    fireEvent.click(screen.getByRole('button',{name:'Reload sessions'}));
    await screen.findByRole('button',{name:/CODEX.*native-a/});
    expect(post).not.toHaveBeenCalled();
  });
  it('accepts a background-startable session without a separate manual reconnect',async()=>{
    const f=fixture();
    const original=f.get.getMockImplementation()!;
    f.get.mockImplementation(async path=>{
      const result=await original(path);
      if(path.endsWith('/sessions/a')) return {...session('a'),status:'DISCONNECTED',dispatch_readiness:{state:'CAN_START',source_kind:'WSL'}};
      return result;
    });
    f.post.mockResolvedValue({run_id:'run-a',session_id:'a',revision:3});
    render(<WorkSessions {...f.props}/>);
    await openSession();
    await screen.findByText('Start WSL on dispatch');
    fireEvent.change(screen.getByLabelText('Execution input'),{target:{value:'Inspect audio'}});
    const start=screen.getByRole('button',{name:'Start execution'}) as HTMLButtonElement;
    await waitFor(()=>expect(start.disabled).toBe(false));
    fireEvent.click(start);
    await waitFor(()=>expect(f.post).toHaveBeenCalledTimes(1));
    expect(f.post).toHaveBeenCalledWith('/api/v1/works/work-a/sessions/a/dispatch',expect.objectContaining({expected_revision:2,input:'Inspect audio'}));
  });
  it.each(['scope-source', 'store-source', 'disabled', 'retired'])('blocks creating a session with an invalid directory/store association: %s', async kind => {
    const { props, get, post } = fixture(); const original = get.getMockImplementation()!;
    get.mockImplementation(async path => {
      const result = await original(path) as { items?: Record<string, unknown>[] };
      if (path === '/api/v1/protection/scopes') return { items: [{ id: 'scope', source_id: kind === 'scope-source' ? 'other' : 'local',
        root: '/work/repo', status: kind === 'retired' ? 'RETIRED' : 'PROTECTED', enabled: kind !== 'disabled' }] };
      if (kind === 'store-source' && path.includes('/session-stores')) return { ...result, items: result.items?.map(item => ({ ...item, source_id: 'other' })) };
      return result;
    });
    render(<WorkSessions {...props} />);
    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    await screen.findByRole('option', { name: /tools\/codex/ });
    fireEvent.change(screen.getByLabelText('Application'), { target: { value: 'app' } });
    await waitFor(() => expect(get.mock.calls.some(([path]) => path.includes('/session-stores'))).toBe(true));
    fireEvent.change(screen.getByLabelText('Session store'), { target: { value: 'store' } });
    fireEvent.change(screen.getByLabelText('Protected directory'), { target: { value: 'scope' } });
    fireEvent.click(screen.getByLabelText('Allow ASG to manage this session'));
    expect((screen.getByRole('button', { name: 'Create' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(screen.getByRole('button', { name: 'Create' }).closest('form')!);
    expect(post).not.toHaveBeenCalled();
  });

  it.each(['AVAILABLE', 'EMPTY', 'DEGRADED'])('allows an explicit NEW session using a backend-supported %s store', async status => {
    const { props, get, post } = fixture(); const original = get.getMockImplementation()!;
    get.mockImplementation(async path => {
      const result = await original(path) as { items?: Record<string, unknown>[] };
      return path.includes('/session-stores') ? { ...result, items: result.items?.map(item => ({ ...item, status })) } : result;
    });
    render(<WorkSessions {...props} />); fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    await screen.findByRole('option', { name: /tools\/codex/ });
    fireEvent.change(screen.getByLabelText('Application'), { target: { value: 'app' } });
    await screen.findByRole('option', { name: new RegExp('/stores/one.*' + status) });
    fireEvent.change(screen.getByLabelText('Session store'), { target: { value: 'store' } });
    fireEvent.change(screen.getByLabelText('Protected directory'), { target: { value: 'scope' } });
    fireEvent.click(screen.getByLabelText('Allow ASG to manage this session'));
    await waitFor(() => expect((screen.getByRole('button', { name: 'Create' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(post.mock.calls.some(([path]) => path.endsWith('/sessions'))).toBe(true));
  });

  it('creates a named work-wide team member without an eager provider launch',async()=>{
    const {props,get,post}=fixture();
    const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>{
      if(path.includes('/discovery/applications'))return {has_more:false,items:[{
        id:'dsh',provider:'DEEPSEEK_HARNESS',source_id:'local',path:'C:/DeepSeek Harness.exe',
        status:'AVAILABLE',managed_execution:{state:'CANDIDATE'},
      }]};
      return original(path);
    });
    render(<WorkSessions {...props} setup={{forTeam:true}}/>);
    await screen.findByRole('option',{name:/DeepSeek Harness.*Text review/});
    fireEvent.change(screen.getByLabelText('Agent name (optional)'),{target:{value:'Mix review'}});
    fireEvent.change(screen.getByLabelText('Application'),{target:{value:'dsh'}});
    await screen.findByText(/local DSH account/);
    expect((screen.getByLabelText('Start on first dispatch') as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByLabelText('Task (optional)')).toBeNull();
    fireEvent.change(screen.getByLabelText('Protected directory'),{target:{value:'scope'}});
    fireEvent.click(screen.getByLabelText('Allow ASG to manage this session'));
    fireEvent.click(screen.getByRole('button',{name:'Create'}));
    await waitFor(()=>expect(post).toHaveBeenCalledWith('/api/v1/works/work-a/sessions',
      expect.objectContaining({nickname:'Mix review',defer_start:true,application_id:'dsh',task_id:null,mode:'NEW'})));
    expect(post).toHaveBeenCalledOnce();
    expect(props.onClose).toHaveBeenCalledOnce();
  });

  it('uses an isolated, fixed, read-only session for a verified DSH installation', async()=>{
    const {props,get,post}=fixture(); const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>{
      if(path.includes('/discovery/applications'))return {has_more:false,items:[{id:'dsh',provider:'DEEPSEEK_HARNESS',source_id:'local',
        path:'C:/DeepSeek Harness.exe',status:'AVAILABLE',managed_execution:{state:'CANDIDATE'}}]};
      return original(path);
    });
    render(<WorkSessions {...props} setup={{}}/>);
    await screen.findByRole('option',{name:/DeepSeek Harness.*Text review/});
    fireEvent.change(screen.getByLabelText('Application'),{target:{value:'dsh'}});
    await screen.findByText(/local DSH account/);
    expect(screen.queryByLabelText('Session store')).toBeNull();
    expect(screen.queryByRole('radio',{name:'Continue existing'})).toBeNull();
    expect((screen.getByLabelText('Read only') as HTMLInputElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Protected directory'),{target:{value:'scope'}});
    const create=screen.getByRole('button',{name:'Create'});
    expect((create as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('Allow ASG to manage this session'));
    fireEvent.click(create);
    await waitFor(()=>expect(post).toHaveBeenCalledWith('/api/v1/works/work-a/sessions',expect.objectContaining({
      application_id:'dsh',store_id:'ASG_DSH_TEXT_REVIEW',mode:'NEW',scope_id:'scope',binding_id:null,read_only:true,control_consent:true
    })));
    expect(get.mock.calls.some(([path])=>path.includes('/session-stores'))).toBe(false);
  });
  it('keeps installed observation-only tools visible while restricting managed creation to supported entries', async () => {
    const { props,get,post }=fixture();const original=get.getMockImplementation()!;const onObserved=vi.fn();
    get.mockImplementation(async path=>{
      if(path.startsWith('/api/v1/discovery/applications')) return {has_more:false,items:[
        {id:'native',provider:'CODEX',source_id:'local',path:'C:/Apps/Codex.exe',status:'AVAILABLE',instances:[]},
        {id:'dsh',provider:'DEEPSEEK_HARNESS',source_id:'local',path:'C:/Apps/DeepSeek Harness.exe',status:'AVAILABLE',running:false,instances:[]},
        {id:'claude',provider:'CLAUDE',source_id:'ubuntu',path:'/usr/bin/claude',status:'AVAILABLE',running:true,instances:[{agent_id:'claude-instance',pid:983}]},
      ]};
      if(path==='/api/v1/discovery/sources')return {items:[{source_id:'ubuntu',kind:'WSL',label:'Ubuntu',freshness:'FRESH',protection:{connected:false,running:false}}]};
      return original(path);
    });
    render(<WorkSessions {...props} setup={{}} onObserved={onObserved}/>);
    expect(await screen.findByText('DeepSeek Harness (DSH)')).toBeTruthy();
    expect(screen.getByText('Claude Code')).toBeTruthy();
    expect(screen.getByRole('button',{name:'Start and connect…'})).toBeTruthy();
    expect(screen.queryByRole('option',{name:/DeepSeek|Claude Code/})).toBeNull();
    expect(screen.getByRole('option',{name:/Codex.*C:.Apps/})).toBeTruthy();
    fireEvent.click(screen.getByText(/Link an observed instance/));
    fireEvent.click(screen.getByRole('button',{name:/Claude Code.*Ubuntu.*PID 983/}));
    expect(onObserved).toHaveBeenCalledWith('claude-instance');
    expect(post).not.toHaveBeenCalled();
  });
  it('preserves a shared uncertain directory command when the session surface closes', async () => {
    const { props, post } = fixture(); const onChange = vi.fn();
    const command = { kind: 'register' as const, sourceId: 'local', path: '/new-project',
      payload: { source_id: 'local', path: '/new-project', request_id: 'same-request' } };
    const view = render(<WorkSessions {...props} protectionCommand={command} onProtectionCommandChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    await screen.findByRole('option', { name: /tools\/codex/ });
    expect((screen.getByLabelText('Application') as HTMLSelectElement).disabled).toBe(true);
    view.rerender(<WorkSessions {...props} visible={false} protectionCommand={command} onProtectionCommandChange={onChange} />);
    view.rerender(<WorkSessions {...props} protectionCommand={command} onProtectionCommandChange={onChange} />);
    await screen.findByRole('option', { name: /tools\/codex/ });
    expect((screen.getByRole('button', { name: 'Create' }) as HTMLButtonElement).disabled).toBe(true);
    expect(post).not.toHaveBeenCalled(); expect(onChange).not.toHaveBeenCalled();
  });

  it('sends selected versioned context and requires confirmation after requirements change', async () => {
    const { props, post } = fixture();
    const artifacts = [{ id: 'artifact-a', version: 2, title: 'Reviewed result' }];
    const view = render(<WorkSessions {...props} artifacts={artifacts} />); await openSession();
    fireEvent.click(screen.getByText('Context to send', { exact: false }));
    fireEvent.click(screen.getByLabelText('Reviewed result · v2'));
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Apply this feedback' } });
    view.rerender(<WorkSessions {...props} artifacts={artifacts} requirementVersion={4} />);
    expect(screen.getByText(/Requirement changed: this draft uses v3/)).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Start execution' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByLabelText('Execution input') as HTMLTextAreaElement).value).toBe('Apply this feedback');
    fireEvent.click(screen.getByRole('button', { name: 'Use current requirement for next execution' }));
    fireEvent.click(screen.getByRole('button', { name: 'Start execution' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).toMatchObject({ requirement_version: 4, input: 'Apply this feedback',
      context_refs: [{ kind: 'artifact', ref_id: 'artifact-a', version: 2 }] });
  });

  it('opens the exact running execution from work attention and keeps new instructions unsent', async () => {
    const { props, post } = fixture(execution('WAITING_INPUT'));
    render(<WorkSessions {...props} target={{ sessionId: 'a', runId: 'run-a' }} />);
    await screen.findByLabelText('Execution input');
    await screen.findByText(/This draft has not been sent/);
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Changed requirements' } });
    expect((screen.getByRole('button', { name: 'Start execution' }) as HTMLButtonElement).disabled).toBe(true);
    expect(post).not.toHaveBeenCalled();
  });

  it('opens guidance for the current DSH turn without sending or moving the next draft',async()=>{
    const {props,get,post}=fixture({...execution('RUNNING'),revision:9});
    const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>{
      if(path.endsWith('/sessions/a'))return {...session('a'),provider:'DEEPSEEK_HARNESS',
        capabilities:{...session('a').capabilities,steer:true,steer_protocol:'DSH_NEXT_STEP',scope_enforcement:'NO_TOOLS'}};
      if(path.endsWith('/runs/run-a'))return {...execution('RUNNING'),revision:9,native_turn_id:'dsh:1',dispatch_state:'ACCEPTED'};
      return original(path);
    });
    render(<WorkSessions {...props} target={{sessionId:'a',runId:'run-a'}}/>);
    const next=await screen.findByLabelText('Execution input') as HTMLTextAreaElement;
    fireEvent.change(next,{target:{value:'Later assignment'}});
    fireEvent.click(await screen.findByRole('button',{name:'Go to guidance'}));
    const guide=await screen.findByLabelText('Additional instructions') as HTMLTextAreaElement;
    await waitFor(()=>expect(document.activeElement).toBe(guide));
    expect(guide.value).toBe('');
    expect(next.value).toBe('Later assignment');
    expect(post).not.toHaveBeenCalled();
  });

  it('does not reopen an old attention target after switching sessions and returning from reading', async () => {
    const { props } = fixture(execution()); const target = { sessionId: 'a', runId: 'run-a' };
    const view = render(<WorkSessions {...props} target={target} />);
    await screen.findByLabelText('Execution input');
    fireEvent.click(screen.getByRole('button', { name: 'Session list' }));
    await openSession('b');
    view.rerender(<WorkSessions {...props} target={target} visible={false} />);
    view.rerender(<WorkSessions {...props} target={target} visible />);
    await waitFor(() => expect(screen.getByText('native-b')).toBeTruthy());
  });

  it('waits for file finalization before offering delivery or new input', async () => {
    const { props, setRun } = fixture(execution('FINALIZING')); const onDelivery = vi.fn();
    render(<WorkSessions {...props} onDelivery={onDelivery} />); await openSession();
    await screen.findAllByText(/Collecting file results/);
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Next execution' } });
    expect((screen.getByRole('button', { name: 'Start execution' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Prepare delivery' })).toBeNull();
    expect((screen.getByRole('button', { name: 'Stop execution' }) as HTMLButtonElement).disabled).toBe(false);
    setRun(execution('COMPLETED'));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Prepare delivery' })).toBeTruthy(), { timeout: 3500 });
  });

  it('connects a disconnected session with explicit management consent and its revision', async () => {
    const { props, get, post } = fixture(); const originalGet = get.getMockImplementation()!;
    get.mockImplementation(async path => path.endsWith('/sessions/a') ? { ...session('a'), state: 'DISCONNECTED', status: 'DISCONNECTED' } : originalGet(path));
    render(<WorkSessions {...props} />); await openSession();
    fireEvent.click(await screen.findByRole('button', { name: 'Connect session' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0]).toEqual(['/api/v1/works/work-a/sessions/a/connect',
      { request_id: expect.any(String), expected_revision: 2, control_consent: true }]);
  });

  it('explains a pending source check without sending a second connection request', async () => {
    const { props, get, post } = fixture(); const original = get.getMockImplementation()!;
    get.mockImplementation(async path => path.endsWith('/sessions/a') ? { ...session('a'), state: 'DISCONNECTED', status: 'DISCONNECTED' } : original(path));
    post.mockRejectedValueOnce(new ApiActionError(409, 'DISCOVERY_SOURCE_NOT_CURRENT'));
    render(<WorkSessions {...props} />); await openSession();
    fireEvent.click(await screen.findByRole('button', { name: 'Connect session' }));
    expect(await screen.findByText(/Refresh discovery and check its connection/)).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('reconciles an uncertain execution without allowing blind input or cancellation', async () => {
    const { props, post } = fixture(execution('UNCERTAIN'));
    render(<WorkSessions {...props} />); await openSession();
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Do not resend' } });
    expect((screen.getByRole('button', { name: 'Start execution' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Stop execution' })).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: 'Reconcile execution' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][0]).toBe('/api/v1/works/work-a/runs/run-a/reconcile');
  });

  it('archives using the current session revision', async () => {
    const { props, post } = fixture(); render(<WorkSessions {...props} />); await openSession();
    fireEvent.click(screen.getByRole('button', { name: 'Archive session' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0][1]).toMatchObject({ expected_revision: 2 });
  });

  it('creates a managed continuation from an exact binding and retries the same UUID', async () => {
    const { props, post } = fixture(); post.mockRejectedValueOnce(new Error('connection lost'));
    render(<WorkSessions {...props} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Create session' }));
    await screen.findByRole('option', { name: /tools\/codex/ });
    fireEvent.change(screen.getByLabelText('Application'), { target: { value: 'app' } });
    await screen.findByRole('option', { name: /stores\/one/ });
    fireEvent.change(screen.getByLabelText('Session store'), { target: { value: 'store' } });
    fireEvent.change(screen.getByLabelText('Protected directory'), { target: { value: 'scope' } });
    fireEvent.click(screen.getByLabelText('Continue existing'));
    await screen.findByRole('option', { name: /native-external/ });
    fireEvent.change(screen.getByLabelText('Existing session'), { target: { value: 'exact-binding' } });
    fireEvent.click(screen.getByLabelText('Allow ASG to manage this session'));
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[0][0]).toBe('/api/v1/works/work-a/sessions');
    expect(post.mock.calls[0][1]).toMatchObject({ application_id: 'app', store_id: 'store', scope_id: 'scope',
      mode: 'CONTINUE', binding_id: 'exact-binding', read_only: true, control_consent: true, expected_revision: 5 });
    expect(post.mock.calls[1][1]).toEqual(post.mock.calls[0][1]);
  });

  it('keeps drafts separate and preserves an uncertain run command across session switches', async () => {
    const { props, post } = fixture(); post.mockRejectedValueOnce(new Error('lost reply'));
    render(<WorkSessions {...props} />); await openSession();
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Draft A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Start execution' }));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: 'Session list' })); await openSession('b');
    expect((screen.getByLabelText('Execution input') as HTMLTextAreaElement).value).toBe('');
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Draft B' } });
    fireEvent.click(screen.getByRole('button', { name: 'Session list' })); await openSession();
    expect((screen.getByLabelText('Execution input') as HTMLTextAreaElement).value).toBe('Draft A');
    fireEvent.click(screen.getByRole('button', { name: 'Start execution' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[1][1]).toEqual(post.mock.calls[0][1]);
    expect(post.mock.calls[0][1]).toMatchObject({ requirement_version: 3, input: 'Draft A', context_refs: [] });
    expect(props.memory.drafts.get('work-a:b')).toBe('Draft B');
  });

  it('binds approval to its execution event and leaves the prompt on an uncertain response', async () => {
    const run = { ...execution('WAITING_APPROVAL'), pending_responses: [{ event_seq: 4, action_ref: 'tool-exact', kind: 'APPROVAL', payload: { text: 'Write selected file', allowed_decisions: ['ALLOW_ONCE', 'DENY', 'CANCEL'] } }] };
    const { props, post } = fixture(run); post.mockRejectedValueOnce(new Error('lost reply'));
    render(<WorkSessions {...props} />); await openSession();
    fireEvent.click(await screen.findByRole('button', { name: 'Allow once' }));
    await screen.findByRole('alert');
    expect(screen.getByText('Write selected file')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Allow once' }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[0][0]).toBe('/api/v1/works/work-a/runs/run-a/responses');
    expect(post.mock.calls[0][1]).toMatchObject({ event_seq: 4, action_ref: 'tool-exact', response: { decision: 'ALLOW_ONCE' } });
    expect(post.mock.calls[1][1]).toEqual(post.mock.calls[0][1]);
  });

  it('joins contiguous text for the same item in the log and sends the original events to delivery', async () => {
    const entries = [
      { kind: 'TEXT', payload: { item_id: 'reply', text: 'ASG-UI-WAKE' } },
      { kind: 'TEXT', payload: { item_id: 'reply', text: '-OK' } },
      { kind: 'TOOL', payload: { title: 'Read file' } },
      { kind: 'TEXT', payload: { item_id: 'reply', text: 'After tool' } },
      { kind: 'STATUS', payload: {} },
      { kind: 'TEXT', payload: { item_id: 'reply', text: 'After hidden status' } },
      { kind: 'TEXT', payload: { item_id: 'another', text: 'Other reply' } },
      { kind: 'TEXT', payload: { text: 'Unidentified one' } },
      { kind: 'TEXT', payload: { text: 'Unidentified two' } },
    ].map((entry, index) => ({ ...entry, seq: index + 1, created_at: 'now' }));
    const { props, stream } = fixture({ ...execution('COMPLETED'), last_seq: entries.length });
    stream.mockResolvedValueOnce(eventResponse(entries.map(entry =>
      `id: ${entry.seq}\ndata: ${JSON.stringify(entry)}\n\n`).join('')));
    const deliver = vi.fn();
    render(<WorkSessions {...props} onDelivery={deliver} />); await openSession();
    expect(await screen.findByText('ASG-UI-WAKE-OK')).toBeTruthy();
    expect(screen.getByText('1–2 · TEXT').parentElement?.textContent).toContain('ASG-UI-WAKE-OK');
    for (const seq of [4, 6, 7, 8, 9]) expect(screen.getByText(`${seq} · TEXT`)).toBeTruthy();
    expect(screen.getByText('3 · TOOL').parentElement?.textContent).toContain('Read file');
    fireEvent.click(screen.getByRole('button', { name: 'Prepare delivery' }));
    expect(deliver).toHaveBeenCalledWith(expect.objectContaining({ events: entries }));
  });

  it('opens a historical receipt by sequence even for a disconnected session without streaming',async()=>{
    const {props,get,stream}=fixture({...execution(),last_seq:721});
    const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>{
      if(path.endsWith('/sessions/a'))return {...session('a'),state:'DISCONNECTED',
        capabilities:{...session('a').capabilities,stream:false}};
      if(path.includes('/runs/run-a/events?'))return {items:path.includes('after=0&') ?
        [{seq:3,type:'DISPATCH_ACCEPTED',payload:{},observed_at:'now'}] :
        [{seq:721,type:'TEXT',payload:{text:'Latest reply'},observed_at:'now'}],has_more:false};
      return original(path);
    });
    render(<WorkSessions {...props} target={{sessionId:'a',runId:'run-a',eventSeq:3}}/>);
    const receipt=await screen.findByText('Dispatch acknowledged');
    expect(receipt.closest('article')?.dataset.located).toBe('true');
    expect(stream).not.toHaveBeenCalled();
    expect(get).toHaveBeenCalledWith('/api/v1/works/work-a/runs/run-a/events?after=221&limit=100');
    fireEvent.click(screen.getByRole('button',{name:/Jump to latest/}));
    expect(await screen.findByText('Latest reply')).toBeTruthy();
  });

  it('uses the matching team stage and offers a direct return from a collaboration history target',async()=>{
    const {props,get}=fixture({...execution(),input_summary:'You are the selected lead performing the final review.'});
    const original=get.getMockImplementation()!;
    get.mockImplementation(async path=>{
      if(path.endsWith('/sessions/a'))return {...session('a'),nickname:'Lead reader'};
      if(path.includes('/events?'))return {items:[{seq:4,type:'DISPATCH_ACCEPTED',payload:{},observed_at:'now'}],has_more:false};
      return original(path);
    });
    const team:WorkTeam={id:'team',revision:1,state:'COMPLETED',phase:'FINISHED',goal:'Check',
      criteria:'Done',round:2,max_rounds:2,requirement_version:3,lead_session_id:'a',session_ids:['a','b'],
      sharing_enabled:false,result:null,can_resume:false,steps:[{task_id:'review',session_id:'a',run_id:'run-a',
        title:'Check tickets',kind:'REVIEW',round:2,state:'COMPLETED',depends_on:[]}]};
    render(<WorkSessions {...props} target={{sessionId:'a',runId:'run-a',eventSeq:4}} team={team}/>);
    await screen.findByRole('heading',{name:'Execution detail · Lead reader'});
    expect(screen.getByRole('region',{name:'Session management'})).toBeTruthy();
    expect(screen.getByRole('button',{name:'Close session management'})).toBeTruthy();
    expect(screen.getByText('Round 2 · Review · Check tickets')).toBeTruthy();
    expect(screen.queryByText(/You are the selected lead/)).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Back to collaboration history'}));
    expect(props.onClose).toHaveBeenCalledOnce();
  });

  it('does not carry selected events or late stream messages across runs on the same session',async()=>{
    const {props,get,stream}=fixture();
    const original=get.getMockImplementation()!;
    const previous={...execution('RUNNING'),id:'previous'};
    const current={...execution(),id:'current'};
    get.mockImplementation(async path=>{
      if(path.includes('/sessions/a/runs?'))return {items:[current,previous],has_more:false};
      if(path.endsWith('/runs/previous'))return previous;
      if(path.endsWith('/runs/current'))return current;
      if(path.includes('/events?'))return {items:[],has_more:false};
      return original(path);
    });
    let late!:(r:Response)=>void;
    const event=(body:string)=>eventResponse('id: 1\ndata: '+JSON.stringify({
      seq:1,kind:'TEXT',payload:{item_id:'same',text:body,phase:'final_answer'},created_at:'now'})+'\n\n');
    stream.mockImplementationOnce(()=>new Promise(resolve=>{late=resolve;}))
      .mockResolvedValueOnce(event('New answer'));
    const deliver=vi.fn();
    const view=render(<WorkSessions {...props} onDelivery={deliver} target={{sessionId:'a',runId:'previous'}}/>);
    await waitFor(()=>expect(stream).toHaveBeenCalledOnce());
    view.rerender(<WorkSessions {...props} onDelivery={deliver} target={{sessionId:'a',runId:'current',eventSeq:1}}/>);
    await screen.findByText('New answer');
    await act(async()=>late(event('Old answer')));
    expect(screen.queryByText('Old answer')).toBeNull();
    expect(screen.getByText('New answer').closest('article')?.dataset.located).toBe('true');
    expect(screen.getAllByRole('button',{name:'Prepare delivery'})).toHaveLength(1);
    fireEvent.click(screen.getByRole('button',{name:'Prepare delivery'}));
    expect(deliver).toHaveBeenCalledWith(expect.objectContaining({events:[
      expect.objectContaining({payload:expect.objectContaining({text:'New answer'})}),
    ]}));
  });

  it('detaches output on closing the panel without stopping execution', async () => {
    const { props, post, stream } = fixture(execution('RUNNING'));
    stream.mockImplementation(async () => new Response(new ReadableStream(), { headers: { 'Content-Type': 'text/event-stream' } }));
    const { rerender } = render(<WorkSessions {...props} />); await openSession();
    await waitFor(() => expect(stream).toHaveBeenCalled());
    const signal = (stream.mock.calls as unknown as [string, AbortSignal][])[0][1];
    rerender(<WorkSessions {...props} visible={false} />);
    await waitFor(() => expect(signal.aborted).toBe(true));
    expect(post).not.toHaveBeenCalled();
    expect(screen.queryByRole('region', { name: 'Session management' })).toBeNull();
  });

  it('shows an approval immediately while the event stream remains open', async () => {
    const { props, stream, setRun } = fixture(execution('RUNNING'));
    let push!: (event: string) => void;
    stream.mockImplementation(async () => new Response(new ReadableStream<Uint8Array>({ start(controller) {
      push = event => controller.enqueue(new TextEncoder().encode(event));
    } }), { headers: { 'Content-Type': 'text/event-stream' } }));
    render(<WorkSessions {...props} />); await openSession();
    await waitFor(() => expect(stream).toHaveBeenCalled());
    setRun({ ...execution('WAITING_APPROVAL'), pending_responses: [{ event_seq: 1, action_ref: 'live-request',
      kind: 'APPROVAL', payload: { title: 'Pending operation', allowed_decisions: ['DENY', 'CANCEL'] } }] });
    await act(async () => push('id: 1\ndata: {"seq":1,"kind":"APPROVAL","payload":{"title":"Pending operation"},"created_at":"now"}\n\n'));
    expect(await screen.findByRole('button', { name: 'Deny' })).toBeTruthy();
  });

  it('honors allowed decisions and submits multiple questions with masked private input', async () => {
    const { props, post } = fixture({ ...execution('WAITING_INPUT'), pending_responses: [
      { event_seq: 3, action_ref: 'limited-operation', kind: 'APPROVAL', payload: { allowed_decisions: ['DENY', 'CANCEL'], title: 'Unavailable write' } },
      { event_seq: 4, action_ref: 'question-set', kind: 'QUESTION', payload: { questions: [
        { id: 'choice', header: 'Target', question: 'Which target?', secret: false, options: [{ label: 'Preview', description: 'Preview environment' }] },
        { id: 'secret', header: 'Credential', question: 'Private value?', secret: true, options: [] },
      ] } },
    ] });
    render(<WorkSessions {...props} />); await openSession();
    expect((await screen.findByRole('button', { name: 'Allow once' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Target'), { target: { value: 'Preview' } });
    const privateInput = screen.getByLabelText('Private value?') as HTMLInputElement;
    expect(privateInput.type).toBe('password');
    fireEvent.change(privateInput, { target: { value: 'private-answer' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit answer' }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({ event_seq: 4, action_ref: 'question-set', response: {
      answers: { choice: { answers: ['Preview'] }, secret: { answers: ['private-answer'] } },
    } });
    expect(screen.queryByText('private-answer')).toBeNull();
  });

  it('loads a real diff from the exact protected baseline and result versions', async () => {
    const { props, get } = fixture({ ...execution(), file_result: { status: 'AVAILABLE', scope_id: 'scope',
      baseline_id: 'before', version_id: 'after', reason_code: null, attribution: 'UNATTRIBUTED' } });
    const existing = get.getMockImplementation()!;
    get.mockImplementation(async path => {
      if (path==='/api/v1/works/work-a/runs/run-a/file-changes?session_id=a&scope_id=scope') return {
        work_id:'work-a',session_id:'a',run_id:'run-a',scope_id:'scope',baseline_id:'before',version_id:'after',
        coverage:{restorable:1,audit_only:0,excluded:0,unreachable:0},attribution:'UNATTRIBUTED',
        files:[{file_id:'file',relative_path:'src/main.ts',change:'MODIFIED',category:'restorable'}]};
      if (path.includes('/files/file/diff?')) return { text_diff: '- before\n+ after' };
      return existing(path);
    });
    const recover=vi.fn();
    render(<WorkSessions {...props} onRecoverFiles={recover}/>); await openSession();
    fireEvent.click(await screen.findByRole('button', { name: 'View recorded changes' }));
    fireEvent.click(screen.getByRole('button',{name:'Review changes and roll back'}));
    expect(recover).toHaveBeenCalledWith({work_id:'work-a',session_id:'a',run_id:'run-a',scope_id:'scope',baseline_id:'before',version_id:'after'});
    fireEvent.click(await screen.findByRole('button', { name: 'src/main.ts' }));
    expect(await screen.findByText(/before.*after/)).toBeTruthy();
    expect(get).toHaveBeenCalledWith('/api/v1/protection/scopes/scope/files/file/diff?before=before&after=after');
    expect(screen.getByText(/Attribution unconfirmed/)).toBeTruthy();
  });

  it('hides recovery for a summary even when the retained result names two versions', async () => {
    const { props } = fixture({ ...execution(), history_status:'SUMMARY_ONLY',
      file_result: { status:'AVAILABLE', scope_id:'scope', baseline_id:'before', version_id:'after',
        reason_code:null, attribution:'UNATTRIBUTED' } });
    render(<WorkSessions {...props} onRecoverFiles={vi.fn()}/>);
    await openSession();
    expect(await screen.findByText('Only the summary remains')).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Review changes and roll back'})).toBeNull();
    expect(screen.queryByRole('button',{name:'View recorded changes'})).toBeNull();
  });

  it('keeps the work core and old return path when session management opens from more actions', async () => {
    const { props, get } = fixture(); const existing = get.getMockImplementation()!;
    get.mockImplementation(async path => {
      if (path === '/api/v1/works/work-a') return { id: 'work-a', title: 'Real work', owner: 'Owner', revision: 5,
        requirement_version: 3, requirement: 'Real requirement', tasks: [], artifacts: [] };
      if (path.endsWith('/view')) return { revision: 1, state: { schema_version: 1, surface: 'space', cards: [],
        viewport: { x: 0, y: 0, zoom: 1 }, space: { viewport: { x: 10, y: 15, zoom: 1 }, nodes: [{ kind: 'requirement', ref_id: 'work-a', version: 3, x: 0, y: 0 }] } } };
      if (path.split('?')[0].endsWith('/agents')) return { items: [] };
      return existing(path);
    });
    history.replaceState(null, '', '/?work=work-a');
    render(<WorkPage client={props.client} />);
    await screen.findByRole('button', { name: 'Open Real work' });
    expect(screen.queryByRole('region', { name: 'Session management' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    fireEvent.click(screen.getByRole('button', { name: 'Session management' }));
    await screen.findByRole('region', { name: 'Session management' });
    expect(screen.getByRole('button', { name: 'Open Real work' })).toBeTruthy();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('region', { name: 'Session management' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Open Real work' })).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'More actions' })));
  });

  it('shows safe summaries, keeps execution completion separate, and opens the bound requirement', async () => {
    const { props, stream } = fixture({ ...execution(), last_seq: 2 });
    stream.mockResolvedValueOnce(eventResponse('id: 1\ndata: {"seq":1,"kind":"MESSAGE","payload":{"text":"Safe output","raw_reasoning":"private details"},"created_at":"now"}\n\nid: 2\ndata: {"seq":2,"kind":"REASONING","payload":{"text":"private reasoning"},"created_at":"now"}\n\n'));
    render(<WorkSessions {...props} />); await openSession();
    expect(await screen.findByText('Safe output')).toBeTruthy();
    expect(screen.queryByText('private details')).toBeNull(); expect(screen.queryByText('private reasoning')).toBeNull();
    expect(screen.queryByText('Accepted')).toBeNull();
    fireEvent.click(screen.getAllByRole('button', { name: 'Requirement v3' })[1]);
    expect(props.onOpenRequirement).toHaveBeenCalledWith(3);
  });

  it('ignores a delayed response from a component unmounted during a work switch', async () => {
    const { props, get } = fixture(); let finish!: (value: unknown) => void;
    get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const { rerender } = render(<WorkSessions key="work-a" {...props} />);
    rerender(<WorkSessions key="work-b" {...props} workId="work-b" />);
    await act(async () => finish({ items: [session('a')], has_more: false }));
    expect(screen.queryByRole('button', { name: /CODEX.*native-a/ })).toBeNull();
  });
  it('queues the existing draft during an active run and preserves Stop behavior', async () => {
    const { props, get, post } = fixture(execution('RUNNING'));
    let pendingItem: Record<string, unknown> | null = null;
    const originalGet = get.getMockImplementation()!, originalPost = post.getMockImplementation()!;
    get.mockImplementation(async path => path.includes('/pending-instruction') ? { item: pendingItem } : originalGet(path));
    post.mockImplementation(async (path, body) => {
      if (path.endsWith('/pending-instruction')) {
        const command = body as Record<string, unknown>;
        pendingItem = { id: 'next-a', work_id: 'work-a', session_id: 'a', ...command,
          state: 'PENDING', reason_code: null, revision: 1, promoted_run_id: null, created_at: '', updated_at: '' };
        return { pending_id: 'next-a', session_id: 'a', request_id: command.request_id,
          predecessor_run_id: command.predecessor_run_id, state: 'PENDING', revision: 1 };
      }
      return originalPost(path, body);
    });
    render(<WorkSessions {...props} />); await openSession();
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Next exact instruction' } });
    const queue = await screen.findByRole('button', { name: 'Queue next instruction' });
    await waitFor(() => expect((queue as HTMLButtonElement).disabled).toBe(false));
    await act(async () => { fireEvent.click(queue); });
    expect(post.mock.calls[0][0]).toBe('/api/v1/works/work-a/sessions/a/pending-instruction');
    expect(post.mock.calls[0][1]).toMatchObject({ predecessor_run_id: 'run-a', input: 'Next exact instruction', requirement_version: 3, expected_revision: 2 });
    expect((screen.getByLabelText('Execution input') as HTMLTextAreaElement).value).toBe('');
    expect(screen.getByText('Queued for next execution')).toBeTruthy();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Stop execution' })); });
    expect(post.mock.calls[1][0]).toBe('/api/v1/works/work-a/runs/run-a/cancel');
    expect(post.mock.calls[1][1]).toMatchObject({ request_id: expect.any(String) });
  });
  it('freezes an unknown queued draft while keeping explicit Stop available', async () => {
    const { props, post } = fixture(execution('RUNNING'));
    post.mockRejectedValueOnce(new Error('lost receipt'));
    render(<WorkSessions {...props} />); await openSession();
    fireEvent.change(screen.getByLabelText('Execution input'), { target: { value: 'Keep this exact draft' } });
    const queue = await screen.findByRole('button', { name: 'Queue next instruction' });
    await waitFor(() => expect((queue as HTMLButtonElement).disabled).toBe(false));
    await act(async () => { fireEvent.click(queue); });
    expect((screen.getByLabelText('Execution input') as HTMLTextAreaElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Stop execution' }) as HTMLButtonElement).disabled).toBe(false);
    expect(props.memory.pendingInstructions.size).toBe(1);
    expect(props.memory.drafts.get('work-a:a')).toBe('Keep this exact draft');
  });

  it('Stop remains available during file finalization and cancels through the existing run route', async () => {
    const { props, get, post } = fixture(execution('FINALIZING'));
    const originalGet = get.getMockImplementation()!;
    get.mockImplementation(async path => path.includes('/pending-instruction') ? { item: {
      id: 'next-a', work_id: 'work-a', session_id: 'a', request_id: 'next-request',
      predecessor_run_id: 'run-a', input: 'Pending instruction', requirement_version: 3,
      context_refs: [], state: 'PENDING', revision: 1, reason_code: null, promoted_run_id: null,
    } } : originalGet(path));
    render(<WorkSessions {...props} />); await openSession();
    await screen.findByText('Queued for next execution');
    const stop = screen.getByRole('button', { name: 'Stop execution' }) as HTMLButtonElement;
    expect(stop.disabled).toBe(false);
    await act(async () => { fireEvent.click(stop); });
    expect(post.mock.calls[0][0]).toBe('/api/v1/works/work-a/runs/run-a/cancel');
    expect(post.mock.calls[0][1]).toEqual({ request_id: expect.any(String) });
    expect(post).toHaveBeenCalledTimes(1);
  });
  it('file-finalization Stop preserves the server cancellation capability boundary', async () => {
    const { props, get, post } = fixture(execution('FINALIZING'));
    const originalGet = get.getMockImplementation()!;
    get.mockImplementation(async path => path.endsWith('/sessions/a')
      ? { ...session('a'), capabilities: { ...session('a').capabilities, cancel: false } } : originalGet(path));
    render(<WorkSessions {...props} />); await openSession();
    const stop = screen.getByRole('button', { name: 'Stop execution' }) as HTMLButtonElement;
    expect(stop.disabled).toBe(true);
    fireEvent.click(stop);
    expect(post).not.toHaveBeenCalled();
  });

  it('keeps a promoted execution visible without reloading the same promotion again', async () => {
    const f = promotionFixture();
    render(<WorkSessions {...f.props} />); await openSession();
    await screen.findByRole('button', { name: 'Refresh next instruction' });
    f.promote('run-next');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Refresh next instruction' })); });
    expect(f.sessionReads()).toBe(4);
    expect(screen.getByLabelText('Execution input')).toBeTruthy();
    expect(screen.getByText('Started as an execution')).toBeTruthy();
    expect(screen.getByRole('button', { name: /Execution ended.*Queued run-next/ }).getAttribute('aria-pressed')).toBe('true');
    expect(f.post).not.toHaveBeenCalled();
  });

  it('does not steal manual history selection when the same promotion is read after refresh', async () => {
    const f = promotionFixture();
    render(<WorkSessions {...f.props} />); await openSession();
    await screen.findByRole('button', { name: 'Refresh next instruction' });
    f.promote('run-next');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Refresh next instruction' })); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Execution ended.*Fix the issue/ })); });
    f.allowReads(6);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Reload sessions' })); });
    expect(f.sessionReads()).toBe(6);
    expect(screen.getByRole('button', { name: /Execution ended.*Fix the issue/ }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: /Execution ended.*Queued run-next/ }).getAttribute('aria-pressed')).toBe('false');
    expect(screen.getByLabelText('Execution input')).toBeTruthy();
    expect(f.post).not.toHaveBeenCalled();
  });

  it('follows a different promoted execution once after handling the previous promotion', async () => {
    const f = promotionFixture();
    render(<WorkSessions {...f.props} />); await openSession();
    await screen.findByRole('button', { name: 'Refresh next instruction' });
    f.promote('run-next');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Refresh next instruction' })); });
    f.allowReads(6); f.promote('run-later');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Refresh next instruction' })); });
    expect(f.sessionReads()).toBe(6);
    expect(screen.getByRole('button', { name: /Execution ended.*Queued run-later/ }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: /Execution ended.*Queued run-next/ }).getAttribute('aria-pressed')).toBe('false');
    expect(screen.getByLabelText('Execution input')).toBeTruthy();
    expect(f.post).not.toHaveBeenCalled();
  });

});
