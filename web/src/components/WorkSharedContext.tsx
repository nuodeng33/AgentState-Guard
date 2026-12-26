import { useI18n } from '../i18n/I18nProvider';
import type { SharedContext } from '../api/execution';
import { formatDateTime } from '../i18n/format';

export default function WorkSharedContext({ value, frozen }: { value: SharedContext; frozen?: boolean }) {
  const { locale } = useI18n(); const zh = locale === 'zh-CN';
  const title = frozen ? (zh ? '本轮实际共享的资料' : 'Shared with this run') : (zh ? '本次检索预览' : 'Retrieved context preview');
  const coverage=value.coverage;
  return <details className="dispatch-context-results"><summary>{title} · {value.items.length}</summary>
    {coverage?.vector_index === 'LOCAL' && <p>{zh ? '本地向量索引' : 'Local vector index'}
      {Number.isSafeInteger(coverage.vectors_reused) && <> · {zh?'复用 '+coverage.vectors_reused+' 条':coverage.vectors_reused+' reused'}</>}
      {Number.isSafeInteger(coverage.unindexed) && coverage.unindexed!>0 && <> · {zh?'还有 '+coverage.unindexed+' 条未索引':coverage.unindexed+' not yet indexed'}</>}</p>}
    {coverage?.vector_index === 'TRANSIENT' && <p>{zh?'本次向量仅用于临时检索。':'This search used temporary vectors.'}</p>}
    {coverage?.truncated === true && <p>{zh?'仅在部分候选资料中检索。':'The search covered a subset of available material.'}</p>}
    {value.status === 'UNAVAILABLE' && <p>{zh ? '本地检索不可用，此次仅附带手选资料。' : 'Retrieval unavailable. Only explicitly selected context is attached.'}</p>}
    {value.status === 'EMPTY' && <p>{zh ? '未匹配到相关片段。' : 'No matching excerpts.'}</p>}
    {value.status === 'OFF' && <p>{zh ? '此工作尚未启用资料共享。' : 'Sharing is off for this work.'}</p>}
    {value.items.map((item, index) => {
      const handoff = item.ref.kind === 'handoff';
      const kind = { task: zh ? '任务' : 'Task', requirement: zh ? '要求' : 'Requirement',
        artifact: zh ? '成果' : 'Artifact', review: zh ? '复核' : 'Review', file: zh ? '文件' : 'File',
        handoff: zh ? '阶段交接' : 'Stage handoff' }[item.ref.kind];
      return <article key={index}>
        <strong>{item.title || kind} {item.ref.version ? 'v' + item.ref.version : ''}</strong>
        <small>{handoff ? (zh ? '来自前序运行' : 'From prior run') :
          item.historical ? (zh ? '历史资料' : 'Historical') : (zh ? '工作资料' : 'Work material')}
          {item.requirement_version ? ' · ' + (zh ? '要求' : 'Requirement') + ' v' + item.requirement_version : ''} · {item.ref.ref_id}</small>
        <p>{item.body}</p>
      </article>;
    })}
    {Boolean(value.progress?.length) && <ul aria-label={zh ? '共享的执行进度' : 'Shared execution progress'}>{value.progress!.map(row => <li key={row.run_id}>{row.run_id.slice(0, 8)} · {row.state} · {formatDateTime(row.updated_at, locale)}</li>)}</ul>}
  </details>;
}
