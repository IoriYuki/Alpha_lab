// Runs a built Site, a real Rust workspace and Chromium on loopback. The test
// ingress supplies a synthetic user; no platform login or hosted grant is used.
import assert from 'node:assert/strict';
import {execFile,spawn} from 'node:child_process';
import {promisify} from 'node:util';
import {fileURLToPath} from 'node:url';
import {randomUUID} from 'node:crypto';
import fs from 'node:fs/promises';
import http from 'node:http';
import {createRequire} from 'node:module';
import os from 'node:os';
import path from 'node:path';
import {once} from 'node:events';
import readline from 'node:readline';
import {setTimeout as delay} from 'node:timers/promises';

import {discoveryPath,exerciseDiscovery} from './discovery_site_flow.mjs';

const [binaryArg, siteArg, option] = process.argv.slice(2);
assert.ok(!option || option==='--codex' || option==='--discovery');
const discovery = option==='--discovery';
assert.ok(binaryArg && siteArg, 'usage: node tests/research_runs_site_smoke.mjs /absolute/alpha-lab /absolute/built/site');
const binary = path.resolve(binaryArg), site = path.resolve(siteArg);
const require = createRequire(path.join(site,'package.json'));
const {Miniflare} = require('miniflare');
const {chromium} = require('playwright');
const temporary = await fs.mkdtemp(path.join(os.tmpdir(),'alpha-research-site-'));
const workspace = path.join(temporary,'workspace');
const servicePath = discovery ? await discoveryPath(temporary) : process.env.PATH;
const rust = spawn(binary, ['workspace','--directory',workspace,'--cwd',temporary,'--port','0','--research-state',path.join(temporary,'runs'),'--research-agent-owner','site-fixture',...(discovery?['--enable-execution']:[])], {
  stdio:['ignore','pipe','inherit'], env:{PATH:servicePath},
});
const stopped = once(rust,'exit');
let mf, ingress, browser;
try {
  const lines = readline.createInterface({input:rust.stdout});
  const [ready] = await Promise.race([once(lines,'line',{signal:AbortSignal.timeout(15000)}),stopped.then(()=>{throw Error('Rust workspace stopped before startup');})]);
  const origin = 'http://'+JSON.parse(ready).listening;
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const token = await fs.readFile(path.join(workspace,'workspace.key'),'utf8');
  const server = path.join(site,'dist/server');
  const config = JSON.parse(await fs.readFile(path.join(server,'wrangler.json'),'utf8'));
  const files = (await fs.readdir(server,{recursive:true})).filter(f=>f.endsWith('.js') && f!==config.main);
  const modules = await Promise.all([config.main,...files].map(async f=>({
    type:'ESModule',path:path.join(server,f),contents:await fs.readFile(path.join(server,f),'utf8'),
  })));
  const upstream = [];
  mf = new Miniflare({
    host:'127.0.0.1',port:0,compatibilityDate:config.compatibility_date,compatibilityFlags:config.compatibility_flags,
    modulesRoot:server, modules, bindings:{RESEARCH_RUN_SITE_IDENTITY:'trusted-platform', ALPHA_WORKSPACE_URL:'https://research-fixture.invalid', ALPHA_WORKSPACE_TOKEN:token},
    async outboundService(request) {
      const url = new URL(request.url);
      assert.equal(url.origin,'https://research-fixture.invalid');
      if (discovery && (url.pathname==='/v1/workspace' || /^\/v1\/workspace\/tasks(?:\/[a-f0-9]{32}\/approve)?$/.test(url.pathname))) {
        assert.ok(['GET','POST'].includes(request.method));
      } else assert.match(url.pathname,/^\/v1\/workspace\/research\/runs(?:\/[a-f0-9]{32}(?:\/approve)?)?$/);
      assert.equal(request.headers.get('Authorization'),'Bearer '+token);
      assert.equal(request.headers.get('X-Alpha-User-Id'),'site-fixture');
      upstream.push([request.method,url.pathname]);
      const res = await fetch(origin+url.pathname+url.search,{method:request.method,headers:{
        Authorization:'Bearer '+token,'X-Alpha-User-Id':'site-fixture','Content-Type':'application/json',
      },body:request.method==='POST'?await request.text():undefined,redirect:'error'});
      return new Response(await res.arrayBuffer(),{status:res.status,headers:{'Content-Type':'application/json'}});
    },
  });
  const session = randomUUID();
  const assets = path.join(site,'dist/client');
  const siteErrors = [];
  ingress = http.createServer(async (req,res)=>{
    try {
      const url = new URL(req.url,'http://127.0.0.1:'+ingress.address().port);
      if (url.pathname.startsWith('/_next/static/')) {
        const file = path.resolve(assets,'.'+decodeURIComponent(url.pathname));
        assert.ok(file.startsWith(assets+path.sep));
        const contents = await fs.readFile(file);
        const mime = {'.js':'text/javascript','.css':'text/css','.woff2':'font/woff2'};
        res.writeHead(200,{'Content-Type':mime[path.extname(file)]??'application/octet-stream'});res.end(contents);return;
      }
      const headers = new Headers();
      for (const name of ['Content-Type','Origin','Accept']) if(req.headers[name.toLowerCase()])headers.set(name,req.headers[name.toLowerCase()]);
      if(req.headers['x-synthetic-session']===session) {
        headers.set('oai-authenticated-user-id','site-fixture');
        headers.set('oai-authenticated-user-email','site@example.invalid');
      }
      const chunks=[];
      for await (const chunk of req) chunks.push(chunk);
      const response = await mf.dispatchFetch(url.href,{method:req.method,headers,body:chunks.length?Buffer.concat(chunks):undefined,redirect:'manual'});
      const forward = Object.fromEntries(response.headers);
      delete forward['content-length'];delete forward['content-encoding'];delete forward['transfer-encoding'];
      res.writeHead(response.status,forward);res.end(Buffer.from(await response.arrayBuffer()));
    } catch(error) {
      siteErrors.push(String(error.message));res.writeHead(500);res.end();
    }
  });
  ingress.listen(0,'127.0.0.1');
  await once(ingress,'listening');
  const base='http://127.0.0.1:'+ingress.address().port;
  const submit='/api/research-runs';
  const body={idempotency_key:'compiled-site-synthetic',question:'Can this fixture reproduce the published synthetic IC?',fixture:'pit_ic_v1',budget_units:1};
  const post = (route,payload,headers={})=>fetch(base+route,{method:'POST',headers:{'Content-Type':'application/json',Origin:base,...headers},body:JSON.stringify(payload)});
  assert.equal((await post(submit,body,{'oai-authenticated-user-id':'site-fixture'})).status,401);
  assert.equal((await post(submit,body,{'x-synthetic-session':session,Origin:'https://untrusted.invalid'})).status,403);
  assert.equal(upstream.length,0);
  browser = await chromium.launch({headless:true,chromiumSandbox:true,...(process.env.ALPHA_BROWSER_EXECUTABLE?{executablePath:process.env.ALPHA_BROWSER_EXECUTABLE}:{})});
  const page=await browser.newPage({viewport:{width:1280,height:880},extraHTTPHeaders:{'x-synthetic-session':session}});
  const browserErrors=[];
  page.on('pageerror',e=>browserErrors.push(e.message));
  await page.route('**/*',route=>new URL(route.request().url()).origin===base?route.continue():route.abort());
  let discoveryResult;
  if (discovery) discoveryResult=await exerciseDiscovery(page,base,upstream);
  else {
    await page.goto(base+'/research-runs');
    await exerciseForm(page,base,upstream);
  }
  if (option==='--codex') {
    const {token:agentToken}=JSON.parse(await fs.readFile(path.join(temporary,'runs/research-agent-grant.json'),'utf8'));
    const submitAndRead=async()=>{
      const script=fileURLToPath(new URL('codex_mcp_smoke.py',import.meta.url));
      const {stdout}=await promisify(execFile)('python3',['-I','-B',script,'--run-fixture','codex-browser-flow'],{
        env:{PATH:process.env.PATH,SYNTHETIC_RUN_URL:origin,SYNTHETIC_RUN_TOKEN:agentToken},timeout:80000,
      });
      return JSON.parse(stdout.trim());
    };
    const before=await submitAndRead();
    assert.equal(before.status,'awaiting_approval');
    assert.equal(before.budget.spent_units,0);
    await page.getByLabel('运行 ID',{exact:true}).fill(before.run_id);
    await page.getByRole('button',{name:'查看或刷新'}).click();
    await page.getByText(before.definition_sha256,{exact:true}).waitFor();
    await page.getByRole('checkbox').check();
    await page.getByRole('button',{name:'批准此运行',exact:true}).click();
    await waitForCompletedFromUI(page,base,before.run_id);
    const after=await submitAndRead();
    assert.equal(after.run_id,before.run_id);
    assert.equal(after.definition_sha256,before.definition_sha256);
    assert.equal(after.status,'succeeded');
    assert.equal(after.budget.spent_units,1);
  }
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
  assert.deepEqual(browserErrors,[]);
  assert.deepEqual(siteErrors,[]);
  console.log(JSON.stringify({scope:'local_synthetic_compiled_site',discovery:discoveryResult,unauthenticated_status:401,foreign_origin_status:403,
    real_rust_upstream:true,approved_run_completed:true,codex_submission_approved_in_browser:option==='--codex',browser_sandbox:true,mobile_overflow:false,platform_login_verified:false}));
} finally {
  if(browser) await browser.close();
  if(ingress?.listening) {const closed=once(ingress,'close');ingress.close();ingress.closeAllConnections();await closed;}
  if(mf)await mf.dispose();
  if(rust.exitCode===null && rust.signalCode===null)rust.kill('SIGTERM');
  await stopped;
  await fs.rm(temporary,{recursive:true,force:true});
}

async function exerciseForm(page,base,upstream) {
  const question='Verify the point-in-time synthetic example under a one-unit budget.';
  await page.getByLabel('研究问题',{exact:true}).fill(question);
  await page.getByRole('spinbutton').fill('1');
  const created=page.waitForResponse(r=>r.url()===base+'/api/research-runs' && r.request().method()==='POST');
  await page.getByRole('button',{name:'提交待审',exact:true}).click();
  const creation=await created;
  assert.equal(creation.status(),201);
  const initial=(await creation.json()).run;
  assert.equal(initial.status,'awaiting_approval');
  assert.equal(initial.definition.question,question);
  assert.equal(initial.budget.spent_units,0);
  const approve=page.getByRole('button',{name:'批准此运行',exact:true});
  await approve.waitFor();
  assert.equal(await approve.isDisabled(),true);
  assert.equal(upstream.filter(([,p])=>p.endsWith('/approve')).length,0);
  await page.getByRole('checkbox').check();
  await approve.click();
  const result=await waitForCompletedFromUI(page,base,initial.run_id);
  const lookup=page.getByRole('button',{name:'查看或刷新'});
  assert.equal(result.budget.spent_units,1);
  // The Site may project a bounded summary of the calculator result.
  assert.equal(result.result.status,'computed');
  assert.equal(result.research_validated,false);
  assert.equal(result.deployment_permitted,false);
  assert.equal(upstream.filter(([,p])=>p.endsWith('/approve')).length,1);
  await page.reload();
  await page.getByLabel('运行 ID',{exact:true}).fill(initial.run_id);
  await lookup.click();
  await page.getByText('已计算',{exact:true}).waitFor();
}

async function waitForCompletedFromUI(page,base,id) {
  const lookup=page.getByRole('button',{name:'查看或刷新'});
  const deadline=Date.now()+35000;
  do {
    const retrieved=page.waitForResponse(r=>r.url()===base+'/api/research-runs/'+id && r.request().method()==='GET');
    await lookup.click();
    const response=await retrieved;
    assert.equal(response.status(),200);
    const result=(await response.json()).run;
    if(result.status==='succeeded'){
      await page.getByRole('status').filter({hasText:'已计算'}).waitFor();
      return result;
    }
    assert.ok(['queued','running'].includes(result.status), 'unexpected run status: '+result.status);
    await delay(160);
  } while (Date.now()<deadline);
  throw Error('Synthetic run did not finish before test deadline');
}
