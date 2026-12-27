import type { DiscoveryApplication } from '../api/types';
import type { ApiClient } from '../api/client';
import EnvironmentSourceControls, { type ConnectionSource } from '../pages/EnvironmentSourceControls';
import { useI18n } from '../i18n/I18nProvider';
import { dispatchFailure } from './DispatchWakeStatus';

export const DSH_TEXT_STORE = 'ASG_DSH_TEXT_REVIEW';

export function canRequestManagedSession(app: DiscoveryApplication, sources: ConnectionSource[]) {
  if (!['AVAILABLE','RUNNING'].includes(app.status)) return false;
  if (app.provider === 'DEEPSEEK_HARNESS') return app.source_id === 'local' && app.managed_execution?.state === 'CANDIDATE';
  if (app.provider !== 'CODEX') return false;
  if (app.source_id === 'local') return true;
  return sources.some(source => source.source_id===app.source_id && source.kind==='WSL' &&
    (source.protection?.connected ?? source.connected)===true);
}
export function applicationName(app: DiscoveryApplication) {
  return app.label || ({DEEPSEEK_HARNESS:'DeepSeek Harness (DSH)', CODEX:'Codex', CLAUDE:'Claude Code',
    CLAUDE_CODE:'Claude Code', KIMI_CODE:'Kimi Code', ZCODE:'Zcode', CLOUDCLI:'CloudCLI'} as Record<string,string>)[app.provider] || app.path.split(/[\\/]/).pop() || app.provider;
}

export default function WorkJoinCatalog({client,apps,sources,onChanged,onObserved,busy}:{
  client: ApiClient; apps: DiscoveryApplication[]; sources: ConnectionSource[]; onChanged:()=>void;
  onObserved?: (id?:string)=>void; busy:boolean;
}) {
  const { locale }=useI18n();const zh=locale==='zh-CN';
  const environment=(id:string) => id==='local'?(zh?'本机':'Local'):sources.find(s=>s.source_id===id)?.label || id;
  const other=apps.filter(app=>!canRequestManagedSession(app,sources));
  const instances=apps.flatMap(app=>(app.instances||[]).filter(item=>item.agent_id).map(item=>({app,item})));
  return <section className="work-join-inventory" aria-label={zh?'程序与进程':'Programs and instances'}>
    {sources.filter(source=>source.kind==='WSL' && typeof (source.protection?.connected ?? source.connected)==='boolean' &&
      (source.protection?.connected ?? source.connected)===false).map(source=><div className="join-source" key={source.source_id}>
        <strong>{source.label}</strong><span>{(source.protection?.running ?? source.running) ? (zh?'运行中，未连接':'Running, disconnected') : (zh?'已发现，待启动':'Discovered, stopped')}</span>
        <EnvironmentSourceControls client={client} source={source} disabled={busy} onChanged={onChanged}/>
      </div>)}
    {other.length>0 && <div><h4>{zh?'已发现 · 仅观察':'Discovered · observation only'}</h4>
      <ul>{other.map(app=><li key={app.id}><strong>{applicationName(app)}</strong> · {environment(app.source_id)}
        <small>{app.status==='AVAILABLE'||app.status==='RUNNING' ?
          (app.provider==='CODEX' ? (zh?'当前环境的执行权限尚未核验':'Execution scope unverified in this environment') :
            app.provider==='DEEPSEEK_HARNESS' ? dispatchFailure(app.managed_execution?.reason_code,zh) ||
              (zh?'此安装尚未通过本机文本复核接入检查':'This installation has not passed the local text-review check') :
            app.provider==='KIMI_CODE' ? (zh?'目录权限边界尚未核验':'Directory isolation unverified') :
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
