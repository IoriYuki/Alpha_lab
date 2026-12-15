'use client';
import SiteLink from './site-link';
import {useCallback,useEffect,useState} from 'react';
import {isRecord} from '../lib/workspace-contract';
import {dates, defaultName, defaultHypothesis, sources, type ReplayResult} from './research';
type Factor={id:number;name:string;hypothesis:string;percentile:number;definition:string;created_at:string};
type Run={factor_id:number;day:string;result:ReplayResult;created_at:string};
type Data={factors:Factor[];runs:Run[]};
const empty:Data={factors:[],runs:[]};
async function readStore(signal?:AbortSignal):Promise<Data>{
 const res=await fetch('/api/lab',{cache:'no-store',signal});
 if(!res.ok)throw Error('读取失败');
 const data:Data=await res.json();
 if(data.factors.length)return data;
 const init=await fetch('/api/lab',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'initialize'}),signal});
 if(!init.ok)throw Error('初始化失败');
 return init.json();
}
function Mark(){return <span className="mark" aria-hidden="true">α</span>}
function Status({text}:{text:string}){return <b className={'badge '+({'触发':'ok','缺证':'warn','范围外':'neutral','未触发':'neutral'}[text as '触发']||'neutral')}>{text}</b>}
export default function Page(){
 const [store,setStore]=useState<Data>(empty),[id,setId]=useState<number|null>(null);
 const [name,setName]=useState(defaultName),[hyp,setHyp]=useState(defaultHypothesis),[pct,setPct]=useState(20);
 const [busy,setBusy]=useState(true),[ready,setReady]=useState(false),[error,setError]=useState(''),[msg,setMsg]=useState(''),[selectedDay,setDay]=useState<string>(dates[0]);
 const [mode,setMode]=useState<'real'|'teaching'>('real');
 const factor=store.factors.find(f=>f.id===id);
 const runs=store.runs.filter(r=>r.factor_id===id);
 const active=runs.find(r=>r.day===selectedDay);
 const dirty=!factor||name.trim()!==factor.name||hyp.trim()!==factor.hypothesis||pct!==factor.percentile;
 const next=dates.find(day=>!runs.some(r=>r.day===day));
 const pick=useCallback((data:Data, f?:Factor)=>{
   setId(f?.id??null);setName(f?.name??defaultName);setHyp(f?.hypothesis??defaultHypothesis);setPct(f?.percentile??20);
   const latest=data.runs.filter(r=>r.factor_id===f?.id).at(-1);setDay(latest?.day??dates[0]);
 },[]);
 const refresh=useCallback((selectedId:number|null,signal?:AbortSignal)=>{
  return readStore(signal).then(data=>{
   if(signal?.aborted)return;
   setStore(data);pick(data,data.factors.find(f=>f.id===selectedId)??data.factors[0]);setReady(true);
  }).catch(()=>{
   if(!signal?.aborted)setError('无法读取云端记录。请检查连接后重新读取。');
  }).finally(()=>{if(!signal?.aborted)setBusy(false)});
 },[pick]);
 useEffect(()=>{
  const controller=new AbortController();
  void refresh(null,controller.signal);
  return ()=>controller.abort();
 },[refresh]);
 async function act(body:Record<string,unknown>){
  setBusy(true);setMsg('');setError('');
  try{const res=await fetch('/api/lab',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
   const data=await res.json();
   if(!isRecord(data))throw Error('响应格式无效，请重新读取。');
   if(!res.ok)throw Error(typeof data.error==='string'?data.error:'保存失败，请重试。');
   if(!Array.isArray(data.factors)||!Array.isArray(data.runs))throw Error('记录不完整，请重新读取。');
   const updated:Data={factors:data.factors,runs:data.runs};
   setStore(updated);pick(updated,updated.factors.find(f=>f.id===data.id));
   if(body.action==='save')setMsg('因子版本已保存到云端。');
   else{setDay(String(body.date));setMsg('回放记录已保存。');}
  }catch(err){setError(err instanceof Error?err.message:'本次操作未确认，请重新读取。');}finally{setBusy(false)}
 }
 return <><header><div className="bar"><span className="word"><Mark/>AlphaLab</span><span className="barline"/><span className="barname">因子研究工作台</span><SiteLink href="/workspace" style={{color:'#c1ed86',fontSize:14,fontWeight:650}}>Agent 工作台</SiteLink><span className="private"><i/>私有空间</span></div></header>
 <main><section className="hero"><div><p className="eyebrow"><b/> CSI 1000 <span>/</span> BEHAVIORAL FACTORS</p><h1>中证 1000 <em>因子实验室</em></h1><p className="intro">追踪散户注意力假设，按交易日检验信号。</p></div><div className="session"><small>历史回放区间</small><strong>2024.12.13 <span>—</span> 12.16</strong><small>2 个交易日 · 中国标准时间</small></div></section>
 <section className="panel" aria-label="Agent 工作台入口" style={{marginBottom:20,display:'flex',gap:16,alignItems:'center',justifyContent:'space-between',flexWrap:'wrap'}}><div><h2>AlphaLab Agent 工作台</h2><p style={{margin:'8px 0 0',color:'#54665d'}}>按职责创建任务，审阅后运行，集中查看分析结果。</p></div><div style={{display:'flex',gap:12,alignItems:'center',flexWrap:'wrap'}}><SiteLink href="/research-discovery" style={{color:'#1b4639',fontWeight:650}}>研究发现</SiteLink><SiteLink href="/research-workspace" style={{color:'#1b4639',fontWeight:650,textUnderlineOffset:4}}>研究配置与候选证据</SiteLink><SiteLink href="/workspace" style={{background:'#1b4639',color:'white',fontWeight:650,borderRadius:7,padding:'11px 17px',textDecoration:'none'}}>进入工作台</SiteLink></div></section>
 <div className="workspace"><section className="panel edit"><div className="sectionhead"><h2>因子卡</h2><span className="tag">{factor?'V'+factor.id:'草稿'}</span></div>
 {store.factors.length>0&&<label>已保存版本<select value={id??''} disabled={busy} onChange={e=>{pick(store,store.factors.find(f=>f.id===Number(e.target.value)));setMsg('');setError('')}}>{store.factors.map(f=><option key={f.id} value={f.id}>V{f.id} · {f.name}</option>)}</select></label>}
 <label>因子名称<input maxLength={70} value={name} onChange={e=>setName(e.target.value)}/></label>
 <label>研究假设<textarea rows={4} maxLength={600} value={hyp} onChange={e=>setHyp(e.target.value)}/></label>
 <label>低竞争阈值<select value={pct} onChange={e=>setPct(Number(e.target.value))}>{[10,20,30].map(p=><option key={p} value={p}>历史第 {p} 百分位</option>)}</select></label>
 <details><summary>查看计算口径</summary><p>以当日生效的中证 1000 成分为研究范围。比较全体合格主板股票当日触板占比和过去 252 个交易日分位数。触板、处于低竞争区且已过同股 10 日冷却期时标记。候选观察窗口为后续 5 个交易日。</p><p>研究假设作为版本说明保存。计算由上述固定规则和所选分位数决定。</p></details>
 <button className="primary save" disabled={busy||!ready||!name.trim()||!hyp.trim()||!dirty} onClick={()=>act({action:'save',name,hypothesis:hyp,percentile:pct})}>{!ready?'正在读取':factor?(dirty?'保存为新版本':'版本已保存'):'保存因子'}</button>
 </section>
 <section className="panel replay"><div className="sectionhead"><h2>交易日回放</h2><span className="tag progress">{runs.length} / 2 已记录</span></div>
 <div className="strip">{dates.map((day,i)=>{const recorded=runs.some(r=>r.day===day);return <button key={day} className={'date '+(day===selectedDay?'active':'')} aria-pressed={day===selectedDay} onClick={()=>setDay(day)}><small>{i===0?'周五':'周一'} · {recorded?'已记录':'待回放'}</small><strong>{day.slice(5).replace('-',' / ')}</strong><span>{i===0?'调入生效前':'调入生效后'}</span></button>})}</div>
 <div className="tools"><div role="group" aria-label="数据类型" className="switch"><button onClick={()=>setMode('real')} aria-pressed={mode==='real'}>历史证据</button><button onClick={()=>setMode('teaching')} aria-pressed={mode==='teaching'}>教学样本</button></div><button className="replaybtn" disabled={busy||!ready||!factor||dirty||!next} onClick={()=>act({action:'replay',factorId:id,date:next})}>{next?'回放 '+next.slice(5).replace('-','/'):'回放已完成'}</button></div>
 {!active?<div className="empty"><span className="emptyicon">⌁</span><h3>{!factor?'先保存因子，开始回放':(dirty?'先保存修改':'当天记录待生成')}</h3><p>{!factor?'将规则保存到云端后，按时间顺序推进两个交易日。':dirty?'新规则将使用独立的回放记录。':'点击回放按钮，系统会按已保存的规则生成当日证据。'}</p></div>:
 mode==='real'?<div className="result"><div className="resulthead"><div><small>历史成分证据</small><h3>{active.result.real.label}</h3></div><Status text={active.result.real.status}/></div>
 <dl><div><dt>当日成分状态</dt><dd>{active.result.real.scope}</dd></div><div><dt>调入公告</dt><dd>2024-11-29</dd></div><div><dt>首个生效交易日</dt><dd>2024-12-16</dd></div></dl><p className="explain">{active.result.real.reason}</p></div>:
 <div className="result"><div className="resulthead"><div><small>合成输入 · 仅演示规则</small><h3>触板与注意力竞争</h3></div></div><div className="metrics"><span>当日触板占比 <b>{active.result.teaching.ratio.toFixed(2)}%</b></span><span>历史阈值 <b>{active.result.teaching.cutoff.toFixed(2)}%</b></span></div>
 {active.result.teaching.rows.map(row=><div key={row.label} className="example"><span>{row.label} <Status text={row.status}/></span><p>{row.reason}</p></div>)}</div>}
 {active&&<div className="footnote">已保存 V{factor?.id} · {active.day} <span>五日收益待观察</span></div>}
 </section></div>
 <section className="source"><div><h2>证据来源</h2><p>历史回放核验深圳机场调入前后的成分身份。教学样本使用虚构的触板和市场占比，独立展示规则判定。</p></div><div className="links">{sources.map(s=><a key={s.url} href={s.url} target="_blank" rel="noreferrer">{s.label} ↗</a>)}</div></section>
 <footer><span><i/>{ready?'云端存储 · 手动回放':'云端存储'}</span><button disabled={busy} onClick={()=>{setMsg('');setError('');setBusy(true);void refresh(id)}}>重新读取云端记录</button></footer>
 <div aria-live="polite" className={error?'toast error':msg?'toast':'sr'}>{error||msg}</div>
 </main></>;
}
