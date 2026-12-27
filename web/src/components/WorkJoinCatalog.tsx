import type { DiscoveryApplication } from '../api/types';
import type { ApiClient } from '../api/client';
import EnvironmentSourceControls, { type ConnectionSource } from '../pages/EnvironmentSourceControls';
import { useI18n } from '../i18n/I18nProvider';
import { dispatchFailure } from './DispatchWakeStatus';

export const DSH_TEXT_STORE = 'ASG_DSH_TEXT_REVIEW';

export function canRequestManagedSession(app: DiscoveryApplication, sources: ConnectionSource[], automatic=false) {
  if (!['AVAILABLE','RUNNING'].includes(app.status)) return false;
  if (app.provider === 'DEEPSEEK_HARNESS') return app.source_id === 'local' && app.managed_execution?.state === 'CANDIDATE';
  if (app.provider === 'KIMI_CODE') {
    if (automatic || app.managed_execution?.state !== 'CANDIDATE' || !app.path.startsWith('/')) return false;
  } else if (app.provider !== 'CODEX') return false;
  // Only a Linux Core can advertise a verified local Kimi reviewer.
  if (app.source_id === 'local') return true;
  return sources.some(source => source.source_id===app.source_id && source.kind==='WSL' &&
    (source.protection?.connected ?? source.connected)===true);
}
export function applicationName(app: DiscoveryApplication) {
  return app.label || ({DEEPSEEK_HARNESS:'DeepSeek Harness (DSH)', CODEX:'Codex', CLAUDE:'Claude Code',
    CLAUDE_CODE:'Claude Code', KIMI_CODE:'Kimi Code', ZCODE:'Zcode', CLOUDCLI:'CloudCLI'} as Record<string,string>)[app.provider] || app.path.split(/[\\/]/).pop() || app.provider;
}

export function hasKimiProfile(app:DiscoveryApplication) {
  const {model,base_url:url,profile_id}=app.managed_execution || {};
  if (typeof profile_id!=='string' || !/^[a-f0-9]{64}$/.test(profile_id) ||
      typeof model!=='string' || typeof url!=='string' ||
      !/^[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,79}$/.test(model) || /^sk-[A-Za-z0-9_-]{14,}/i.test(model)) return false;
  if (url==='https://api.moonshot.ai/v1' || url==='https://api.moonshot.cn/v1') return true;
  const loopback=/^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})\/v1$/.exec(url);
  return !!loopback && Number(loopback[1])<=65535;
}

export function KimiReviewInfo({app}:{app:DiscoveryApplication}) {
  const zh=useI18n().locale==='zh-CN';
  if (!hasKimiProfile(app)) return <p role="alert">{zh?
    '模型或接口地址未通过核验，请刷新后重新确认。':
    'Could not verify the model or endpoint. Refresh before approving this session.'}</p>;
  return <div className="kimi-review-info">
    <strong>{zh?'Kimi · 只读文本复核':'Kimi · Read-only text review'}</strong>
    <dl>
      <dt>{zh?'模型':'Model'}</dt><dd><bdi>{app.managed_execution?.model}</bdi></dd>
      <dt>{zh?'接口地址':'Endpoint'}</dt><dd><bdi>{app.managed_execution?.base_url}</bdi></dd>
    </dl>
    <small>{zh?'指令和随附文本会发往此接口。文件、终端和 MCP 工具均已关闭。仅支持单独派工，断开后需新建会话。':
      'Instructions and attached text go to this endpoint. File, terminal and MCP tools are off. Direct assignments only. Create a new session after disconnection.'}</small>
  </div>;
}

export default function WorkJoinCatalog({client,apps,sources,onChanged,onObserved,busy,automatic=false}:{
  client: ApiClient; apps: DiscoveryApplication[]; sources: ConnectionSource[]; onChanged:()=>void;
  onObserved?: (id?:string)=>void; busy:boolean; automatic?:boolean;
}) {
  const { locale }=useI18n();const zh=locale==='zh-CN';
  const environment=(id:string) => id==='local'?(zh?'本机':'Local'):sources.find(s=>s.source_id===id)?.label || id;
  const other=apps.filter(app=>!canRequestManagedSession(app,sources));
  const kimiIssue=(app:DiscoveryApplication)=>{
    const source=sources.find(item=>item.source_id===app.source_id);
    if(source?.kind==='WSL' && (source.protection?.connected ?? source.connected)!==true)
      return zh?'先连接此 WSL 环境，再刷新 Kimi 接入状态。':'Connect this WSL environment, then refresh Kimi availability.';
    const code=app.managed_execution?.reason_code;
    return dispatchFailure(code && /^KIMI_[A-Z_]+$/.test(code) && code!=='KIMI_TEXT_REVIEW_ONLY' ?
      code : 'KIMI_REVIEW_AGENT_UNSUPPORTED',zh);
  };
  const instances=apps.flatMap(app=>(app.instances||[]).filter(item=>item.agent_id).map(item=>({app,item})));
  return <section className="work-join-inventory" aria-label={zh?'程序与进程':'Programs and instances'}>
    {sources.filter(source=>source.kind==='WSL' && typeof (source.protection?.connected ?? source.connected)==='boolean' &&
      (source.protection?.connected ?? source.connected)===false).map(source=><div className="join-source" key={source.source_id}>
        <strong>{source.label}</strong><span>{(source.protection?.running ?? source.running) ? (zh?'运行中，未连接':'Running, disconnected') : (zh?'已发现，待启动':'Discovered, stopped')}</span>
        <EnvironmentSourceControls client={client} source={source} disabled={busy} onChanged={onChanged}/>
      </div>)}
    {automatic && apps.some(app=>app.provider==='KIMI_CODE' && canRequestManagedSession(app,sources)) &&
      <small>{zh?'Kimi 仅支持在派工面板单独复核文本。':'Kimi is available for direct text review in Dispatch work.'}</small>}
    {other.length>0 && <div><h4>{zh?'已发现 · 仅观察':'Discovered · observation only'}</h4>
      <ul>{other.map(app=><li key={app.id}><strong>{applicationName(app)}</strong> · {environment(app.source_id)}
        <small>{app.provider==='KIMI_CODE' ? kimiIssue(app) : app.status==='AVAILABLE'||app.status==='RUNNING' ?
          (app.provider==='CODEX' ? (zh?'当前环境的执行权限尚未核验':'Execution scope unverified in this environment') :
            app.provider==='DEEPSEEK_HARNESS' ? dispatchFailure(app.managed_execution?.reason_code,zh) ||
              (zh?'此安装尚未通过本机文本复核接入检查':'This installation has not passed the local text-review check') :
              (zh?'此程序尚无受管执行适配器':'No managed execution adapter for this program')) :
          (zh?'当前程序状态不可用':'Program currently unavailable')} · {app.running?(zh?'已观测到进程':'Process observed'):(zh?'当前未观测到进程':'No current process observed')}</small>
      </li>)}</ul></div>}
    {onObserved && <details><summary>{zh?'关联已发现的进程':'Link an observed instance'} · {instances.length}</summary>
      {instances.map(({app,item})=><button key={item.agent_id} type="button" disabled={busy} onClick={()=>onObserved(item.agent_id)}>
        {applicationName(app)} · {environment(app.source_id)} · {item.pid ? 'PID '+item.pid : item.agent_id.slice(0,8)}
      </button>)}
      {!instances.length && <small>{zh?'当前目录页未列出可关联实例。':'No instances on this catalog page.'}</small>}
      <button type="button" onClick={()=>onObserved()}>{zh?'查看发现与关联记录':'Open discovery and links'}</button></details>}
  </section>;
}
