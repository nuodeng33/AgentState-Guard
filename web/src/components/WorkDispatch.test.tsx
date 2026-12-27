import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiActionError, type ApiClient } from '../api/client';
import WorkDispatch, { DispatchDrafts } from './WorkDispatch';

const fixture = () => {
  const sessions = ['windows', 'ubuntu'].map((id,i)=>({id,work_id:'w',provider:'CODEX',nickname:id,
    source_id:id,scope_id:'scope-'+id,scope_root:i?'/workspace/a':'C:/Work/a',task_id:'task',read_only:true,
    state:'READY',revision:i+3,capabilities:{send:true}}));
  const post = vi.fn(async (path:string, body: Record<string,unknown>):Promise<unknown> => {
    if(path.endsWith('/division-preview')) return {rows:sessions.map(s=>({session_id:s.id,input:'Check '+s.id}))};
    if(path.endsWith('/context-sharing'))return {revision:2,enabled:body.enabled};
    if(path.endsWith('/context-preview'))return {status:'READY',items:[{ref:{kind:'review',ref_id:'r'},body:'Inspect the subtitle timing'}]};
    const parts = path.split('/');
    const id = parts[parts.length - 2];
    return {run_id:'run-'+id,session_id:id,revision:5};
  });
  const client={get:vi.fn(async (path:string)=>{
    if(path.endsWith('/team'))return {team:null,work_revision:1};
    if(path.endsWith('/context-sharing')) return {enabled:true};
    if(path.includes('/discovery/sources'))return {items:sessions.map(s=>({label:s.id,source_id:s.source_id}))};
    return {items:sessions,has_more:false};
  }),post} as unknown as ApiClient;
  const props={client,workId:'w',version:1,revision:1,drafts:new DispatchDrafts(),tasks:[{id:'task',title:'Title timing'}],
    artifacts:[{id:'art',title:'Cut',version:2}],visible:true,onCreate:vi.fn(),onAgents:vi.fn(),onManageSessions:vi.fn(),
    onOpenRun:vi.fn(),onRevision:vi.fn(),activity:[]};
  return {post,props,sessions};
};
afterEach(cleanup);
describe('Work dispatch',()=>{
  it('allows a live Kimi text reviewer to receive a manual assignment and excludes it from team selections',async()=>{
    const {props,post,sessions}=fixture();
    Object.assign(sessions[1],{provider:'KIMI_CODE',nickname:'Kimi review',task_id:null,
      store_id:'ASG_KIMI_TEXT_REVIEW',capabilities:{send:true,write:false,scope_enforcement:'NO_TOOLS'},
      dispatch_readiness:{state:'READY',source_kind:'WSL'}});
    render(<WorkDispatch {...props}/>);
    fireEvent.click(await screen.findByRole('button',{name:/Assign to Kimi review/}));
    fireEvent.change(screen.getByLabelText('Work instruction'),{target:{value:'Check the announcement'}});
    fireEvent.click(screen.getByRole('button',{name:'Review instruction'}));
    expect(screen.getByText('Text review only · /workspace/a')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Confirm dispatch'}));
    await waitFor(()=>expect(post).toHaveBeenCalledWith('/api/v1/works/w/sessions/ubuntu/dispatch',
      expect.objectContaining({input:'Check the announcement'})));
    fireEvent.click(screen.getByRole('button',{name:'Autonomous team'}));
    await screen.findByLabelText('Acceptance criteria');
    expect(screen.queryByRole('checkbox',{name:/Kimi review/})).toBeNull();
    expect(post).toHaveBeenCalledOnce();
  });

  it('refreshes an archived participant on the visible desk without losing the written instruction',async()=>{
    vi.useFakeTimers();
    try{
      const {props,sessions}=fixture(), changed=vi.fn();
      await act(async()=>{render(<WorkDispatch {...props} onParticipants={changed}/>);});
      fireEvent.click(screen.getByRole('button',{name:/Assign to windows/i}));
      fireEvent.change(screen.getByLabelText('Work instruction'),{target:{value:'Keep this instruction'}});
      sessions[0].state='ARCHIVED';
      await act(async()=>{await vi.advanceTimersByTimeAsync(8000);});
      expect(screen.queryByRole('button',{name:/Assign to windows/i})).toBeNull();
      expect((screen.getByLabelText('Work instruction') as HTMLTextAreaElement).value).toBe('Keep this instruction');
      expect((screen.getByRole('button',{name:'Review instruction'}) as HTMLButtonElement).disabled).toBe(true);
      expect(changed).toHaveBeenLastCalledWith('w',[{id:'ubuntu',task_id:'task',name:'ubuntu'}]);
    }finally{vi.useRealTimers();}
  });
  it('publishes only loaded non-archived participants from this Work without notifying again on draft edits',async()=>{
    const {props,sessions}=fixture();
    sessions[1].state='ARCHIVED';
    const changed=vi.fn();
    const view=render(<WorkDispatch {...props} onParticipants={changed}/>);
    await waitFor(()=>expect(changed).toHaveBeenCalledWith('w',[{id:'windows',task_id:'task',name:'windows'}]));
    fireEvent.change(screen.getByLabelText('Work instruction'),{target:{value:'Keep this draft'}});
    view.rerender(<WorkDispatch {...props} onParticipants={(w,p)=>changed(w,p)}/>);
    expect(changed).toHaveBeenCalledTimes(1);
    view.rerender(<WorkDispatch {...props} workId="different" onParticipants={changed}/>);
    await screen.findByRole('button',{name:'Reload recipients'});
    expect(changed).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button',{name:/Assign to windows/i})).toBeNull();
  });
  it('offers a first task or agent in the empty workspace without showing a disabled form',async()=>{
    const {props,sessions}=fixture();
    sessions.length=0;
    const onNewTask=vi.fn();
    render(<WorkDispatch {...props} tasks={[]} onNewTask={onNewTask}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Create task'}));
    expect(onNewTask).toHaveBeenCalledOnce();
    expect(screen.queryByLabelText('Work instruction')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Write a draft'}));
    expect(screen.getByLabelText('Work instruction')).toBeTruthy();
  });
  it('shows the message in its confirmation and opens the waiting question for this session',async()=>{
    const {props}=fixture();
    const view=render(<WorkDispatch {...props}/>);
    fireEvent.click(await screen.findByRole('button',{name:/Assign to windows/i}));
    fireEvent.change(screen.getByLabelText('Work instruction'),{target:{value:'Check the timing at the end'}});
    fireEvent.click(screen.getByRole('button',{name:'Review instruction'}));
    expect(screen.getByText('Check the timing at the end')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Edit assignments'}));
    view.rerender(<WorkDispatch {...props} activity={[{id:'r',session_id:'windows',task_id:'task',state:'WAITING_INPUT',provider:'CODEX',updated_at:'2026-11-29T12:00:00Z',requirement_version:1}]}/>);
    fireEvent.click(screen.getByRole('button',{name:'Answer question'}));
    expect(props.onOpenRun).toHaveBeenCalledWith({sessionId:'windows',runId:'r'});
  });
  it('dispatches and starts an authorized WSL session in one request; uncertain receipts reuse the frozen command',async()=>{
    const {props,post,sessions}=fixture();
    Object.assign(sessions[0],{state:'DISCONNECTED',dispatch_readiness:{state:'UNAVAILABLE',reason_code:'SESSION_RECONCILIATION_REQUIRED'}});
    Object.assign(sessions[1],{state:'DISCONNECTED',dispatch_readiness:{state:'CAN_START',source_kind:'WSL'}});
    let finish:(value:unknown)=>void=()=>{};
    const path='/api/v1/works/w/sessions/ubuntu/dispatch';
    post.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
    render(<WorkDispatch {...props}/>);
    const unavailable=await screen.findByRole('button',{name:/Assign to windows/i});
    expect((unavailable as HTMLButtonElement).disabled).toBe(true);
    expect((await screen.findByText(/Start WSL on dispatch/)).textContent).toContain('Start WSL');
    fireEvent.click(screen.getByRole('button',{name:/Assign to ubuntu/i}));
    fireEvent.change(screen.getByLabelText('Work instruction'),{target:{value:'Check mix'}});
    fireEvent.click(screen.getByRole('button',{name:'Review instruction'}));
    fireEvent.click(screen.getByRole('button',{name:'Confirm dispatch'}));
    expect((await screen.findByRole('status')).textContent).toContain('Background start requested');
    expect(post.mock.calls.map(([p])=>p)).toEqual([path]);
    // The Core completed the wake, but the result packet was lost.
    Object.assign(sessions[1],{state:'READY',dispatch_readiness:{state:'READY'}});
    finish(Promise.reject(new ApiActionError(503,'SESSION_WAKE_TIMEOUT')));
    await screen.findByText(/Still waiting for the session/);
    fireEvent.click(screen.getByRole('button',{name:'Retry same request'}));
    await screen.findByRole('button',{name:/View execution/});
    expect(post.mock.calls[1]).toEqual(post.mock.calls[0]);
  });
  it('sends two reviewed assignments and recovers a lost receipt without sending the other one again', async()=>{
    const {props,post} = fixture();const original=post.getMockImplementation()!;let uncertain=true;
    post.mockImplementation(async(path,body)=>{
      if(path.includes('/ubuntu/runs') && uncertain){uncertain=false;throw Error('offline');}
      return original(path,body);
    });
    render(<WorkDispatch {...props}/>);
    await screen.findByRole('button',{name:/Assign to windows/i});
    fireEvent.change(screen.getByLabelText('Work object'),{target:{value:'artifact:art:2'}});
    fireEvent.change(screen.getByLabelText('Work instruction'),{target:{value:'Inspect subtitle timing'}});
    fireEvent.click(screen.getByRole('button',{name:/Assign to windows/i}));
    fireEvent.click(screen.getByRole('button',{name:/Assign to ubuntu/i}));
    fireEvent.click(screen.getByRole('button',{name:'Draft division with AI'}));
    await waitFor(()=>expect((screen.getAllByLabelText('Individual instruction')[1] as HTMLTextAreaElement).value).toBe('Check ubuntu'));
    fireEvent.click(screen.getByRole('button',{name:'Review parallel dispatch'}));
    expect(post.mock.calls.filter(([p])=>p.endsWith('/runs'))).toHaveLength(0);
    fireEvent.click(screen.getByRole('button',{name:'Confirm dispatch'}));
    fireEvent.click(await screen.findByRole('button',{name:'Retry same request'}));
    await waitFor(()=>expect(screen.getAllByRole('button',{name:/View execution/})).toHaveLength(2));
    const sent=post.mock.calls.filter(([p])=>p.endsWith('/runs'));expect(sent).toHaveLength(3);
    expect(sent[1]).toEqual(sent[2]);expect(sent[0][1]).toMatchObject({requirement_version:1,input:'Check windows',context_refs:[{kind:'artifact',ref_id:'art',version:2}]});
    expect(sent[1][1]).toMatchObject({expected_revision:4,input:'Check ubuntu'});
  });
  it('keeps other task participants visible and opens an explicitly authorized setup for the new task', async()=>{
    const {props, post} = fixture();
    render(<WorkDispatch {...props} tasks={[...props.tasks,{id:'new-task',title:'New task'}]}/>);
    await screen.findByRole('button',{name:/Assign to windows/i});
    fireEvent.change(screen.getByLabelText('Work object'),{target:{value:'task:new-task:'}});
    fireEvent.click(screen.getByRole('button',{name:/Create task session with windows/i}));
    expect(props.onCreate).toHaveBeenCalledWith('new-task', expect.objectContaining({id:'windows',task_id:'task'}));
    expect(post).not.toHaveBeenCalled();
  });
  it('shows the scoped preview, holds stale drafts and keeps both human choices when the coordinator is unavailable',async()=>{
    const {props,post}=fixture();const original=post.getMockImplementation()!;
    post.mockImplementation((p,b)=>p.endsWith('/division-preview')?Promise.reject(new ApiActionError(409,'COORDINATOR_UNCONFIGURED')):original(p,b));
    const view=render(<WorkDispatch {...props}/>);
    await screen.findByRole('button',{name:/Assign to windows/i});
    fireEvent.change(screen.getByLabelText('Work instruction'),{target:{value:'Review cut'}});
    fireEvent.click(screen.getByRole('button',{name:/Assign to windows/i}));
    fireEvent.click(screen.getByRole('button',{name:'Preview shared material'}));
    expect(await screen.findByText('Inspect the subtitle timing')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:/Assign to ubuntu/i}));
    fireEvent.click(screen.getByRole('button',{name:'Draft division with AI'}));
    await screen.findByText(/Configure the advisory model/);
    expect(post.mock.calls.some(([p])=>p.endsWith('/runs'))).toBe(false);
    view.rerender(<WorkDispatch {...props} version={2}/>);
    expect((screen.getByRole('button',{name:'Review parallel dispatch'}) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button',{name:'Use current version'}));
    expect((screen.getByLabelText('Work instruction') as HTMLTextAreaElement).value).toBe('Review cut');
    fireEvent.click(within(screen.getByRole('region',{name:'Work coordination'})).getByRole('button',{name:'Add agent'}));
    expect(props.onCreate).toHaveBeenCalledWith(undefined);
  });
});
