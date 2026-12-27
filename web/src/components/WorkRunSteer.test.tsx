import {act,cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,describe,expect,it,vi} from 'vitest';
import {ApiActionError,type ApiClient} from '../api/client';
import {normalizeRun,normalizeSession,type RunEvent} from '../api/execution';
import {I18nProvider} from '../i18n/I18nProvider';
import WorkRunSteer,{type SteerDraft} from './WorkRunSteer';

const session=normalizeSession({id:'session-a',work_id:'work',provider:'CODEX',state:'READY',source_id:'local',
  revision:81,nickname:'Editor',native_session_id:'original',capabilities:{steer:true,send:true}});
const run=normalizeRun({id:'run-a',session_id:'session-a',state:'RUNNING',revision:4,requirement_version:1,
  baseline_id:'snapshot-before',native_turn_id:'turn-a',dispatch_state:'ACCEPTED',last_seq:11});
const accepted=(request_id:string)=>({run_id:run.id,session_id:session.id,request_id,state:'ACCEPTED'});
const input='Keep the original and save a copy.';
const endpoint='/api/v1/works/work/sessions/session-a/runs/run-a/steer';
const event=(kind:string,request_id:string,seq=13):RunEvent=>({seq,kind,created_at:'now',payload:{request_id}});
const edit=(value=input)=>fireEvent.change(screen.getByLabelText('Additional instructions'),{target:{value}});
const click=(name:string)=>fireEvent.click(screen.getByRole('button',{name}));
const send=()=>click('Send guidance');
const open=()=>click('Guide current task');

function fixture(locale='en-US'){
  const get=vi.fn(async (_path:string):Promise<unknown>=>({items:[],has_more:false}));
  const post=vi.fn(async (_path:string,body:{request_id:string}):Promise<unknown>=>accepted(body.request_id));
  const onChanged=vi.fn();
  const props={client:{get,post} as unknown as ApiClient,workId:'work',session,run,visible:true,disabled:false,
    memory:new Map<string,SteerDraft>(),events:[] as RunEvent[],onChanged};
  const page=(overrides:Partial<typeof props>={})=><I18nProvider systemLanguage={locale}>
    <WorkRunSteer {...props} {...overrides}/>
  </I18nProvider>;
  const view=render(page());
  return {props,get,post,onChanged,show:(overrides:Partial<typeof props>)=>view.rerender(page(overrides)),unmount:view.unmount};
}

afterEach(cleanup);

describe('steer the confirmed current turn',()=>{
  const kimi={id:session.id,work_id:'work',provider:'KIMI_CODE',source_id:'ubuntu',state:'READY',
    store_id:'ASG_KIMI_TEXT_REVIEW',read_only:true,native_session_id:'reviewer',
    capabilities:{steer:true,steer_protocol:'KIMI_ACP',scope_enforcement:'NO_TOOLS',send:true,write:false}};
  const prompt={id:run.id,session_id:session.id,state:'RUNNING',revision:7,dispatch_state:'ACCEPTED',steer_ready:true};

  it('requires a verified Kimi profile and an explicit live prompt signal, even if an ID is supplied',()=>{
    for(const changed of [{read_only:false},{state:'DISCONNECTED'},{store_id:'other'},
      ...[{steer_protocol:'DSH_NEXT_STEP'},{steer:'true'},{write:true},{scope_enforcement:'UNKNOWN'}]
        .map(fields=>({capabilities:{...kimi.capabilities,...fields}}))]){
      expect(normalizeSession({...kimi,...changed}).capabilities.steer).toBe(false);
    }
    for(const changed of [{steer_ready:false},{steer_ready:'true'},{steer_ready:undefined,native_turn_id:'borrowed'},
      {dispatch_state:'SENDING'},{state:'WAITING_INPUT'},{state:'COMPLETED'}]){
      expect(normalizeRun({...prompt,...changed},kimi.provider).steer_ready).toBe(false);
    }
    expect(normalizeRun(prompt,'CODEX').steer_ready).toBe(false);
    expect(normalizeRun(prompt,'DEEPSEEK_HARNESS').steer_ready).toBe(false);
  });

  it.each(['en-US','zh-CN'])('sends one explicit Kimi guidance request without a native turn ID (%s)',async locale=>{
    const {post,show}=fixture(locale);
    const zh=locale==='zh-CN';
    const reviewer=normalizeSession(kimi);
    const update=(ready:boolean)=>show({session:reviewer,run:normalizeRun({...prompt,steer_ready:ready},kimi.provider)});
    update(false);
    click(zh?'引导当前任务':'Guide current task');
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).disabled).toBe(true);
    update(true);
    expect(screen.getByText(zh?/可能重新生成当前答复/:/may regenerate the current reply/)).toBeTruthy();
    fireEvent.change(screen.getByRole('textbox'),{target:{value:'Check the opening time.'}});
    click(zh?'发送引导':'Send guidance');
    await screen.findByText(zh?/Kimi 已接收补充要求/:/Kimi accepted your guidance/);
    expect(post.mock.calls).toEqual([[endpoint,{request_id:expect.any(String),expected_revision:7,input:'Check the opening time.'}]]);
  });

  it('never redirects an unconfirmed Kimi command to a new prompt or the next-instruction slot',async()=>{
    const {post,show}=fixture();
    show({session:normalizeSession(kimi),run:normalizeRun(prompt,kimi.provider)});
    post.mockRejectedValueOnce(new ApiActionError(503));
    open();edit('Review only this draft.');send();
    await screen.findByText(/Delivery is unconfirmed/);
    expect(screen.queryByRole('button',{name:'Send guidance'})).toBeNull();
    expect(post.mock.calls.map(([path])=>path)).toEqual([endpoint]);
  });

  it('requires a provider-specific capability and keeps the dispatch baseline separate from file results',()=>{
    expect(session.capabilities.steer).toBe(true);
    expect(run.steer_ready).toBe(true);
    expect(run.baseline_id).toBe('snapshot-before');
    expect(normalizeRun({id:'r',state:'RUNNING',baseline_id:55}).baseline_id).toBeUndefined();
    expect(normalizeRun({id:'r',state:'RUNNING',dispatch_state:'ACCEPTED'}).steer_ready).toBe(false);
    for(const value of ['true',1,null,undefined,false]){
      expect(normalizeSession({id:'s',provider:'CODEX',capabilities:{steer:value}}).capabilities.steer).toBe(false);
    }
    expect(normalizeSession({id:'s',provider:'DEEPSEEK_HARNESS',capabilities:{steer:true}}).capabilities.steer).toBe(false);
  });

  it('distinguishes DSH inbox acceptance from the next step picking up guidance',async()=>{
    const {post,show}=fixture();
    const raw={id:session.id,work_id:'work',native_session_id:'dsh-agent',source_id:'local',
      provider:'DEEPSEEK_HARNESS',state:'READY',read_only:true,
      capabilities:{steer:true,steer_protocol:'DSH_NEXT_STEP',send:true,scope_enforcement:'NO_TOOLS',write:false}};
    for(const mismatch of [{source_id:'remote'},{read_only:false},
      {capabilities:{...raw.capabilities,scope_enforcement:'UNAVAILABLE'}},
      {capabilities:{...raw.capabilities,steer_protocol:'unknown'}},
      {capabilities:{...raw.capabilities,write:true}}]){
      expect(normalizeSession({...raw,...mismatch}).capabilities.steer).toBe(false);
    }
    const reviewer=normalizeSession(raw);
    show({session:reviewer});open();
    expect(screen.getByText(/DSH finishes its current step/)).toBeTruthy();
    edit('Change the time to 11:25.');send();
    await screen.findByText(/DSH received the guidance/);
    const request_id=post.mock.calls[0][1].request_id;
    const claim={...event('STATUS',request_id),payload:{kind:'guidance.claimed',request_id}};
    show({session:reviewer,events:[claim]});
    expect(screen.getByText('DSH picked up the guidance in this turn.')).toBeTruthy();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toBe(endpoint);
  });

  it('sends a distinct explicit command with the run revision, keeps the current turn and clears the confirmed draft',async()=>{
    const {post,get,onChanged}=fixture();
    expect(screen.queryByRole('textbox')).toBeNull();
    open();edit('   ');send();
    expect(post).not.toHaveBeenCalled();
    edit(input);
    expect(screen.getByText(/current turn/)).toBeTruthy();
    const button=screen.getByRole('button',{name:'Send guidance'});
    fireEvent.click(button);fireEvent.click(button);
    await screen.findByText(/Guidance accepted/);
    expect(post.mock.calls).toEqual([[endpoint,{expected_revision:4,request_id:expect.any(String),input}]]);
    expect(get).not.toHaveBeenCalled();
    expect(onChanged).toHaveBeenCalledOnce();
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('');
  });

  it('offers an explanation instead of a queue or restart for unsupported sessions',()=>{
    const {show,post}=fixture('zh-CN');
    show({session:{...session,provider:'DEEPSEEK_HARNESS'}});
    expect(screen.getByText('此成员不支持中途引导。')).toBeTruthy();
    expect(screen.queryByRole('button')).toBeNull();
    show({session:{...session,capabilities:{...session.capabilities,steer:false}}});
    expect(screen.getByText('此成员不支持中途引导。')).toBeTruthy();
    expect(post).not.toHaveBeenCalled();
  });

  it('retains the receipt when the answer finishes before the POST resolves',async()=>{
    const {show,post}=fixture();
    let finish!:()=>void;
    post.mockImplementationOnce((_path,body)=>new Promise(resolve=>{
      finish=()=>resolve(accepted(body.request_id));
    }));
    open();edit();send();
    show({run:{...run,status:'COMPLETED'}});
    await act(async()=>finish());
    expect(await screen.findByText(/Guidance received for this turn/)).toBeTruthy();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('does not act while disabled, mismatched, unconfirmed, waiting for input or finished',()=>{
    const {show,post}=fixture();
    open();edit();
    for(const overrides of [
      {disabled:true},{run:{...run,steer_ready:false}},{run:{...run,revision:0}},
      {run:{...run,status:'COMPLETED' as const}},{run:{...run,status:'WAITING_INPUT' as const}},
      {session:{...session,status:'UNCERTAIN' as const}},
      {run:{...run,pending_responses:[{event_seq:3,action_ref:'a',kind:'QUESTION',payload:{}}]}},
    ]){
      show(overrides);
      expect((screen.getByRole('button',{name:'Send guidance'}) as HTMLButtonElement).disabled).toBe(true);
    }
    show({run:{...run,session_id:'other'}});
    expect(screen.queryByRole('textbox')).toBeNull();
    show({workId:'wrong'});
    expect(screen.queryByRole('textbox')).toBeNull();
    show({visible:false});
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it('retains separate drafts and cannot apply a late response to another run',async()=>{
    const {show,post,onChanged}=fixture();
    let resolve!:(receipt:unknown)=>void;
    post.mockImplementationOnce(()=>new Promise(ok=>{resolve=ok;}));
    open();edit();send();
    const requestId=post.mock.calls[0][1].request_id;
    show({run:{...run,id:'run-b'}});
    expect(screen.queryByRole('textbox')).toBeNull();
    open();edit('Another draft');
    await act(async()=>resolve(accepted(requestId)));
    expect(onChanged).not.toHaveBeenCalled();
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('Another draft');
    show({});
    expect(screen.getByText(/Guidance accepted/)).toBeTruthy();
    show({run:{...run,id:'run-b'}});
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('Another draft');
    expect(post).toHaveBeenCalledOnce();
  });

  it('shows the pending command after reopening and then accepts its matching late receipt',async()=>{
    const {show,post}=fixture();
    let resolve!:(receipt:unknown)=>void;
    post.mockImplementationOnce(()=>new Promise(ok=>{resolve=ok;}));
    open();edit();send();
    const requestId=post.mock.calls[0][1].request_id;
    show({visible:false});show({});
    expect(screen.getByText(/Sending guidance/)).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Send guidance'})).toBeNull();
    await act(async()=>resolve(accepted(requestId)));
    await screen.findByText(/Guidance accepted/);
    expect(post).toHaveBeenCalledOnce();
  });

  it.each([
    ['lost network',()=>Promise.reject(new Error('private network details'))],
    ['timeout',()=>Promise.reject(new ApiActionError(408))],
    ['server failure',()=>Promise.reject(new ApiActionError(503))],
    ['unknown state',(id:string)=>({...accepted(id),state:'SENT'})],
    ['unknown receipt',(id:string)=>({...accepted(id),state:'UNCERTAIN'})],
    ['wrong request',()=>accepted('another')],
    ['wrong run',(id:string)=>({...accepted(id),run_id:'other'})],
    ['wrong session',(id:string)=>({...accepted(id),session_id:'other'})],
  ] as const)('holds the original request and never resends after %s',async(cause,reply)=>{
    const {show,post,get,onChanged}=fixture();
    post.mockImplementationOnce(async(_path,body)=>reply(body.request_id));
    open();edit();send();
    await screen.findByText(/Delivery is unconfirmed/);
    const id=post.mock.calls[0][1].request_id;
    show({visible:false});show({});
    expect(screen.getByText('Request · '+id.slice(-8))).toBeTruthy();
    expect(screen.queryByText(/private network details/)).toBeNull();
    expect(screen.queryByRole('button',{name:'Send guidance'})).toBeNull();
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(input);
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).disabled).toBe(true);
    expect(onChanged).toHaveBeenCalledTimes(cause==='unknown receipt'?1:0);
    expect(get).not.toHaveBeenCalled();
    expect(post).toHaveBeenCalledOnce();
  });

  it('checks the exact request through read-only paging and refuses unrelated receipts',async()=>{
    const {show,post,get,onChanged}=fixture();
    post.mockRejectedValueOnce(new Error('network'));
    open();edit();send();
    await screen.findByText(/Delivery is unconfirmed/);
    const id=post.mock.calls[0][1].request_id;
    show({events:[event('STEER_INTENT',id,12),event('STEER_ACCEPTED','other')]});
    get.mockRejectedValueOnce(new Error('private details'))
      .mockResolvedValueOnce({items:[event('STEER_INTENT',id,12),event('STEER_ACCEPTED','other',16)],has_more:true})
      .mockResolvedValueOnce({items:[event('STEER_ACCEPTED',id,18)],has_more:false});
    click('Check receipt');
    await screen.findByText('Could not read the receipt. Check again later.');
    click('Check receipt');
    await screen.findByRole('button',{name:'Continue checking'});
    click('Continue checking');
    await screen.findByText(/Guidance accepted/);
    expect(get.mock.calls.map(([url])=>url)).toEqual([11,11,16].map(n=>'/api/v1/works/work/runs/run-a/events?after='+n+'&limit=100'));
    expect(screen.queryByText(/private details/)).toBeNull();
    expect(onChanged).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledOnce();
  });

  it('gives the matching event priority over a late failed call and isolates subsequent requests',async()=>{
    const {show,post,onChanged}=fixture();
    let reject!:(error:unknown)=>void;
    post.mockImplementationOnce(()=>new Promise((_resolve,fail)=>{reject=fail;}));
    open();edit();send();
    const id=post.mock.calls[0][1].request_id;
    show({events:[event('STEER_ACCEPTED',id)]});
    await screen.findByText(/Guidance accepted/);
    edit('Another instruction.');
    post.mockRejectedValueOnce(new Error('lost'));
    send();
    const nextId=post.mock.calls[1][1].request_id;
    expect(nextId).not.toBe(id);
    await screen.findByText(/Delivery is unconfirmed/);
    await act(async()=>reject(new Error('old request lost')));
    show({events:[event('STEER_ACCEPTED',id)]});
    expect(screen.getByText('Request · '+nextId.slice(-8))).toBeTruthy();
    show({events:[event('STEER_REJECTED',nextId,14)]});
    await screen.findByText(/Guidance rejected/);
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('Another instruction.');
    expect(post).toHaveBeenCalledTimes(2);
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it.each([
    [422,'WORK_CONTENT_SENSITIVE','Remove possible credentials before sending.'],
    [409,'STEER_TARGET_CHANGED','The target changed. Check the agent and turn.'],
    [409,'RUN_REVISION_CONFLICT','The run changed. Check the latest progress.'],
  ] as const)('explains HTTP %s %s without losing the draft or automatically retrying',async(status,code,message)=>{
    const {show,post,onChanged}=fixture();
    post.mockRejectedValueOnce(new ApiActionError(status,code));
    open();edit();send();
    await screen.findByText(message);
    expect(onChanged).toHaveBeenCalledTimes(code==='RUN_REVISION_CONFLICT'?1:0);
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(input);
    expect(post).toHaveBeenCalledOnce();
    show({run:{...run,revision:5}});
    edit('Fixed');send();
    await screen.findByText(/Guidance accepted/);
    expect(post.mock.calls[1][1]).toMatchObject({expected_revision:5,input:'Fixed'});
    expect(post.mock.calls[1][1].request_id).not.toBe(post.mock.calls[0][1].request_id);
  });

  it('blocks blind resubmission after reload and shows Chinese read-only verification',async()=>{
    const {show,get,post}=fixture('zh-CN');
    show({events:[event('STEER_INTENT','earlier-request',20)]});
    click('引导当前任务');
    expect(screen.queryByRole('button',{name:'发送引导'})).toBeNull();
    expect(screen.getByText(/尚未确认是否送达/)).toBeTruthy();
    get.mockResolvedValueOnce({items:[event('STEER_ACCEPTED','earlier-request',22)],has_more:false});
    click('核对回执');
    await screen.findByText(/上次引导的回执已核对/);
    expect(get).toHaveBeenCalledWith('/api/v1/works/work/runs/run-a/events?after=20&limit=100');
    expect(post).not.toHaveBeenCalled();
  });

  it('blocks a new request until the outstanding receipt from another view is confirmed, preserving the unsent draft',async()=>{
    const {show,get,post,onChanged}=fixture();
    post.mockRejectedValueOnce(new ApiActionError(409,'STEER_UNCONFIRMED'));
    open();edit();send();
    await screen.findByText('Check the previous guidance receipt first.');
    expect(onChanged).toHaveBeenCalledOnce();
    expect(screen.queryByRole('button',{name:'Send guidance'})).toBeNull();
    show({events:[event('STEER_UNCERTAIN','other',15)]});
    click('Check receipt');
    await screen.findByText('Still unconfirmed. Check the original session.');
    get.mockResolvedValueOnce({items:[event('STEER_ACCEPTED','other',21)],has_more:false});
    click('Check receipt');
    await screen.findByText(/Previous receipt checked/);
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(input);
    expect(post).toHaveBeenCalledOnce();
  });

  it('retains a collapsed draft, enforces length, and shows safe reasons for provider rejections',async()=>{
    const {show,post}=fixture();
    open();edit('x'.repeat(4001));send();
    expect(post).not.toHaveBeenCalled();
    edit();open();
    expect(screen.getByText('Draft')).toBeTruthy();
    show({visible:false});show({});
    fireEvent.click(screen.getByRole('button',{name:/Guide current task/}));
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(input);
    post.mockImplementationOnce(async(_path,body)=>({...accepted(body.request_id),state:'REJECTED',reason_code:'sensitive private value'}));
    send();
    await screen.findByText(/Guidance rejected/);
    expect(screen.queryByText(/sensitive private value/)).toBeNull();
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(input);
    expect(post).toHaveBeenCalledOnce();
  });
});
