'use client';
import SiteLink from '../site-link';

import {useRef, useState, type ChangeEvent, type FormEvent} from 'react';
import {
  assertionKeys, assertionLabels, metricKeys, metricLabels, parseResearchEvaluation, parseResearchRequest,
  researchStatusDescriptions, researchStatusLabels, researchStatuses, syntheticResearchExample,
  type AssertionValue, type ResearchEvaluation, type ResearchRequest,
} from '../../lib/research-contract';
import {boundedText, isRecord, MAX_WORKSPACE_REQUEST_BYTES, userIdPattern, type WorkspaceIdentity} from '../../lib/workspace-contract';
import './research-workspace.css';

const errorMessages: Record<string, string> = {
  SIGN_IN_REQUIRED: '请先登录，再提交合成合同预检。', NOT_CONFIGURED: '研究预检服务尚未配置，草稿仍可编辑。',
  INVALID_RESEARCH_CONTRACT: '合同格式无效。请核对完整字段、长度、数字和合成模式；不能提交绩效或验证状态。',
  INVALID_TASK: '服务未接受这份合同，请检查格式后重试。', INVALID_REQUEST: '预检请求无效，请检查合同后重试。',
  CONTENT_TOO_LARGE: '完整合同不能超过 64 KiB，请缩短文字或减少多余空格。', ORIGIN_REJECTED: '请从当前研究工作台提交预检。',
  JSON_REQUIRED: '请使用本页表单提交 JSON 合同。', NOT_FOUND: '当前服务尚未提供研究预检接口。',
  BUSY: '服务暂时繁忙，请稍后重试。', EXECUTION_UNAVAILABLE: '预检服务暂时不可用。',
  UPSTREAM_UNAVAILABLE: '预检服务暂时无法连接，或结果未通过校验。没有产生验证或部署许可。',
};
const gateLabels: Record<string, string> = {...assertionLabels, retail_constraints: '持仓与杠杆限制',
  experiment_budget: '实验次数预算', compute_budget: '计算时间预算', cost_budget: '成本预算',
  code_sha256: '代码摘要绑定', data_sha256: '数据摘要绑定', protocol_sha256: '协议摘要绑定', f1_adv60: 'F1 固定窗口算术'};
function initialDraft(): ResearchRequest {
  return {...syntheticResearchExample(), candidate: {id: '', hypothesis: ''}};
}
function parseInput(source: string) {
  if (new TextEncoder().encode(source).byteLength > MAX_WORKSPACE_REQUEST_BYTES) throw Error(errorMessages.CONTENT_TOO_LARGE);
  let value: unknown;
  try {value = JSON.parse(source);} catch {throw Error('文件不是有效 JSON，请检查后重新导入。');}
  return parseResearchRequest(value);
}
function numberOf(value: string) {return value === '' ? Number.NaN : Number(value);}
function numericValue(value: number) {return Number.isFinite(value) ? value : '';}
function identityOf(value: unknown): WorkspaceIdentity | null {
  if (!isRecord(value) || typeof value.user_id !== 'string' || !userIdPattern.test(value.user_id) || !boundedText(value.display_name, 1000, true)) return null;
  return {user_id: value.user_id, display_name: value.display_name};
}

export default function ResearchWorkspacePage() {
  const [draft, setDraft] = useState<ResearchRequest>(initialDraft);
  const [jsonText, setJsonText] = useState(() => JSON.stringify(initialDraft(), null, 2));
  const [evaluation, setEvaluation] = useState<ResearchEvaluation | null>(null);
  const [identity, setIdentity] = useState<WorkspaceIdentity | null>(null);
  const [busy, setBusy] = useState(false); const inFlight = useRef(false);
  const [notice, setNotice] = useState('草稿只保留在当前页面，尚未提交。');
  const [error, setError] = useState(''); const [signIn, setSignIn] = useState(false);
  const [serviceState, setServiceState] = useState('尚未连接');

  function update(next: ResearchRequest) {
    setDraft(next); setJsonText(JSON.stringify(next, null, 2)); setEvaluation(null); setError('');
    setNotice('草稿已修改，之前的预检结果不再适用。');
  }
  function profile<K extends keyof ResearchRequest['profile']>(key: K, value: ResearchRequest['profile'][K]) {
    update({...draft, profile: {...draft.profile, [key]: value}});
  }
  function applyJson(source: string) {
    try {update(parseInput(source)); setNotice('合成合同已导入，仅作为上传者提供的断言；尚未预检。');}
    catch (cause) {setError(cause instanceof Error ? cause.message : '无法读取合成合同。');}
  }
  async function upload(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]; event.target.value = '';
    if (!file || inFlight.current) return;
    if (file.size > MAX_WORKSPACE_REQUEST_BYTES) {setError(errorMessages.CONTENT_TOO_LARGE); return;}
    try {const source = await file.text(); if (!inFlight.current) applyJson(source);} catch {setError('无法读取文件，请重新选择 JSON 文件。');}
  }
  async function evaluate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (inFlight.current) return;
    let request: ResearchRequest;
    try {request = parseInput(JSON.stringify(draft));}
    catch (cause) {setError(cause instanceof Error ? cause.message : errorMessages.INVALID_RESEARCH_CONTRACT); return;}
    inFlight.current = true; setBusy(true); setError(''); setNotice(''); setEvaluation(null); setSignIn(false);
    try {
      const response = await fetch('/api/research-admission', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(request), cache: 'no-store', signal: AbortSignal.timeout(12000)});
      const body: unknown = await response.json();
      if (!isRecord(body)) throw Error('Invalid response');
      const actor = identityOf(body.identity); setIdentity(actor);
      if (!response.ok) {
        const code = typeof body.code === 'string' ? body.code : '';
        setError(errorMessages[code] ?? errorMessages.UPSTREAM_UNAVAILABLE); setSignIn(code === 'SIGN_IN_REQUIRED');
        setServiceState(code === 'NOT_CONFIGURED' ? '未配置' : code === 'SIGN_IN_REQUIRED' ? '待登录' : '暂不可用'); return;
      }
      if (!actor) throw Error('Missing identity');
      const result = {...body}; delete result.identity;
      const parsed = parseResearchEvaluation(result);
      if (parsed.candidate_id !== request.candidate.id) throw Error('Candidate mismatch');
      setEvaluation(parsed); setServiceState('已连接'); setNotice('合成预检已完成。所有研究绩效仍为未知；未产生科学验证或部署许可。');
    } catch {setServiceState('连接中断'); setError(errorMessages.UPSTREAM_UNAVAILABLE);}
    finally {inFlight.current = false; setBusy(false);}
  }
  const hasCandidate = draft.candidate.id.trim().length > 0;
  const jsonDirty = jsonText !== JSON.stringify(draft, null, 2);
  return <div className="rw-page"><header><div className="bar">
    <SiteLink href="/" className="word rw-brand"><span className="mark" aria-hidden="true">α</span>AlphaLab</SiteLink>
    <span className="barline"/><span className="barname">研究工作台</span>
    <SiteLink href="/workspace" className="rw-nav">Agent 工作台</SiteLink>
  </div></header><main>
    <section className="hero rw-hero"><div><p className="eyebrow">RESEARCH WORKSPACE</p><h1>明确研究边界，<em>逐项核对证据</em></h1><p className="intro">配置研究计划，整理候选证据，再检查准入条件。</p></div>
      <div className="rw-mode"><strong>合成合同预检</strong>检查输入与准入规则，不执行研究，不授予科学验证或部署许可。</div></section>
    <p className="rw-banner">当前只处理草稿与合成断言。输入“通过”不代表证据已独立核实；净收益等指标保持未知。</p>
    <p className="rw-help"><SiteLink href="/research-discovery">选择标的与策略</SiteLink> · <SiteLink href="/research-runs">提交或查看合成研究运行</SiteLink></p>
    <div className="rw-identity" data-testid="research-service">服务：{serviceState} · {identity ? '最近预检身份：' + identity.display_name : '提交时验证登录身份'}</div>
    {error && <div className="rw-alert" role="alert">{error}</div>}
    {signIn && <p><a href="/signin-with-chatgpt?return_to=%2Fresearch-workspace" target="_top">使用 ChatGPT 登录</a></p>}
    <p className="rw-notice" role="status">{notice}</p>
    <div className="rw-columns"><section className="panel" aria-labelledby="research-config-title"><div className="sectionhead"><h2 id="research-config-title">研究配置</h2><span className="tag">草稿</span></div>
      <form onSubmit={evaluate}>
        <label className="rw-field"><span>市场</span><select data-testid="research-market" disabled={busy} value={draft.profile.market} onChange={event => profile('market', event.target.value as ResearchRequest['profile']['market'])}><option value="CN_A">中国 A 股</option><option value="US_EQUITY">美国股票</option><option value="OTHER">其他市场</option></select></label>
        <label className="rw-field"><span>股票池</span><input required disabled={busy} value={draft.profile.universe} onChange={event => profile('universe', event.target.value)} maxLength={200}/></label>
        <label className="rw-field"><span>策略</span><select disabled={busy} value={draft.profile.strategy} onChange={event => profile('strategy', event.target.value as ResearchRequest['profile']['strategy'])}><option value="factor_long_only">因子多头</option><option value="portfolio_long_only">组合多头</option></select></label>
        <div className="rw-row"><label className="rw-field"><span>资金规模</span><input required type="number" min="0" step="any" disabled={busy} value={numericValue(draft.profile.capital)} onChange={event => profile('capital', numberOf(event.target.value))}/></label>
          <label className="rw-field"><span>币种</span><select disabled={busy} value={draft.profile.currency} onChange={event => profile('currency', event.target.value as 'CNY' | 'USD')}><option value="CNY">CNY</option><option value="USD">USD</option></select></label></div>
        <div className="rw-row"><label className="rw-field"><span>持仓方向</span><select disabled={busy} value={String(draft.profile.long_only)} onChange={event => profile('long_only', event.target.value === 'true')}><option value="true">仅多头</option><option value="false">允许其他方向</option></select></label>
          <label className="rw-field"><span>杠杆倍数</span><input required type="number" min="0" step="any" disabled={busy} value={numericValue(draft.profile.leverage)} onChange={event => profile('leverage', numberOf(event.target.value))}/></label></div>
        <p className="rw-help">参数是用户草稿；是否符合市场配置由预检返回，不会自动启动实验。</p>
        <h3 className="rw-section-divider">研究预算与计划</h3>
        {([
          ['max_experiments', 'experiments', '实验次数', 1, 100000],
          ['max_compute_seconds', 'compute_seconds', '计算秒数', 0, 31536000],
          ['max_cost_units', 'cost_units', '成本单位', 0, undefined],
        ] as const).map(([limitKey, plannedKey, label, minimum, maximum]) => <div className="rw-row" key={limitKey}>
          <label className="rw-field"><span>{label}上限</span><input required type="number" min={limitKey === 'max_cost_units' ? 0 : 1} max={maximum} step={limitKey === 'max_cost_units' ? 'any' : 1} disabled={busy} value={numericValue(draft.profile.budget[limitKey])} onChange={event => profile('budget', {...draft.profile.budget, [limitKey]: numberOf(event.target.value)})}/></label>
          <label className="rw-field"><span>计划{label}</span><input required type="number" min={minimum} step={plannedKey === 'cost_units' ? 'any' : 1} disabled={busy} value={numericValue(draft.planned[plannedKey])} onChange={event => update({...draft, planned: {...draft.planned, [plannedKey]: numberOf(event.target.value)}})}/></label>
        </div>)}
        <p className="rw-help">预算只用于限额比较，成本单位不代表真实账单或授权消费。</p>
        <h3 className="rw-section-divider">单个研究候选</h3>
        <label className="rw-field"><span>候选 ID</span><input data-testid="research-candidate-id" required maxLength={80} disabled={busy} value={draft.candidate.id} onChange={event => update({...draft, candidate: {...draft.candidate, id: event.target.value}})} placeholder="输入候选标识"/></label>
        <label className="rw-field"><span>研究假设</span><textarea required maxLength={2000} rows={4} disabled={busy} value={draft.candidate.hypothesis} onChange={event => update({...draft, candidate: {...draft.candidate, hypothesis: event.target.value}})} placeholder="描述待检验的问题，不填写收益承诺。"/></label>
        <div className="rw-actions"><button className="primary" type="submit" disabled={busy || jsonDirty || !hasCandidate || !draft.candidate.hypothesis.trim()} data-testid="research-evaluate">{busy ? '正在检查合同' : '提交合成预检'}</button><button className="rw-button" type="button" disabled={busy} onClick={() => {update(initialDraft()); setNotice('候选已清空，未保留预检结果。');}}>清空候选</button></div>
        {jsonDirty && <p className="rw-help">JSON 编辑区有未应用的修改，请先应用到草稿再预检。</p>}
        <p className="rw-help">只发送当前合同给工作台规则服务；不会调用 Agent 或执行回测。</p>
      </form>
    </section><section className="panel" aria-labelledby="candidate-evidence-title"><div className="sectionhead"><h2 id="candidate-evidence-title">候选证据</h2><span className="tag">{hasCandidate ? '单个候选' : '尚未提供'}</span></div>
      <div className="rw-actions"><button className="rw-button" disabled={busy} onClick={() => {update(syntheticResearchExample()); setNotice('已载入明确标注的合成示例；所有断言未知，未执行预检。');}} data-testid="research-example">载入合成示例</button>
        <label className="rw-button">导入 JSON <input className="rw-file-input" data-testid="research-import" aria-label="导入合成研究合同 JSON" type="file" accept="application/json,.json" disabled={busy} onChange={event => void upload(event)}/></label></div>
      <p className="rw-help">只接收 v1 合成合同，最大 64 KiB。不能导入净收益、验证状态、路径或上游 URL。</p>
      {!hasCandidate ? <div className="rw-empty"><strong>尚无候选证据</strong>填写候选 ID 与研究假设，或手动载入合成示例。</div> : <article className="rw-candidate" data-testid="research-candidate">
        <div className="rw-candidate-head"><h3>{draft.candidate.id}</h3><span className={'rw-status ' + (evaluation && evaluation.status !== 'research_candidate' ? 'rw-status-blocked' : '')} data-testid="research-status">{evaluation ? researchStatusLabels[evaluation.status] : '待预检'}</span></div>
        <p style={{whiteSpace:'pre-wrap'}}>{draft.candidate.hypothesis}</p>
        <dl className="rw-metrics">{metricKeys.map(key => <div className="rw-metric" key={key}><dt>{metricLabels[key]}</dt><dd data-testid={'research-metric-' + key}>未知</dd></div>)}</dl>
        <p>本端点不计算研究绩效；缺失值为 <code>null</code>，不补零。</p>
        <p data-testid="research-admission">科学验证：未获得 · 部署许可：未获得</p>
        {evaluation && <><p data-testid="research-completeness">合成断言标记通过：{evaluation.evidence_completeness.passed} / {evaluation.evidence_completeness.total}（{(evaluation.evidence_completeness.ratio * 100).toFixed(1)}%）；这不是独立证据完整度。</p>
          <ul className="rw-evidence-list" data-testid="research-gates">{evaluation.gates.map(gate => <li key={gate.id}><strong>{gateLabels[gate.id] ?? gate.id}：{gate.status === 'pass' ? '通过' : gate.status === 'blocked' ? '阻断' : '失败'}</strong> · {gate.message}</li>)}</ul>
          <div className="rw-result-record"><strong>预检结果边界</strong><ul className="rw-evidence-list">{evaluation.limitations.map((item, index) => <li key={index}>{item}</li>)}</ul><dl><div><dt>请求摘要</dt><dd><code>{evaluation.request_sha256}</code></dd></div><div><dt>规则版本</dt><dd>{evaluation.policy_version}</dd></div><div><dt>范围</dt><dd>{evaluation.scope}</dd></div></dl></div></>}
      </article>}
      <details className="rw-details"><summary>合成断言（上传者填写，未经独立核验）</summary><p className="rw-help">默认均为未知。全部改成“通过”也不能获得 validated 或 deployment_permitted。</p>
        <div className="rw-row">{assertionKeys.map(key => <label className="rw-field" key={key}><span>{assertionLabels[key]}</span><select disabled={busy} value={draft.assertions[key]} onChange={event => update({...draft, assertions: {...draft.assertions, [key]: event.target.value as AssertionValue}})}><option value="unknown">未知</option><option value="pass">断言通过</option><option value="fail">断言失败</option></select></label>)}</div>
      </details>
      <details className="rw-details"><summary>代码、数据与协议绑定</summary><p className="rw-help">没有摘要时保留 null；填写摘要仅检查格式，不证明文件存在或内容已验证。</p>
        {(['code_sha256', 'data_sha256', 'protocol_sha256'] as const).map(key => <label className="rw-field" key={key}><span>{key}</span><input disabled={busy} value={draft.bindings[key] ?? ''} maxLength={64} placeholder="null（未知）" onChange={event => update({...draft, bindings: {...draft.bindings, [key]: event.target.value || null}})}/></label>)}
      </details>
      <details className="rw-details"><summary>F1：固定 60 个观测值</summary><p className="rw-help">通过完整 JSON 提供 amounts 与 proven_zero，各恰好 60 项。缺失值不能按零补齐；未证明的零值会阻断。固定分母为 60，全零仍阻断。</p>
        <p data-testid="research-f1">{evaluation ? 'F1：' + ({not_supplied:'未提供',pass:'通过',blocked:'阻断'}[evaluation.f1_adv60.status]) + '；均值：' + (evaluation.f1_adv60.mean === null ? '未知' : String(evaluation.f1_adv60.mean)) : draft.f1_adv60 === null ? 'F1 未提供，尚未预检。' : '已提供 60 个合成观测值，尚未预检。'}</p>
      </details>
      <details className="rw-details"><summary>完整合同 JSON</summary><label className="rw-field"><span>JSON 编辑区</span><textarea className="rw-json" rows={12} disabled={busy} value={jsonText} onChange={event => {setJsonText(event.target.value); setEvaluation(null); setError(''); setNotice('JSON 已修改，旧预检结果已清除；请先应用到草稿。');}} spellCheck={false}/></label><button className="rw-button" disabled={busy} onClick={() => applyJson(jsonText)}>应用 JSON 到草稿</button><p className="rw-help">编辑区需先应用；提交预检使用上方当前草稿。</p></details>
    </section></div>
    <section className="rw-state-guide" aria-labelledby="research-status-guide"><h2 id="research-status-guide">五种状态分别表示什么</h2><div className="rw-state-grid">{researchStatuses.map(status => <div key={status}><strong>{researchStatusLabels[status]}</strong><code>{status}</code>{researchStatusDescriptions[status]}</div>)}</div></section>
    <footer className="rw-footer"><span>AlphaLab · 研究配置与候选证据</span><SiteLink href="/workspace">返回 Agent 工作台</SiteLink></footer>
  </main></div>;
}
