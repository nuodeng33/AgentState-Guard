import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { StrictMode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiRequestError, type ApiClient } from '../api/client';
import { mergeTimeline, readTimeline, timelinePath, type TimelineItem, type TimelinePage } from '../api/timeline';
import { I18nProvider } from '../i18n/I18nProvider';
import WorkTimeline from './WorkTimeline';

const members = [
  {session_id:'s-lead',name:'DSH',provider:'DEEPSEEK_HARNESS',native_id_suffix:'df192a32',source_id:'local',archived:false},
  {session_id:'s-a',name:'Codex',provider:'CODEX',native_id_suffix:'d123a452',source_id:'local',archived:true},
  {session_id:'s-b',name:'Codex',provider:'CODEX',native_id_suffix:'b389c2ad',source_id:'local',archived:false},
];
const source = {session_id:'s-a', run_id:'r-writer',event_seq:28};
const recipient = {session_id:'s-lead', run_id:'r-review',event_seq:4};
const entry: TimelineItem={
  id:'handoff/writer/review',kind:'HANDOFF',state:'ACCEPTED',at:'2026-12-27T01:00:02Z',
  from:'s-a',to:'s-lead',team_id:'team',task_id:'task',task_title:'Review notice',round:1,
  text:'The departure board shows 14:30.',truncated:false,origin:source,destination:recipient,
  reason_code:null,artifact_id:null,version:null,
};
const feed:TimelinePage={work_id:'work',items:[entry],members,has_more:false,next_cursor:null,active:true};
const more={...feed,has_more:true,next_cursor:'a+/='};
const records=(...items:Partial<TimelineItem>[]):TimelinePage=>({...feed,items:items.map((item,i)=>({...entry,id:'entry'+i,...item}))});
const root='/api/v1/works/work/timeline?limit=40';
const button=(name:string|RegExp)=>screen.getByRole('button',{name});
const selector=()=>screen.getByRole('combobox',{name:'Filter by member'});

function fixture(get=vi.fn(async (_path:string)=>feed),locale='en-US') {
  const onOpenArtifact=vi.fn(), onOpenRun=vi.fn(), onClose=vi.fn();
  const client={get} as unknown as ApiClient;
  const page=(workId='work',visible=true)=><I18nProvider systemLanguage={locale}>
    <WorkTimeline client={client} workId={workId} title="Night ferry" visible={visible}
      onOpenArtifact={onOpenArtifact} onClose={onClose} onOpenRun={onOpenRun}/>
  </I18nProvider>;
  const view=render(page());
  return {get,onOpenArtifact,onOpenRun,onClose,rerender:(workId?:string,visible?:boolean)=>view.rerender(page(workId,visible))};
}
afterEach(()=>{cleanup(); vi.useRealTimers();vi.restoreAllMocks();});

describe('Work timeline projection',()=>{
  it('allows just one initial read and one retry across the StrictMode mount replay',async()=>{
    vi.useFakeTimers();
    const get=vi.fn(async (_path:string)=>feed).mockRejectedValueOnce(new ApiRequestError('Busy',503));
    render(<StrictMode><WorkTimeline client={{get} as unknown as ApiClient} workId="work" title="Night ferry"
      visible onClose={vi.fn()} onOpenRun={vi.fn()}/></StrictMode>);
    await act(async()=>{await vi.advanceTimersByTimeAsync(599);});
    expect(get).toHaveBeenCalledTimes(1);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1);});
    expect(get).toHaveBeenCalledTimes(2);
    expect(screen.getByText(entry.text)).toBeTruthy();
  });

  it.each([
    new ApiRequestError('API request timed out',null,'API_REQUEST_TIMEOUT'),
    new ApiRequestError('API unreachable'),
    new ApiRequestError('Busy',503),
  ])('keeps loading during one short retry of a transient first read %s',async error=>{
    vi.useFakeTimers();
    const get=vi.fn(async (_path:string)=>feed).mockRejectedValueOnce(error);
    fixture(get);
    await act(async()=>{await vi.advanceTimersByTimeAsync(599);});
    expect(get).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Loading history…')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    await act(async()=>{await vi.advanceTimersByTimeAsync(1);});
    expect(get.mock.calls).toEqual([[root],[root]]);
    expect(screen.getByText(entry.text)).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('stops after the second failure and waits for manual retry',async()=>{
    vi.useFakeTimers();
    const get=vi.fn(async (_path:string)=>feed).mockRejectedValueOnce(new ApiRequestError('Busy',503))
      .mockRejectedValueOnce(new ApiRequestError('API unreachable'));
    fixture(get);
    await act(async()=>{await vi.advanceTimersByTimeAsync(30000);});
    expect(get).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Could not read collaboration history.')).toBeTruthy();
    await act(async()=>{fireEvent.click(button('Retry'));});
    expect(get).toHaveBeenCalledTimes(3);
    expect(screen.getByText(entry.text)).toBeTruthy();
  });

  it.each(['forbidden','missing','malformed'])('does not repeat an invalid first request or response (%s)',async reason=>{
    vi.useFakeTimers();
    const get=vi.fn(async (_path:string)=>feed);
    if(reason==='malformed')get.mockResolvedValueOnce({...feed,work_id:'wrong'});
    else get.mockRejectedValueOnce(new ApiRequestError('Denied',reason==='forbidden'?403:404));
    fixture(get);
    await act(async()=>{await vi.advanceTimersByTimeAsync(15000);});
    expect(get).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert')).toBeTruthy();
    expect(screen.queryByText(entry.text)).toBeNull();
  });

  it('does not fast-retry an update or an older page when entries exist',async()=>{
    vi.useFakeTimers();
    const get=vi.fn(async (_path:string)=>more).mockResolvedValueOnce(more)
      .mockRejectedValueOnce(new ApiRequestError('Busy',503)).mockRejectedValueOnce(new ApiRequestError('API unreachable'));
    fixture(get);
    await act(async()=>{});
    await act(async()=>{fireEvent.click(button('Refresh')); await vi.advanceTimersByTimeAsync(620);});
    expect(screen.getByText(/Update failed/)).toBeTruthy();
    expect(screen.getByText(entry.text)).toBeTruthy();
    expect(get).toHaveBeenCalledTimes(2);
    await act(async()=>{fireEvent.click(button('Load earlier entries')); await vi.advanceTimersByTimeAsync(620);});
    expect(screen.getByText(/Could not load earlier/)).toBeTruthy();
    expect(get).toHaveBeenCalledTimes(3);
    expect(get).toHaveBeenLastCalledWith(root+'&before=a%2B%2F%3D');
  });

  it.each(['covered','unmount','document','filter','work'])('cancels the pending retry on %s',async change=>{
    vi.useFakeTimers();
    const hidden=vi.spyOn(document,'hidden','get').mockReturnValue(false);
    const get=vi.fn(async (path:string)=>({...feed,work_id:path.includes('/other/')?'other':'work'}))
      .mockRejectedValueOnce(new ApiRequestError('Busy',503));
    const {rerender}=fixture(get);
    await act(async()=>{await vi.advanceTimersByTimeAsync(200);});
    if(change==='covered')rerender('work',false);
    if(change==='unmount')cleanup();
    if(change==='document'){
      hidden.mockReturnValue(true);
      fireEvent(document,new Event('visibilitychange'));
    }
    if(change==='filter')fireEvent.click(button('Assignments and handoffs only'));
    if(change==='work')rerender('other');
    await act(async()=>{await vi.advanceTimersByTimeAsync(800);});
    expect(get.mock.calls.filter(([path])=>path===root)).toHaveLength(1);
    if(change==='filter'||change==='work')expect(screen.getByText(entry.text)).toBeTruthy();
  });

  it('discards a late rejection across a visibility change',async()=>{
    vi.useFakeTimers();
    const hidden=vi.spyOn(document,'hidden','get').mockReturnValue(false);
    let reject!:(error:Error)=>void;
    const get=vi.fn(async (_path:string)=>feed).mockImplementationOnce(()=>new Promise<TimelinePage>((_resolve,fail)=>{reject=fail;}));
    fixture(get);
    await act(async()=>{});
    hidden.mockReturnValue(true);
    fireEvent(document,new Event('visibilitychange'));
    hidden.mockReturnValue(false);
    await act(async()=>{fireEvent(document,new Event('visibilitychange'));});
    await act(async()=>{
      reject(new ApiRequestError('API unreachable'));
      await vi.advanceTimersByTimeAsync(750);
    });
    expect(get).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText(entry.text)).toBeTruthy();
  });

  it('retries the same member and suppresses the stale response after switching members',async()=>{
    vi.useFakeTimers();
    let resolve!:(page:TimelinePage)=>void;
    const get=vi.fn(async (_path:string)=>feed).mockResolvedValueOnce(feed)
      .mockRejectedValueOnce(new ApiRequestError('API unreachable'))
      .mockImplementationOnce(()=>new Promise<TimelinePage>(ok=>{resolve=ok;}))
      .mockResolvedValueOnce(records({from:'s-b',origin:{...source,session_id:'s-b'},text:'Second member'}));
    fixture(get);
    await act(async()=>{});
    fireEvent.change(selector(),{target:{value:'s-a'}});
    await act(async()=>{await vi.advanceTimersByTimeAsync(600);});
    expect(get.mock.calls.slice(-2)).toEqual([[root+'&session_id=s-a'],[root+'&session_id=s-a']]);
    await act(async()=>{fireEvent.change(selector(),{target:{value:'s-b'}});});
    await act(async()=>resolve(feed));
    expect(screen.getByText('Second member')).toBeTruthy();
    expect(screen.queryByText(entry.text)).toBeNull();
  });

  it('filters assignments and handoffs across pages, independently of the member',async()=>{
    const get=vi.fn(async (path:string)=>path.includes('transfers_only=true') ? feed :
      records(entry,{kind:'PROGRESS',text:'Background note'}));
    fixture(get);
    await screen.findByText('Background note');
    const only=button('Assignments and handoffs only');
    fireEvent.click(only);
    await waitFor(()=>expect(screen.queryByText('Background note')).toBeNull());
    await screen.findByText(entry.text);
    expect(get).toHaveBeenLastCalledWith(root+'&transfers_only=true');
    expect(only.getAttribute('aria-pressed')).toBe('true');
    fireEvent.change(selector(),{target:{value:'s-lead'}});
    await waitFor(()=>expect(get).toHaveBeenLastCalledWith(root+'&session_id=s-lead&transfers_only=true'));
    fireEvent.click(only);
    await screen.findByText('Background note');
    expect(get).toHaveBeenLastCalledWith(root+'&session_id=s-lead');
  });
  it('requires the right Work and member, valid event references and a progressing cursor',()=>{
    expect(timelinePath('work 1','session/1','+/=')).toBe('/api/v1/works/work%201/timeline?limit=40&before=%2B%2F%3D&session_id=session%2F1');
    expect(readTimeline(feed,'work','s-lead')).toEqual(feed);
    expect(()=>readTimeline(feed,'other','')).toThrow(ApiRequestError);
    expect(()=>readTimeline(feed,'work','s-b')).toThrow(ApiRequestError);
    expect(()=>readTimeline(more,'work','',more.next_cursor)).toThrow(ApiRequestError);
    for (const broken of [
      {...feed,items:[entry,entry]}, {...feed,members:[...members,members[0]]}, records({at:'x'}),
      records({from:'another'}), records({destination:{...recipient,event_seq:0}}),
      records({origin:{...source,session_id:'s-b'}}), records({destination:source}),
      records({origin:{...source,session_id:'s-other'}}), records({origin:{...source,run_id:'../other'}}),
      records({artifact_id:'f',version:-1}), {...more,next_cursor:null},
    ]) expect(()=>readTimeline(broken,'work','')).toThrow(ApiRequestError);
  });

  it('joins only overlapping pages, replaces changed state and keeps the oldest cursor',()=>{
    const before={...records({id:'f'},{id:'e'},{id:'d'},{id:'c'},{id:'b'}),has_more:true,next_cursor:'2'};
    const after={...records({id:'g'},{id:'f',state:'SENT'},{id:'e'}),has_more:true,next_cursor:'new'};
    const merged=mergeTimeline(before,after,false);
    expect(merged.items.map(r=>r.id)).toEqual(['g','f','e','d','c','b']);
    expect(merged.items[1].state).toBe('SENT');
    expect(merged.next_cursor).toBe('2');
    expect(mergeTimeline(before,more,false)).toEqual(more);
    expect(mergeTimeline(before,{...feed,items:[]},false).items).toEqual([]);
  });
});

describe('Collaboration history',()=>{
  it('labels draft roles supplied by the team and never infers them from the message',async()=>{
    const message={kind:'PROGRESS',state:'RECORDED',to:null,destination:null,text:'{"decision":"PASS"}'} as const;
    const page=records({...message,draft_role:'REVIEW'},{...message,draft_role:'PLAN'},message);
    const {onOpenRun}=fixture(vi.fn(async()=>page));
    expect(await screen.findByText('Review draft')).toBeTruthy();
    expect(screen.getByText('Assignment draft')).toBeTruthy();
    expect(screen.getAllByText(message.text)).toHaveLength(1);
    fireEvent.click(screen.getAllByRole('button',{name:/Source event/})[0]);
    expect(onOpenRun).toHaveBeenCalledTimes(1);
    expect(()=>readTimeline(records({draft_role:'PLAN'}),'work','')).toThrow();
  });

  it('shows member suffixes and opens the exact source, recipient and saved version',async()=>{
    const get=vi.fn(async (_path:string)=>records(
      {kind:'DELIVERY',artifact_id:'a',version:3,to:null,state:'COMPLETED',destination:null,text:'Final notice'},
      {},{kind:'ASSIGNMENT',destination:null,state:'QUEUED',text:'Check ticket'},
    ));
    const {onOpenRun,onOpenArtifact,onClose}=fixture(get);
    const text=await screen.findByText(entry.text);
    expect(get).toHaveBeenCalledWith(root);
    const row=within(text.closest('li')!);
    expect(row.getByText(/Codex · d123a452 \(archived\)/)).toBeTruthy();
    expect(row.getByText('DSH · df192a32')).toBeTruthy();
    const open=row.getByRole('button',{name:/Source event.*#28/});
    fireEvent.click(open);
    expect(onOpenRun).toHaveBeenCalledWith({sessionId:'s-a',runId:'r-writer',eventSeq:28},open);
    const dest=row.getByRole('button',{name:/Receiving run.*#4/});
    fireEvent.click(dest);
    expect(onOpenRun).toHaveBeenCalledWith({sessionId:'s-lead',runId:'r-review',eventSeq:4},dest);
    const planned=within(screen.getByText('Check ticket').closest('li')!);
    expect(planned.getByText('Awaiting dispatch')).toBeTruthy();
    expect(planned.queryByRole('button',{name:/Receiving run/})).toBeNull();
    fireEvent.click(button('Open result v3'));
    expect(onOpenArtifact).toHaveBeenCalledWith('a',3);
    fireEvent.keyDown(button('Close collaboration history'),{key:'Escape'});
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('does not infer a successful review or read receipt and separates a request from its answer',async()=>{
    const data=records(
      {kind:'APPROVAL',state:'WAITING',to:null,destination:null,text:'确认访问？'},
      {kind:'RESPONSE',state:'SENT',from:null,to:'s-a',origin:source,destination:{...source,event_seq:30},text:''},
      {kind:'REVIEW',state:'COMPLETED',to:null,destination:null,text:'仍需改稿'},
      {kind:'INTERRUPTION',state:'UNCERTAIN',from:null,origin:null,text:'',reason_code:'RUN_RECONCILIATION_REQUIRED'},
    );
    const {onOpenRun}=fixture(vi.fn(async (_path:string)=>data),'zh-CN');
    expect(await screen.findByText('复核结束')).toBeTruthy();
    expect(screen.queryByText(/已读|已通过|已保存/)).toBeNull();
    expect(screen.getByText('答复内容不在此展示。')).toBeTruthy();
    expect(screen.getByText(/运行结果待核对/)).toBeTruthy();
    for (const [name,seq] of [[/去审批/,28],[/原请求/,28],[/答复记录/,30],[/查看原因/,4]] as const) {
      fireEvent.click(button(name));
      expect(onOpenRun.mock.calls[onOpenRun.mock.calls.length-1]?.[0]?.eventSeq).toBe(seq);
    }
  });

  it('only offers real execution links for a queued stage, a direct instruction and a question',async()=>{
    const data=records(
      {kind:'ASSIGNMENT',state:'QUEUED',text:'Ready to assign',origin:null,destination:null},
      {kind:'INSTRUCTION',state:'ACCEPTED',text:'Check the return journey',from:null,origin:null},
      {kind:'QUESTION',state:'WAITING',to:null,destination:null,text:'Which platform?'},
      {kind:'INTERRUPTION',state:'HELD',text:'Run budget',from:null,origin:null,
        destination:{...recipient,event_seq:null},reason_code:'TEAM_RUN_LIMIT'},
    );
    const {onOpenRun}=fixture(vi.fn(async (_path:string)=>data));
    const planned=within((await screen.findByText('Ready to assign')).closest('li')!);
    expect(planned.queryByRole('button')).toBeNull();
    expect(screen.getByText(/Not enough runs/)).toBeTruthy();
    fireEvent.click(button(/Receiving run/));
    fireEvent.click(button(/Reply ·/));
    fireEvent.click(button(/View reason/));
    expect(onOpenRun.mock.calls.map(([target])=>target)).toEqual([
      {sessionId:'s-lead',runId:'r-review',eventSeq:4},
      {sessionId:'s-a',runId:'r-writer',eventSeq:28},
      {sessionId:'s-lead',runId:'r-review'},
    ]);
  });

  it('filters by either party, discards old requests and cannot leak records across works',async()=>{
    let finish!:(value:TimelinePage)=>void;
    const slow=new Promise<TimelinePage>(resolve=>{finish=resolve;});
    const get=vi.fn(async (path:string)=>{
      if (path.endsWith('s-a')) return slow;
      if (path.endsWith('s-b')) return records({text:'Other station',from:'s-b',origin:null});
      if (path.includes('/next/')) return {...feed,work_id:'next',members:[],items:[]};
      return feed;
    });
    const {rerender}=fixture(get);
    await screen.findByText(entry.text);
    fireEvent.change(selector(),{target:{value:'s-a'}});
    await waitFor(()=>expect(get).toHaveBeenLastCalledWith(root+'&session_id=s-a'));
    expect(screen.queryByText(entry.text)).toBeNull();
    fireEvent.change(selector(),{target:{value:'s-b'}});
    expect(await screen.findByText('Other station')).toBeTruthy();
    await act(async()=>finish(feed));
    expect(screen.queryByText(entry.text)).toBeNull();
    expect((selector() as HTMLSelectElement).value).toBe('s-b');
    rerender('next');
    expect(screen.queryByText('Other station')).toBeNull();
    expect(await screen.findByText(/After the first dispatch/)).toBeTruthy();
    expect((selector() as HTMLSelectElement).value).toBe('');
  });

  it('keeps accessible raw text, user position and focus when returning from execution',async()=>{
    const content='<script>alert("plain")</script>'+'文'.repeat(250)+' end';
    const data=records({text:content,truncated:true},{id:'older',text:'Checkpoint 2'});
    const {rerender}=fixture(vi.fn(async (_path:string)=>data));
    const expand=await screen.findByRole('button',{name:'Expand excerpt'});
    const list=screen.getByRole('list');
    expect(list.querySelector('script')).toBeNull();
    fireEvent.click(expand);
    expect(screen.getByText(content)).toBeTruthy();
    const opener=within(expand.closest('li')!).getByRole('button',{name:/Source event/});
    opener.focus();
    list.parentElement!.scrollTop=370;
    fireEvent.click(opener);
    rerender('work',false);
    expect(screen.queryByRole('dialog')).toBeNull();
    await act(async()=>{rerender('work',true);});
    expect(document.activeElement).toBe(opener);
    expect(list.parentElement!.scrollTop).toBe(370);
    expect(screen.getByText(content)).toBeTruthy();
  });

  it('deduplicates pagination and recovers from a failed update or cursor',async()=>{
    const get=vi.fn(async (_path:string):Promise<TimelinePage>=>more);
    get.mockResolvedValueOnce(more)
      .mockRejectedValueOnce(new Error('do not print this'))
      .mockResolvedValueOnce(more)
      .mockRejectedValueOnce(new ApiRequestError('invalid',422,'TIMELINE_CURSOR_INVALID'))
      .mockResolvedValueOnce(more)
      .mockResolvedValueOnce({ ...feed, items:[entry,{...entry,id:'old',text:'Last month'}] });
    fixture(get);
    await screen.findByText(entry.text);
    fireEvent.click(button('Refresh'));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.queryByText('do not print this')).toBeNull();
    expect(screen.getByText(entry.text)).toBeTruthy();
    fireEvent.click(button('Retry'));
    await waitFor(()=>expect(screen.queryByRole('alert')).toBeNull());
    fireEvent.click(button('Load earlier entries'));
    expect(await screen.findByText(/History changed/)).toBeTruthy();
    expect(get).toHaveBeenLastCalledWith(root+'&before=a%2B%2F%3D');
    fireEvent.click(button('Reload'));
    await screen.findByRole('button',{name:'Load earlier entries'});
    fireEvent.click(button('Load earlier entries'));
    expect(await screen.findByText('Last month')).toBeTruthy();
    expect(screen.getAllByText(entry.text)).toHaveLength(1);
    expect(screen.queryByRole('button',{name:'Load earlier entries'})).toBeNull();
  });

  it('keeps the reading position when newer records arrive until the user jumps back',async()=>{
    vi.useFakeTimers();
    const get=vi.fn(async (_path:string)=>feed).mockResolvedValueOnce(feed).mockResolvedValueOnce(
      records({id:'new',text:'The return trip was confirmed.'},entry));
    fixture(get);
    await act(async()=>{});
    const box=screen.getByRole('list').parentElement!;
    const row=screen.getByText(entry.text).closest('li')!;
    vi.spyOn(row,'getBoundingClientRect').mockImplementation(()=>new DOMRect(0,
      screen.queryByText('The return trip was confirmed.')?120:-20,400,100));
    box.scrollTop=180;
    fireEvent.scroll(box);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1000);});
    expect(box.scrollTop).toBe(320);
    fireEvent.click(button(/New entries/));
    expect(box.scrollTop).toBe(0);
    expect(button('Refresh')).toBeTruthy();
  });

  it('polls only the leading page, pauses when covered and skips hidden documents',async()=>{
    vi.useFakeTimers();
    const hidden=vi.spyOn(document,'hidden','get').mockReturnValue(false);
    const {rerender,get}=fixture();
    await act(async()=>{});
    expect(get).toHaveBeenCalledTimes(1);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1000);});
    expect(get).toHaveBeenCalledTimes(2);
    hidden.mockReturnValue(true);
    fireEvent(document,new Event('visibilitychange'));
    await act(async()=>{await vi.advanceTimersByTimeAsync(15000);});
    expect(get).toHaveBeenCalledTimes(2);
    hidden.mockReturnValue(false);
    await act(async()=>{fireEvent(document,new Event('visibilitychange'));});
    expect(get).toHaveBeenCalledTimes(3);
    rerender('work',false);
    await act(async()=>{await vi.advanceTimersByTimeAsync(10000);});
    expect(get).toHaveBeenCalledTimes(3);
  });

  it('quietly marks each successful active sync, keeps focus, and backs off to idle polling',async()=>{
    vi.useFakeTimers();
    const inactive={...feed,active:false};
    const get=vi.fn(async (_path:string)=>inactive).mockResolvedValueOnce(feed).mockResolvedValueOnce(feed);
    fixture(get);
    await act(async()=>{});
    const sync=screen.getByTitle('Last successful sync');
    const first=sync.getAttribute('datetime');
    expect(sync.textContent).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    expect(screen.getByText(/Auto-updating/)).toBeTruthy();
    const selected=button(/Receiving run/);
    selected.focus();
    await act(async()=>{await vi.advanceTimersByTimeAsync(999);});
    expect(get).toHaveBeenCalledTimes(1);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1);});
    expect(get).toHaveBeenCalledTimes(2);
    expect(sync.getAttribute('datetime')).not.toBe(first);
    expect(document.activeElement).toBe(selected);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1000);});
    expect(screen.queryByText(/Auto-updating/)).toBeNull();
    expect(get).toHaveBeenCalledTimes(3);
    await act(async()=>{await vi.advanceTimersByTimeAsync(11999);});
    expect(get).toHaveBeenCalledTimes(3);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1);});
    expect(get).toHaveBeenCalledTimes(4);
  });

  it('backs off repeated failures without advancing the sync clock, then returns to one second',async()=>{
    vi.useFakeTimers();
    const get=vi.fn(async (_path:string)=>feed).mockResolvedValueOnce(feed)
      .mockRejectedValueOnce(new ApiRequestError('Busy',503)).mockRejectedValueOnce(new ApiRequestError('Busy',503));
    fixture(get,'zh-CN');
    await act(async()=>{});
    const synced=()=>screen.getByTitle('上次同步成功').getAttribute('datetime');
    const stamp=synced();
    expect(screen.getByText(/自动更新/)).toBeTruthy();
    await act(async()=>{await vi.advanceTimersByTimeAsync(2999);});
    expect(get).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/保留上次读取的记录/)).toBeTruthy();
    expect(synced()).toBe(stamp);
    await act(async()=>{await vi.advanceTimersByTimeAsync(4000);});
    expect(get).toHaveBeenCalledTimes(3);
    expect(synced()).toBe(stamp);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1);});
    expect(get).toHaveBeenCalledTimes(4);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(synced()).not.toBe(stamp);
    await act(async()=>{await vi.advanceTimersByTimeAsync(1000);});
    expect(get).toHaveBeenCalledTimes(5);
  });

  it('does not overlap slow polls or lose a request for an earlier page',async()=>{
    vi.useFakeTimers();
    let resolve!:(page:TimelinePage)=>void;
    const get=vi.fn(async (_path:string):Promise<TimelinePage>=>records({id:'old',text:'Previous week'}))
      .mockResolvedValueOnce(more).mockImplementationOnce(()=>new Promise<TimelinePage>(ok=>{resolve=ok;}));
    fixture(get);
    await act(async()=>{await vi.advanceTimersByTimeAsync(6000);});
    expect(get).toHaveBeenCalledTimes(2);
    expect(button('Refresh')).toBeTruthy();
    expect(screen.queryByText(/Updating…/)).toBeNull();
    fireEvent.click(button('Load earlier entries'));
    fireEvent.click(button('Load earlier entries'));
    expect(get).toHaveBeenCalledTimes(2);
    await act(async()=>resolve(more));
    expect(get.mock.calls).toEqual([[root],[root],[root+'&before=a%2B%2F%3D']]);
    expect(screen.getByText('Previous week')).toBeTruthy();
    expect(screen.getByText(entry.text)).toBeTruthy();
  });
});
