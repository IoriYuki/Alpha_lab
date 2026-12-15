'use client';
import SiteLink from '../site-link';
import {useEffect, useRef, useState} from 'react';
import {makeSubmission, resultLines, topics, type Topic, type Recommendation} from '../../lib/discovery';
import {parseResearchRun, type ResearchRun} from '../../lib/research-run-contract';
import {message, request} from './client';
import Researcher from './researcher';
import './discovery.css';

const base = '/api/research-runs';
const states: Record<ResearchRun['status'], string> = {awaiting_approval:'待批准', queued:'排队中', running:'计算中',
  succeeded:'已完成', blocked:'数据阻断', failed:'失败', interrupted:'已中断'};
type Entry = {topic: Topic; run?: ResearchRun; error?: string};
type Action = 'prepare' | 'approve' | 'refresh';
export default function DiscoveryPage() {
  const [rec, setRec] = useState<Recommendation | null>(null);
  const [owner, setOwner] = useState('');
  const [filter, setFilter] = useState('全部');
  const [selection, setSelection] = useState<string[]>([]);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState('');
  const guard = useRef(false);
  const locked = busy || entries.length > 0;
  const shown = rec ? rec.picks.map(p => topics.find(t => t.id === p.id)!) : topics;
  const visible = shown.filter(t => filter === '全部' || t.kind === filter);
  const ready = entries.filter(e => e.run?.status === 'awaiting_approval');
  const active = entries.some(e => e.run?.status === 'queued' || e.run?.status === 'running');

  function changeSource(next: Recommendation | null, actor: string) {
    if (guard.current || entries.length) return;
    setRec(next); setOwner(actor); setSelection([]); setFilter('全部'); setIssue('');
  }
  function toggle(id: string) {setSelection(s=>s.includes(id) ? s.filter(item=>item!==id) : [...s,id]);}

  async function batch(action: Action) {
    if (guard.current) return;
    guard.current = true; setBusy(true); setIssue('');
    let actor = owner;
    const rows: Entry[] = entries.length ? entries.slice() : shown.filter(t=>selection.includes(t.id)).map(topic=>({topic}));
    try {
      if (!rows.length) return;
      // Check the current session before submitting a selection from a previous Agent response.
      if (actor && rec && action === 'prepare') {
        const session = await request('/api/agent-workspace');
        if (session.owner !== actor) throw Error('当前登录身份已变化，请重新选择方向。');
      }
      for (let i=0; i<rows.length; i++) {
        const {topic,run} = rows[i];
        if ((action === 'prepare' && run) || (action === 'approve' && run?.status !== 'awaiting_approval') ||
            (action === 'refresh' && !run)) continue;
        const body = makeSubmission(topic,rec);
        try {
          const res = action === 'prepare' ? await request(base, body) :
            action === 'approve' ? await request(base + '/' + run!.run_id + '/approve', {definition_sha256:run!.definition_sha256}) :
            await request(base + '/' + run!.run_id);
          if (actor && actor !== res.owner) throw Error('当前登录身份已变化。');
          actor = res.owner;
          const parsed = parseResearchRun(res.data.run);
          if (parsed.definition.fixture !== body.fixture || parsed.definition.question !== body.question || parsed.definition.budget_units !== 1 ||
              (run && (parsed.run_id !== run.run_id || parsed.definition_sha256 !== run.definition_sha256))) throw Error('运行回执与所选方向不一致。');
          rows[i] = {topic,run:parsed};
        } catch(e) {
          rows[i] = {topic,run,error:message(e)};
          // An uncertain approval must be checked against the store before another attempt.
          break;
        }
      }
      setOwner(actor); setEntries(rows);
    } catch(e) {setIssue(message(e));}
    finally {guard.current=false; setBusy(false);}
  }
  useEffect(()=>{
    if (!active || busy || issue || entries.some(e=>e.error)) return;
    const timer = setTimeout(()=>void batch('refresh'), 2500);
    return ()=>clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[entries, active, busy, issue]);

  return <div className="dis-page"><header className="dis-header"><SiteLink href="/" className="dis-brand"><b>α</b> AlphaLab</SiteLink>
    <nav aria-label="研究导航"><SiteLink href="/research-workspace">研究配置</SiteLink><SiteLink href="/research-runs">运行记录</SiteLink></nav></header>
    <main className="dis-main"><div className="dis-intro"><h1>研究发现</h1><p>了解标的与策略，选择要核查的方向。当前可运行范围为内置合成样本。</p></div>
      <Researcher locked={locked} onChoose={changeSource}/>
      <div className="dis-layout"><section aria-labelledby="directions-heading">
        <div className="dis-heading"><h2 id="directions-heading">{rec ? '研究员推荐' : '可研究目录'}</h2>
          {rec && <button className="dis-subtle" disabled={locked} onClick={()=>changeSource(null,'')}>返回完整目录</button>}</div>
        <div className="dis-tabs" role="group" aria-label="筛选研究类型">{['全部','标的','策略'].map(f=>
          <button key={f} aria-pressed={f===filter} onClick={()=>setFilter(f)}>{f}</button>)}</div>
        <div className="dis-cards">{visible.map(t=><article key={t.id} className={'dis-card'+(selection.includes(t.id)?' dis-selected':'')}>
          <div className="dis-cardtop"><span>{t.kind}{t.symbol ? ' / ' + t.symbol : ''}</span>
            <label><input type="checkbox" aria-label={'选择'+t.title} checked={selection.includes(t.id)} disabled={locked} onChange={()=>toggle(t.id)}/> 选择</label></div>
          <details><summary><h3>{t.title}</h3><span className="dis-expand" aria-hidden="true">＋</span></summary>
            <div className="dis-detail"><p>{t.description}</p><h4>研究问题</h4><p>{t.question}</p><h4>依据与输出</h4><p>{t.evidence}</p></div></details>
          <p className="dis-caption">{rec ? rec.picks.find(p=>p.id===t.id)?.reason : t.subtitle}</p>
        </article>)}</div>
        {!visible.length && <p>本次推荐中没有此类型。可切换到“全部”。</p>}
      </section>
      <aside className="dis-basket" aria-labelledby="basket-heading"><h2 id="basket-heading">本次研究</h2>
        <p className="dis-budget">已选 <strong>{selection.length}</strong> 项 · 最多 <strong>{selection.length}</strong> 调用单位</p>
        {!entries.length && <>{selection.length ? <ul>{shown.filter(t=>selection.includes(t.id)).map(t=><li key={t.id}>{t.title}</li>)}</ul> :
          <p>勾选标的或策略后，在这里核对运行清单。</p>}
          <button className="dis-primary" disabled={busy || !selection.length} onClick={()=>void batch('prepare')}>{busy ? '正在准备…' : '核对并准备运行'}</button></>}
        {entries.length>0 && <><p>每项单独绑定定义和 1 单位预算。同一来源与项目重试时复用原运行。</p>
          <ul className="dis-runs">{entries.map(({topic,run,error})=><li key={topic.id}>
            <h3>{topic.title}</h3><span className="dis-state">{run ? states[run.status] : '待创建'}</span>
            {run && <><details><summary>定义与运行编号</summary><p>{run.definition.question}</p><code>{run.run_id}</code><p>定义摘要</p><code>{run.definition_sha256}</code></details>
              {resultLines(topic,run).map((line,i)=><p key={i}>{line}</p>)}
              {run.error && <p>{run.error}</p>}</>}
            {error && <p className="dis-error" role="alert">{error}</p>}
          </li>)}</ul>
          {entries.some(e=>!e.run) && <button className="dis-btn" disabled={busy} onClick={()=>void batch('prepare')}>继续准备未创建项</button>}
          {ready.length>0 && <button className="dis-primary" disabled={busy || entries.some(e=>!e.run || e.error)} onClick={()=>void batch('approve')}>确认并运行 {ready.length} 项</button>}
          {entries.some(e=>e.run) && <button className="dis-btn" disabled={busy} onClick={()=>void batch('refresh')}>刷新回执</button>}
          <button className="dis-subtle" disabled={busy} onClick={()=>{setEntries([]);setIssue('');}}>返回选择</button></>}
        {issue && <p role="alert" className="dis-error">{issue}</p>}
        {(issue.includes('请先使用 ChatGPT 登录') || entries.some(e=>e.error?.includes('请先使用 ChatGPT 登录'))) &&
          <a href="/signin-with-chatgpt?return_to=%2Fresearch-discovery" target="_top">使用 ChatGPT 登录</a>}
      </aside></div>
    </main></div>;
}
