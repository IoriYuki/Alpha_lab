import {isRecord, shaPattern, type WorkspaceTask} from './workspace-contract.ts';
import type {ResearchFixture, ResearchRun} from './research-run-contract.ts';

export type Topic = {
  id: string; kind: '标的' | '策略'; title: string; subtitle: string; description: string;
  question: string; evidence: string; fixture: ResearchFixture; symbol?: string;
};

export const topics: readonly Topic[] = [
  {id: 'instrument-a', kind: '标的', title: '合成标的 A', subtitle: '跟踪一只成分从建仓到换出',
    symbol: 'SYNTHETIC_A', fixture: 'portfolio_v1',
    description: 'A 是固定组合样本中的一只虚构证券。它随评分和成分变化参与调仓，可用来追踪一只证券的买卖时点与费用。',
    question: '在固定组合回放中，SYNTHETIC_A 何时成交，每笔数量、价格和费用是多少？',
    evidence: '使用三期名册、历史评分与买卖报价。运行完整组合后，只列 A 的成交。'},
  {id: 'instrument-c', kind: '标的', title: '合成标的 C', subtitle: '观察中途进入组合后的交易',
    symbol: 'SYNTHETIC_C', fixture: 'portfolio_v1',
    description: 'C 是固定组合样本中的虚构证券。它在后段进入组合，适合查看调仓买入和期末清仓的先后关系。',
    question: '在固定组合回放中，SYNTHETIC_C 的买入和清仓怎样影响其成交记录？',
    evidence: '使用同一合成组合的名册与报价。展示 C 的实际成交，组合收益不能归为 C 的收益。'},
  {id: 'rank-signal', kind: '策略', title: '截面因子排序', subtitle: '比较评分排序与下一期收益排序',
    fixture: 'pit_ic_v1', description: '在同一决策时点对合成证券按评分排序，再与随后收益排序对照。信息系数衡量两者的相关程度。',
    question: '固定 PIT 样本的评分与随后收益的 Pearson IC 和秩 IC 分别是多少？',
    evidence: '使用决策时已可见的评分、当期成分与同区间收益。一个合成截面的相关性不能推断未来表现。'},
  {id: 'fixed-lot', kind: '策略', title: '固定手数组合', subtitle: '观察调仓与费用如何改变组合净值',
    fixture: 'portfolio_v1', description: '每期按合成评分选择两只证券，按固定手数持有和调仓，最后清仓。账户逐笔记录现金、持仓和费用。',
    question: '固定手数合成组合在三次决策和期末清仓后，费用、净收益和观测时点最大回撤是多少？',
    evidence: '使用固定的资金、成交手数和费率，由 Qlib 核对账本。回撤只涵盖样例的估值时点。'},
];

export const recommendationTitle = '研究发现 · 推荐标的与策略';
export const recommendationInstructions = '你是 AlphaLab 研究员。根据用户关注点，从提供的固定合成目录中选择 1 至 4 个值得研究的不同项目，按相关性排序。每项给出中文理由，说明值得查证的具体问题。仅使用目录和用户提供的文字。不得编造行情、回测值或真实投资建议。最终结果的 output 字段须是纯 JSON 数组，每项恰有 id 和 reason 两个字段，reason 不超过 180 字。';
export function makeRecommendationTask(focus: string) {
  const clean = focus.trim();
  if (!clean || [...clean].length > 240 || /[\u0000-\u001f]/u.test(clean)) throw Error('请填写 1–240 字的单行研究关注点。');
  const catalog = topics.map(({id, kind, title, question, evidence}) => ({id, kind, title, question, evidence}));
  return {role: 'researcher', title: recommendationTitle, instructions: recommendationInstructions,
    context: JSON.stringify({version: 1, focus: clean, catalog})};
}

type Pick = {id: string; reason: string};
export type Recommendation = {taskId: string; definition: string; artifact: string; picks: Pick[]};
export function isDiscoveryTask(task: WorkspaceTask) {
  if (task.role !== 'researcher' || task.title !== recommendationTitle || task.instructions !== recommendationInstructions) return false;
  try {return makeRecommendationTask(JSON.parse(task.context).focus).context === task.context;} catch {return false;}
}
export function readRecommendation(task: WorkspaceTask): Recommendation {
  if (!isDiscoveryTask(task) || task.status !== 'succeeded' || task.result?.role !== 'researcher' ||
      !task.artifact_sha256 || !shaPattern.test(task.artifact_sha256)) throw Error('尚无该研究员任务的已完成推荐。');
  let value: unknown;
  try {value = JSON.parse(task.result.output);} catch {throw Error('研究员输出格式不符，无法作为推荐载入。');}
  if (!Array.isArray(value) || value.length < 1 || value.length > topics.length) throw Error('推荐数量无效。');
  const seen = new Set<string>();
  const picks = value.map(row => {
    if (!isRecord(row) || Object.keys(row).length !== 2 || typeof row.id !== 'string' ||
        !topics.some(t => t.id === row.id) || seen.has(row.id) || typeof row.reason !== 'string' ||
        !row.reason.trim() || [...row.reason].length > 180 || /[\u0000-\u001f]/u.test(row.reason)) throw Error('推荐项目或理由不符合目录约定。');
    seen.add(row.id);
    return {id: row.id, reason: row.reason.trim()};
  });
  return {taskId: task.id, definition: task.definition_sha256, artifact: task.artifact_sha256, picks};
}

// The backend reuses the same owner/key on a retry, including after a lost response.
export function makeSubmission(topic: Topic, recommendation: Recommendation | null) {
  const reason = recommendation?.picks.find(p => p.id === topic.id)?.reason;
  if (recommendation && !reason) throw Error('该项目不在此份推荐中。');
  const source = recommendation ? '研究员任务 ' + recommendation.taskId + '；产物 ' + recommendation.artifact + '；理由 ' + reason : '内置合成目录';
  return {fixture: topic.fixture, budget_units: 1,
    question: topic.question + '（研究发现 v1，项目 ' + topic.id + '，来源 ' + source + '）',
    idempotency_key: ['discovery-v1', recommendation?.taskId ?? 'catalog', topic.id].join('.')};
}

export function resultLines(topic: Topic, run: ResearchRun): string[] {
  if (run.status === 'blocked') {
    const block = run.result?.block;
    return [isRecord(block) && typeof block.reason === 'string' ? '数据阻断 · ' + block.reason : '计算已阻断，详见回执。'];
  }
  if (run.status !== 'succeeded' || !run.result) return [];
  const result = run.result.result;
  if (topic.symbol) {
    const missing = ['回执缺少可核对的逐笔成交记录。'];
    if (!isRecord(result) || result.ledger_verified !== true || !Array.isArray(result.executions) ||
        !result.executions.every(row => isRecord(row) && typeof row.instrument === 'string')) return missing;
    const fills = result.executions.filter(row => row.instrument === topic.symbol);
    if (!fills.every(row => (row.side === 'buy' || row.side === 'sell') &&
        Number.isSafeInteger(row.execution_utc_s) && Number.isSafeInteger(row.quantity) && row.quantity > 0 &&
        Number.isSafeInteger(row.price_minor) && row.price_minor > 0 && Number.isSafeInteger(row.fee_minor) && row.fee_minor >= 0)) return missing;
    return fills.length ? fills.map(row => '时点 ' + row.execution_utc_s + ' · ' + (row.side === 'buy' ? '买入' : '卖出') +
      ' ' + row.quantity + ' 股 · 价格 ' + row.price_minor + ' · 费用 ' + row.fee_minor + '（最小货币单位）') : ['此样本内未记录该标的成交。'];
  }
  if (topic.id === 'rank-signal') {
    const calc = run.result.calculation;
    const period = isRecord(calc) && Array.isArray(calc.periods) ? calc.periods[0] : null;
    if (isRecord(period)) return ['Pearson IC ' + printable(period.pearson_ic) + ' · 秩 IC ' + printable(period.rank_ic) + ' · 样本数 ' + printable(period.sample_size)];
  } else if (isRecord(result)) {
    const pct = (v: unknown) => typeof v === 'number' && Number.isFinite(v) ? (v * 100).toFixed(2) + '%' : '未提供';
    return ['净收益 ' + pct(result.net_return) + ' · 观测时点最大回撤 ' + pct(result.max_drawdown),
      '合计费用 ' + printable(result.total_fees_minor) + '（最小货币单位）'];
  }
  return ['回执中缺少本项所需的指标。'];
}
function printable(v: unknown) {
  return typeof v === 'number' && Number.isFinite(v) ? String(Number(v.toFixed(4))) : '未提供';
}
