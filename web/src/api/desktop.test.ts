// @vitest-environment-options {"url":"http://tauri.localhost/"}
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createApiClient } from './client';
import { getDesktopStatus, isDesktop, sendDesktopAction, type DesktopStatus } from './desktop';

const ready: DesktopStatus = {core_state:'ready',restart_count:0,background_count:2,tray_available:true};

function fixture() {
  const invoke = vi.fn(async (_name: string):Promise<unknown> => ready);
  vi.stubGlobal('__TAURI_INTERNALS__', {invoke});
  const calls: [string, string | null][] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input),'http://tauri.localhost').pathname;
    calls.push([path,new Headers(init?.headers).get('X-Session-Token')]);
    return new Response(JSON.stringify(path==='/api/session' ? {token:'test-token-'+calls.length} : {ok:true}));
  });
  return {invoke,calls,fetchImpl,client:createApiClient(fetchImpl,undefined,{maxAttempts:1,wait:async()=>{}})};
}

beforeEach(()=>vi.stubEnv('DEV',false));
afterEach(()=>{vi.unstubAllEnvs();vi.unstubAllGlobals();});

describe('packaged desktop host',()=>{
  it('does not grant development pages an IPC fallback',async()=>{
    vi.stubEnv('DEV',true);
    const {invoke,client}=fixture();
    expect(isDesktop()).toBe(false);
    await expect(getDesktopStatus()).rejects.toThrow('DESKTOP_UNAVAILABLE');
    await expect(sendDesktopAction('desktop_background')).rejects.toThrow('DESKTOP_UNAVAILABLE');
    await client.get('/api/v1/works');
    expect(invoke).not.toHaveBeenCalled();
  });

  it.each(['conflict','starting','restarting','stopped'])('sends no request when Core is %s',async state=>{
    const {client,invoke,fetchImpl}=fixture();
    invoke.mockResolvedValue({...ready,core_state:state});
    await expect(client.bootstrap()).rejects.toThrow();
    await expect(client.get('/api/v1/works')).rejects.toThrow();
    await expect(client.post('/api/v1/works',{})).rejects.toThrow();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it('checks the host again before opening a stream and refuses malformed state',async()=>{
    const {client,invoke,calls}=fixture();
    await client.bootstrap();
    invoke.mockResolvedValueOnce({...ready,core_state:'conflict'}).mockResolvedValueOnce({...ready,restart_count:-1});
    await expect(client.stream!('/api/v1/events')).rejects.toThrow();
    await expect(client.post('/api/v1/work',{})).rejects.toThrow();
    expect(calls).toEqual([['/api/session',null]]);
  });

  it('refreshes once across concurrent reads and a mutation after restart',async()=>{
    const {client,invoke,calls}=fixture();
    await client.bootstrap();
    invoke.mockResolvedValue({...ready,restart_count:1});
    await Promise.all([client.post('/team',{}),client.get('/runs'),client.stream!('/events')]);
    expect(calls.slice(0,2)).toEqual([['/api/session',null],['/api/session',null]]);
    expect(calls.slice(2).sort()).toEqual([['/events','test-token-2'],['/runs','test-token-2'],['/team','test-token-2']]);
  });

  it('never replays a mutation after the transport lost its receipt',async()=>{
    const {client,fetchImpl,calls}=fixture();
    await client.bootstrap();
    fetchImpl.mockRejectedValueOnce(Error('lost'));
    await expect(client.post('/team',{})).rejects.toThrow();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(calls).toEqual([['/api/session',null]]);
  });

  it('reports explicit shell refusal without claiming that a window was hidden',async()=>{
    const {invoke}=fixture();
    expect(await getDesktopStatus()).toEqual(ready);
    invoke.mockResolvedValueOnce(false).mockResolvedValueOnce(true).mockResolvedValueOnce(null);
    await expect(sendDesktopAction('desktop_background')).rejects.toThrow('DESKTOP_NOT_APPLIED');
    await sendDesktopAction('desktop_retry');
    await sendDesktopAction('desktop_quit');
    expect(invoke.mock.calls.map(call=>call[0])).toEqual(['desktop_status','desktop_background','desktop_retry','desktop_quit']);
  });
});
