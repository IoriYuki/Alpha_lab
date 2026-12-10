'use client';

import Link from 'next/link';
import {useRef, useState, type FormEvent} from 'react';
import {
  parseResearchRun, parseRunSubmission, researchFixtures, researchRunLimits, type ResearchFixture, type ResearchRun,
} from '../../lib/research-run-contract';
import {isRecord, taskIdPattern} from '../../lib/workspace-contract';
import './research-runs.css';

const endpoint = '/api/research-runs';
const fixtureLabels: Record<ResearchFixture, string> = {
  pit_ic_v1: '时间点截面与因子 IC',
  portfolio_v1: '受约束的合成组合',
  pit_ic_late_v1: '时间点截面与迟到观测',
};
const statusLabels: Record<ResearchRun['status'], string> = {
  awaiting_approval: '待审批', queued: '已排队', running: '运行中', succeeded: '已计算',
  blocked: '已阻断', failed: '失败', interrupted: '已中断',
};
const failureLabels: Record<NonNullable<ResearchRun['error']>, string> = {
  approval_expired: '审批已过期', lease_expired: '运行时限已到',
  worker_failed: '合成计算失败', service_restarted: '计算服务已重启',
};

export default function ResearchRunsPage() {
  const [question, setQuestion] = useState('');
  const [fixture, setFixture] = useState<ResearchFixture>('pit_ic_v1');
  const [budget, setBudget] = useState('3');
  const [runId, setRunId] = useState('');
  const [run, setRun] = useState<ResearchRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [issue, setIssue] = useState('');
  const [signIn, setSignIn] = useState(false);
  const pending = useRef(false);
  const submissionKeys = useRef(new Map<string, string>());

  async function request(path: string, body?: Record<string, unknown>, switching = false) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setIssue('');
    setSignIn(false);
    setConfirmed(false);
    if (switching) setRun(null);
    try {
      const response = await fetch(endpoint + path, body ? {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
      } : {cache: 'no-store'});
      const data = await response.json();
      if (!isRecord(data)) throw Error('研究服务返回了无效的运行信息。');
      if (!response.ok) {
        if (response.status === 401) {
          setRun(null);
          setSignIn(true);
        }
        throw Error(typeof data.error === 'string' ? data.error : '操作未完成。');
      }
      const result = parseResearchRun(data.run);
      setRun(result);
      setRunId(result.run_id);
    } catch (error) {
      setIssue(error instanceof Error && error.message !== 'Failed to fetch' ? error.message : '工作台暂时无法连接，请重试。');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (pending.current) return;
    const definition = {question, fixture, budget_units: Number(budget)};
    try {
      const draft = JSON.stringify(definition);
      const key = submissionKeys.current.get(draft) ??
        Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
      const payload = parseRunSubmission({...definition, idempotency_key: key});
      submissionKeys.current.set(draft, key);
      void request('', payload, true);
    } catch {
      setIssue('请填写有效的研究问题和 1–10 之间的整数预算。');
    }
  }

  function openRun(event: FormEvent) {
    event.preventDefault();
    const id = runId.trim();
    if (!taskIdPattern.test(id)) {
      setIssue('运行 ID 需要 32 位小写十六进制字符。');
      return;
    }
    void request('/' + id, undefined, run?.run_id !== id);
  }

  const remaining = run ? run.budget.limit_units - run.budget.spent_units - run.budget.reserved_units : 0;
  const retry = run !== null && (run.status === 'failed' || run.status === 'interrupted') && run.attempt_number > 0;

  function approve(event: FormEvent) {
    event.preventDefault();
    if (!confirmed || !run || remaining < 1 || (!retry && run.status !== 'awaiting_approval')) return;
    void request('/' + run.run_id + '/approve', {
      definition_sha256: run.definition_sha256, ...(retry ? {expected_attempt: run.attempt_number} : {}),
    });
  }

  return <div className="rw-page rw-runs">
    <header><div className="bar">
      <Link href="/" prefetch={false} className="word rw-brand"><span className="mark" aria-hidden="true">α</span>AlphaLab</Link>
      <Link href="/research-workspace" prefetch={false} className="rw-nav">返回研究工作台</Link>
    </div></header>
    <main>
      <section className="hero rw-hero"><div>
        <h1>合成研究运行</h1>
        <p className="intro">提交问题和限定样例，核对预算后单独审批。回执仅用于合成验收。</p>
      </div></section>
      {issue && <p className="rw-alert" role="alert">{issue}</p>}
      {signIn && <p><a href="/signin-with-chatgpt?return_to=%2Fresearch-runs" target="_top">使用 ChatGPT 登录</a></p>}
      <div className="rw-columns">
        <section className="panel" aria-labelledby="submit-title">
          <h2 id="submit-title">提交待审运行</h2>
          <form onSubmit={submit}>
            <label className="rw-field"><span>研究问题</span><textarea required disabled={busy} rows={4}
              maxLength={researchRunLimits.question * 2} value={question} onChange={event => setQuestion(event.target.value)} /></label>
            <label className="rw-field"><span>合成样例</span><select disabled={busy} value={fixture}
              onChange={event => setFixture(event.target.value as ResearchFixture)}>
              {researchFixtures.map(item => <option key={item} value={item}>{fixtureLabels[item]}</option>)}
            </select></label>
            <label className="rw-field"><span>该运行的预算上限（1–10 单位）</span><input type="number" required min={1} max={10}
              step={1} disabled={busy} value={budget} onChange={event => setBudget(event.target.value)} /></label>
            <button type="submit" className="primary" disabled={busy}>提交待审</button>
          </form>
        </section>
        <section className="panel" aria-labelledby="run-title">
          <h2 id="run-title">查看已有运行</h2>
          <form onSubmit={openRun}>
            <label className="rw-field"><span>运行 ID</span><input required maxLength={32} pattern="[0-9a-f]{32}"
              autoComplete="off" disabled={busy} value={runId} onChange={event => setRunId(event.target.value)} /></label>
            <button className="rw-button" disabled={busy}>查看或刷新</button>
          </form>
          <p className="rw-notice" role="status">{busy ? '正在联系研究服务…' : run ? statusLabels[run.status] : ''}</p>
          {run && <div className="rw-section-divider">
            <h3>运行定义</h3>
            <dl className="rw-result-record rw-run-record">
              <div><dt>运行 ID</dt><dd><code>{run.run_id}</code></dd></div>
              <div><dt>研究问题</dt><dd style={{whiteSpace: 'pre-wrap'}}>{run.definition.question}</dd></div>
              <div><dt>合成样例</dt><dd>{fixtureLabels[run.definition.fixture]} <code>{run.definition.fixture}</code></dd></div>
              <div><dt>预算上限</dt><dd>{run.definition.budget_units} 单位</dd></div>
              <div><dt>定义摘要</dt><dd><code>{run.definition_sha256}</code></dd></div>
            </dl>
            {run.status === 'awaiting_approval' && <form onSubmit={approve}>
              <label className="rw-help"><input type="checkbox" disabled={busy}
                checked={confirmed} onChange={event => setConfirmed(event.target.checked)} /> 我已核对上述问题、样例、预算与摘要，同意运行。</label>
              <div className="rw-actions"><button className="primary" disabled={busy || !confirmed}>批准此运行</button></div>
            </form>}
            {retry && <form onSubmit={approve}>
              <p className="rw-help">第 {run.attempt_number} 次尝试{run.status === 'failed' ? '失败' : '中断'}
                {run.error ? '（' + failureLabels[run.error] + '）' : ''}，该运行还可用 {remaining} 单位。</p>
              {remaining > 0 && <>
                <label className="rw-help"><input type="checkbox" disabled={busy} checked={confirmed}
                  onChange={event => setConfirmed(event.target.checked)} /> 我同意按上述定义和剩余预算重新尝试。</label>
                <div className="rw-actions"><button className="primary" disabled={busy || !confirmed}>再试一次</button></div>
              </>}
            </form>}
            <h3>运行回执</h3>
            <p className="rw-help">尝试次数 {run.attempt_number} · 已用 {run.budget.spent_units} 单位 · 已预留 {run.budget.reserved_units} 单位</p>
            {run.result === null ? <p className="rw-help">当前没有计算回执。可按运行 ID 刷新。</p> :
              <pre className="rw-json">{JSON.stringify(run.result, null, 2)}</pre>}
            {run.attempts.length > 1 && <details className="rw-details">
              <summary>历次尝试（{run.attempts.length}）</summary>
              <ol>{run.attempts.map(attempt => <li key={attempt.attempt}>
                {statusLabels[attempt.status]} · 已用 {attempt.spent_units} 单位
                {attempt.manifest.error && <> · {failureLabels[attempt.manifest.error]}</>}
                <br /><code>{attempt.manifest_sha256}</code>
              </li>)}</ol>
            </details>}
            {run.manifest !== null && <details className="rw-details">
              <summary>查看运行清单与摘要</summary>
              <p className="rw-help"><code>{run.manifest_sha256}</code></p>
              <pre className="rw-json">{JSON.stringify(run.manifest, null, 2)}</pre>
            </details>}
          </div>}
        </section>
      </div>
    </main>
  </div>;
}
