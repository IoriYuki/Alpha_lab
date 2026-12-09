// Synthetic loopback integration: real Rust bridge -> temporary TLS -> actual Site proxy.
// This is not hosted Worker, platform identity, public HTTPS or production verification.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import https from 'node:https';
import readline from 'node:readline';
import {spawn,spawnSync,execFileSync} from 'node:child_process';
import {fileURLToPath,pathToFileURL} from 'node:url';

const [binary,site]=process.argv.slice(2);
const expectedRoles=['researcher','architect','reviewer','implementer','validator','quant'];
assert.ok(binary && site,'usage: node tests/site-contract.mjs /absolute/alpha-lab /absolute/site');
if (!process.env.ALPHA_TLS_TEST_DIR) {
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),'alpha-rust-contract-'));
  fs.chmodSync(temp,0o700);
  try {
    const cert=path.join(temp,'cert.pem'),key=path.join(temp,'key.pem');
    execFileSync('openssl',['req','-x509','-newkey','rsa:2048','-nodes','-days','1',
      '-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1,DNS:localhost',
      '-keyout',key,'-out',cert],{stdio:'ignore'});
    fs.chmodSync(key,0o600);
    const child=spawnSync(process.execPath,['--experimental-strip-types',fileURLToPath(import.meta.url),binary,site],{
      env:{...process.env,NODE_EXTRA_CA_CERTS:cert,ALPHA_TLS_TEST_DIR:temp},encoding:'utf8',timeout:30000,
    });
    if(child.stdout)process.stdout.write(child.stdout);
    if(child.stderr)process.stderr.write(child.stderr);
    if(child.error)throw child.error;
    assert.equal(child.status,0,'local TLS contract validation failed');
  } finally {fs.rmSync(temp,{recursive:true,force:true});}
} else {
  const temp=process.env.ALPHA_TLS_TEST_DIR,root=path.join(temp,'state');
  const cli=(...args)=>JSON.parse(execFileSync(binary,['--state',root,...args],{encoding:'utf8'}));
  cli('demo');const initial=cli('status');cli('demo');assert.deepEqual(cli('status'),initial);
  const child=spawn(binary,['--state',root,'bridge','--port','0'],{stdio:['ignore','pipe','pipe']});
  const finished=new Promise(resolve=>child.once('exit',resolve));
  let tls;
  try {
    const address=await new Promise((resolve,reject)=>{
      const timeout=setTimeout(()=>reject(Error('bridge readiness timeout')),5000);
      const lines=readline.createInterface({input:child.stdout});
      lines.once('line',line=>{clearTimeout(timeout);lines.close();resolve(JSON.parse(line).listening)});
      child.once('error',e=>{clearTimeout(timeout);reject(e)});
      child.once('exit',()=>{clearTimeout(timeout);reject(Error('bridge exited before ready'))});
    });
    assert.match(address,/^127\.0\.0\.1:\d+$/);
    const token=fs.readFileSync(path.join(root,'site-reader.key'),'utf8');
    const operator=fs.readFileSync(path.join(root,'operator.key'),'utf8');
    assert.notEqual(token,operator);
    const upstream='http://'+address;
    assert.equal((await fetch(upstream+'/v1/snapshot')).status,401);
    assert.equal((await fetch(upstream+'/v1/snapshot',{headers:{Authorization:'Bearer '+operator}})).status,401);
    assert.equal((await fetch(upstream+'/v1/snapshot',{method:'POST'})).status,405);
    let requests=0;
    tls=https.createServer({key:fs.readFileSync(path.join(temp,'key.pem')),cert:fs.readFileSync(path.join(temp,'cert.pem'))},(req,res)=>{
      requests++;
      const forward=http.request(upstream+req.url,{method:req.method,headers:req.headers},r=>{res.writeHead(r.statusCode,r.headers);r.pipe(res)});
      forward.on('error',()=>{res.writeHead(502);res.end()});req.pipe(forward);
    });
    await new Promise((resolve,reject)=>{tls.once('error',reject);tls.listen(0,'127.0.0.1',resolve)});
    const {controlResponse}=await import(pathToFileURL(path.join(site,'lib/control-proxy.ts')));
    const {parseControlSnapshot,roles}=await import(pathToFileURL(path.join(site,'lib/control-snapshot.ts')));
    assert.deepEqual([...roles],expectedRoles);
    const settings={CONTROL_PLANE_URL:'https://127.0.0.1:'+tls.address().port,CONTROL_PLANE_READER_TOKEN:token};
    assert.equal((await controlResponse(null,settings)).status,401);
    assert.equal((await controlResponse('synthetic-integration-user',{})).status,503);
    assert.equal(requests,0);
    const reply=await controlResponse('synthetic-integration-user',settings);
    assert.equal(reply.status,200);assert.equal(reply.headers.get('cache-control'),'private, no-store');
    const text=await reply.text();assert.ok(!text.includes(token)&&!text.includes(operator));
    const snapshot=parseControlSnapshot(text);assert.equal(snapshot.tasks.length,6);
    assert.equal(snapshot.schema_version,2);
    assert.deepEqual(snapshot.tasks.map(t=>t.role).sort(),[...expectedRoles].sort());
    assert.throws(()=>parseControlSnapshot(JSON.stringify({...snapshot,schema_version:1})));
    for(const alias of ['sol','astra','terra']) {
      const invalid=structuredClone(snapshot);
      invalid.tasks[0].role=alias;invalid.tasks[0].result.role=alias;
      assert.throws(()=>parseControlSnapshot(JSON.stringify(invalid)));
    }
    assert.equal(snapshot.tasks.find(t=>t.role==='quant').result.result.mean,2.5);
    assert.equal((await controlResponse('synthetic-integration-user',{...settings,CONTROL_PLANE_READER_TOKEN:operator})).status,502);
    const database=fs.readFileSync(path.join(root,'state.sqlite3'));
    assert.equal((await controlResponse('synthetic-integration-user',settings)).status,200);
    assert.deepEqual(fs.readFileSync(path.join(root,'state.sqlite3')),database);
    assert.deepEqual(cli('status'),initial);
    const artifact=path.join(root,initial.tasks[0].artifact),original=fs.readFileSync(artifact);
    try {
      fs.writeFileSync(artifact,'{}');
      const failure=await controlResponse('synthetic-integration-user',settings);
      assert.equal(failure.status,502);assert.equal((await failure.json()).code,'UPSTREAM_UNAVAILABLE');
    } finally {fs.writeFileSync(artifact,original);}
    console.log(JSON.stringify({provenance:'RECONSTRUCTED_FROM_CHAT',scope:'LOCAL_SYNTHETIC_RUST_TLS_CONTRACT',passed:true,
      checks:['repeat-demo-six-workers','actual-rust-http','reader-operator-separation','write405',
        'site-anonymous401-no-upstream','site-unconfigured503-no-upstream','trusted-local-tls-fetch',
        'responsibility-role-v2-snapshot','legacy-v1-rejected','development-aliases-rejected','quant-result','wrong-reader502','read-keeps-db-bytes-and-state',
        'artifact-corruption502','no-capability-disclosure'],
      hosted_worker_verified:false,platform_identity_verified:false,production_D1_accessed:false,site_deployed:false},null,2));
  } finally {
    if(tls){tls.closeAllConnections();await new Promise(resolve=>tls.close(resolve));}
    child.kill('SIGTERM');await finished;
  }
}
