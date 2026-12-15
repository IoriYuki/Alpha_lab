'use client';
import {useEffect, useRef, useState} from 'react';
import {isDiscoveryTask, makeRecommendationTask, readRecommendation, type Recommendation} from '../../lib/discovery';
import {parseWorkspace, parseWorkspaceTask, workspaceStatusLabels, type WorkspaceTask} from '../../lib/workspace-contract';
import {message, request} from './client';

const base = '/api/agent-workspace';
export default function Researcher({locked, onChoose}: {locked: boolean; onChoose: (r: Recommendation, owner: string) => void}) {
  const [focus, setFocus] = useState('');
  const [task, setTask] = useState<WorkspaceTask | null>(null);
  const [owner, setOwner] = useState('');
  const [issue, setIssue] = useState('');
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const draft = useRef({context: '', key: ''});

  async function act(action: 'create' | 'approve' | 'read', taskId?: string) {
    if (inflight.current) return;
    inflight.current = true; setBusy(true); setIssue('');
    try {
      let found: WorkspaceTask | undefined;
      let actor = '';
      if (action === 'read') {
        let before = '';
        const seen = new Set<string>();
        do {
          const res = await request(base + (before ? '?before=' + before : ''));
          if (actor && actor !== res.owner) throw Error('登录身份已变化，请重新读取。');
          actor = res.owner;
          const page = parseWorkspace(res.data);
          found = page.tasks.find(t => (!taskId || t.id === taskId) && isDiscoveryTask(t));
          if (found || !page.next_before) break;
          before = page.next_before;
          if (seen.has(before) || seen.size >= 100) throw Error('分页异常，请在 Agent 工作台查看任务。');
          seen.add(before);
        } while (true);
        if (!found) throw Error('当前用户没有匹配的推荐任务。');
      } else if (action === 'create') {
        const body = makeRecommendationTask(focus);
        if (draft.current.context !== body.context) draft.current = {context:body.context, key:crypto.randomUUID()};
        const res = await request(base + '/tasks', {...body, idempotency_key: draft.current.key});
        found = parseWorkspaceTask(res.data.task); actor = res.owner;
        if (found.context !== body.context) throw Error('推荐请求与返回任务不一致。');
      } else {
        if (!task || task.status !== 'awaiting_approval') return;
        const res = await request(base + '/tasks/' + task.id + '/approve', {definition_sha256: task.definition_sha256});
        found = parseWorkspaceTask(res.data.task); actor = res.owner;
        if (actor !== owner || found.id !== task.id || found.definition_sha256 !== task.definition_sha256) throw Error('任务归属或定义已变化。');
      }
      if (!isDiscoveryTask(found)) throw Error('任务不符合研究推荐协议。');
      setTask(found); setOwner(actor);
    } catch (e) {setIssue(message(e));}
    finally {inflight.current = false; setBusy(false);}
  }

  useEffect(() => {
    if (!task || locked || (task.status !== 'queued' && task.status !== 'running')) return;
    const timer = setTimeout(() => {void act('read', task.id);}, 3500);
    return () => clearTimeout(timer);
    // act('read') uses the supplied ID and the shared in-flight guard.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [task, locked]);

  return <section className="dis-agent" aria-label="研究员推荐">
    <div><h2>让研究员推荐</h2><p>写下关注点，研究员会从下方合成目录挑选方向并给出理由。</p></div>
    <form onSubmit={e => {e.preventDefault(); void act('create');}}>
      <label htmlFor="dis-focus">研究关注点</label>
      <input id="dis-focus" placeholder="例如：想了解调仓成本" value={focus} maxLength={240} onChange={e=>setFocus(e.target.value)} disabled={busy || locked}/>
      <button className="dis-primary" disabled={busy || locked || !focus.trim()}>准备推荐任务</button>
      <button type="button" className="dis-subtle" disabled={busy || locked} onClick={()=>void act('read')}>读取最近任务</button>
    </form>
    {task && <div className="dis-task"><strong>研究员 · {workspaceStatusLabels[task.status]}</strong>
      <p>{JSON.parse(task.context).focus}</p>
      {task.status === 'awaiting_approval' && <button className="dis-btn" disabled={busy || locked} onClick={()=>void act('approve')}>批准生成推荐</button>}
      {task.status === 'succeeded' && <button className="dis-btn" disabled={busy || locked} onClick={()=>{try {onChoose(readRecommendation(task),owner); setIssue('');} catch(e){setIssue(message(e));}}}>查看本次推荐</button>}
      {task.status !== 'succeeded' && <button className="dis-subtle" disabled={busy || locked} onClick={()=>void act('read',task.id)}>刷新任务</button>}
      {task.error && <p>{task.error}</p>}
    </div>}
    {issue && <p role="alert" className="dis-error">{issue}</p>}
    {issue.includes('请先使用 ChatGPT 登录') && <a href="/signin-with-chatgpt?return_to=%2Fresearch-discovery" target="_top">使用 ChatGPT 登录</a>}
  </section>;
}
