/** Read-only catalog over an explicitly isolated D1 binding; never uses the legacy DB. */
export type CatalogDatabase = {
  prepare(sql: string): {bind(...values: (string | number)[]): {
    all(): Promise<{results?: Record<string, unknown>[]; success?: boolean}>;
  }};
};
export type CatalogSettings = {
  CATALOG_DB?: CatalogDatabase;
  CATALOG_ID?: string;
  CATALOG_OWNER_ID?: string;
  CATALOG_READER_TOKEN?: string;
  CATALOG_SIGNING_KEY?: string;
  CATALOG_SITE_IDENTITY?: string;
};
export type CatalogAudit = {
  schema_version: 1; request_id: string; catalog_id: string | null;
  subject_sha256: string | null; tool: string | null; code: string; status: number;
};
type Options = {
  browserUser?: {userId: string} | null;
  /** Set only by a server adapter behind an independently verified platform ingress. */
  trustedBrowserIngress?: boolean;
  now?: () => number;
  audit?: (event: CatalogAudit) => void;
};
type Tool = 'search_factors' | 'get_factor' | 'get_replay_evidence';
type Query = {tool: Tool; keyword: string; limit: number; cursor: string | null; ref: string; day: string};
type Factor = {id: number; identity: string; name: string; hypothesis: string; percentile: number; definition: string; created_at: string};
type Config = {db: CatalogDatabase; id: string; owner: string; token: string; signingKey: string};
const encoder = new TextEncoder();
const idPattern = /^[A-Za-z0-9_.:-]{1,64}$/;
const userPattern = /^[A-Za-z0-9_.:-]{1,200}$/;
const shaPattern = /^[a-f0-9]{64}$/;
const MAX_RESPONSE_BYTES = 131072;
const MAX_RESULT_BYTES = 65536;
const MAX_REQUEST_URL = 4096;
const QUERY_TIMEOUT_MS = 8000;
const buckets = new Map<string, {start: number; count: number}>();
// Reject oversized or NUL-containing values instead of hashing a truncated row.
// All column names and aliases here are code constants, never request parameters.
function safeColumn(column: string, alias: string, maximumBytes: number): string {
  return `CASE WHEN typeof(${column})='text' AND instr(${column},char(0))=0 AND length(CAST(${column} AS BLOB))<=${maximumBytes} THEN ${column} ELSE NULL END AS ${alias}`;
}
function factorColumns(prefix = ''): string {
  return [`${prefix}id AS id`, `${prefix}percentile AS percentile`,
    ...([['identity', 65536], ['name', 1024], ['hypothesis', 8000], ['definition', 32000], ['created_at', 256]] as const)
      .map(([column, maximum]) => safeColumn(prefix + column, column, maximum))].join(', ');
}

class Fault extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string) {super(code); this.status = status; this.code = code;}
}
function fail(status: number, code: string): never {throw new Fault(status, code);}
function record(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) fail(502, 'INVALID_STORED_DATA');
  return value as Record<string, unknown>;
}
function text(value: unknown, maximum: number, nullable = false): string | null {
  if (nullable && (value === null || value === undefined)) return null;
  if (typeof value !== 'string' || value.length > maximum || value.includes('\0')) fail(502, 'INVALID_STORED_DATA');
  return value;
}
function integer(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) fail(502, 'INVALID_STORED_DATA');
  return value;
}
async function digest(value: string): Promise<string> {
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(value))), byte => byte.toString(16).padStart(2, '0')).join('');
}
function equal(left: Uint8Array, right: Uint8Array): boolean {
  if (left.length !== right.length) return false;
  let diff = 0;
  for (let i = 0; i < left.length; i++) diff |= left[i] ^ right[i];
  return diff === 0;
}
function base64(bytes: Uint8Array): string {
  return btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join('')).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function unbase64(value: string): Uint8Array {
  if (!/^[A-Za-z0-9_-]+$/.test(value)) throw Error('invalid encoding');
  const bytes = Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), character => character.charCodeAt(0));
  if (base64(bytes) !== value) throw Error('noncanonical encoding');
  return bytes;
}
async function signature(config: Config, purpose: string, payload: string): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey('raw', encoder.encode(config.signingKey), {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']);
  return new Uint8Array(await crypto.subtle.sign('HMAC', key, encoder.encode(purpose + '.' + payload)));
}
async function seal(config: Config, purpose: string, values: unknown[]): Promise<string> {
  const payload = base64(encoder.encode(JSON.stringify(values)));
  return purpose + '.' + payload + '.' + base64(await signature(config, purpose, payload));
}
async function unseal(config: Config, purpose: string, value: string, status: number, code: string): Promise<unknown[]> {
  try {
    const parts = value.split('.');
    if (parts.length !== 3 || parts[0] !== purpose || !equal(unbase64(parts[2]), await signature(config, purpose, parts[1]))) throw Error('invalid signature');
    const decoded: unknown = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(unbase64(parts[1])));
    if (!Array.isArray(decoded) || decoded[0] !== config.id) throw Error('invalid catalog');
    return decoded;
  } catch {return fail(status, code);}
}
function configure(settings: CatalogSettings): Config {
  const {CATALOG_DB: db, CATALOG_ID: id, CATALOG_OWNER_ID: owner, CATALOG_READER_TOKEN: token, CATALOG_SIGNING_KEY: signingKey} = settings;
  if (!db || !id || !idPattern.test(id) || !owner || !userPattern.test(owner) ||
      !token || !/^[\x21-\x7e]{32,512}$/.test(token) || !signingKey || !/^[\x21-\x7e]{32,512}$/.test(signingKey) ||
      signingKey === token || id === token || id === signingKey) fail(503, 'NOT_CONFIGURED');
  return {db, id, owner, token, signingKey};
}
async function authenticate(request: Request, config: Config, settings: CatalogSettings, options: Options): Promise<string> {
  const authorization = request.headers.get('Authorization');
  if (authorization !== null) {
    if (!authorization.startsWith('Bearer ') || authorization.length > 519) fail(401, 'UNAUTHORIZED');
    const supplied = await digest(authorization.slice(7));
    if (!equal(encoder.encode(supplied), encoder.encode(await digest(config.token)))) fail(401, 'UNAUTHORIZED');
    return 'service-reader';
  }
  if (settings.CATALOG_SITE_IDENTITY !== 'trusted-platform' || options.trustedBrowserIngress !== true || !options.browserUser) fail(401, 'UNAUTHORIZED');
  if (options.browserUser.userId !== config.owner) fail(403, 'FORBIDDEN');
  return 'site-owner:' + config.owner;
}
function limitRequests(subject: string, now: number) {
  for (const [key, value] of buckets) if (now - value.start >= 60000 || now < value.start) buckets.delete(key);
  let bucket = buckets.get(subject);
  if (!bucket) {
    if (buckets.size >= 1024) fail(429, 'RATE_LIMITED');
    bucket = {start: now, count: 0}; buckets.set(subject, bucket);
  }
  if (++bucket.count > 60) fail(429, 'RATE_LIMITED');
}
function validDay(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return false;
  const time = Date.parse(value + 'T00:00:00.000Z');
  return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === value;
}
function parseQuery(request: Request): Query {
  if (request.method !== 'GET') fail(405, 'METHOD_NOT_ALLOWED');
  if (request.url.length > MAX_REQUEST_URL || request.body !== null) fail(400, 'INVALID_REQUEST');
  const url = new URL(request.url), params = url.searchParams;
  if (url.pathname !== '/api/factor-catalog') fail(404, 'NOT_FOUND');
  const tool = params.get('tool');
  if (!['search_factors', 'get_factor', 'get_replay_evidence'].includes(tool ?? '')) fail(400, 'INVALID_REQUEST');
  const allowed = tool === 'search_factors' ? ['tool', 'keyword', 'limit', 'cursor'] : tool === 'get_factor' ? ['tool', 'factor_ref'] : ['tool', 'factor_ref', 'day'];
  for (const name of params.keys()) if (!allowed.includes(name) || params.getAll(name).length !== 1) fail(400, 'INVALID_REQUEST');
  const keyword = (params.get('keyword') ?? '').trim(), count = params.get('limit') ?? '10';
  const cursor = params.get('cursor'), ref = params.get('factor_ref') ?? '', day = params.get('day') ?? '';
  if (Array.from(keyword).length > 80 || /[\x00-\x1f\x7f]/.test(keyword) || !/^(?:[1-9]|1[0-9]|2[0-5])$/.test(count) || (cursor !== null && (cursor.length === 0 || cursor.length > 512))) fail(400, 'INVALID_REQUEST');
  if (tool !== 'search_factors' && (!ref || ref.length > 256)) fail(400, 'INVALID_REQUEST');
  if (tool === 'get_replay_evidence' && !validDay(day)) fail(400, 'INVALID_REQUEST');
  return {tool: tool as Tool, keyword, limit: Number(count), cursor, ref, day};
}
async function select(config: Config, sql: string, values: (string | number)[], maximum: number): Promise<Record<string, unknown>[]> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    // D1 has no per-query AbortSignal. The response deadline does not cancel its read.
    const result = await Promise.race([
      config.db.prepare(sql).bind(...values).all(),
      new Promise<never>((_resolve, reject) => {timer = setTimeout(() => reject(new Fault(504, 'QUERY_TIMEOUT')), QUERY_TIMEOUT_MS);}),
    ]);
    if (result.success === false || !Array.isArray(result.results) || result.results.length > maximum) fail(502, 'INVALID_STORED_DATA');
    return result.results;
  } finally {if (timer !== undefined) clearTimeout(timer);}
}
function factorRow(value: Record<string, unknown>): Factor {
  const row = {id: integer(value.id), identity: text(value.identity, 16384)!, name: text(value.name, 256)!,
    hypothesis: text(value.hypothesis, 2000)!, percentile: integer(value.percentile), definition: text(value.definition, 8000)!, created_at: text(value.created_at, 64)!};
  if (row.id === 0) fail(502, 'INVALID_STORED_DATA');
  return row;
}
async function revision(row: Factor): Promise<string> {
  return digest(JSON.stringify([row.id, row.identity, row.name, row.hypothesis, row.percentile, row.definition, row.created_at]));
}
async function item(config: Config, row: Factor) {
  const hash = await revision(row);
  return {factor_ref: await seal(config, 'fc1', [config.id, row.id, hash]), name: row.name,
    definition_version: null, revision_sha256: hash, evidence_type: 'stored_factor_metadata', created_at: row.created_at};
}
async function readReference(config: Config, reference: string): Promise<{id: number; revision: string}> {
  const parts = await unseal(config, 'fc1', reference, 404, 'NOT_FOUND');
  if (parts.length !== 3 || typeof parts[1] !== 'number' || !Number.isSafeInteger(parts[1]) || parts[1] < 1 || typeof parts[2] !== 'string' || !shaPattern.test(parts[2])) fail(404, 'NOT_FOUND');
  return {id: parts[1], revision: parts[2]};
}
async function getFactor(config: Config, reference: string): Promise<Factor> {
  const expected = await readReference(config, reference);
  const rows = await select(config, `SELECT ${factorColumns()} FROM factors WHERE id=? LIMIT 1`, [expected.id], 1);
  if (rows.length === 0) fail(404, 'NOT_FOUND');
  const row = factorRow(rows[0]);
  if (await revision(row) !== expected.revision) fail(409, 'STALE_REFERENCE');
  return row;
}
async function search(config: Config, query: Query, subject: string) {
  const keywordHash = await digest(query.keyword);
  let before = Number.MAX_SAFE_INTEGER;
  if (query.cursor) {
    const parts = await unseal(config, 'cc1', query.cursor, 400, 'INVALID_CURSOR');
    if (parts.length !== 5 || parts[1] !== subject || parts[2] !== keywordHash || parts[3] !== query.limit ||
        typeof parts[4] !== 'number' || !Number.isSafeInteger(parts[4]) || parts[4] < 1) fail(400, 'INVALID_CURSOR');
    before = parts[4];
  }
  const rows = (await select(config, `SELECT ${factorColumns()} FROM factors WHERE id ${query.cursor ? '<' : '<='} ? AND (instr(lower(name),lower(?)) > 0 OR instr(lower(hypothesis),lower(?)) > 0) ORDER BY id DESC LIMIT ?`,
    [before, query.keyword, query.keyword, query.limit + 1], query.limit + 1)).map(factorRow);
  const page = rows.slice(0, query.limit);
  return {items: await Promise.all(page.map(row => item(config, row))),
    next_cursor: rows.length > query.limit ? await seal(config, 'cc1', [config.id, subject, keywordHash, query.limit, page.at(-1)!.id]) : null};
}
function optionalMetric(value: unknown): number | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== 'number' || !Number.isFinite(value)) fail(502, 'INVALID_STORED_DATA');
  return value;
}
function assessment(value: unknown) {
  const row = value === null || value === undefined ? {} : record(value);
  const status = text(row.status, 40, true);
  if (status !== null && !['范围外', '缺证', '未触发', '触发'].includes(status)) fail(502, 'INVALID_STORED_DATA');
  return {label: text(row.label, 256, true), status, reason: text(row.reason, 2000, true)};
}
async function replayEvidence(config: Config, reference: string, day: string) {
  const expected = await readReference(config, reference);
  // One SELECT observes the factor revision and evidence in the same SQLite read.
  const rows = await select(config, `SELECT ${factorColumns('f.')}, r.id AS replay_id, ${safeColumn('r.result', 'replay_result', MAX_RESULT_BYTES)}, ${safeColumn('r.created_at', 'replay_created_at', 256)} FROM factors f LEFT JOIN replays r ON r.factor_id=f.id AND r.day=? WHERE f.id=? LIMIT 1`, [day, expected.id], 1);
  if (rows.length === 0) fail(404, 'NOT_FOUND');
  const factor = factorRow(rows[0]);
  if (await revision(factor) !== expected.revision) fail(409, 'STALE_REFERENCE');
  if (rows[0].replay_id === null) fail(404, 'NOT_FOUND');
  integer(rows[0].replay_id);
  const raw = text(rows[0].replay_result, 65536)!;
  if (encoder.encode(raw).byteLength > MAX_RESULT_BYTES) fail(502, 'INVALID_STORED_DATA');
  let parsed: unknown;
  try {parsed = JSON.parse(raw);} catch {return fail(502, 'INVALID_STORED_DATA');}
  const data = record(parsed);
  const missing = ['data_snapshot', 'protocol', 'authoritative_research_version'];
  const recordDate = text(data.date, 10, true);
  if (recordDate !== null && !validDay(recordDate)) fail(502, 'INVALID_STORED_DATA');
  if (recordDate !== null && recordDate !== day) fail(409, 'EVIDENCE_VERSION_MISMATCH');
  const definition = text(data.definition, 8000, true) || null;
  if (definition !== null && definition !== factor.definition) fail(409, 'EVIDENCE_VERSION_MISMATCH');
  if (recordDate === null) missing.push('record_date');
  if (definition === null) missing.push('record_definition');
  const real = data.real === null || data.real === undefined ? {} : record(data.real);
  const teaching = data.teaching === null || data.teaching === undefined ? {} : record(data.teaching);
  const teachingRows = teaching.rows ?? [];
  if (!Array.isArray(teachingRows) || teachingRows.length > 25) fail(502, 'INVALID_STORED_DATA');
  return {factor_ref: reference, day, evidence_type: 'stored_replay_evidence',
    real: {kind: 'unverified_historical_scope', ...assessment(real), scope: text(real.scope, 256, true)},
    teaching: {kind: 'deterministic_teaching_sample', ratio: optionalMetric(teaching.ratio), cutoff: optionalMetric(teaching.cutoff), rows: teachingRows.map(assessment)},
    source_revision: text(data.sourceRevision, 256, true), definition, created_at: text(rows[0].replay_created_at, 64),
    version_lineage: {factor_revision_sha256: expected.revision, stored_result_sha256: await digest(raw), record_date_match: recordDate === null ? null : true,
      definition_match: definition === null ? null : true, research_version_verified: false, missing_fields: missing},
    profits: {gross_return: null, net_return: null, pnl: null, reason: 'no_backtest_profit_evidence'},
    research_validated: false, deployment_permitted: false};
}

function containsSecret(value: unknown, secrets: string[]): boolean {
  if (typeof value === 'string') return secrets.some(secret => value.includes(secret));
  if (Array.isArray(value)) return value.some(item => containsSecret(item, secrets));
  if (value !== null && typeof value === 'object') return Object.values(value).some(item => containsSecret(item, secrets));
  return false;
}

/** Auth + bounded SELECTs + projections. No caller-controlled URL, SQL, DB or identity. */
export async function factorCatalogResponse(request: Request, settings: CatalogSettings, options: Options = {}): Promise<Response> {
  const requestId = crypto.randomUUID();
  let catalogId: string | null = null, subject: string | null = null, tool: Tool | null = null;
  let status = 200, code = 'OK', data: Record<string, unknown>;
  try {
    const config = configure(settings); catalogId = config.id;
    const principal = await authenticate(request, config, settings, options);
    subject = await digest(config.id + '\0' + principal);
    limitRequests(subject, (options.now ?? Date.now)());
    const query = parseQuery(request); tool = query.tool;
    let result: Record<string, unknown>;
    if (query.tool === 'search_factors') result = await search(config, query, subject);
    else if (query.tool === 'get_factor') {
      const factor = await getFactor(config, query.ref);
      result = {factor: {...await item(config, factor), definition: factor.definition, hypothesis: factor.hypothesis,
        parameters: {percentile: factor.percentile}, source: {kind: 'isolated_catalog', catalog_id: config.id},
        missing_version_info: ['data_snapshot', 'protocol', 'authoritative_definition_version']}};
    } else result = {evidence: await replayEvidence(config, query.ref, query.day)};
    data = {schema_version: 1, catalog_id: config.id, ...result};
    const body = JSON.stringify(data);
    if (encoder.encode(body).byteLength > MAX_RESPONSE_BYTES || containsSecret(data, [config.token, config.signingKey])) fail(502, 'INVALID_STORED_DATA');
  } catch (error) {
    status = error instanceof Fault ? error.status : 503;
    code = error instanceof Fault ? error.code : 'CATALOG_UNAVAILABLE';
    data = {error: {code}};
  }
  const event: CatalogAudit = {schema_version: 1, request_id: requestId, catalog_id: catalogId, subject_sha256: subject, tool, code, status};
  try {(options.audit ?? (entry => console.info(JSON.stringify(entry))))(event);} catch { /* Audit sinks never expose request contents. */ }
  return Response.json(data, {status, headers: {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
    'X-Request-Id': requestId, ...(status === 429 ? {'Retry-After': '60'} : {}), ...(status === 405 ? {Allow: 'GET'} : {})}});
}
