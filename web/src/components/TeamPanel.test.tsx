import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type ApiClient } from '../api/client';
import {readSharedContext} from '../api/execution';
import { type WorkTeam } from '../api/team';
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
  const props={client:{get,post} as unknown as ApiClient,workId:'work',version:4,revision:7,
    requirement:'Update captions',drafts:new DispatchDrafts(),tasks:[],artifacts:[],visible:true,
    onCreate:vi.fn(),onOpenRun:vi.fn(),onAgents:vi.fn(),onManageSessions:vi.fn(),onRevision:vi.fn(),
    onOpenArtifact:vi.fn(),activity:[] as WorkRunActivity[]};
  return {post,get,props};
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
  it('waits for the first inventory without requesting another dispatch',async()=>{
    const {props,post}=fixture({...team,reason_code:'TEAM_WAITING_DISCOVERY'});
    render(<WorkDispatch {...props}/>);
    expect(await screen.findByText('Checking agents before resuming')).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Resume'})).toBeNull();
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
    expect(post).not.toHaveBeenCalled();
    click('Authorize and start');
    await screen.findByRole('button',{name:'Pause dispatch'});
    expect(post).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledWith('/api/v1/works/work/team',{
      request_id:expect.any(String),expected_revision:7,requirement_version:4,goal:'Update captions',
      criteria:'Check timings',session_ids:['writer','reviewer'],lead_session_id:'writer',max_rounds:4,consent:true,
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

  it('keeps the original request across a lost receipt and leaving the workbench',async()=>{
    const {props,post}=fixture();
    post.mockRejectedValueOnce(Error('No response'));
    const ui=render(<WorkDispatch {...props}/>);
    await fill();
    click('Review team and permissions');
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
    fireEvent.click(within(screen.getByRole('region',{name:'Team progress'})).getByRole('button',{name:/View output/}));
    expect(props.onOpenRun).toHaveBeenCalledWith({sessionId:'writer',runId:'run-x'});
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
