import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,describe,expect,it,vi} from 'vitest';
import type {ApiClient} from '../api/client';
import {normalizeSession} from '../api/execution';
import WorkStagePlan from './WorkStagePlan';

const tasks=[{id:'a',title:'Captions',depends_on:[]},{id:'b',title:'Mix',depends_on:['a']}];
const sessions=['a','b','c'].map((id,i)=>normalizeSession({id,work_id:'w',source_id:'local',provider:'CODEX',read_only:i===0,
  scope_id:'scope-'+id,scope_root:'C:/'+id,task_id:i===0?'a':i===1?'b':null,revision:1,
  state:i===2?'DISCONNECTED':'READY',dispatch_readiness:i===2?{state:'CAN_START',source_kind:'NATIVE'}:{state:'READY'},capabilities:{send:true}}));
const plan={id:'plan',state:'ACTIVE',revision:5,requirement_version:2,steps:[
  {task_id:'a',session_id:'a',instruction:'Check captions',depends_on:[],state:'RUNNING',run_id:'run-a'},
  {task_id:'b',session_id:'b',instruction:'Check sound',depends_on:['a'],state:'WAITING'},
]};
const fixture=(current:typeof plan|null=null)=>{
  const get=vi.fn(async()=>({plan:current,work_revision:10}));
  const post=vi.fn(async()=>({plan,work_revision:11}));
  return {get,post,props:{client:{get,post} as unknown as ApiClient,workId:'w',version:2,revision:10,visible:true,sharing:true,tasks,sessions,
    sessionLabel:(s:{id:string})=>'Agent '+s.id,activity:[],onRevision:vi.fn(),onOpenRun:vi.fn()}};
};
const click=(name:string)=>fireEvent.click(screen.getByRole('button',{name}));
const choose=(title:string,id:string,text:string)=>{
  fireEvent.click(screen.getByRole('checkbox',{name:title}));
  fireEvent.change(screen.getByLabelText('Agent for '+title),{target:{value:id}});
  fireEvent.change(screen.getByLabelText('Instruction for '+title),{target:{value:text}});
};
afterEach(cleanup);
describe('Stage dispatch plan',()=>{
  it('keeps live Kimi sessions out of automatic assignments',async()=>{
    const {props,post}=fixture();
    const kimi=normalizeSession({id:'k',work_id:'w',provider:'KIMI_CODE',store_id:'ASG_KIMI_TEXT_REVIEW',
      source_id:'ubuntu',state:'READY',read_only:true,dispatch_readiness:{state:'READY'},
      capabilities:{scope_enforcement:'NO_TOOLS',write:false,send:true}});
    render(<WorkStagePlan {...props} sessions={[kimi]}/>);
    click('Automatic dispatch plan');
    fireEvent.click(await screen.findByRole('checkbox',{name:'Mix'}));
    const picker=screen.getByLabelText('Agent for Mix') as HTMLSelectElement;
    expect(Array.from(picker.options).map(item=>item.value)).toEqual(['']);
    expect(post).not.toHaveBeenCalled();
  });
  it('requires unfinished prerequisites and explicit review of eligible sessions and exact step instructions',async()=>{
    const {props,post,get}=fixture();
    render(<WorkStagePlan {...props}/>);
    click('Automatic dispatch plan');
    await screen.findByRole('checkbox',{name:'Mix'});
    choose('Mix','c','Check sound');
    expect((screen.getByRole('button',{name:'Review entire plan'}) as HTMLButtonElement).disabled).toBe(true);
    const options=Array.from((screen.getByLabelText('Agent for Mix') as HTMLSelectElement).options).map(o=>o.value);
    expect(options).toEqual(['','b','c']);
    choose('Captions','a','Check captions');
    click('Review entire plan');
    expect(post).not.toHaveBeenCalled();
    expect(screen.getByText(/Starts in background/)).toBeTruthy();
    expect(screen.getByText('Check captions')).toBeTruthy();
    expect(screen.getByText(/receive excerpts of their direct predecessors/)).toBeTruthy();
    expect(screen.getByText('Check sound')).toBeTruthy();
    get.mockResolvedValue({plan,work_revision:11});
    click('Authorize automatic dispatch');
    await waitFor(()=>expect(props.onRevision).toHaveBeenCalledWith(11));
    expect(post).toHaveBeenCalledWith('/api/v1/works/w/stage-plan',{request_id:expect.any(String),expected_revision:10,
      requirement_version:2,consent:true,steps:[{task_id:'a',session_id:'a',instruction:'Check captions'},{task_id:'b',session_id:'c',instruction:'Check sound'}]});
  });
  it('holds a stale review, accepts an already completed prerequisite and rechecks an ambiguous receipt with the original id',async()=>{
    const {props,post,get}=fixture();
    const done=[{...tasks[0],stage:{state:'COMPLETED'}},tasks[1]];
    const view=render(<WorkStagePlan {...props} sharing={false} tasks={done}/>);
    click('Automatic dispatch plan');
    await screen.findByRole('checkbox',{name:'Mix'});
    choose('Mix','b','Verify fade');
    click('Review entire plan');
    expect(screen.getByText(/Only task dependencies are shared/)).toBeTruthy();
    view.rerender(<WorkStagePlan {...props} sharing={false} tasks={done} version={3}/>);
    expect((screen.getByRole('button',{name:'Authorize automatic dispatch'}) as HTMLButtonElement).disabled).toBe(true);
    click('Edit plan');click('Review entire plan');
    post.mockRejectedValueOnce(new Error('lost receipt'));
    click('Authorize automatic dispatch');
    get.mockResolvedValue({plan,work_revision:11});
    fireEvent.click(await screen.findByRole('button',{name:'Check same request'}));
    await waitFor(()=>expect(props.onRevision).toHaveBeenCalledWith(11));
    expect(post.mock.calls[1]).toEqual(post.mock.calls[0]);
  });
  it('links the exact run for a question and revokes against the plan revision',async()=>{
    const {props,post,get}=fixture(plan);
    render(<WorkStagePlan {...props} activity={[{id:'run-a',session_id:'a',task_id:'a',provider:'CODEX',state:'WAITING_INPUT',updated_at:'now',requirement_version:2}]}/>);
    fireEvent.click(await screen.findByRole('button',{name:/Automatic dispatch plan/}));
    fireEvent.click(await screen.findByRole('button',{name:/Answer question/}));
    expect(props.onOpenRun).toHaveBeenCalledWith({sessionId:'a',runId:'run-a'});
    const revoked={...plan,state:'REVOKED'};
    get.mockResolvedValue({plan:revoked,work_revision:11});post.mockResolvedValue({plan:revoked,work_revision:11});
    click('Revoke remaining dispatches');
    await screen.findByRole('button',{name:'Create another plan'});
    expect(post).toHaveBeenCalledWith('/api/v1/works/w/stage-plan/plan/revoke',{request_id:expect.any(String),expected_revision:5});
  });
});
