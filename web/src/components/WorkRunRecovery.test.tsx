import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiActionError, ApiRequestError, type ApiClient } from '../api/client';
import { I18nProvider } from '../i18n/I18nProvider';
import WorkRunRecovery from './WorkRunRecovery';

afterEach(cleanup);

const snapshot = {
  run_id: 'r', revision: 4, inspection_digest: 'a'.repeat(64), reason: 'REVIEW',
  external_check: false, remote: false, native_check: false, has_turn_id: false,
  transport: 'ENDED', channel: 'OFFLINE',
  workspace: { scope_root: 'D:/clips', changed: 1, changes: [{ path: 'final.txt', kind: 'MODIFIED' }] },
};
const receipt = {
  run_id: 'r', state: 'INTERRUPTED', reason_code: 'RUN_HANDOFF_CONFIRMED', replayed: false, version_id: 'v2',
};
const path = '/api/v1/works/w/runs/r/recovery';

function fixture(fields: Partial<typeof snapshot> = {}, language = 'en-US') {
  const get = vi.fn(async (_path: string) => ({...snapshot, ...fields}));
  const post = vi.fn(async (_path: string, _body: unknown) => receipt);
  const onRecovered = vi.fn();
  const client = {get,post} as unknown as ApiClient;
  render(<I18nProvider systemLanguage={language}>
    <WorkRunRecovery key="r" client={client} workId="w" runId="r" onRecovered={onRecovered}/>
  </I18nProvider>);
  return { get, post, onRecovered };
}
function button(name: string) {
  return screen.getByRole('button', {name}) as HTMLButtonElement;
}
async function open() {
  fireEvent.click(button('Inspect workspace for handoff'));
  await screen.findByText('final.txt');
}

describe('Unconfirmed execution handoff', () => {
  it('only inspects on demand and requires confirmation before releasing a checked directory', async () => {
    const {get, post, onRecovered} = fixture();
    expect(get).not.toHaveBeenCalled();
    await open();
    expect(get).toHaveBeenCalledWith(path);
    expect(screen.getByText('D:/clips')).toBeTruthy();
    const commit = button('Mark interrupted and release');
    expect(commit.disabled).toBe(true);
    fireEvent.click(screen.getByRole('checkbox'));
    expect(commit.disabled).toBe(false);
    fireEvent.click(commit);
    await waitFor(() => expect(onRecovered).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledWith(path,expect.objectContaining({
      action:'release', expected_revision:4, inspection_digest:snapshot.inspection_digest,
      confirmed:true, external_verified:false,
    }));
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('requires separate confirmation of manual process checks for older records', async () => {
    const {post} = fixture({transport:'UNTRACKED',external_check:true},'zh-CN');
    fireEvent.click(button('检查目录与接管条件'));
    await screen.findByText('final.txt');
    fireEvent.click(screen.getByRole('checkbox',{name:/我已核对变更/}));
    expect(button('标记中断并释放目录').disabled).toBe(true);
    fireEvent.click(screen.getByRole('checkbox',{name:/缺少原进程标识/}));
    fireEvent.click(button('标记中断并释放目录'));
    await waitFor(() => expect(post).toHaveBeenCalledWith(path, expect.objectContaining({external_verified:true})));
  });

  it.each(['STOP_TEAM','REVOKE_PLAN','CHANNEL_BUSY','TRANSPORT_ACTIVE','TRANSPORT_UNKNOWN'])(
    'leaves the directory reserved when %s', async reason => {
      const {post} = fixture({reason});
      await open();
      expect(screen.queryByRole('checkbox')).toBeNull();
      expect(screen.getByRole('status').textContent).toBeTruthy();
      expect(post).not.toHaveBeenCalled();
    },
  );

  it('keeps disconnect and release as distinct decisions', async () => {
    const {get,post,onRecovered} = fixture();
    get.mockResolvedValueOnce({...snapshot, native_check:true, reason:'DISCONNECT',channel:'CONNECTED',transport:'ACTIVE'});
    post.mockResolvedValueOnce({...receipt, state:'UNCERTAIN',reason_code:'RUN_RECOVERY_DISCONNECT'});
    await open();
    expect(screen.getByText(/Try reconciling with Codex/)).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(button('Close ASG connection'));
    await waitFor(() => expect(button('Mark interrupted and release').disabled).toBe(true));
    expect(get).toHaveBeenCalledTimes(2);
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith(path,expect.objectContaining({action:'disconnect'}));
    expect(onRecovered).not.toHaveBeenCalled();
  });

  it('retries an unconfirmed decision with the original id without authorizing a new request', async () => {
    const {post,onRecovered} = fixture();
    post.mockRejectedValueOnce(new ApiRequestError('timeout'));
    await open();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(button('Mark interrupted and release'));
    fireEvent.click(await screen.findByRole('button',{name:'Retry same decision'}));
    await waitFor(() => expect(onRecovered).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0]).toEqual(post.mock.calls[1]);
  });

  it('drops stale confirmation when the directory changed', async () => {
    const {post,onRecovered} = fixture();
    post.mockRejectedValueOnce(new ApiActionError(409,'RUN_INSPECTION_CHANGED'));
    await open();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(button('Mark interrupted and release'));
    await screen.findByRole('alert');
    expect(onRecovered).not.toHaveBeenCalled();
    await open();
    expect(button('Mark interrupted and release').disabled).toBe(true);
  });

  it('does not expose actions for a conflicting response', async () => {
    fixture({reason:'REVIEW',transport:'ACTIVE'});
    fireEvent.click(button('Inspect workspace for handoff'));
    await screen.findByRole('alert');
    expect(screen.queryByRole('checkbox')).toBeNull();
  });
});
