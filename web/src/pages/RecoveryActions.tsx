/**
 * Settings can save a checkpoint and test it in isolation. Live file recovery
 * is a separate, preview-based workflow in the workbench. Re-read the
 * authoritative projection after each action and keep failures as receipts.
 */

import { useState } from 'react';

import type { ApiClient } from '../api/client';
import { failureText } from '../api/errorText';
import { createRecoveryCheckpoint, testRecovery } from '../api/product';
import type { RecoveryActionResult } from '../api/types';
import { useT, type Translate } from '../i18n/I18nProvider';

export type ActionPhase =
  | { kind: 'idle' }
  | { kind: 'running' }
  | { kind: 'done'; result: RecoveryActionResult }
  | { kind: 'fail'; reasonCode: string };

function reasonOf(err: unknown): string {
  return failureText(err);
}

export function useRecoveryAction(
  run: (client: ApiClient) => Promise<RecoveryActionResult>,
  client: ApiClient,
  onChanged: () => void,
): { phase: ActionPhase; start: () => void } {
  const [phase, setPhase] = useState<ActionPhase>({ kind: 'idle' });
  const start = () => {
    setPhase({ kind: 'running' });
    run(client).then(
      (result) => {
        setPhase({ kind: 'done', result });
        onChanged();
      },
      (err: unknown) => setPhase({ kind: 'fail', reasonCode: reasonOf(err) }),
    );
  };
  return { phase, start };
}

/** Top-of-page Create Checkpoint action. Creation ≠ recoverable. */
export function CreateCheckpointAction({
  client,
  onChanged,
}: {
  client: ApiClient;
  onChanged: () => void;
}) {
  const t = useT();
  const { phase, start } = useRecoveryAction((c) => createRecoveryCheckpoint(c), client, onChanged);
  return (
    <div className="recovery-create">
      <div className="action-row">
        <button
          type="button"
          className="btn btn-primary"
          onClick={start}
          disabled={phase.kind === 'running'}
        >
          {phase.kind === 'running' ? t('recovery.create.running') : t('recovery.create')}
        </button>
        <ActionOutcome phase={phase} t={t} />
      </div>
      {phase.kind === 'done' && (
        <p className="muted">
          {t('recovery.create.done', {
            status: phase.result.status,
            id: phase.result.checkpoint_id ?? '—',
          })}
        </p>
      )}
    </div>
  );
}

/** Testing a checkpoint never writes back to the live directory. */
export function RecoveryItemActions({
  checkpointId,
  client,
  onChanged,
  disabled,
}: {
  checkpointId: string;
  client: ApiClient;
  onChanged: () => void;
  /** Fail-closed items reject mutations at the server anyway; keep the row quiet. */
  disabled?: boolean;
}) {
  const t = useT();
  const test = useRecoveryAction((c) => testRecovery(checkpointId, c), client, onChanged);
  return (
    <div className="recovery-item-actions">
      <div className="action-row">
        <button
          type="button"
          className="btn"
          onClick={test.start}
          disabled={disabled || test.phase.kind === 'running'}
        >
          {test.phase.kind === 'running' ? t('recovery.test.running') : t('recovery.test')}
        </button>
      </div>
      <ActionOutcome phase={test.phase} t={t} />
    </div>
  );
}

function ActionOutcome({ phase, t }: { phase: ActionPhase; t: Translate }) {
  if (phase.kind === 'done') {
    return (
      <span className="muted recovery-action-receipt" role="status">
        {t('recovery.action.receipt')} <code>{phase.result.status}</code>{' '}
        <code>{phase.result.reason_code}</code>
      </span>
    );
  }
  if (phase.kind === 'fail') {
    return (
      <span className="muted recovery-action-fail" role="alert">
        {t('recovery.action.failed', { reasonCode: phase.reasonCode })}
      </span>
    );
  }
  return null;
}
