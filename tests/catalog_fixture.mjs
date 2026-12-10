// Integration fixture only: actual workerd + durable, temporary D1 and the Site domain module.
// No production manifest/config/secrets are read. The browser routes below inject explicit
// fixture identities; they are not a platform-login adapter and are never production routes.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import { createHash, randomBytes } from 'node:crypto';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import readline from 'node:readline';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const site = path.resolve(process.env.ALPHALAB_SITE_ROOT || path.join(repo, 'site'));
const requireSite = createRequire(path.join(site, 'package.json'));
const { Miniflare, Log, LogLevel } = requireSite('miniflare');
const esbuild = requireSite('esbuild');
const modulePath = path.join(site, 'lib/factor-catalog.ts');
const migrationPath = path.join(site, 'drizzle/0000_exotic_rick_jones.sql');
const hash = value => createHash('sha256').update(value).digest('hex');
const source = await fs.readFile(modulePath);
const migration = await fs.readFile(migrationPath, 'utf8');
const packaged = path.join(repo, 'site/lib/factor-catalog.ts');
if (packaged !== modulePath) {
  try { assert.equal(hash(await fs.readFile(packaged)), hash(source), 'packaged/selected catalog module differs'); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
}
const primaryToken = process.env.CATALOG_READER_TOKEN;
const foreignToken = process.env.CATALOG_FIXTURE_FOREIGN_TOKEN;
assert.ok(primaryToken && primaryToken.length >= 32, 'fixture requires CATALOG_READER_TOKEN');
assert.ok(foreignToken && foreignToken.length >= 32 && primaryToken !== foreignToken,
  'fixture requires a different CATALOG_FIXTURE_FOREIGN_TOKEN');
const provided = process.env.ALPHALAB_CATALOG_FIXTURE_DIR;
const directory = provided ? path.resolve(provided) : await fs.mkdtemp(path.join(os.tmpdir(), 'alphalab-catalog-d1-'));
assert.equal((await fs.readdir(directory)).length, 0, 'fixture directory must be empty');
const catalogs = [
  { name: 'primary', id: 'p0b-primary-fixture', owner: 'fixture-owner-primary', token: primaryToken,
    signing: randomBytes(32).toString('hex'), d1: '11111111-1111-4111-8111-111111111111' },
  { name: 'foreign', id: 'p0b-foreign-fixture', owner: 'fixture-owner-foreign', token: foreignToken,
    signing: randomBytes(32).toString('hex'), d1: '22222222-2222-4222-8222-222222222222' },
];
const built = await esbuild.build({
  stdin: { sourcefile: 'catalog-integration-worker.ts', loader: 'ts', resolveDir: site, contents: `
import {factorCatalogResponse} from ${JSON.stringify(modulePath)};
export default {async fetch(request, env) {
  const url = new URL(request.url);
  const fixture = url.pathname;
  let settings = env;
  const options = {};
  if (fixture === '/__fixture/browser-owner' || fixture === '/__fixture/browser-other' || fixture === '/__fixture/untrusted-owner') {
    options.browserUser = {userId: fixture === '/__fixture/browser-other' ? 'fixture-foreign-user' : env.CATALOG_OWNER_ID};
    options.trustedBrowserIngress = fixture !== '/__fixture/untrusted-owner';
    url.pathname = '/api/factor-catalog';
  } else if (fixture === '/__fixture/no-catalog-db') {
    settings = {...env, DB: env.CATALOG_DB, CATALOG_DB: undefined};
    url.pathname = '/api/factor-catalog';
  } else if (fixture !== '/api/factor-catalog') return new Response('not found', {status:404});
  return factorCatalogResponse(new Request(url, request), settings, options);
}};` },
  bundle: true, write: false, format: 'esm', target: 'es2022', platform: 'browser', logLevel: 'silent',
});
let services = [];
let disposed = false;
function emit(value) { process.stdout.write(JSON.stringify({fixture_control:true, ...value}) + '\n'); }
async function start() {
  services = [];
  for (const catalog of catalogs) {
    const mf = new Miniflare({
      modules: true, script: built.outputFiles[0].text, compatibilityDate: '2026-05-15',
      host: '127.0.0.1', port: 0, log: new Log(LogLevel.ERROR),
      d1Databases: { CATALOG_DB: catalog.d1 }, d1Persist: path.join(directory, catalog.name),
      bindings: { CATALOG_ID: catalog.id, CATALOG_OWNER_ID: catalog.owner,
        CATALOG_READER_TOKEN: catalog.token, CATALOG_SIGNING_KEY: catalog.signing,
        CATALOG_SITE_IDENTITY: 'trusted-platform' },
      outboundService: () => new Response('External network disabled by integration fixture', { status: 502 }),
    });
    const url = await mf.ready;
    assert.equal(url.hostname, '127.0.0.1');
    services.push({ ...catalog, mf, url: url.origin, db: await mf.getD1Database('CATALOG_DB') });
  }
}
async function dispose() {
  await Promise.all(services.map(service => service.mf.dispose()));
  services = [];
}
async function seed() {
  for (const service of services) {
    for (const sql of migration.split('--> statement-breakpoint').map(value => value.trim()).filter(Boolean)) {
      await service.db.prepare(sql).run();
    }
    const names = service.name === 'primary' ? [
      [1, 'Momentum Alpha SYNTHETIC'], [2, 'Momentum Beta SYNTHETIC'], [3, 'Value Gamma SYNTHETIC'],
      [4, 'Literal 100%_ Edge SYNTHETIC'], [5, 'Momentum Delta SYNTHETIC'],
      [Number.MAX_SAFE_INTEGER, 'Boundary Max SYNTHETIC'],
    ] : [[1, 'FOREIGN Momentum Secret SYNTHETIC'], [2, 'FOREIGN Value SYNTHETIC']];
    for (const [id, name] of names) {
      await service.db.prepare('INSERT INTO factors(id,identity,name,hypothesis,percentile,definition,created_at) VALUES(?,?,?,?,?,?,?)')
        .bind(id, `${service.id}:synthetic-identity:${id}`, name, 'Synthetic stored hypothesis; not adopted research.',
          20, 'SYNTHETIC-ATTENTION/1', '2026-12-10T00:00:00Z').run();
    }
    const evidence = { date: '2024-12-13', definition: 'SYNTHETIC-ATTENTION/1',
      real: { label: 'Synthetic historical scope', scope: 'unverified fixture', status: '缺证', reason: 'No admitted market evidence.' },
      teaching: { ratio: 0.65, cutoff: 1.0, rows: [{label:'教学样例', status:'触发', reason:'Deterministic fixture only.'}] },
      sourceRevision: 'SYNTHETIC-P0B-v1', forward: 'No return evidence',
      profits: { gross_return: 0.99, net_return: 0.98, pnl: 123456 },
      research_validated: true, deployment_permitted: true,
      raw_extra_fixture: 'DO_NOT_EXPOSE_SYNTHETIC_RAW' };
    for (const [factor, day, result] of [[1, '2024-12-13', evidence],
      [1, '2024-12-16', {...evidence, date:'2024-12-16'}], [2, '2024-12-13', {date:'2024-12-13'}]]) {
      await service.db.prepare('INSERT INTO replays(factor_id,day,result,created_at) VALUES(?,?,?,?)')
        .bind(factor, day, JSON.stringify(result, null, 2) + '\n', '2026-12-10T00:01:00Z').run();
    }
  }
}
async function snapshot() {
  const data = {};
  for (const service of services) {
    data[service.name] = {
      factors: (await service.db.prepare('SELECT * FROM factors ORDER BY id').all()).results,
      replays: (await service.db.prepare('SELECT * FROM replays ORDER BY id').all()).results,
    };
  }
  return { data, sha256: hash(JSON.stringify(data)) };
}
async function sqliteFiles(root = directory) {
  const result = [];
  for (const entry of await fs.readdir(root, {withFileTypes:true})) {
    const filename = path.join(root, entry.name);
    if (entry.isDirectory()) result.push(...await sqliteFiles(filename));
    else if (entry.isFile() && entry.name.endsWith('.sqlite')) {
      const info = await fs.stat(filename);
      result.push({ path: path.relative(directory, filename), bytes: info.size });
    }
  }
  return result;
}
async function metadata() {
  const files = await sqliteFiles();
  assert.ok(files.length >= 2 && files.every(file => file.bytes > 0), 'D1 must be persisted as actual SQLite files');
  return {
    primary_url: services[0].url, foreign_url: services[1].url,
    catalog_id: catalogs[0].id, foreign_catalog_id: catalogs[1].id,
    module_sha256: hash(source), migration_sha256: hash(migration), sqlite_files: files,
    versions: { node: process.versions.node, miniflare: requireSite('miniflare/package.json').version,
      workerd: requireSite('workerd/package.json').version, esbuild: esbuild.version },
  };
}
try {
  await start(); await seed();
  const baseline = await snapshot();
  emit({ready:true, ...(await metadata()), snapshot_sha256:baseline.sha256});
  for await (const line of readline.createInterface({input:process.stdin, crlfDelay:Infinity})) {
    const request = JSON.parse(line);
    if (request.command === 'snapshot') emit({ok:true, ...(await snapshot()), ...(await metadata())});
    else if (request.command === 'restart') {
      assert.deepEqual(await snapshot(), baseline, 'fixture data changed before restart');
      await dispose(); await start();
      assert.deepEqual(await snapshot(), baseline, 'persistent D1 data changed across workerd restart');
      emit({ok:true, ...(await metadata()), snapshot_sha256:baseline.sha256});
    } else if (request.command === 'stop') {
      assert.deepEqual(await snapshot(), baseline, 'catalog requests changed stored data');
      await dispose(); disposed = true;
      emit({ok:true, stopped:true, snapshot_sha256:baseline.sha256, sqlite_files:await sqliteFiles()});
      process.stdin.pause();
      break;
    } else throw Error('unsupported fixture command');
  }
} finally {
  if (!disposed) await dispose();
  if (!provided) await fs.rm(directory, {recursive:true, force:true});
}
