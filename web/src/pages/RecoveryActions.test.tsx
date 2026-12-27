/** Checkpoint creation and isolated testing are the only settings actions. */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { createApiClient, type ApiClient } from '../api/client';
import RecoveryPage from './RecoveryPage';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const BASE_VIEW = {
  schema_version: 'r4-p8-1',
  view: 'recovery',
  status: 'AVAILABLE',
  reason_code: 'R4_RECOVERY_AVAILABLE',
  evidence_refs: [],
  items: [] as Record<string, unknown>[],
  recovery_level: 'R0',
  r1_verified: false,
  r2_verified: false,
  r3_verified: false,
  test_restore_status: 'NOT_RUN_P6',
  trusted_baseline_status: 'NONE',
  trusted_baseline_id: null,
  checkpoint_count: 0,
  latest_checkpoint: null as Record<string, unknown> | null,
  actual_restore_status: 'NOT_RUN',
  recovery_verified: false,
  verified_at: null,
  capabilities: { create_checkpoint: true, test_restore: true, restore: false },
  limitations: ['PRODUCT_CONFIG_TARGET_ONLY'],
};

const GOOD_ITEM = {
  checkpoint_id: '42',
  execution_domain_id: 'self-runtime',
  status: 'COMPLETE',
  reason_code: 'RECOVERY_COVERAGE_COMPLETE',
  requested_targets: 1,
  authorized_snapshot_targets: 1,
  intact_manifest_blob_targets: 1,
  authorized_snapshot_coverage: 1,
  manifest_blob_coverage: 1,
  test_restore_verified_targets: 1,
  test_restore_status: 'VERIFIED_R2',
  recovery_level: 'R2',
  r1_verified: true,
  r2_verified: true,
  r3_verified: false,
  trusted_baseline_status: 'NONE',
  trusted_baseline_id: null,
  evidence_refs: [],
};

function withItem(item: Record<string, unknown>): typeof BASE_VIEW {
  return { ...BASE_VIEW, items: [item], checkpoint_count: 1, latest_checkpoint: item };
}

interface Recorded {
  path: string;
  method: string;
  body: unknown;
}

const CREATED = {
  schema_version: 'product-recovery-action-1',
  status: 'AVAILABLE',
  reason_code: 'RECOVERY_SNAPSHOT_CREATED',
  checkpoint_id: '43',
  manifest_digest: 'ab12',
  verified_targets: 1,
  evidence_refs: ['evt-9'],
};

function buildClient(viewPayload: () => object, action: { body: object; status?: number }) {
  const calls: Recorded[] = [];
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === '/api/session') {
      calls.push({ path, method: 'GET', body: null });
      return json({ token: 't' });
    }
    if (path === '/api/v1/recovery' && init?.method !== 'POST') {
      calls.push({ path, method: 'GET', body: null });
      return json(viewPayload());
    }
    if (path.startsWith('/api/v1/recovery') && init?.method === 'POST') {
      const body = JSON.parse(String(init.body ?? '{}')) as unknown;
      calls.push({ path, method: 'POST', body });
      return json(action.body, action.status ?? 200);
    }
    return json({ error: 'unexpected' }, 500);
  });
  const client = createApiClient(fetchImpl as unknown as typeof fetch);
  return { client: client as ApiClient, calls };
}

describe('Recovery actions', () => {
  it('Create Checkpoint posts exactly {} then re-reads the projection', async () => {
    const { client, calls } = buildClient(() => BASE_VIEW, { body: CREATED });
    render(<RecoveryPage client={client} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Create Checkpoint' }));
    const posts = () => calls.filter((c) => c.method === 'POST');
    await waitFor(() => expect(posts().length).toBe(1));
    expect(posts()[0].path).toBe('/api/v1/recovery/checkpoints');
    expect(posts()[0].body).toEqual({});
    // created ≠ recoverable
    expect((await screen.findByText(/43/)).textContent).toContain('≠ recoverable');
    expect(calls.filter((c) => c.method === 'GET' && c.path === '/api/v1/recovery').length).toBeGreaterThanOrEqual(2);
  });

  it('Test Restore posts exactly {} to /{id}/test and shows the receipt', async () => {
    const { client, calls } = buildClient(() => withItem(GOOD_ITEM), {
      body: { ...CREATED, reason_code: 'TEST_RESTORE_VERIFIED', verified_targets: 2 },
    });
    render(<RecoveryPage client={client} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Test Restore' }));
    const posts = () => calls.filter((c) => c.method === 'POST');
    await waitFor(() => expect(posts().length).toBe(1));
    expect(posts()[0].path).toBe('/api/v1/recovery/42/test');
    expect(posts()[0].body).toEqual({});
    await waitFor(() =>
      expect(screen.getAllByRole('status').some((el) => el.textContent?.includes('TEST_RESTORE_VERIFIED'))).toBe(true),
    );
  });

  it('never offers a direct write even if an older Core advertises it', async () => {
    const { client, calls } = buildClient(() => ({
      ...withItem(GOOD_ITEM),
      capabilities: { ...BASE_VIEW.capabilities, restore: true },
    }), { body: CREATED });
    render(<RecoveryPage client={client} />);

    await screen.findByRole('button', { name: 'Test Restore' });
    expect(screen.getByText(/File → File recovery/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Restore' })).toBeNull();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(calls.filter(c => c.method === 'POST')).toHaveLength(0);
  });

  it.each(['disabled', 'degraded'])('leaves checkpoints readable when actions are %s', async mode => {
    const { client, calls } = buildClient(() => ({
      ...withItem(GOOD_ITEM),
      status: mode === 'degraded' ? 'DEGRADED' : 'AVAILABLE',
      capabilities: { create_checkpoint: mode === 'degraded', test_restore: mode === 'degraded', restore: true },
    }), { body: CREATED });
    render(<RecoveryPage client={client} />);

    expect(await screen.findByText('checkpoint 42')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Create Checkpoint' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Test Restore' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Restore' })).toBeNull();
    expect(calls.filter(c => c.method === 'POST')).toHaveLength(0);
  });

  it('failed action surfaces only the stable backend reason_code', async () => {
    const { client } = buildClient(() => withItem(GOOD_ITEM), {
      body: { reason_code: 'RECOVERY_DISCOVERY_UNAVAILABLE' },
      status: 503,
    });
    render(<RecoveryPage client={client} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Test Restore' }));
    const hit = await screen.findByText(/RECOVERY_DISCOVERY_UNAVAILABLE/);
    expect(hit.getAttribute('role')).toBe('alert');
    expect(hit.textContent).toContain('left unchanged');
    expect(hit.textContent).not.toMatch(/stack|Error:/);
  });

  it('fail-closed checkpoints keep mutation actions disabled', async () => {
    const broken = { ...GOOD_ITEM, recovery_level: 'R0', status: 'EVIDENCE_INSUFFICIENT' };
    const { client } = buildClient(() => withItem(broken), { body: CREATED });
    render(<RecoveryPage client={client} />);

    expect((await screen.findByRole('button', { name: 'Test Restore' })).hasAttribute('disabled')).toBe(true);
    expect(screen.queryByRole('button', { name: 'Restore' })).toBeNull();
    // Create is still allowed: it is the way out of R0.
    expect(screen.getByRole('button', { name: 'Create Checkpoint' }).hasAttribute('disabled')).toBe(false);
  });
});
