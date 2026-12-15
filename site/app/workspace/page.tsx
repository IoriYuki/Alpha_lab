'use client';
import SiteLink from '../site-link';

import {useCallback, useEffect, useRef, useState, type FormEvent} from 'react';
import {
  boundedText, isRecord, parseWorkspace, parseWorkspaceTask, userIdPattern, workspaceRoleDescriptions,
  workspaceRoleLabels, workspaceRoles, workspaceStatusLabels,
  type Workspace, type WorkspaceIdentity, type WorkspaceRole, type WorkspaceTask,
} from '../../lib/workspace-contract';
import './workspace.css';

const messages: Record<string, string> = {
  SIGN_IN_REQUIRED: '请先登录，查看和管理你自己的任务。',
  NOT_CONFIGURED: '工作台服务尚未配置。连接完成后，可以在这里创建任务并查看结果。',
  INVALID_TASK: '任务内容未被接受，请检查职责、标题、任务说明和背景资料。',
  INVALID_REQUEST: '请求内容无效，请刷新后重试。', INVALID_APPROVAL: '审阅信息已失效，请刷新并重新审阅任务。',
  CONTENT_TOO_LARGE: '内容过长，请缩短任务说明或背景资料。',
  STATE_CONFLICT: '任务状态已变化，或本次提交与此前请求冲突。请刷新后再操作。',
  NOT_FOUND: '任务不存在，或不属于当前登录用户。',
  EXECUTION_UNAVAILABLE: '执行暂未启用或暂时不可用。已创建的任务会保留，稍后可重新操作。',
  BUSY: '工作台暂时繁忙，请稍后重试。',
  ORIGIN_REJECTED: '请从当前工作台页面提交操作。',
  JSON_REQUIRED: '请使用工作台表单提交任务。',
  UPSTREAM_UNAVAILABLE: '暂时无法连接工作台。提交结果可能尚未确认，请刷新或重试；重复提交会复用同一请求。',
};
const initialDraft = {role: 'researcher' as WorkspaceRole, title: '', instructions: '', context: ''};
function codeOf(value: unknown) {
  return isRecord(value) && typeof value.code === 'string' && messages[value.code] ? value.code : 'UPSTREAM_UNAVAILABLE';
}
function identityOf(value: unknown): WorkspaceIdentity | null {
  if (!isRecord(value) || !isRecord(value.identity) || typeof value.identity.user_id !== 'string' || !userIdPattern.test(value.identity.user_id) ||
      !boundedText(value.identity.display_name, 1000, true)) return null;
  return {user_id: value.identity.user_id, display_name: value.identity.display_name};
}
function time(value: number) {return new Date(value * 1000).toLocaleString('zh-CN', {month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'});}

export default function AgentWorkspacePage() {
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [identity, setIdentity] = useState<WorkspaceIdentity | null>(null);
  const [connection, setConnection] = useState<'loading' | 'ready' | 'signin' | 'unconfigured' | 'error'>('loading');
  const [error, setError] = useState(''); const [notice, setNotice] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [action, setAction] = useState<'create' | 'approve' | 'cancel' | null>(null);
  const [draft, setDraft] = useState(initialDraft);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [reviewedFor, setReviewedFor] = useState<string | null>(null);
  const [before, setBefore] = useState<string | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const requestSequence = useRef(0); const fetching = useRef(false); const mutating = useRef(false);
  const pendingCreate = useRef<{fingerprint: string; key: string} | null>(null);
  const userId = useRef<string | null>(null);

  const refresh = useCallback(async (cursor: string | null, quiet = false) => {
    if (fetching.current || mutating.current) return;
    fetching.current = true; setRefreshing(true);
    const sequence = ++requestSequence.current;
    if (!quiet) setError('');
    try {
      const response = await fetch('/api/agent-workspace' + (cursor ? '?before=' + cursor : ''), {
        cache: 'no-store', signal: AbortSignal.timeout(12000),
      });
      const body: unknown = await response.json();
      if (sequence !== requestSequence.current) return;
      const currentIdentity = identityOf(body);
      if (currentIdentity?.user_id !== userId.current) {setSelectedId(null); setReviewedFor(null); pendingCreate.current = null;}
      userId.current = currentIdentity?.user_id ?? null; setIdentity(currentIdentity);
      if (!response.ok) {
        const code = codeOf(body); setWorkspace(null); setError(messages[code]);
        setConnection(code === 'SIGN_IN_REQUIRED' ? 'signin' : code === 'NOT_CONFIGURED' ? 'unconfigured' : 'error');
        return;
      }
      if (!currentIdentity) throw Error('Missing identity');
      const value = parseWorkspace(body); setWorkspace(value); setConnection('ready'); setError('');
      setSelectedId(current => value.tasks.some(task => task.id === current) ? current : value.tasks[0]?.id ?? null);
    } catch {
      if (sequence === requestSequence.current) {setConnection('error'); setWorkspace(null); setError(messages.UPSTREAM_UNAVAILABLE);}
    } finally {fetching.current = false; setRefreshing(false);}
  }, []);

  useEffect(() => {
    let active = true;
    queueMicrotask(() => {if (active) void refresh(before);});
    return () => {active = false;};
  }, [before, refresh]);
  const hasActiveTasks = workspace?.tasks.some(task => task.status === 'queued' || task.status === 'running') ?? false;
  useEffect(() => {
    if (!autoRefresh || !hasActiveTasks) return;
    const timer = setInterval(() => {if (document.visibilityState === 'visible') void refresh(before, true);}, 5000);
    return () => clearInterval(timer);
  }, [autoRefresh, hasActiveTasks, before, refresh]);
  useEffect(() => () => {requestSequence.current++;}, []);
  const selected = workspace?.tasks.find(task => task.id === selectedId) ?? null;
  const reviewed = !!selected && reviewedFor === selected.id + ':' + selected.definition_sha256;

  async function mutate(kind: 'create' | 'approve' | 'cancel', task?: WorkspaceTask) {
    if (mutating.current || fetching.current) return;
    let url = '/api/agent-workspace/tasks'; let body: Record<string, unknown>;
    if (kind === 'create') {
      const fingerprint = JSON.stringify(draft);
      if (pendingCreate.current?.fingerprint !== fingerprint) pendingCreate.current = {fingerprint, key: crypto.randomUUID()};
      body = {...draft, idempotency_key: pendingCreate.current.key};
    } else {
      if (!task || kind === 'approve' && !reviewed) return;
      url += '/' + task.id + '/' + kind;
      body = kind === 'approve' ? {definition_sha256: task.definition_sha256} : {};
    }
    mutating.current = true; setAction(kind); setError(''); setNotice(''); ++requestSequence.current;
    let confirmed: WorkspaceTask | null = null;
    try {
      const response = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body), signal: AbortSignal.timeout(12000)});
      const result: unknown = await response.json();
      const currentIdentity = identityOf(result); setIdentity(currentIdentity);
      if (currentIdentity?.user_id !== userId.current) {
        setWorkspace(null); setSelectedId(null); setReviewedFor(null); setConnection(currentIdentity ? 'error' : 'signin');
        userId.current = currentIdentity?.user_id ?? null; pendingCreate.current = null;
        if (response.ok) throw Error('Identity changed');
      }
      if (!response.ok) {
        const code = codeOf(result); setError(messages[code]);
        if (code === 'SIGN_IN_REQUIRED') {setWorkspace(null); setConnection('signin');}
        if (code === 'NOT_CONFIGURED') {setWorkspace(null); setConnection('unconfigured');}
        return;
      }
      if (!isRecord(result) || !currentIdentity || currentIdentity.user_id !== userId.current) throw Error('Identity changed');
      confirmed = parseWorkspaceTask(result.task);
      setSelectedId(confirmed.id); setReviewedFor(null);
      setWorkspace(current => current ? {...current, tasks: [confirmed!, ...current.tasks.filter(item => item.id !== confirmed!.id)].slice(0, 10)} : current);
      if (kind === 'create') {setDraft(initialDraft); pendingCreate.current = null; setNotice('任务已创建。请核对任务内容，再批准只读分析。');}
      else setNotice(kind === 'approve' ? '批准请求已确认，任务状态会自动更新。' : '任务已取消。');
    } catch {setError(messages.UPSTREAM_UNAVAILABLE);}
    finally {
      mutating.current = false; setAction(null);
      if (confirmed) {
        if (kind === 'create' && before !== null) setBefore(null);
        else void refresh(before, true);
      }
    }
  }
  function create(event: FormEvent<HTMLFormElement>) {event.preventDefault(); void mutate('create');}
  const connected = connection === 'ready' && workspace !== null;
  const busy = action !== null;
  const connectionLabel = {loading: '正在连接', ready: '已连接', signin: '待登录', unconfigured: '未配置', error: '连接中断'}[connection];

  return <div className="aw-page"><header><div className="bar aw-bar">
    <SiteLink className="word aw-brand" href="/"><span className="mark" aria-hidden="true">α</span>AlphaLab</SiteLink>
    <span className="barline"/><span className="barname">Agent 工作台</span>
    <SiteLink className="aw-header-link" href="/control-plane">合成查看器</SiteLink>
    <span className="private">私有空间</span>
  </div></header>
  <main className="aw-main">
    <section className="hero aw-hero"><div><p className="eyebrow">ALPHALAB WORKSPACE</p>
      <h1>把问题交给<em>合适的职责</em></h1><p className="intro">创建任务，审阅后运行，在这里跟进结果。</p>
    </div><div className="aw-mode"><strong>只读文本分析</strong><span>实现职责提供代码建议，不写入源文件。</span></div></section>

    <section className="aw-session" aria-label="连接与身份">
      <div><span className={'aw-connection aw-connection-' + connection} data-testid="workspace-connection">{connectionLabel}</span>
        <span className="aw-identity" data-testid="workspace-identity">{identity ? '当前身份：' + identity.display_name : connection === 'loading' ? '正在确认登录身份' : '尚未确认登录身份'}</span></div>
      <button className="aw-button" onClick={() => void refresh(before)} disabled={busy || refreshing}>{refreshing ? '刷新中' : '刷新任务'}</button>
    </section>
    {error && <div className="aw-alert" role="alert">{error}</div>}
    {connection === 'signin' && <a className="aw-signin" href="/signin-with-chatgpt?return_to=%2Fworkspace" target="_top">使用 ChatGPT 登录</a>}
    {connected && !workspace.execution_enabled && <p className="aw-callout" role="status">工作台已连接，执行暂未启用。可以创建任务并审阅内容，启用执行后再批准运行。</p>}
    <p className="aw-notice" role="status">{notice || '这里只显示当前登录用户的任务。'}</p>
    <section className="aw-callout" aria-label="研究工作台入口"><strong>研究配置与候选证据</strong><p style={{margin:'5px 0 8px'}}>整理市场、资金与研究预算，查看候选的证据缺口和准入预检。</p><SiteLink href="/research-workspace" style={{color:'inherit',fontWeight:650,textUnderlineOffset:4}}>打开研究工作台</SiteLink></section>

    <div className="aw-columns">
      <section className="panel aw-compose" aria-labelledby="new-task-heading">
        <div className="sectionhead"><h2 id="new-task-heading">新建任务</h2><span className="tag">先审阅，再运行</span></div>
        <form onSubmit={create}>
          <label htmlFor="workspace-role">选择职责</label>
          <select id="workspace-role" value={draft.role} disabled={busy} onChange={event => setDraft({...draft, role: event.target.value as WorkspaceRole})}>
            {workspaceRoles.map(role => <option key={role} value={role}>{workspaceRoleLabels[role]} · {role}</option>)}
          </select>
          <p className="aw-role-hint">{workspaceRoleDescriptions[draft.role]}</p>
          <label htmlFor="workspace-title">任务标题 <span>{draft.title.length} / 120</span></label>
          <input id="workspace-title" required maxLength={120} value={draft.title} disabled={busy} placeholder="这项任务要解决什么问题？" onChange={event => setDraft({...draft, title: event.target.value})}/>
          <label htmlFor="workspace-instructions">任务说明 <span>{draft.instructions.length} / 4000</span></label>
          <textarea id="workspace-instructions" required rows={5} maxLength={4000} value={draft.instructions} disabled={busy} placeholder="描述目标、需要交付的内容和判断标准。" onChange={event => setDraft({...draft, instructions: event.target.value})}/>
          <label htmlFor="workspace-context">背景资料 <span>可选 · {draft.context.length} / 40000</span></label>
          <textarea id="workspace-context" rows={6} maxLength={40000} value={draft.context} disabled={busy} placeholder="粘贴分析所需的资料、代码或已有结论。" onChange={event => setDraft({...draft, context: event.target.value})}/>
          <p className="aw-form-note">创建后不会立即执行。你可以先核对内容，也可以取消未执行的任务。</p>
          <button className="primary aw-create" type="submit" disabled={!connected || busy || refreshing || !draft.title.trim() || !draft.instructions.trim()}>{action === 'create' ? '正在创建' : '创建待审阅任务'}</button>
        </form>
      </section>

      <section className="panel aw-task-panel" aria-labelledby="tasks-heading">
        <div className="sectionhead"><h2 id="tasks-heading">我的任务</h2><span className="tag">{workspace ? workspace.total_tasks + ' 项' : '尚未读取'}</span></div>
        <label className="aw-auto"><input type="checkbox" checked={autoRefresh} onChange={event => setAutoRefresh(event.target.checked)}/>排队或分析中每 5 秒更新</label>
        {!connected ? <div className="empty aw-empty"><h3>{connection === 'loading' ? '正在读取工作台' : connection === 'unconfigured' ? '等待连接工作台服务' : connection === 'signin' ? '登录后查看任务' : '等待重新连接'}</h3><p>任务和结果来自实际工作台，不加载演示记录。</p></div> : workspace.tasks.length === 0 ?
          <div className="empty aw-empty"><h3>{before ? '没有更早的任务' : '从一个明确的问题开始'}</h3><p>创建任务后，在这里审阅、批准并查看分析结果。</p></div> :
          <div className="aw-task-list" aria-label="任务列表">{workspace.tasks.map(task => <button key={task.id} type="button" className={'aw-task-item ' + (selected?.id === task.id ? 'selected' : '')} aria-pressed={selected?.id === task.id} onClick={() => {setSelectedId(task.id); setReviewedFor(null); setNotice('');}} data-testid="workspace-task">
            <span className="aw-task-title">{task.title}</span><span className={'badge aw-status-' + task.status}>{workspaceStatusLabels[task.status]}</span>
            <span className="aw-task-meta">{workspaceRoleLabels[task.role]} · 更新于 {time(task.updated_at)}</span>
          </button>)}</div>}
        {connected && <nav className="aw-pagination" aria-label="任务分页"><button className="aw-button" disabled={!before || busy || refreshing} onClick={() => {setSelectedId(null); setBefore(null);}}>返回最新</button>
          <button className="aw-button" disabled={!workspace.next_before || busy || refreshing} onClick={() => {setSelectedId(null); setBefore(workspace.next_before);}}>较早任务</button></nav>}

        {selected && <article className="aw-detail" aria-labelledby="task-detail-title">
          <div className="sectionhead"><div><p className="aw-role-caption">{workspaceRoleLabels[selected.role]} · {selected.role}</p><h3 id="task-detail-title">{selected.title}</h3></div><span className={'badge aw-status-' + selected.status}>{workspaceStatusLabels[selected.status]}</span></div>
          <h4>任务说明</h4><p className="aw-task-text">{selected.instructions}</p>
          <details className="aw-context" open={selected.status === 'awaiting_approval' && !!selected.context}><summary>背景资料{!selected.context && '（未提供）'}</summary><pre>{selected.context || '此任务没有额外背景资料。'}</pre></details>
          {selected.status === 'awaiting_approval' && <div className="aw-review">
            <p>请核对上面的职责、任务说明与背景资料。批准后，这些资料会发送给 Codex 进行只读分析，结果会保存在此任务中。</p>
            <label><input type="checkbox" checked={reviewed} disabled={busy} onChange={event => setReviewedFor(event.target.checked ? selected.id + ':' + selected.definition_sha256 : null)}/>我已审阅以上内容，同意发送给 Codex 并运行。</label>
            <button className="primary" disabled={!reviewed || busy || refreshing || !workspace?.execution_enabled} onClick={() => void mutate('approve', selected)}>{action === 'approve' ? '正在批准' : '批准并运行'}</button>
          </div>}
          {selected.status === 'queued' && <p className="aw-callout">任务已批准，正在等待执行。开始前仍可取消。</p>}
          {selected.status === 'running' && <p className="aw-callout" role="status">正在分析。你可以留在此页等待，或稍后回来刷新结果。执行中的任务不能取消。</p>}
          {['awaiting_approval', 'queued'].includes(selected.status) && <button className="aw-button aw-cancel" disabled={busy || refreshing} onClick={() => void mutate('cancel', selected)}>{action === 'cancel' ? '正在取消' : '取消此任务'}</button>}
          {selected.error && <p className="aw-alert" role="alert">{selected.error}</p>}
          {selected.result && <section className="aw-result" aria-labelledby="result-heading"><h4 id="result-heading">分析结果</h4><p className="aw-task-text">{selected.result.summary}</p><pre data-testid="workspace-result">{selected.result.output}</pre>
            {selected.result.limitations.length > 0 && <div className="aw-limitations"><h4>结果边界</h4><ul>{selected.result.limitations.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
          </section>}
          <details className="aw-record"><summary>任务记录</summary><dl><div><dt>任务 ID</dt><dd>{selected.id}</dd></div><div><dt>创建时间</dt><dd>{time(selected.created_at)}</dd></div><div><dt>定义摘要</dt><dd>{selected.definition_sha256}</dd></div>
            {selected.native_thread_id && <div><dt>执行线程</dt><dd>{selected.native_thread_id}</dd></div>}{selected.artifact_sha256 && <div><dt>结果摘要</dt><dd>{selected.artifact_sha256}</dd></div>}</dl></details>
        </article>}
      </section>
    </div>
    <footer className="aw-footer"><span>AlphaLab · 任务、审阅与结果集中管理</span><SiteLink href="/">因子研究页面</SiteLink></footer>
  </main></div>;
}
