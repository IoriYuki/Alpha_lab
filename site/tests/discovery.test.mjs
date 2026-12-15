import assert from 'node:assert/strict';
import test from 'node:test';
import {isDiscoveryTask,makeRecommendationTask,makeSubmission,readRecommendation,resultLines,topics} from '../lib/discovery.ts';

const favorites=[{id:'rank-signal',reason:'核查截面排序'},{id:'instrument-a',reason:'核对成交费用'}];
const task={...makeRecommendationTask('查换仓费用'), id:'1'.repeat(32), definition_sha256:'2'.repeat(64),
  status:'succeeded', artifact_sha256:'3'.repeat(64), result:{role:'researcher',output:JSON.stringify(favorites)}};
test('only a completed researcher task bound to this known catalog supplies directions',()=>{
  assert.deepEqual(readRecommendation(task).picks,favorites);
  for(const changed of [{role:'quant'},{title:'other'},{instructions:'other'},{context:'{}'},
    {context:task.context.replace('SYNTHETIC_A','OTHER')},{status:'running'},{artifact_sha256:null},{result:{role:'quant',output:'[]'}}])
    assert.throws(()=>readRecommendation({...task,...changed}));
  assert.ok(!isDiscoveryTask({...task,context:null}));
});
test('invalid, duplicate or executable fields never become directions',()=>{
  for(const data of [[],[favorites[0],favorites[0]],[{id:'unlisted',reason:'x'}],[{...favorites[0],run:true}],
    [{...favorites[0],reason:'x'.repeat(181)}],[{...favorites[0],reason:' '}],{}])
    assert.throws(()=>readRecommendation({...task,result:{role:'researcher',output:JSON.stringify(data)}}));
  assert.throws(()=>makeRecommendationTask('   '));assert.throws(()=>makeRecommendationTask('x'.repeat(241)));
});
test('a selection only prepares one fixed unit and retains its source across retries',()=>{
  const r=readRecommendation(task), topic=topics.find(t=>t.id==='rank-signal');
  const body=makeSubmission(topic,r);
  assert.equal(body.budget_units,1);assert.equal(body.fixture,'pit_ic_v1');
  assert.match(body.question,new RegExp(task.artifact_sha256));assert.match(body.question,/核查截面排序/);
  assert.deepEqual(makeSubmission(topic,readRecommendation(task)),body);
  assert.notEqual(makeSubmission(topic,null).idempotency_key,body.idempotency_key);
  assert.notEqual(makeSubmission(topic,{...r,taskId:'f'.repeat(32)}).idempotency_key,body.idempotency_key);
  assert.throws(()=>makeSubmission(topics.find(t=>t.id==='instrument-c'),r));
});
test('instrument outcomes show only its fills; missing evidence has no gain or invented IC',()=>{
  const a=topics.find(t=>t.id==='instrument-a'),ic=topics.find(t=>t.id==='rank-signal');
  const run={status:'succeeded',result:{result:{net_return:3,ledger_verified:true,executions:[
    {instrument:'SYNTHETIC_A',side:'buy',quantity:10,price_minor:100,fee_minor:2,execution_utc_s:310},
    {instrument:'SYNTHETIC_C',side:'sell',quantity:10,price_minor:200,fee_minor:4,execution_utc_s:600}]}}};
  const lines=resultLines(a,run);
  assert.equal(lines.length,1);assert.match(lines[0],/买入 10 股/);assert.doesNotMatch(lines[0],/净收益|200/);
  for (const result of [{net_return:3}, {...run.result.result, ledger_verified:false},
    {...run.result.result, executions:[{...run.result.result.executions[0],side:'unknown'}]}])
    assert.deepEqual(resultLines(a,{...run,result:{result}}),['回执缺少可核对的逐笔成交记录。']);
  assert.deepEqual(resultLines(ic,{status:'failed',result:null}),[]);
  assert.match(resultLines(ic,{status:'blocked',result:{block:{reason:'incomplete_panel'}}})[0],/incomplete_panel/);
  assert.match(resultLines(ic,{status:'succeeded',result:{calculation:{periods:[{rank_ic:null}]}}})[0],/秩 IC 未提供/);
});
