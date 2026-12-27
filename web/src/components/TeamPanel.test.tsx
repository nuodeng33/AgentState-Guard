import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type ApiClient } from '../api/client';
import {readSharedContext} from '../api/execution';
import { readTeamSnapshot, type WorkTeam } from '../api/team';
import { fileIssue } from './TeamRequirements';
import { I18nProvider } from '../i18n/I18nProvider';
import WorkDispatch, { DispatchDrafts } from './WorkDispatch';
import WorkSharedContext from './WorkSharedContext';
import type { WorkRunActivity } from './WorkExecutionStatus';

const team: WorkTeam = {
  id:'t1', work_id:'work', state:'ACTIVE', phase:'PLANNING', revision:2, goal:'Update captions',
  criteria:'Check timings', max_rounds:3, round:1, requirement_version:4,
  session_ids:['writer','reviewer'], lead_session_id:'reviewer', sharing_enabled:false,
  can_resume:false, steps:[], result:null,
};
const assignment = {task_id:'captions',title:'Check captions',run_id:'run-x',session_id:'writer',
  kind:'EXECUTE' as const,round:2,depends_on:['plan'],state:'RUNNING' as const};

function fixture(initial:WorkTeam|null=null){
  const ready={work_id:'work',provider:'CODEX',source_id:'local',scope_root:'C:/clips',scope_id:'scope',
    state:'READY',revision:3,task_id:null,read_only:false,dispatch_readiness:{state:'READY'},capabilities:{send:true}};
  const sessions=[
    {...ready,id:'writer',nickname:'Editor'},
    {...ready,id:'reviewer',nickname:'Review',provider:'DEEPSEEK_HARNESS',read_only:true,
      state:'DISCONNECTED',dispatch_readiness:{state:'CAN_START',source_kind:'NATIVE'},capabilities:{send:false}},
    {...ready,id:'another',nickname:'Other'},
    {...ready,id:'bound',nickname:'Task only',task_id:'locked'},
    {...ready,id:'closed',nickname:'Archived',state:'ARCHIVED'},
    {...ready,id:'unknown',nickname:'Not connected',state:'UNCERTAIN'},
  ];
  let current=initial;
  const get=vi.fn(async (path:string)=>{
    if(path.endsWith('/team'))return {team:current,work_revision:7};
    if(path.includes('/sessions?'))return {items:sessions,has_more:false};
    if(path.endsWith('/context-sharing'))return {enabled:false};
    if(path.endsWith('/stage-plan'))return {plan:null,work_revision:7};
    return {items:[]};
  });
  const post=vi.fn(async (path:string,body:unknown)=>{
    if(path.endsWith('/team'))current=team;
    if(path.endsWith('/pause'))current={...team,state:'PAUSED',can_resume:true,revision:3};
    if(path.endsWith('/resume'))current={...team,state:'ACTIVE',revision:4};
    if(path.endsWith('/stop'))current={...team,state:'STOPPED',revision:5};
    return {team:current,work_revision:7};
  });
  const detect=vi.fn(async (_path:string,_body:unknown)=>({files:[] as {path:string}[]}));
  const client={get,post:(path:string,body:unknown)=>
    path.endsWith('/team-files-preview') ? detect(path,body) : post(path,body)} as unknown as ApiClient;
  const props={client,workId:'work',version:4,revision:7,
    requirement:'Update captions',drafts:new DispatchDrafts(),tasks:[],artifacts:[],visible:true,
    onCreate:vi.fn(),onOpenRun:vi.fn(),onAgents:vi.fn(),onManageSessions:vi.fn(),onRevision:vi.fn(),
    onOpenArtifact:vi.fn(),activity:[] as WorkRunActivity[]};
  return {post,get,props,detect};
}

function click(name:string|RegExp) { fireEvent.click(screen.getByRole('button',{name})); }
async function fill() {
  click('Autonomous team');
  fireEvent.change(await screen.findByLabelText('Acceptance criteria'),{target:{value:'Check timings'}});
  fireEvent.click(await screen.findByRole('checkbox',{name:'Editor'}));
  fireEvent.click(screen.getByRole('checkbox',{name:'Review'}));
}
afterEach(cleanup);

describe('Work team authorization',()=>{
  it('uses one display identifier for duplicate frozen planner names before and after wake',()=>{
    const ids=['11111111-aaa-12345678','22222222-bbb-98765432','33333333-ccc-77777777'];
    const members=ids.map((id,i)=>({session_id:id,provider:'CODEX',read_only:true,
      name:(i===2?'My own label':'Reader')+' · '+id.slice(0,8)}));
    const snapshot={work_revision:2,team:{...team,session_ids:ids,lead_session_id:ids[2],members}};
    const names=(value:ReturnType<typeof readTeamSnapshot>)=>value.team?.members?.map(item=>item.name);
    expect(names(readTeamSnapshot(snapshot,'work'))).toEqual(['Reader · 12345678','Reader · 98765432','My own label · 33333333']);
    const active={...snapshot.team,members:members.map((m,i)=>({...m,native_id_suffix:'abcdef0'+i}))};
    expect(names(readTeamSnapshot({...snapshot,team:active},'work'))).toEqual(['Reader · abcdef00','Reader · abcdef01','My own label · 33333333']);
    expect(members[0].name).toBe('Reader · 11111111');
  });

  it('waits for the first inventory without requesting another dispatch',async()=>{
    const {props,post}=fixture({...team,reason_code:'TEAM_WAITING_DISCOVERY'});
    render(<WorkDispatch {...props}/>);
    expect(await screen.findByText('Checking agents before resuming')).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Resume'})).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it('distinguishes same-name members, app targets and native suffixes directly on team steps',async()=>{
    const {props,get}=fixture({...team,phase:'WORKING',members:[
      {session_id:'writer',provider:'CODEX',name:'Editor',read_only:false,native_id_suffix:'09930012',
        desktop:{app:'NOTEPAD',input_path:'draft.md'}},
      {session_id:'reviewer',provider:'CODEX',name:'Editor',read_only:true,native_id_suffix:'34211889',
        desktop:{app:'BROWSER',input_path:'final.html'}}],
      steps:[assignment,{...assignment,session_id:'reviewer',task_id:'review',title:'Check page',run_id:'run-y'}]});
    render(<WorkDispatch {...props}/>);
    const button=await screen.findByRole('button',{name:/View desktop.*Notepad.*draft.md.*09930012.*run-x/});
    expect(screen.getByRole('button',{name:/View desktop.*Offline browser.*final.html.*34211889.*run-y/})).toBeTruthy();
    expect(get.mock.calls.some(([path])=>path.endsWith('/desktop'))).toBe(false);
    fireEvent.click(button);
    await screen.findByRole('alert');
    expect(get).toHaveBeenCalledWith('/api/v1/works/work/runs/run-x/desktop');
    expect(get).not.toHaveBeenCalledWith('/api/v1/works/work/runs/run-y/desktop');
  });

  it('allows only a matching Notepad export, never a browser or unsaved desktop, as a team writer',async()=>{
    const {props,post}=fixture();
    const get=props.client.get;
    const sessions=['writer','browser','scratch'].map((id,i)=>({
      id,work_id:'work',provider:'CODEX',source_id:'local',state:'READY',nickname:'Reader',
      scope_id:id,scope_root:'C:/demo/'+id,native_session_id:'turn-'+(10000001+i),
      capabilities:{send:true},dispatch_readiness:{state:'READY'},read_only:false,
      desktop:i===0 ? {app:'NOTEPAD',output_path:'clip.md'} : i===1 ? {app:'BROWSER',input_path:'page.html'} : {app:'NOTEPAD'},
    }));
    props.client={...props.client,get:vi.fn(async (path:string)=>path.includes('/sessions?') ?
      {items:sessions,has_more:false}:get(path))} as unknown as ApiClient;
    render(<WorkDispatch {...props}/>);
    click('Autonomous team');
    for(const suffix of ['10000001','10000002','10000003'])
      fireEvent.click(await screen.findByRole('checkbox',{name:'Reader · '+suffix}));
    fireEvent.click(screen.getByText('Deliverable files'));
    click('Add file check');
    fireEvent.change(screen.getByLabelText('Relative path'),{target:{value:'other.md'}});
    expect(screen.getByText(/Notepad can export only/)).toBeTruthy();
    expect((screen.getByRole('button',{name:'Review team and permissions'}) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Relative path'),{target:{value:'clip.md'}});
    const writers=within(screen.getByLabelText('Check in')).getAllByRole('option');
    expect(writers.map(row=>row.textContent)).toEqual(['Any selected writable folder','Reader · 10000001']);
    expect(post).not.toHaveBeenCalled();
  });
  it.each(['en-US','zh-CN'])('shows the exact default acceptance criteria in %s before allowing a goal-only team',async locale=>{
    const {props,post}=fixture();
    const zh=locale==='zh-CN';
    render(<I18nProvider systemLanguage={locale}><WorkDispatch {...props}/></I18nProvider>);
    click(zh?'自主协作':'Autonomous team');
    const criteria=await screen.findByLabelText(zh?'验收标准':'Acceptance criteria') as HTMLTextAreaElement;
    expect(criteria.value).toBe('');
    expect(criteria.placeholder).toContain(zh?'交付可直接使用的结果':'Deliver a usable result');
    fireEvent.click(await screen.findByRole('checkbox',{name:'Editor'}));
    fireEvent.click(screen.getByRole('checkbox',{name:'Review'}));
    click(zh?'核对团队与权限':'Review team and permissions');
    expect(screen.getByText(zh?'默认验收标准':'Default acceptance criteria')).toBeTruthy();
    expect(screen.getByText(criteria.placeholder)).toBeTruthy();
    await screen.findByText(zh?/本次只由带队人复核/:/Lead review only/);
    expect(post).not.toHaveBeenCalled();
    click(zh?'授权并开始协作':'Authorize and start');
    await screen.findByRole('button',{name:zh?'暂停后续派工':'Pause dispatch'});
    expect(post.mock.calls[0][1]).toEqual(expect.objectContaining({goal:'Update captions',criteria:criteria.placeholder}));
  });
  it('marks the selected team as reserved even if automatic progress is collapsed',async()=>{
    const {props,post}=fixture(team);
    render(<WorkDispatch {...props}/>);
    await screen.findByRole('button',{name:'Pause dispatch'});
    expect(await screen.findByText('2 authorized agents')).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Add agent'})).toBeNull();
    click('Autonomous team');
    await screen.findAllByText('Reserved by team');
    const editor=screen.getByRole('button',{name:/Assign to Editor/}) as HTMLButtonElement;
    const other=screen.getByRole('button',{name:/Assign to Other/}) as HTMLButtonElement;
    expect(editor.disabled).toBe(true);
    expect(other.disabled).toBe(false);
    fireEvent.click(editor);
    expect(editor.getAttribute('aria-pressed')).toBe('false');
    expect(post).not.toHaveBeenCalled();
  });

  it('keeps failed and skipped work out of saved checkpoints, retaining the original run',async()=>{
    const {props}=fixture({...team,round:2,state:'HELD',reason_code:'TEAM_EXECUTION_FAILED',steps:[
      {...assignment,task_id:'plan',title:'Divide',kind:'PLAN',state:'COMPLETED',run_id:'plan-run'},
      {...assignment,state:'FAILED',run_state:'FAILED'},
      {...assignment,task_id:'audio',title:'Export audio',state:'SKIPPED',run_id:null},
    ]});
    render(<WorkDispatch {...props}/>);
    await screen.findByText('Saved checkpoints · 1');
    expect(screen.queryByRole('button',{name:'Resume from checkpoint'})).toBeNull();
    expect(screen.getByText('Unfinished assignments · 2')).toBeTruthy();
    expect(screen.getByText(/Skipped after upstream failure/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'View reason · Check captions'}));
    expect(props.onOpenRun).toHaveBeenCalledWith({sessionId:'writer',runId:'run-x'});
  });
  it('keeps the roster opt-in, limits candidates, and submits the reviewed roles with one consent',async()=>{
    const {props,post}=fixture();
    render(<WorkDispatch {...props}/>);
    click('Autonomous team');
    expect((await screen.findByLabelText('Goal') as HTMLTextAreaElement).value).toBe('Update captions');
    const editor=await screen.findByRole('checkbox',{name:'Editor'}) as HTMLInputElement;
    expect(editor.checked).toBe(false);
    expect(screen.queryByRole('checkbox',{name:'Archived'})).toBeNull();
    expect(screen.queryByRole('checkbox',{name:'Task only'})).toBeNull();
    expect((screen.getByRole('checkbox',{name:'Not connected'}) as HTMLInputElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Acceptance criteria'),{target:{value:'Check timings'}});
    fireEvent.click(editor);
    const preview=screen.getByRole('button',{name:'Review team and permissions'}) as HTMLButtonElement;
    expect(preview.disabled).toBe(true);
    fireEvent.click(screen.getByRole('checkbox',{name:'Review'}));
    fireEvent.change(screen.getByRole('combobox',{name:'Lead'}),{target:{value:'writer'}});
    fireEvent.change(screen.getByRole('combobox',{name:'Round limit'}),{target:{value:'4'}});
    fireEvent.click(preview);
    expect(screen.getByText(/Handoffs use this team/)).toBeTruthy();
    await screen.findByText(/Lead review only/);
    expect(post).not.toHaveBeenCalled();
    click('Authorize and start');
    await screen.findByRole('button',{name:'Pause dispatch'});
    expect(post).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledWith('/api/v1/works/work/team',{
      request_id:expect.any(String),expected_revision:7,requirement_version:4,goal:'Update captions',
      criteria:'Check timings',session_ids:['writer','reviewer'],lead_session_id:'writer',max_rounds:4,files:[],consent:true,
    });
  });

  it('disarms a stale preview and requests a work-level member with deferred start',async()=>{
    const {props,post}=fixture();
    const ui=render(<WorkDispatch {...props}/>);
    await fill();
    click('Add agent');
    expect(props.onCreate).toHaveBeenCalledWith(undefined,undefined,true);
    click('Review team and permissions');
    ui.rerender(<WorkDispatch {...props} revision={8} version={5}/>);
    const confirm=await screen.findByRole('button',{name:'Authorize and start'}) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    click('Edit team');
    expect(screen.getByText('Use requirement v5')).toBeTruthy();
    expect(post).not.toHaveBeenCalled();
  });

  it('shows detected files, then binds the edited checks and limits to the single reviewed dispatch',async()=>{
    const {props,post,detect}=fixture();
    detect.mockResolvedValueOnce({files:[{path:'index.html'},{path:'extra.txt'}]});
    render(<WorkDispatch {...props}/>);
    await fill();
    fireEvent.change(screen.getByLabelText('Total run limit'),{target:{value:'8'}});
    fireEvent.change(screen.getByLabelText('Parallel limit'),{target:{value:'1'}});
    click('Review team and permissions');
    await screen.findByText('extra.txt');
    expect(detect).toHaveBeenCalledWith('/api/v1/works/work/team-files-preview',
      {goal:'Update captions',criteria:'Check timings'});
    expect(post).not.toHaveBeenCalled();
    click('Edit file checks');
    click('Remove file 2');
    const writers=screen.getByLabelText('Check in');
    expect(within(writers).queryByRole('option',{name:'Review'})).toBeNull();
    fireEvent.change(writers,{target:{value:'writer'}});
    fireEvent.change(screen.getByLabelText('Required text (optional)'),{target:{value:'End titles'}});
    click('Review team and permissions');
    expect(screen.getByText('8 total runs · up to 1 at a time')).toBeTruthy();
    expect(screen.getByText(/Contains .*End titles/)).toBeTruthy();
    expect(screen.queryByText('extra.txt')).toBeNull();
    click('Authorize and start');
    await screen.findByRole('button',{name:'Pause dispatch'});
    expect(post).toHaveBeenCalledOnce();
    expect(detect).toHaveBeenCalledOnce();
    expect(post.mock.calls[0][1]).toEqual(expect.objectContaining({max_runs:8,max_parallel:1,
      files:[{path:'index.html',session_id:'writer',contains:'End titles'}]}));
  });

  it('does not silently authorize text-only work on detection failure or when the wrong writer is selected',async()=>{
    const {props,post,detect}=fixture();
    detect.mockRejectedValueOnce(Error('No response')).mockResolvedValueOnce({files:[{path:'summary.md'}]});
    render(<WorkDispatch {...props}/>);
    await fill();
    click('Review team and permissions');
    await screen.findByText(/Could not detect deliverables/);
    expect((screen.getByRole('button',{name:'Authorize and start'}) as HTMLButtonElement).disabled).toBe(true);
    click('Retry detection');
    await screen.findByText('summary.md');
    click('Edit file checks');
    fireEvent.change(screen.getByLabelText('Check in'),{target:{value:'writer'}});
    fireEvent.click(screen.getByRole('checkbox',{name:'Other'}));
    fireEvent.click(screen.getByRole('checkbox',{name:'Editor'}));
    expect(screen.getByText('Select a current writer for each file.')).toBeTruthy();
    expect((screen.getByRole('button',{name:'Review team and permissions'}) as HTMLButtonElement).disabled).toBe(true);
    click('Remove file 1');
    click('Review team and permissions');
    await screen.findByText(/Lead review only/);
    expect(post).not.toHaveBeenCalled();
    click('Authorize and start');
    await screen.findByRole('button',{name:'Pause dispatch'});
    expect(post.mock.calls[0][1]).toEqual(expect.objectContaining({files:[]}));
    expect(detect).toHaveBeenCalledTimes(2);
  });

  it('rejects ambiguous, absolute and escaping paths without preventing relative subfolders',()=>{
    const writers=[{id:'writer',name:'Editor'}];
    expect(fileIssue([{path:'reports/提案.md'}],writers,false)).toBe('');
    for(const path of ['','/private','../secret.txt','reports/../index','docs/.','c:/work','a//b','CON','lpt1.pdf','a*','a\\b']){
      expect(fileIssue([{path}],writers,false)).toContain('relative file path');
    }
    expect(fileIssue([{path:'doc.md'},{path:'DOC.md'}],writers,false)).toContain('duplicate');
    expect(fileIssue([{path:'doc.md'}],[],false)).toContain('write access');
    const limited=[{id:'notes',name:'Notes',output:'clip.md'}];
    expect(fileIssue([{path:'clip.md'}],limited,false)).toBe('');
    expect(fileIssue([{path:'wrong.md'}],limited,false)).toContain('authorized filename');
    expect(fileIssue([{path:'wrong.md',session_id:'notes'}],[...limited,...writers],false)).toContain('authorized filename');
    expect(fileIssue([{path:'wrong.md'}],[...limited,...writers],false)).toBe('');
  });

  it('reuses only the previous sessions and lead in a new opt-in draft, without the old authority or rules',async()=>{
    const {props,post,detect}=fixture({...team,state:'COMPLETED',phase:'FINISHED',lead_session_id:'writer',
      criteria:'Previous custom criteria',max_rounds:8,max_runs:6,max_parallel:1,
      verification:{state:'PASSED',checks:[{path:'old.txt',state:'PASSED',session_id:'writer',
        contains:null,version_id:'previous',run_id:'prior-run',sha256:'abcdef',bytes:368}]}});
    render(<WorkDispatch {...props}/>);
    await screen.findByText('Result saved');
    click('Autonomous team');
    click('New team run');
    const editor=screen.getByRole('checkbox',{name:'Editor'}) as HTMLInputElement;
    expect(editor.checked).toBe(false);
    click('Use previous members');
    expect(editor.checked).toBe(true);
    expect((screen.getByRole('checkbox',{name:'Review'}) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole('checkbox',{name:'Other'}) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText('Lead') as HTMLSelectElement).value).toBe('writer');
    expect((screen.getByLabelText('Round limit') as HTMLSelectElement).value).toBe('3');
    expect((screen.getByLabelText('Acceptance criteria') as HTMLTextAreaElement).value).toBe('');
    expect((screen.getByLabelText('Parallel limit') as HTMLSelectElement).value).toBe('');
    expect((screen.getByLabelText('Total run limit') as HTMLSelectElement).value).toBe('');
    expect(detect).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
    click('Review team and permissions');
    await screen.findByText(/No file checks specified/);
    expect(screen.queryByText('old.txt')).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it('leaves the selection empty instead of replacing a member who is busy or no longer available',async()=>{
    const {props,post}=fixture({...team,state:'STOPPED',session_ids:['writer','reviewer','closed']});
    props.activity=[{id:'occupied',session_id:'writer',state:'RUNNING',provider:'CODEX',
      task_id:'other',updated_at:'2026-11-01T00:00:00Z',requirement_version:4}];
    render(<WorkDispatch {...props}/>);
    await screen.findByText('Stopped');
    click('Autonomous team');
    click('New team run');
    const reuse=await screen.findByRole('button',{name:'Use previous members'}) as HTMLButtonElement;
    expect(reuse.disabled).toBe(true);
    expect(screen.getByText(/Choose members manually.*Editor.*closed/)).toBeTruthy();
    fireEvent.click(reuse);
    expect(screen.queryAllByRole('checkbox',{checked:true})).toHaveLength(0);
    expect(post).not.toHaveBeenCalled();
  });

  it('keeps the original request across a lost receipt and leaving the workbench',async()=>{
    const {props,post}=fixture();
    post.mockRejectedValueOnce(Error('No response'));
    const ui=render(<WorkDispatch {...props}/>);
    await fill();
    click('Review team and permissions');
    await screen.findByText(/Lead review only/);
    click('Authorize and start');
    await screen.findByText(/Receipt missing/);
    ui.unmount();
    render(<WorkDispatch {...props}/>);
    click('Autonomous team');
    click('Check original request');
    await screen.findByRole('button',{name:'Pause dispatch'});
    expect(post.mock.calls).toHaveLength(2);
    expect(post.mock.calls[0]).toEqual(post.mock.calls[1]);
  });

  it('maps questions to exact runs and submits only revision-bound pause, resume and stop commands',async()=>{
    const {props,post}=fixture({...team,phase:'WORKING',round:2,steps:[assignment]});
    props.activity=[{id:'run-x',session_id:'writer',state:'WAITING_INPUT',provider:'CODEX',requirement_version:4,
      task_id:'captions',updated_at:'2026-11-01T00:00:00Z'}];
    render(<WorkDispatch {...props}/>);
    fireEvent.click(await screen.findByRole('button',{name:/Answer question · Check captions/}));
    expect(props.onOpenRun).toHaveBeenCalledWith({sessionId:'writer',runId:'run-x'});
    click('Pause dispatch');
    fireEvent.click(await screen.findByRole('button',{name:'Resume from checkpoint'}));
    await screen.findByRole('button',{name:'Pause dispatch'});
    click('Stop team');
    expect(post.mock.calls).toHaveLength(2);
    click('Confirm stop');
    await screen.findByText('Stopped');
    expect(post.mock.calls).toEqual(['pause','resume','stop'].map((action,i)=>
      ['/api/v1/works/work/team/t1/'+action,{expected_revision:i+2,request_id:expect.any(String)}]));
  });

  it('asks for a distinct extra round when the current budget is exhausted',async()=>{
    const {props,post}=fixture({...team,state:'HELD',round:3,can_resume:true,
      reason_code:'TEAM_ROUND_LIMIT',feedback:'Correct the credits'});
    render(<WorkDispatch {...props}/>);
    await screen.findByText('Correct the credits');
    expect(post).not.toHaveBeenCalled();
    expect(screen.queryByRole('button',{name:'Resume from checkpoint'})).toBeNull();
    click('Authorize one more round');
    await screen.findByRole('button',{name:'Pause dispatch'});
    expect(post.mock.calls[0][0]).toBe('/api/v1/works/work/team/t1/resume');
  });

  it('opens the exact saved result and retains its handoff history',async()=>{
    const {props}=fixture({...team,state:'COMPLETED',phase:'FINISHED',round:2,
      result:{artifact_id:'output',version:2,title:'Final captions',body:'Checked credits'},
      steps:[{...assignment,state:'COMPLETED',completed_at:'2026-12-20T03:00:00Z'}]});
    render(<WorkDispatch {...props}/>);
    await screen.findByText('Result saved');
    click('Autonomous team');
    fireEvent.click(await screen.findByRole('button',{name:'Open final result ↗'}));
    expect(props.onOpenArtifact).toHaveBeenCalledWith('output',2);
    fireEvent.click(screen.getByText(/Saved checkpoints/));
    fireEvent.click(within(screen.getByRole('region',{name:'Team progress'})).getByRole('button',{name:/View run details/}));
    expect(props.onOpenRun).toHaveBeenCalledWith({sessionId:'writer',runId:'run-x'});
  });

  it('distinguishes failed checks from saved files and links their original run and handoff',async()=>{
    const check={path:'index.html',session_id:'writer',contains:'End titles',run_id:'run-x',
      version_id:'v42',sha256:'abcdef',bytes:248};
    const {props}=fixture({...team,state:'HELD',reason_code:'TEAM_RUN_LIMIT',runs_used:6,max_runs:6,max_parallel:2,
      feedback:'文件核验未通过 · notes.md · TEAM_FILE_EMPTY\nPlease finish the notes.',
      open_issues:[{id:'open',title:'Notes',problem:'Notes still pending'}],
      verification:{state:'FAILED',checks:[{...check,state:'PASSED'},
        {...check,path:'notes.md',state:'FAILED',reason_code:'TEAM_FILE_EMPTY',sha256:null,bytes:0}]},
      steps:[{...assignment,state:'COMPLETED',handoff:{summary:'Timing checked',checks:['4 seconds confirmed'],
        unresolved:['Notes still pending'],decisions:['Use one line'],files:['index.html'],truncated:false}}]});
    render(<WorkDispatch {...props}/>);
    await screen.findByText('1 / 2 passed');
    expect(screen.getByText('Empty file')).toBeTruthy();
    expect(screen.getByText(/File check failed · notes.md · Empty file/)).toBeTruthy();
    expect(screen.getByText('6 / 6')).toBeTruthy();
    expect(screen.getByText('Up to 2 in parallel')).toBeTruthy();
    expect(screen.queryByRole('button',{name:/Authorize one more round|Resume from checkpoint/})).toBeNull();
    expect(screen.getByRole('button',{name:'View checked file index.html'})).toBeTruthy();
    expect(screen.queryByRole('button',{name:'View checked file notes.md'})).toBeNull();
    click('Open run for index.html');
    expect(props.onOpenRun).toHaveBeenCalledWith({sessionId:'writer',runId:'run-x'});
    fireEvent.click(screen.getByText(/Saved checkpoints/));
    expect(within(screen.getByRole('region',{name:'Still needs verification'})).getByText('Notes still pending')).toBeTruthy();
    fireEvent.click(screen.getByText(/Handoff · Issues reported 1/));
    expect(screen.getByText('4 seconds confirmed')).toBeTruthy();
    expect(screen.getByText('Use one line')).toBeTruthy();
  });

  it('keeps past failures in the historical handoff after a later recheck closed them',async()=>{
    const handoff={summary:'Timing notes',checks:[],decisions:[],files:[],truncated:false};
    const {props}=fixture({...team,state:'COMPLETED',phase:'FINISHED',round:2,open_issues:[],steps:[
      {...assignment,round:1,task_id:'original',state:'COMPLETED',handoff:{...handoff,unresolved:['Credits cut off']}},
      {...assignment,state:'COMPLETED',handoff:{...handoff,unresolved:[],resolutions:[{id:'fix-1',evidence:'Checked final frame'}]}},
    ]});
    render(<WorkDispatch {...props}/>);
    await screen.findByText('Result saved');
    click('Autonomous team');
    expect(screen.queryByRole('region',{name:'Still needs verification'})).toBeNull();
    fireEvent.click(screen.getByText(/Saved checkpoints/));
    expect(screen.getByText('Credits cut off').closest('details')?.open).toBe(false);
    fireEvent.click(screen.getByText(/Handoff · Rechecks 1/));
    expect(screen.getByText('fix-1').textContent).toBe('fix-1');
    expect(screen.getByText(/Checked final frame/)).toBeTruthy();
  });

  it('rejects invalid check and handoff records before replacing the last team snapshot',()=>{
    for(const partial of [{verification:{state:'PASSED',checks:[null]}},
      {steps:[{...assignment,handoff:{summary:'partial'}}]}, {runs_used:'unknown'}]){
      expect(()=>readTeamSnapshot({work_revision:7,team:{...team,...partial} as WorkTeam},'work')).toThrow(/Invalid team receipt/);
    }
  });

  it('labels retrieved handoffs as prior runs, including their reference',()=>{
    const retrieved=readSharedContext({status:'READY',coverage:{vector_index:'LOCAL',vectors_reused:5,unindexed:2},
      items:[{ref:{kind:'handoff',ref_id:'source-run'},title:'Timing',body:'Four seconds'}]});
    render(<WorkSharedContext frozen value={retrieved!}/>);
    fireEvent.click(screen.getByText(/Shared with this run/));
    expect(screen.getByText('Local vector index · 5 reused · 2 not yet indexed')).toBeTruthy();
    expect(screen.getByText('From prior run · source-run')).toBeTruthy();
  });
});
