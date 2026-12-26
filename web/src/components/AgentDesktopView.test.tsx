import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiClient } from '../api/client';
import AgentDesktopView from './AgentDesktopView';

const image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRhoAAAAASUVORK5CYII=';
const grant={app:'BROWSER' as const,input_path:'preview/index.html'};
const frame={
  ...grant,run_id:'run1',session_id:'session',screen_id:'screen-1',state:'OPEN',step:4,
  last_action:'click',reason_code:null,updated_at:'2026-12-27T02:00:00Z',output_path:null,
  width:1,height:1,png_base64:image,
};
const drawImage=vi.fn(),release=vi.fn();
const bitmap=()=>({width:1,height:1,close:release});
function fixture() {
  const get=vi.fn(async (_path:string):Promise<unknown>=>frame);
  const post=vi.fn(async (_path:string,_body:unknown):Promise<unknown>=>({...frame,state:'STOPPED',png_base64:null}));
  const props={workId:'work',runId:'run1',sessionId:'session',active:true,
    client:{get,post} as unknown as ApiClient,name:'Agent A',suffix:'12345678',grant};
  return {props,get,post};
}
const open=()=>fireEvent.click(screen.getByRole('button',{name:/View desktop/}));

beforeEach(()=>{
  vi.spyOn(HTMLCanvasElement.prototype,'getContext').mockReturnValue({drawImage} as unknown as CanvasRenderingContext2D);
  vi.stubGlobal('createImageBitmap',vi.fn(async()=>bitmap()));
});
afterEach(()=>{
  cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.clearAllMocks();
});

describe('private per-run background desktop',()=>{
  it('loads on request only, shows exact identities, zooms and erases pixels on dismissal',async()=>{
    const {props,get,post}=fixture();
    render(<AgentDesktopView {...props}/>);
    expect(get).not.toHaveBeenCalled();
    expect(screen.getByRole('button',{name:/Offline browser.*preview\/index.html.*Agent A.*12345678.*run1/})).toBeTruthy();
    open();
    const canvas=await screen.findByRole('img') as HTMLCanvasElement;
    expect(get).toHaveBeenCalledWith('/api/v1/works/work/runs/run1/desktop');
    expect(drawImage).toHaveBeenCalledOnce();
    expect(release).toHaveBeenCalledOnce();
    expect(screen.getByText('screen-1')).toBeTruthy();
    expect(screen.getByText('Step 4 · Clicked')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Zoom in'}));
    expect(screen.getByText('125%')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Fit width'}));
    expect(screen.getByText('100%')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Zoom out'}));
    expect(screen.getByText('75%')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Close'}));
    expect(canvas.width).toBe(0);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it.each([{run_id:'other'},{session_id:'other'},{app:'NOTEPAD'},{input_path:'other.html'},
    {output_path:'outside.txt'},{screen_id:null},{png_base64:'data:image/png;base64,'+image},{width:300}])(
    'never decodes a frame with a conflicting target or invalid metadata %#',async changes=>{
      const {props,get}=fixture();
      get.mockResolvedValueOnce({...frame,...changes});
      render(<AgentDesktopView {...props}/>);
      open();
      await screen.findByRole('alert');
      expect(drawImage).not.toHaveBeenCalled();
      expect(createImageBitmap).not.toHaveBeenCalled();
      expect(screen.queryByRole('button',{name:'End this desktop'})).toBeNull();
    });

  it('drops late pixels from the previous run even if decoding finished after switching',async()=>{
    const {props}=fixture();
    let finish!:(b:ReturnType<typeof bitmap>)=>void;
    const decode=vi.fn(()=>new Promise<ReturnType<typeof bitmap>>(resolve=>{finish=resolve;}));
    vi.stubGlobal('createImageBitmap',decode);
    const view=render(<AgentDesktopView {...props}/>);
    open();
    await waitFor(()=>expect(decode).toHaveBeenCalled());
    view.rerender(<AgentDesktopView {...props} runId="run2"/>);
    await act(async()=>finish(bitmap()));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(drawImage).not.toHaveBeenCalled();
    expect(release).toHaveBeenCalledOnce();
  });

  it('pauses when hidden, rechecks on return and discards a replaced desktop',async()=>{
    vi.useFakeTimers();
    const hidden=vi.spyOn(document,'hidden','get').mockReturnValue(false);
    const {props,get}=fixture();
    const view=render(<AgentDesktopView {...props}/>);
    await act(async()=>{open();});
    expect(get).toHaveBeenCalledOnce();
    hidden.mockReturnValue(true);
    fireEvent(document,new Event('visibilitychange'));
    await act(async()=>vi.advanceTimersByTimeAsync(6000));
    expect(get).toHaveBeenCalledOnce();
    expect(screen.queryByRole('img')).toBeNull();
    get.mockResolvedValueOnce({...frame,screen_id:'screen-2'});
    hidden.mockReturnValue(false);
    await act(async()=>{fireEvent(document,new Event('visibilitychange'));});
    expect(get).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('alert').textContent).toContain('desktop changed');
    expect(drawImage).toHaveBeenCalledOnce();
    view.rerender(<AgentDesktopView {...props} visible={false}/>);
    expect(screen.queryByRole('dialog')).toBeNull();
    await act(async()=>vi.advanceTimersByTimeAsync(6000));
    expect(get).toHaveBeenCalledTimes(2);
  });

  it('requires confirmation and posts a stop only to the currently bound desktop',async()=>{
    const {props,post}=fixture();
    render(<AgentDesktopView {...props}/>);
    open();
    fireEvent.click(await screen.findByRole('button',{name:'End this desktop'}));
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Cancel'}));
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'End this desktop'}));
    fireEvent.click(screen.getByRole('button',{name:'Confirm end'}));
    await waitFor(()=>expect(screen.queryByRole('button',{name:'Confirm end'})).toBeNull());
    expect(post.mock.calls).toEqual([['/api/v1/works/work/runs/run1/desktop/stop',
      {screen_id:'screen-1',request_id:expect.any(String)}]]);
    expect(screen.getAllByText('Stopped manually').length).toBeGreaterThan(0);
    expect(screen.queryByRole('img')).toBeNull();
    expect(screen.queryByRole('button',{name:'End this desktop'})).toBeNull();
  });

  it('does not keep requesting a closed view or expose expired bytes',async()=>{
    vi.useFakeTimers();
    const {props,get}=fixture();
    get.mockResolvedValueOnce({...frame,state:'EXPIRED',reason_code:'DESKTOP_SNAPSHOT_EXPIRED'});
    render(<AgentDesktopView {...props}/>);
    await act(async()=>{open();});
    expect(screen.getByText('The temporary view expired.')).toBeTruthy();
    await act(async()=>vi.advanceTimersByTimeAsync(6000));
    expect(get).toHaveBeenCalledOnce();
    expect(drawImage).not.toHaveBeenCalled();
  });
});
