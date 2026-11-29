import { useI18n } from '../i18n/I18nProvider';
import type { SharedContext } from '../api/execution';
import { formatDateTime } from '../i18n/format';

export default function WorkSharedContext({ value, frozen }: { value: SharedContext; frozen?: boolean }) {
  const { locale } = useI18n(); const zh = locale === 'zh-CN';
  const title = frozen ? (zh ? '本轮实际共享的资料' : 'Shared with this run') : (zh ? '本次检索预览' : 'Retrieved context preview');
  return <details className="dispatch-context-results"><summary>{title} · {value.items.length}</summary>
    {value.status === 'UNAVAILABLE' && <p>{zh ? '本地检索不可用，此次仅附带手选资料。' : 'Retrieval unavailable. Only explicitly selected context is attached.'}</p>}
    {value.status === 'EMPTY' && <p>{zh ? '未匹配到相关片段。' : 'No matching excerpts.'}</p>}
    {value.status === 'OFF' && <p>{zh ? '此工作尚未启用资料共享。' : 'Sharing is off for this work.'}</p>}
    {value.items.map((item, index) => <article key={index}><strong>{item.title || ({ task: zh ? '任务' : 'Task', requirement: zh ? '要求' : 'Requirement', artifact: zh ? '成果' : 'Artifact', review: zh ? '复核' : 'Review', file: zh ? '文件' : 'File' })[item.ref.kind]} {item.ref.version ? 'v' + item.ref.version : ''}</strong><small>{item.historical ? (zh ? '历史资料' : 'Historical') : (zh ? '工作资料' : 'Work material')}{item.requirement_version ? ' · ' + (zh ? '要求' : 'Requirement') + ' v' + item.requirement_version : ''} · {item.ref.ref_id}</small><p>{item.body}</p></article>)}
    {Boolean(value.progress?.length) && <ul aria-label={zh ? '共享的执行进度' : 'Shared execution progress'}>{value.progress!.map(row => <li key={row.run_id}>{row.run_id.slice(0, 8)} · {row.state} · {formatDateTime(row.updated_at, locale)}</li>)}</ul>}
  </details>;
}
