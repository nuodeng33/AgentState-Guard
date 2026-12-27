import { ApiRequestError, type ApiClient } from './client';
import type { ProtectionScope } from './execution';

export type RecoveryFile = { file_id: string; relative_path: string; category?: string; reason_code?: string;
  change?: 'ADDED' | 'REMOVED' | 'MODIFIED' | 'PERMISSIONS'; permissions_changed?: boolean };
export type RunFileTarget = {
  work_id: string; session_id: string; run_id: string; scope_id: string; baseline_id: string; version_id: string;
};
export type RunFiles = RunFileTarget & {
  source_id:string; environment:string; scope_status:string;
  baseline_at:string; captured_at:string; files:RecoveryFile[]; attribution:'UNATTRIBUTED';
  coverage:{restorable:number; audit_only:number; excluded:number; unreachable:number};
};
export async function readRunFiles(client:ApiClient, target:RunFileTarget) {
  const query=new URLSearchParams({session_id:target.session_id,scope_id:target.scope_id});
  const details=await client.get<RunFiles>(`/api/v1/works/${encodeURIComponent(target.work_id)}/runs/${encodeURIComponent(target.run_id)}/file-changes?${query}`);
  if (!details || (Object.keys(target) as (keyof RunFileTarget)[]).some(k=>!target[k] || details[k]!==target[k]) ||
    details.attribution!=='UNATTRIBUTED' || !Array.isArray(details.files) ||
    !details.coverage || ['restorable','audit_only','excluded','unreachable'].some(key=>{
      const count=details.coverage[key as keyof RunFiles['coverage']];
      return !Number.isSafeInteger(count)||count<0;
    }) || details.files.some(f=>!f?.file_id || !f.relative_path || !f.change || !['ADDED','REMOVED','MODIFIED','PERMISSIONS'].includes(f.change)) ||
    new Set(details.files.map(f=>f.file_id)).size!==details.files.length) {
    throw new ApiRequestError('Invalid run file record',null,'PROTECTION_RUN_MISMATCH');
  }
  return details;
}
export type DirectoryVersion = { id: string; created_at: string; available: boolean | number;
  metadata_available: boolean; details_included: boolean; files: RecoveryFile[] };
export type RecoverySelection = RecoveryFile & { before: RecoveryFile | null; after: RecoveryFile | null };
export type RecoveryPreview = { status: string; preview_id?: string; digest?: string; expires_at?: string; mode?: string;
  scope_id?: string; selection?: RecoverySelection[]; affected_work_ids?: string[]; reason_code?: string };
export type RecoveryOperation = { id: string; kind: string; scope_id: string | null; state: string;
  request_id?: string; created_at: string; reason_code?: string; steps?: { relative_path: string; before: RecoveryFile | null; after: RecoveryFile | null }[] };
export type RecoveryDiff = { text_diff: string | null; binary: boolean; truncated?: boolean };
export type RecoveryCommand = { request_id: string; preview_id: string; digest: string };
export const RECOVERY_PAGE_SIZE = 50;
export const recoveryActive = (state: string) => ['QUEUED', 'RUNNING', 'COMPENSATING'].includes(state);
export function recoveryApi(client: ApiClient) {
  return {
    scopes: () => client.get<{ items: ProtectionScope[] }>('/api/v1/protection/scopes'),
    versions: (scope: string, offset: number) => client.get<{ items: DirectoryVersion[] }>(
      `/api/v1/protection/scopes/${encodeURIComponent(scope)}/versions?limit=50&offset=${offset}&view=full`),
    operations: (offset: number) => client.get<{ items: RecoveryOperation[] }>(
      `/api/v1/recovery/operations?limit=50&offset=${offset}&view=summary`),
    operation: (id: string) => client.get<RecoveryOperation>(`/api/v1/recovery/operations/${encodeURIComponent(id)}`),
    preview: (body: { scope_id: string; mode: 'restore_version' | 'undo_operation' | 'undo_run' | 'undo_run_content'; file_ids: string[];
      version_id?: string; operation_id?: string; work_id?:string; session_id?:string; run_id?:string }) =>
      client.post<RecoveryPreview>('/api/v1/recovery/previews', body),
    diff: (preview: string, file: string) => client.get<RecoveryDiff>(
      `/api/v1/recovery/previews/${encodeURIComponent(preview)}/files/${encodeURIComponent(file)}/diff`),
    apply: (body: RecoveryCommand) => client.post<RecoveryOperation>('/api/v1/recovery/operations', body),
  };
}
