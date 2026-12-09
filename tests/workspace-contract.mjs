// Real Rust native service + trusted local TLS + actual Site proxy, with fixture identity.
// One explicitly enabled real Codex task. No deployed Worker, production DB or research API.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import https from 'node:https';
import readline from 'node:readline';
import {spawn,spawnSync,execFileSync} from 'node:child_process';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {createHash} from 'node:crypto';

const [binary,site,evidence]=process.argv.slice(2);
assert.ok(binary && site && evidence,'usage: node tests/workspace-contract.mjs BINARY SITE NEW_EVIDENCE_DIR');
if(!process.env.ALPHA_WORKSPACE_TEST_TLS){
  assert.ok(!fs.existsSync(evidence),'evidence directory must be new');fs.mkdirSync(evidence,{mode:0o700});
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),'alpha-workspace-tls-'));
  try{
    const cert=path.join(temp,'cert.pem'),key=path.join(temp,'key.pem');
    execFileSync('openssl',['req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1,DNS:localhost','-keyout',key,'-out',cert],{stdio:'ignore'});
    fs.chmodSync(key,0o600);
    const child=spawnSync(process.execPath,['--experimental-strip-types',fileURLToPath(import.meta.url),binary,site,evidence],{
      env:{...process.env,NODE_EXTRA_CA_CERTS:cert,ALPHA_WORKSPACE_TEST_TLS:temp},encoding:'utf8',timeout:240000,
    });
    if(child.stdout)process.stdout.write(child.stdout);if(child.stderr)process.stderr.write(child.stderr);
    if(child.error)throw child.error;assert.equal(child.status,0,'workspace integration failed');
  }finally{fs.rmSync(temp,{recursive:true,force:true});}
}else{
  const temp=process.env.ALPHA_WORKSPACE_TEST_TLS,root=path.join(evidence,'runtime');
  const child=spawn(binary,['workspace','--directory',root,'--cwd',site,'--port','0','--enable-execution'],{stdio:['ignore','pipe','pipe']});
  const stopped=new Promise(resolve=>child.once('exit',resolve));let stderr='';child.stderr.on('data',b=>{stderr+=b.toString()});
  let tls;
  const checks=[];
  try{
    const address=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('workspace readiness timeout')),5000);
      const lines=readline.createInterface({input:child.stdout});
      lines.once('line',line=>{clearTimeout(timer);lines.close();resolve(JSON.parse(line).listening)});
      child.once('error',reject);child.once('exit',()=>reject(Error('workspace stopped before ready')));
    });
    const token=fs.readFileSync(path.join(root,'workspace.key'),'utf8'),upstream='http://'+address;
    assert.equal((await fetch(upstream+'/v1/workspace')).status,401);checks.push('rust-rejects-missing-capability');
    let requests=0;
    tls=https.createServer({key:fs.readFileSync(path.join(temp,'key.pem')),cert:fs.readFileSync(path.join(temp,'cert.pem'))},(req,res)=>{
      requests++;const forward=http.request(upstream+req.url,{method:req.method,headers:req.headers},r=>{res.writeHead(r.statusCode,r.headers);r.pipe(res)});
      forward.on('error',()=>{res.writeHead(502);res.end()});req.pipe(forward);
    });
    await new Promise((resolve,reject)=>{tls.once('error',reject);tls.listen(0,'127.0.0.1',resolve)});
    const {workspaceResponse}=await import(pathToFileURL(path.join(site,'lib/workspace-proxy.ts')));
    const settings={ALPHA_WORKSPACE_URL:'https://127.0.0.1:'+tls.address().port,ALPHA_WORKSPACE_TOKEN:token};
    const user={userId:'workspace-test-owner',displayName:'隔离验收用户'},other={userId:'workspace-test-other',displayName:'其他验收用户'};
    const request=(route,body)=>new Request('https://workspace.invalid/api/agent-workspace'+route,body===undefined?{}:{method:'POST',headers:{Origin:'https://workspace.invalid','Content-Type':'application/json'},body:JSON.stringify(body)});
    const call=async(route,body,actor=user)=>workspaceResponse(request(route,body),actor,settings);
    assert.equal((await workspaceResponse(request(''),null,settings)).status,401);
    assert.equal((await workspaceResponse(request(''),user,{})).status,503);
    assert.equal(requests,0);checks.push('site-auth-and-configuration-before-upstream');
    const bad=new Request('https://workspace.invalid/api/agent-workspace/tasks',{method:'POST',headers:{Origin:'https://evil.invalid','Content-Type':'application/json'},body:'{}'});
    assert.equal((await workspaceResponse(bad,user,settings)).status,403);checks.push('cross-origin-write-rejected');
    const payload={role:'reviewer',title:'Site 工作台入口验收',instructions:'审查以下函数是否存在边界问题，给出简短解释和建议。仅依据所给文本，不调用工具。',context:'export function mean(values) { return values.reduce((a,b) => a+b, 0) / values.length; }',idempotency_key:'site-workspace-native-review-1'};
    const created=await call('/tasks',payload);assert.equal(created.status,201);const task=(await created.json()).task;
    assert.equal(task.status,'awaiting_approval');checks.push('create-persists-awaiting-approval');
    assert.equal((await (await call('/tasks',payload)).json()).task.id,task.id);
    assert.equal((await call('/tasks',{...payload,title:'changed'})).status,409);checks.push('creation-idempotency-and-conflict');
    assert.equal((await call('/tasks/'+task.id+'/approve',{definition_sha256:task.definition_sha256},other)).status,404);
    assert.equal((await (await call('',undefined,other)).json()).tasks.length,0);checks.push('owner-isolation');
    assert.equal((await call('/tasks/'+task.id+'/approve',{definition_sha256:'0'.repeat(64)})).status,409);checks.push('approval-binds-reviewed-digest');
    const approval=await call('/tasks/'+task.id+'/approve',{definition_sha256:task.definition_sha256});assert.equal(approval.status,200);
    assert.ok(['queued','running'].includes((await approval.json()).task.status));
    assert.equal((await call('/tasks/'+task.id+'/approve',{definition_sha256:task.definition_sha256})).status,200);checks.push('approval-enqueues-once');
    const deadline=Date.now()+200000;let completed;
    while(Date.now()<deadline){
      const response=await call('');assert.equal(response.status,200);const raw=await response.text();assert.ok(!raw.includes(token));
      const current=JSON.parse(raw).tasks.find(t=>t.id===task.id);
      if(['succeeded','failed','interrupted'].includes(current.status)){completed=current;break;}
      await new Promise(resolve=>setTimeout(resolve,1000));
    }
    assert.ok(completed,'task completion timeout');
    fs.writeFileSync(path.join(evidence,'native-task.json'),JSON.stringify(completed,null,2),{mode:0o600});
    assert.equal(completed.status,'succeeded','native task must complete');assert.equal(completed.result.role,'reviewer');assert.ok(completed.result.output.length);
    const artifact=fs.readFileSync(path.join(root,'artifacts',task.id,'result.json'));
    assert.equal(createHash('sha256').update(artifact).digest('hex'),completed.artifact_sha256);
    checks.push('real-native-turn-completed-through-site-proxy','validated-result-and-artifact-hash','no-token-in-response');
    assert.equal((await call('/tasks/'+task.id+'/approve',{definition_sha256:task.definition_sha256})).status,200);
    assert.equal((await (await call('')).json()).total_tasks,1);checks.push('completed-approval-does-not-rerun');
    const cancelled=(await (await call('/tasks',{...payload,idempotency_key:'cancel-task'})).json()).task;
    assert.equal((await (await call('/tasks/'+cancelled.id+'/cancel',{})).json()).task.status,'cancelled');checks.push('unstarted-task-cancellation');
    const receipt={scope:'local_site_proxy_rust_native_contract',passed:true,checks,native_task_id:task.id,
      native_thread_id:completed.native_thread_id,artifact_sha256:completed.artifact_sha256,
      platform_identity_verified:false,identity_source:'explicit fixture supplied to actual Site proxy',
      hosted_worker_verified:false,production_D1_accessed:false,site_deployed:false,real_model_tasks:1};
    fs.writeFileSync(path.join(evidence,'contract.json'),JSON.stringify(receipt,null,2),{mode:0o600});console.log(JSON.stringify(receipt,null,2));
  }finally{
    if(tls){tls.closeAllConnections();await new Promise(resolve=>tls.close(resolve));}
    child.kill('SIGTERM');await stopped;
    fs.writeFileSync(path.join(evidence,'service-stderr.log'),stderr,{mode:0o600});
  }
}
