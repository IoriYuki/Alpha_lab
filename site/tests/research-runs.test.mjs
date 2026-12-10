import {test} from 'node:test';
import assert from 'node:assert/strict';
import {parseResearchRun} from '../lib/research-run-contract.ts';
import {workspaceResponse} from '../lib/workspace-proxy.ts';

const origin = 'https://alphalab.example';
const path = '/api/research-runs';
const id = 'a'.repeat(32);
const definition_sha256 = 'b'.repeat(64);
const token = 'test-research-workspace-capability'.repeat(2);
const settings = {ALPHA_WORKSPACE_URL: 'https://workspace.example/protected', ALPHA_WORKSPACE_TOKEN: token};
const user = {userId: 'fixture:user', displayName: '测试用户'};
const input = {question: ' 查看合成因子回执 ', fixture: 'pit_ic_v1', budget_units: 3, idempotency_key: 'draft-1'};
const definition = {schema_version: 1, scope: 'synthetic_research_recipe', question: input.question,
  fixture: input.fixture, budget_units: input.budget_units, synthetic_only: true, research_validated: false, deployment_permitted: false};
const run = (updates = {}) => ({schema_version: 1, scope: 'synthetic_research_run', run_id: id,
  definition_sha256, definition, status: 'awaiting_approval', result: null,
  research_validated: false, deployment_permitted: false,
  budget: {limit_units: 3, reserved_units: 0, spent_units: 0}, attempt_number: 0, attempts: [],
  manifest: null, manifest_sha256: null, error: null, ...updates});
const manifest = {manifest: {schema_version: 1, scope: 'synthetic_research_attempt', run_id: id,
  definition_sha256, research_validated: false, deployment_permitted: false, result_sha256: 'f'.repeat(64)},
  manifest_sha256: 'e'.repeat(64)};
const receipt = (status, updates = {}) => ({schema_version: 1, scope: 'synthetic_pit_ic', status,
  synthetic_only: true, research_validated: false, deployment_permitted: false, ...updates});
const post = (route = path, body = input, headers = {}) => new Request(origin + route, {
  method: 'POST', body: JSON.stringify(body), headers: {Origin: origin, 'Content-Type': 'application/json', ...headers},
});
const get = (route = path + '/' + id, headers = {}) => new Request(origin + route, {headers});
const noFetch = () => assert.fail('Unexpected upstream request');

test('research runs require identity, trusted origin, expected methods and exact payloads', async () => {
  for (const [request, identity, expected] of [
    [post(), null, 401], [get(), null, 401], [post(undefined, input, {Origin: 'https://elsewhere.example'}), user, 403],
    [post(undefined, input, {'Content-Type': 'text/plain'}), user, 415],
    [get(path), user, 405], [post(path + '/' + id), user, 405], [get(path + '/untrusted'), user, 404],
    [get(path + '/' + id + '?before=' + id), user, 400], [post(path, {...input, fixture: 'arbitrary'}), user, 400],
    [post(path, {...input, question: '长'.repeat(501)}), user, 400], [post(path, {...input, question: 'a\nb'}), user, 400],
    [post(path, {...input, budget_units: 11}), user, 400], [post(path, {...input, extra: 1}), user, 400],
    [post(path + '/' + id + '/approve', {definition_sha256, expected_attempt: 0}), user, 400],
    [post(path + '/' + id + '/approve', {definition_sha256, expected_attempt: '1'}), user, 400],
    [post('/api/agent-workspace/tasks/' + id + '/approve', {definition_sha256, expected_attempt: 1}), user, 400],
  ]) {
    assert.equal((await workspaceResponse(request, identity, settings, noFetch)).status, expected);
  }
});

test('submit, retrieve, and approve use fixed routes and server-owned credentials', async () => {
  const expected = [
    [post(), '/v1/workspace/research/runs', input, run()],
    [get(undefined, {'X-Alpha-User-Id': 'other', Authorization: 'Bearer browser'}), '/v1/workspace/research/runs/' + id, null, run()],
    [post(path + '/' + id + '/approve', {definition_sha256}), '/v1/workspace/research/runs/' + id + '/approve',
      {definition_sha256}, run({status: 'queued'})],
    [post(path + '/' + id + '/approve', {definition_sha256, expected_attempt: 1}), '/v1/workspace/research/runs/' + id + '/approve',
      {definition_sha256, expected_attempt: 1}, run({status: 'queued', attempt_number: 2})],
  ];
  for (const [request, upstream, body, result] of expected) {
    let calls = 0;
    const response = await workspaceResponse(request, user, settings, async (url, options) => {
      calls++;
      assert.equal(url, settings.ALPHA_WORKSPACE_URL + upstream);
      assert.equal(options.headers.Authorization, 'Bearer ' + token);
      assert.equal(options.headers['X-Alpha-User-Id'], user.userId);
      assert.equal(options.redirect, 'manual');
      assert.deepEqual(options.body ? JSON.parse(options.body) : null, body);
      return Response.json({...result, internal_only: 'private'}, {status: upstream.endsWith('/runs') ? 201 : 200});
    });
    assert.equal(calls, 1);
    assert.equal(response.status, upstream.endsWith('/runs') ? 201 : 200);
    assert.equal(response.headers.get('Cache-Control'), 'private, no-store');
    const data = await response.json();
    assert.equal(data.run.internal_only, undefined);
    assert.equal(data.run.definition.question, input.question);
    assert.equal(parseResearchRun(data.run).status, result.status);
  }
});

test('research run response rejects mismatched IDs, approvals, credentials and receipt scopes', async () => {
  const incorrect = [
    run({run_id: 'd'.repeat(32)}),
    run({...manifest, status: 'succeeded', result: receipt('blocked')}),
    run({...manifest, status: 'blocked', result: receipt('blocked', {scope: 'synthetic_portfolio_replay'})}),
    run({...manifest, status: 'succeeded', result: receipt('computed', {research_validated: true})}),
    run({...manifest, status: 'succeeded', result: receipt('computed'), manifest_sha256: null}),
    run({...manifest, status: 'succeeded', result: receipt('computed'),
      manifest: {...manifest.manifest, definition_sha256: 'd'.repeat(64)}}),
    run({budget: {limit_units: 3, reserved_units: 0, spent_units: 4}}),
    run({private: token}),
  ];
  for (const response of incorrect) {
    const result = await workspaceResponse(get(), user, settings, async () => Response.json(response));
    assert.equal(result.status, 502);
    assert.ok(!(await result.text()).includes(token));
  }
  const approve = post(path + '/' + id + '/approve', {definition_sha256});
  const response = await workspaceResponse(approve, user, settings, async () => Response.json(run({definition_sha256: 'c'.repeat(64)})));
  assert.equal(response.status, 502);
  for (const [runStatus, receiptStatus] of [['succeeded','computed'], ['blocked','blocked']]) {
    const result = await workspaceResponse(get(), user, settings,
      async () => Response.json(run({...manifest, status: runStatus, result: receipt(receiptStatus)})));
    assert.equal(result.status, 200);
    assert.equal((await result.json()).run.result.status, receiptStatus);
  }
  const failed = parseResearchRun(run({...manifest, status: 'failed', attempt_number: 1, error: 'worker_failed',
    manifest: {...manifest.manifest, result_sha256: null}}));
  assert.equal(failed.error, 'worker_failed');
});

test('completed attempts retain their scoped failure and manifest after a retry', () => {
  const previous = {attempt: 1, status: 'interrupted', spent_units: 1, manifest_sha256: 'a'.repeat(64),
    manifest: {run_id: id, definition_sha256, error: 'service_restarted'}, result: null};
  const stored = run({status: 'queued', attempt_number: 2, attempts: [previous]});
  const projected = parseResearchRun(stored);
  assert.equal(projected.attempts[0].manifest.error, 'service_restarted');
  assert.deepEqual(parseResearchRun(projected).attempts, projected.attempts);
  previous.manifest.run_id = 'c'.repeat(32);
  assert.throws(() => parseResearchRun(stored));
});
