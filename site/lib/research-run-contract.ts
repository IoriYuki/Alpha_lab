import {boundedText, isRecord, shaPattern, taskIdPattern} from './workspace-contract.ts';

export const researchFixtures = ['pit_ic_v1', 'portfolio_v1', 'pit_ic_late_v1'] as const;
export const researchRunLimits = {question: 500} as const;
export type ResearchFixture = typeof researchFixtures[number];
const statuses = ['awaiting_approval', 'queued', 'running', 'succeeded', 'blocked', 'failed', 'interrupted'] as const;
const failures = ['approval_expired', 'lease_expired', 'worker_failed', 'service_restarted'] as const;

function validQuestion(question: unknown): question is string {
  return boundedText(question, researchRunLimits.question, true) && !/\p{Cc}/u.test(question);
}
function validFixture(value: unknown): value is ResearchFixture {
  return researchFixtures.includes(value as ResearchFixture);
}
function validBudget(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 10;
}
function digest(value: unknown): value is string {
  return typeof value === 'string' && shaPattern.test(value);
}

export function parseRunSubmission(body: unknown) {
  if (!isRecord(body) || Object.keys(body).length !== 4 || !validQuestion(body.question) ||
      !validFixture(body.fixture) || !validBudget(body.budget_units) ||
      typeof body.idempotency_key !== 'string' || !/^[A-Za-z0-9._:-]{1,120}$/.test(body.idempotency_key)) {
    throw Error('Invalid research run submission');
  }
  return {question: body.question, fixture: body.fixture, budget_units: body.budget_units, idempotency_key: body.idempotency_key};
}

type AttemptState = 'succeeded' | 'blocked' | 'failed' | 'interrupted';
type Failure = typeof failures[number];
type AttemptSummary = {
  attempt: number; status: AttemptState; spent_units: number; manifest_sha256: string;
  manifest: {run_id: string; definition_sha256: string; error: Failure | null};
};

export type ResearchRun = {
  schema_version: 1;
  scope: 'synthetic_research_run';
  run_id: string;
  status: typeof statuses[number];
  definition_sha256: string;
  research_validated: false;
  deployment_permitted: false;
  definition: {
    question: string; fixture: ResearchFixture; budget_units: number;
    schema_version: 1; scope: 'synthetic_research_recipe'; synthetic_only: true;
    research_validated: false; deployment_permitted: false;
  };
  attempt_number: number;
  attempts: AttemptSummary[];
  budget: {limit_units: number; reserved_units: number; spent_units: number};
  manifest: Record<string, unknown> | null;
  manifest_sha256: string | null;
  error: typeof failures[number] | null;
  result: Record<string, unknown> | null;
};

function nonnegativeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

export function parseResearchRun(run: unknown): ResearchRun {
  if (!isRecord(run) || run.schema_version !== 1 || run.scope !== 'synthetic_research_run' ||
      run.research_validated !== false || run.deployment_permitted !== false ||
      typeof run.run_id !== 'string' || !taskIdPattern.test(run.run_id) ||
      !statuses.includes(run.status as ResearchRun['status']) || !digest(run.definition_sha256) ||
      !isRecord(run.definition) || !nonnegativeInteger(run.attempt_number) ||
      !isRecord(run.budget)) throw Error('研究服务返回了无效的运行信息。');
  const {question, fixture, budget_units, schema_version, scope, synthetic_only, research_validated, deployment_permitted} = run.definition;
  if (!validQuestion(question) || !validFixture(fixture) || !validBudget(budget_units) ||
      schema_version !== 1 || scope !== 'synthetic_research_recipe' ||
      synthetic_only !== true || research_validated !== false || deployment_permitted !== false) {
    throw Error('研究服务返回了无效的运行定义。');
  }
  const {limit_units, reserved_units, spent_units} = run.budget;
  if (limit_units !== budget_units || !nonnegativeInteger(reserved_units) || !nonnegativeInteger(spent_units) ||
      reserved_units + spent_units > budget_units) throw Error('研究服务返回了无效的预算回执。');
  const status = run.status as ResearchRun['status'];
  if (!Array.isArray(run.attempts) || run.attempts.length > 30 || run.attempts.length > run.attempt_number) {
    throw Error('研究服务返回了无效的尝试次数。');
  }
  const attempts: AttemptSummary[] = run.attempts.map((item, index) => {
    if (!isRecord(item) || item.attempt !== index + 1 || !['succeeded', 'blocked', 'failed', 'interrupted'].includes(String(item.status)) ||
        (item.spent_units !== 0 && item.spent_units !== 1) || !digest(item.manifest_sha256) ||
        !isRecord(item.manifest) || item.manifest.run_id !== run.run_id ||
        item.manifest.definition_sha256 !== run.definition_sha256 ||
        (item.manifest.error !== null && !failures.includes(item.manifest.error as Failure))) {
      throw Error('研究服务返回了不属于本次运行的尝试记录。');
    }
    return {attempt: index + 1, status: item.status as AttemptState, spent_units: item.spent_units,
      manifest_sha256: item.manifest_sha256, manifest: {run_id: item.manifest.run_id as string,
        definition_sha256: item.manifest.definition_sha256 as string, error: item.manifest.error as Failure | null}};
  });
  const {result, manifest, manifest_sha256} = run;
  if (!(manifest === null ? manifest_sha256 === null : isRecord(manifest) && digest(manifest_sha256) &&
      manifest.schema_version === 1 && manifest.scope === 'synthetic_research_attempt' &&
      manifest.run_id === run.run_id && manifest.definition_sha256 === run.definition_sha256 &&
      manifest.research_validated === false && manifest.deployment_permitted === false &&
      (result === null ? manifest.result_sha256 === null : digest(manifest.result_sha256)))) {
    throw Error('研究服务返回了无效的运行清单。');
  }
  if (status === 'succeeded' || status === 'blocked') {
    const scope = fixture === 'portfolio_v1' ? 'synthetic_portfolio_replay' : 'synthetic_pit_ic';
    if (!isRecord(result) || result.schema_version !== 1 || result.scope !== scope ||
        result.status !== (status === 'succeeded' ? 'computed' : 'blocked') ||
        result.synthetic_only !== true || result.research_validated !== false || result.deployment_permitted !== false ||
        manifest === null) {
      throw Error('研究服务返回了无效的计算回执。');
    }
  } else if (result !== null) throw Error('运行状态与回执不一致。');
  return {schema_version: 1, scope: 'synthetic_research_run', run_id: run.run_id, status,
    definition_sha256: run.definition_sha256, research_validated: false, deployment_permitted: false,
    definition: {question, fixture, budget_units, schema_version, scope, synthetic_only, research_validated, deployment_permitted},
    attempt_number: run.attempt_number, attempts, budget: {limit_units, reserved_units, spent_units},
    manifest: manifest as ResearchRun['manifest'], manifest_sha256: manifest_sha256 as ResearchRun['manifest_sha256'],
    error: failures.includes(run.error as typeof failures[number]) ? run.error as typeof failures[number] : null,
    result: result as ResearchRun['result']};
}
