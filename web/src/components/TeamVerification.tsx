import type { ApiClient } from '../api/client';
import type { TeamHandoff, WorkTeam } from '../api/team';
import { useI18n } from '../i18n/I18nProvider';
import type { ExecutionTarget } from './WorkExecutionStatus';
import TeamFilePreview from './TeamFilePreview';

type Props = {
  client: ApiClient; workId: string; team: WorkTeam;
  name: (id:string) => string;
  onOpenRun: (target:ExecutionTarget) => void;
};

const failures: Record<string,[string,string]> = {
  TEAM_FILE_MISSING: ['未找到指定文件', 'Missing file'],
  TEAM_FILE_UNCHANGED: ['文件与执行前相同', 'File unchanged'],
  TEAM_FILE_EMPTY: ['文件为空', 'Empty file'],
  TEAM_FILE_CONTENT_MISMATCH: ['缺少指定文字', 'Required text missing'],
  TEAM_FILE_UNAVAILABLE: ['无法核对目录版本', 'Folder version unavailable'],
  TEAM_FILE_AMBIGUOUS: ['多个成员有同名文件，需指定目录', 'Same file in multiple folders. Specify a writer.'],
};

export function reviewFeedback(text: string, zh: boolean) {
  return text.replace(/^未解决 · (H[0-9A-F]{12}-[1-8]) · /gm,zh?'当时未解决 · $1 · ':'Reported issue · $1 · ')
    .replace(/^文件核验未通过 · (.+) · (TEAM_FILE_[A-Z_]+)$/gm, (line, path, code) => {
    const label = failures[code]?.[zh ? 0 : 1];
    return label ? [zh ? '文件核验未通过' : 'File check failed', path, label].join(' · ') : line;
  });
}

export function TeamOpenIssues({issues}: {issues:WorkTeam['open_issues']}) {
  const zh=useI18n().locale==='zh-CN';
  if (!issues?.length) return null;
  const title=zh?'仍需复验':'Still needs verification';
  return <section className="team-open-issues" aria-label={title}>
    <strong>{title} · {issues.length}</strong>
    {issues.map(issue=><div key={issue.id}>
      <strong>{issue.title}</strong> <code>{issue.id}</code>
      <p>{issue.problem}</p>
    </div>)}
  </section>;
}

export function TeamHandoffDetails({value}: {value:TeamHandoff}) {
  const zh=useI18n().locale==='zh-CN';
  const isRecheck = (line:string) => value.resolutions?.some(item=>line.includes(item.id) && line.includes(item.evidence));
  const fields: [string, string[]][] = [
    [zh?'交接时报告的问题':'Issues reported at handoff',value.unresolved],
    [zh?'检查记录':'Checks',value.checks.filter(line=>!isRecheck(line))],
    [zh?'关键决定':'Decisions',value.decisions], [zh?'交付文件':'Files',value.files],
  ];
  const summary=value.summary.split('\n').filter(line=>{
    const item=line.replace(/^\s*(?:[-*]\s*)?\[?(?:BLOCKED|CHECK|DECISION|FILE|未解决|阻塞|核验|检查|决定|文件)\]?\s*[:：]\s*/i,'').trim();
    return !isRecheck(line) && !fields.some(([,items])=>items.includes(item));
  }).join('\n').trim();
  return <details className="team-handoff">
    <summary>{zh?'交接记录':'Handoff'}
      {!!value.unresolved.length && (zh?' · 当时报告 '+value.unresolved.length+' 项问题':' · Issues reported '+value.unresolved.length)}
      {!!value.resolutions?.length && (zh?' · 复验 '+value.resolutions.length+' 项':' · Rechecks '+value.resolutions.length)}
    </summary>
    {summary && <p>{summary}</p>}
    {!!value.resolutions?.length && <div><strong>{zh?'复验依据':'Recheck evidence'}</strong>
      {value.resolutions.map((resolution,i)=><p key={i}><code>{resolution.id}</code> · {resolution.evidence}</p>)}
    </div>}
    {fields.map(([title,items])=>items.length>0 && <div key={title}>
      <strong>{title}</strong>{items.map((entry,index)=><p key={index}>{entry}</p>)}
    </div>)}
    {value.truncated && <small>{zh ? '这里只显示摘录。打开执行详情可核对完整记录。' :
      'This is an excerpt. Open run details for the complete record.'}</small>}
  </details>;
}

export default function TeamVerification({client, workId, team, name, onOpenRun}:Props) {
  const zh = useI18n().locale === 'zh-CN';
  const verification = team.verification;
  if (!verification || verification.state==='UNSPECIFIED') {
    return team.state==='COMPLETED' ?
      <small>{zh?'带队人已复核，未指定文件检查。':'Reviewed by the lead. No file checks specified.'}</small> : null;
  }
  const checks = verification.checks;
  const count = checks.filter(row=>row.state==='PASSED').length;
  return <section className="team-verified" aria-label={zh?'文件核验':'File verification'} data-verdict={verification.state}>
    <header><strong>{zh?'文件核验':'File verification'}</strong>
      <span>{count} / {checks.length} {zh?'通过':'passed'}</span></header>
    {checks.map(check=>{
      const failed = check.state==='FAILED';
      const status = failed ? failures[check.reason_code ?? '']?.[zh?0:1] || (zh?'未通过':'Not verified') :
        check.state==='PASSED' ? (zh?'已通过':'Passed') : (zh?'等待交付':'Pending');
      const run = team.steps.find(step=>step.run_id===check.run_id && step.session_id===check.session_id);
      return <div key={check.path} data-verdict={check.state}>
        <div className="team-verified-row">
          <bdi>{check.path}</bdi><strong>{status}</strong>
        </div>
        <small>{check.session_id ? name(check.session_id) : (zh?'任意已选的可写目录':'Any selected writable folder')}
          {check.bytes != null && <> · {check.bytes.toLocaleString(zh?'zh-CN':'en-US')} {zh?'字节':'bytes'}</>}</small>
        {check.contains && <small>{zh?'正文需包含':'Must contain'} “{check.contains}”</small>}
        {(check.version_id || check.sha256) && <details>
          <summary>{zh?'核对版本':'Version details'}</summary>
          {check.version_id && <small>{zh?'目录版本':'Folder version'} · <code>{check.version_id}</code></small>}
          {check.sha256 && <small>SHA-256 · <code>{check.sha256}</code></small>}
        </details>}
        <div className="team-verified-actions">
          {check.state==='PASSED' && <TeamFilePreview client={client} workId={workId} teamId={team.id} check={check}/>}
          {run && check.run_id && <button type="button" aria-label={(zh?'查看文件来源 ':'Open run for ')+check.path}
            onClick={()=>onOpenRun({sessionId:run.session_id,runId:check.run_id!})}>
            {zh?'来源运行':'Source run'} ↗
          </button>}
        </div>
      </div>;
    })}
    {verification.state==='PASSED' && <small>{zh ? '仅确认上述文件条件。负责人验收单独记录。' :
      'Only the listed file conditions were checked. Owner acceptance is separate.'}</small>}
  </section>;
}
