'use client';
import SiteLink from '../site-link';

import {useRef, useState} from 'react';
import {MAX_SNAPSHOT_BYTES, parseControlSnapshot, roles, roleLabels, type ControlSnapshot, type TaskState} from '../../lib/control-snapshot';
import './control-plane.css';

const labels: Record<TaskState, string> = {
  awaiting_approval: '待审批', queued: '待执行', running: '执行中', succeeded: '已完成', failed: '失败',
};

export default function ControlPlanePage() {
  const [snapshot, setSnapshot] = useState<ControlSnapshot | null>(null);
  const [source, setSource] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [signIn, setSignIn] = useState(false);
  const [filter, setFilter] = useState('all');
  const generation = useRef(0);
  const fileInput = useRef<HTMLInputElement>(null);

  async function importFile(file: File | undefined) {
    if (!file) return;
    const current = ++generation.current;
    setBusy(true); setError(''); setSignIn(false); setSnapshot(null); setSource('');
    try {
      if (file.size > MAX_SNAPSHOT_BYTES) throw Error('快照不能超过 2 MB。');
      const parsed = parseControlSnapshot(await file.text());
      if (current === generation.current) { setSnapshot(parsed); setSource('本地文件 · ' + file.name); }
    } catch (err) {
      if (current === generation.current) setError(err instanceof Error ? err.message : '快照无法读取。');
    } finally { if (current === generation.current) setBusy(false); }
  }

  async function connect() {
    const current = ++generation.current;
    setBusy(true); setError(''); setSignIn(false); setSnapshot(null); setSource('');
    try {
      const response = await fetch('/api/control-plane', {cache: 'no-store', signal: AbortSignal.timeout(12000)});
      if (!response.ok) {
        if (response.status === 401) setSignIn(true);
        const data: unknown = await response.json();
        const code = data && typeof data === 'object' && 'code' in data ? data.code : null;
        throw Error(code === 'NOT_CONFIGURED' ? '实时服务尚未配置。请先导入合成快照。' :
          response.status === 401 ? '请先登录后读取实时控制面。' : '控制面连接失败，请稍后重试。');
      }
      const parsed = parseControlSnapshot(await response.text());
      if (current === generation.current) { setSnapshot(parsed); setSource('只读服务 · 刚刚读取'); }
    } catch (err) {
      if (current === generation.current) setError(err instanceof Error ? err.message : '控制面连接失败。');
    } finally { if (current === generation.current) setBusy(false); }
  }

  function clear() {
    ++generation.current; setSnapshot(null); setSource(''); setError(''); setBusy(false); setSignIn(false);
    if (fileInput.current) fileInput.current.value = '';
  }
  const tasks = snapshot?.tasks ?? [];
  const visible = tasks.filter(task => filter === 'all' || task.role === filter);
  return <><header><div className="bar"><SiteLink className="word cp-brand" href="/">α AlphaLab</SiteLink><span className="barline"/><span className="barname">Agent 控制面</span><span className="private">只读 · 合成验证</span></div></header>
    <main className="cp-main"><section className="hero"><div><p className="eyebrow">CODEX ORCHESTRATOR</p><h1>Agent <em>控制面</em></h1><p className="intro">查看六角色任务、执行状态与产物记录。</p></div><SiteLink className="cp-back" href="/">返回因子工作台 ↗</SiteLink></section>
      <section className="panel cp-connect" aria-labelledby="connection-heading">
        <div className="sectionhead"><h2 id="connection-heading">连接与快照</h2><span className="tag" data-testid="connection-state">{busy ? '读取中' : snapshot ? '快照已载入' : '未连接'}</span></div>
        <p>此页面只显示合成工程任务。导入文件仅在当前页面处理，不上传，不写入研究数据库。</p>
        <div className="cp-actions"><label className="cp-file">导入合成快照<input ref={fileInput} aria-label="导入合成快照" type="file" accept=".json,application/json" disabled={busy} onChange={e => void importFile(e.target.files?.[0])}/></label>
          <button className="primary" disabled={busy} onClick={() => void connect()}>读取实时控制面</button><button className="cp-clear" onClick={clear} disabled={!snapshot && !error && !busy}>清除快照</button></div>
        <div role="status" className="cp-notice">{source || '尚未读取任务；不使用历史测试结果填充。'}</div>
        {error && <p role="alert" className="cp-error">{error}</p>}
        {signIn && <a href="/signin-with-chatgpt?return_to=%2Fcontrol-plane" target="_top">使用 ChatGPT 登录</a>}
        {snapshot && <p className="cp-disclaimer">{source.startsWith('本地文件') ? '文件已通过格式校验，来源身份未验证。' : '服务返回的合成快照已通过格式校验。'} 页面展示的 SHA-256 不代表历史状态已恢复。</p>}
      </section>
      <section className="cp-counts" aria-label="任务统计"><div><small>任务总数</small><strong>{snapshot ? tasks.length : '—'}</strong></div><div><small>已完成</small><strong>{snapshot ? tasks.filter(t => t.status === 'succeeded').length : '—'}</strong></div><div><small>待审批 / 执行中</small><strong>{snapshot ? tasks.filter(t => ['awaiting_approval', 'queued', 'running'].includes(t.status)).length : '—'}</strong></div><div><small>失败</small><strong>{snapshot ? tasks.filter(t => t.status === 'failed').length : '—'}</strong></div></section>
      <section className="panel cp-tasks" aria-labelledby="tasks-heading"><div className="sectionhead"><h2 id="tasks-heading">角色任务</h2><label>角色 <select aria-label="筛选角色" value={filter} onChange={e => setFilter(e.target.value)}><option value="all">全部角色</option>{roles.map(role => <option key={role} value={role}>{roleLabels[role]}（{role}）</option>)}</select></label></div>
        {!snapshot ? <div className="empty"><h3>等待连接</h3><p>导入控制面导出的 JSON，或读取已配置的只读服务。</p></div> : visible.length === 0 ? <p>当前筛选下没有任务。</p> :
          <div className="cp-task-list">{visible.map(task => <article key={task.id} className="cp-task" data-testid="control-task"><div className="sectionhead"><h3>{roleLabels[task.role]}（{task.role}）</h3><span className={'badge ' + (task.status === 'succeeded' ? 'ok' : task.status === 'failed' ? 'warn' : 'neutral')}>{labels[task.status]}</span></div><dl><div><dt>任务</dt><dd>{task.id}</dd></div><div><dt>逻辑线程</dt><dd>{task.thread_id}</dd></div><div><dt>执行次数</dt><dd>{task.attempt}</dd></div></dl>
            {task.result && <details><summary>查看合成结果与校验和</summary><p className="cp-hash">SHA-256：{task.checksum}</p><pre>{JSON.stringify(task.result, null, 2)}</pre></details>}</article>)}</div>}
      </section><footer><span>RECONSTRUCTED_FROM_CHAT · SYNTHETIC ONLY</span><span>无审批、执行或研究写入操作</span></footer>
    </main></>;
}
