import {
  boundedText, isRecord, MAX_WORKSPACE_BYTES, MAX_WORKSPACE_REQUEST_BYTES, parseWorkspace,
  parseWorkspaceTask, shaPattern, taskIdPattern, userIdPattern, workspaceRoles,
} from './workspace-contract.ts';
import {parseResearchEvaluation, parseResearchRequest} from './research-contract.ts';
import {parseResearchRun, parseRunSubmission} from './research-run-contract.ts';

type WorkspaceSettings = {ALPHA_WORKSPACE_URL?: string; ALPHA_WORKSPACE_TOKEN?: string};
type AuthenticatedUser = {userId: string; displayName: string};
type Endpoint = {kind: 'list' | 'create' | 'approve' | 'cancel' | 'research-evaluate' |
  'run-create' | 'run-read' | 'run-approve'; path: string; runId?: string};
const reads = (route: Endpoint) => route.kind === 'list' || route.kind === 'run-read';
const identity = (user: AuthenticatedUser | null) => user ? {user_id: user.userId, display_name: user.displayName} : null;
const reply = (data: Record<string, unknown>, status: number, user: AuthenticatedUser | null) => Response.json({...data, identity: identity(user)}, {
  status, headers: {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'},
});
class RequestFault extends Error {
  status: number; code: string;
  constructor(status: number, code: string, message: string) {super(message); this.status = status; this.code = code;}
}
function endpoint(request: Request): Endpoint {
  const url = new URL(request.url);
  let route: Endpoint;
  if (url.pathname === '/api/agent-workspace') route = {kind: 'list', path: '/v1/workspace'};
  else if (url.pathname === '/api/research-admission') route = {kind: 'research-evaluate', path: '/v1/workspace/research/evaluate'};
  else if (url.pathname === '/api/research-runs') route = {kind: 'run-create', path: '/v1/workspace/research/runs'};
  else if (url.pathname.startsWith('/api/research-runs/')) {
    const match = /^\/api\/research-runs\/([0-9a-f]{32})(\/approve)?$/.exec(url.pathname);
    if (!match) throw new RequestFault(404, 'NOT_FOUND', '研究请求不存在。');
    route = {kind: match[2] ? 'run-approve' : 'run-read', runId: match[1], path: '/v1/workspace/research/runs/' + match[1] + (match[2] ?? '')};
  }
  else if (url.pathname === '/api/agent-workspace/tasks') route = {kind: 'create', path: '/v1/workspace/tasks'};
  else {
    const match = /^\/api\/agent-workspace\/tasks\/([^/]+)\/(approve|cancel)$/.exec(url.pathname);
    if (!match || !taskIdPattern.test(match[1])) throw new RequestFault(404, 'NOT_FOUND', '工作台请求不存在。');
    route = {kind: match[2] as 'approve' | 'cancel', path: '/v1/workspace/tasks/' + match[1] + '/' + match[2]};
  }
  if (url.search) {
    const entries = [...url.searchParams.entries()];
    if (route.kind !== 'list' || entries.length !== 1 || entries[0][0] !== 'before' || !taskIdPattern.test(entries[0][1])) {
      throw new RequestFault(400, 'INVALID_REQUEST', '请求中包含不支持的分页参数。');
    }
    route.path += '?before=' + entries[0][1];
  }
  if (request.method !== (reads(route) ? 'GET' : 'POST')) throw new RequestFault(405, 'METHOD_NOT_ALLOWED', '此操作不支持该请求方式。');
  return route;
}
async function boundedBody(body: ReadableStream<Uint8Array> | null, limit: number, declared: string | null): Promise<string> {
  if (declared !== null && (!/^\d+$/.test(declared) || Number(declared) > limit)) throw new RequestFault(413, 'CONTENT_TOO_LARGE', '内容过长，请缩短任务或背景资料。');
  if (!body) throw new RequestFault(400, 'INVALID_REQUEST', '请求内容为空。');
  const reader = body.getReader(); const chunks: Uint8Array[] = []; let size = 0;
  try {
    while (true) {
      const part = await reader.read(); if (part.done) break;
      size += part.value.byteLength;
      if (size > limit) throw new RequestFault(413, 'CONTENT_TOO_LARGE', '内容过长，请缩短任务或背景资料。');
      chunks.push(part.value);
    }
  } finally {await reader.cancel(); reader.releaseLock();}
  const bytes = new Uint8Array(size); let offset = 0;
  for (const chunk of chunks) {bytes.set(chunk, offset); offset += chunk.byteLength;}
  return new TextDecoder('utf-8', {fatal: true}).decode(bytes);
}
function exactKeys(value: Record<string, unknown>, names: string[]) {
  return Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name));
}
async function payload(request: Request, route: Endpoint): Promise<Record<string, unknown>> {
  if (request.headers.get('Origin') !== new URL(request.url).origin) throw new RequestFault(403, 'ORIGIN_REJECTED', '请从当前工作台页面提交操作。');
  if (request.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase() !== 'application/json') throw new RequestFault(415, 'JSON_REQUIRED', '请使用工作台表单提交任务。');
  let body: unknown;
  try {body = JSON.parse(await boundedBody(request.body, MAX_WORKSPACE_REQUEST_BYTES, request.headers.get('Content-Length')));}
  catch (error) {if (error instanceof RequestFault) throw error; throw new RequestFault(400, 'INVALID_REQUEST', '任务内容无法读取。');}
  if (!isRecord(body)) throw new RequestFault(400, 'INVALID_REQUEST', '任务内容格式无效。');
  if (route.kind === 'research-evaluate') {
    try {return {...parseResearchRequest(body)};}
    catch {throw new RequestFault(400, 'INVALID_RESEARCH_CONTRACT', '仅接受字段完整、大小受限的 v1 合成研究合同；不接受绩效、验证状态或额外字段。');}
  }
  if (route.kind === 'run-create') {
    try {return {...parseRunSubmission(body)};}
    catch {throw new RequestFault(400, 'INVALID_RESEARCH_RUN', '请检查研究问题、合成样例和单次预算。');}
  }
  if (route.kind === 'create') {
    if (!exactKeys(body, ['role', 'title', 'instructions', 'context', 'idempotency_key']) ||
        !workspaceRoles.includes(body.role as typeof workspaceRoles[number]) || !boundedText(body.title, 120, true) ||
        !boundedText(body.instructions, 4000, true) || !boundedText(body.context, 40000) ||
        typeof body.idempotency_key !== 'string' || !/^[A-Za-z0-9._:-]{1,120}$/.test(body.idempotency_key)) {
      throw new RequestFault(400, 'INVALID_TASK', '请检查职责、标题、任务说明和背景资料的长度。');
    }
    return {role: body.role, title: body.title, instructions: body.instructions, context: body.context, idempotency_key: body.idempotency_key};
  }
  if (route.kind === 'approve' || route.kind === 'run-approve') {
    const retry = route.kind === 'run-approve' && Object.hasOwn(body, 'expected_attempt');
    if (!exactKeys(body, retry ? ['definition_sha256', 'expected_attempt'] : ['definition_sha256']) ||
        typeof body.definition_sha256 !== 'string' || !shaPattern.test(body.definition_sha256) ||
        (retry && (typeof body.expected_attempt !== 'number' || !Number.isSafeInteger(body.expected_attempt) || body.expected_attempt < 1))) {
      throw new RequestFault(400, 'INVALID_APPROVAL', route.kind === 'approve' ?
        '任务审阅信息无效，请刷新后重新审阅。' : '审阅信息无效，请刷新后重新审阅。');
    }
    return {definition_sha256: body.definition_sha256, ...(retry ? {expected_attempt: body.expected_attempt} : {})};
  }
  if (!exactKeys(body, [])) throw new RequestFault(400, 'INVALID_REQUEST', '取消操作不接受额外内容。');
  return {};
}
export async function workspaceResponse(request: Request, user: AuthenticatedUser | null, settings: WorkspaceSettings, fetcher: typeof fetch = fetch, localDevelopment = false): Promise<Response> {
  if (!user) return reply({error: '请先登录 AlphaLab 工作台。', code: 'SIGN_IN_REQUIRED'}, 401, null);
  if (!userIdPattern.test(user.userId)) return reply({error: '登录身份无法验证，请重新登录。', code: 'SIGN_IN_REQUIRED'}, 401, null);
  let route: Endpoint, body: Record<string, unknown> | undefined;
  try {route = endpoint(request); if (!reads(route)) body = await payload(request, route);}
  catch (error) {
    if (error instanceof RequestFault) return reply({error: error.message, code: error.code}, error.status, user);
    return reply({error: '工作台请求无效。', code: 'INVALID_REQUEST'}, 400, user);
  }
  if (!settings.ALPHA_WORKSPACE_URL || !settings.ALPHA_WORKSPACE_TOKEN) return reply({error: '工作台服务尚未配置，当前无法创建或执行任务。', code: 'NOT_CONFIGURED'}, 503, user);
  try {
    const base = new URL(settings.ALPHA_WORKSPACE_URL), token = settings.ALPHA_WORKSPACE_TOKEN;
    // Only route code passes Vite's compile-time DEV constant. This cannot be enabled by a request or environment secret.
    const localHttp = localDevelopment && ['terminal.local', 'localhost', '127.0.0.1'].includes(new URL(request.url).hostname) &&
      /^http:\/\/127\.0\.0\.1:[0-9]+(?:\/|$)/.test(settings.ALPHA_WORKSPACE_URL) &&
      base.protocol === 'http:' && base.hostname === '127.0.0.1' && base.port !== '';
    if ((base.protocol !== 'https:' && !localHttp) || base.username || base.password || base.search || base.hash || token.length < 32 || /[\r\n]/.test(token)) throw Error('Invalid configuration');
    const headers: Record<string, string> = {Authorization: 'Bearer ' + token, 'X-Alpha-User-Id': user.userId};
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const upstream = await fetcher(base.href.replace(/\/$/, '') + route.path, {
      method: request.method, headers, ...(body === undefined ? {} : {body: JSON.stringify(body)}),
      // Workerd rejects redirect: 'error'. Manual keeps credentials and request
      // bodies at the fixed upstream; every 3xx is rejected by !upstream.ok below.
      redirect: 'manual', cache: 'no-store', signal: AbortSignal.timeout(8000),
    });
    if (!upstream.ok) {
      await upstream.body?.cancel();
      const errors: Record<number, [string, string]> = {
        400: ['INVALID_TASK', '任务内容未被接受，请检查后重试。'],
        404: ['NOT_FOUND', '该任务不存在，或不属于当前用户。'],
        409: ['STATE_CONFLICT', '任务状态已变化，或提交内容与此前请求冲突。请刷新后重试。'],
        413: ['CONTENT_TOO_LARGE', '内容过长，请缩短任务或背景资料。'],
        429: ['BUSY', '工作台暂时繁忙，请稍后重试。'],
        503: ['EXECUTION_UNAVAILABLE', '任务执行尚未启用或暂时不可用。'],
      };
      const known = errors[upstream.status];
      if (known) return reply({code: known[0], error: known[1]}, upstream.status, user);
      throw Error('Upstream rejected request');
    }
    const raw = await boundedBody(upstream.body, MAX_WORKSPACE_BYTES, upstream.headers.get('Content-Length'));
    // Never forward the service capability, including if a malformed service echoes it.
    if (raw.includes(token)) throw Error('Capability in upstream response');
    const data: unknown = JSON.parse(raw);
    if (route.kind === 'research-evaluate') {
      const evaluation = parseResearchEvaluation(data);
      if (evaluation.candidate_id !== (body?.candidate as {id?: string} | undefined)?.id) throw Error('Candidate mismatch');
      return reply({...evaluation}, 200, user);
    }
    if (route.kind === 'run-create' || route.kind === 'run-read' || route.kind === 'run-approve') {
      const run = parseResearchRun(data);
      if ((route.runId && route.runId !== run.run_id) ||
          (route.kind === 'run-approve' && body?.definition_sha256 !== run.definition_sha256) ||
          (route.kind === 'run-create' && (body?.question !== run.definition.question ||
            body.fixture !== run.definition.fixture || body.budget_units !== run.definition.budget_units))) throw Error('Run mismatch');
      return reply({run}, route.kind === 'run-create' && upstream.status === 201 ? 201 : 200, user);
    }
    if (route.kind === 'list') return reply({...parseWorkspace(data)}, 200, user);
    if (!isRecord(data)) throw Error('Invalid task response');
    return reply({task: parseWorkspaceTask(data.task)}, route.kind === 'create' && upstream.status === 201 ? 201 : 200, user);
  } catch {
    return reply({error: '工作台暂时无法连接，或返回内容未通过校验。请稍后刷新。', code: 'UPSTREAM_UNAVAILABLE'}, 502, user);
  }
}
