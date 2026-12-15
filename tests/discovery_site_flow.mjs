// Only used by the isolated compiled-Site test. The test service can find
// exactly two executables: its deterministic text fixture and the numerical Python.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {execFileSync} from 'node:child_process';

export async function discoveryPath(temporary) {
  const bin = path.join(temporary,'fixed-test-path');
  await fs.mkdir(bin);
  const python = execFileSync('python3',['-I','-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  await fs.symlink(python,path.join(bin,'python3'));
  const program = `#!${python}
import json, sys
from pathlib import Path
prompt = sys.stdin.read()
assert 'instrument-a' in prompt and 'rank-signal' in prompt
result = {"role":"researcher","summary":"固定测试回复","output":json.dumps([{"id":"rank-signal","reason":"用评分和后续收益核对截面排序。"},{"id":"instrument-a","reason":"查单个标的换出时的成交与费用。"}],ensure_ascii=False),"limitations":["deterministic test fixture"]}
Path(sys.argv[sys.argv.index('--output-last-message')+1]).write_text(json.dumps(result,ensure_ascii=False))
for e in [{"type":"thread.started","thread_id":"test-fixture-only"},{"type":"turn.started"},{"type":"item.completed","item":{"type":"agent_message","text":"fixture"}},{"type":"turn.completed"}]: print(json.dumps(e))
`;
  await fs.writeFile(path.join(bin,'codex'),program,{mode:0o700});
  return bin;
}

export async function exerciseDiscovery(page,base,upstream) {
  await page.goto(base+'/research-workspace');
  await page.getByTestId('research-example').click();
  await page.getByTestId('research-candidate').waitFor();
  await page.getByRole('link',{name:'选择标的与策略'}).click();
  await page.waitForURL(base+'/research-discovery');
  const choose = title=>page.getByRole('checkbox',{name:'选择'+title,exact:true});
  const click = text=>page.getByRole('button',{name:text,exact:true}).click();
  await page.getByRole('heading',{name:'研究发现',exact:true}).waitFor();
  if (process.env.ALPHA_DISCOVERY_SHOTS) await page.screenshot({path:path.join(process.env.ALPHA_DISCOVERY_SHOTS,'catalog.png'),fullPage:true});
  await page.getByText('合成标的 A',{exact:true}).click();
  await page.getByText(/A 是固定组合样本/).waitFor();
  await click('策略'); assert.equal(await choose('合成标的 A').count(),0);
  await click('全部');
  await page.getByLabel('研究关注点').fill('比较截面排序和单只标的的换仓费用');
  await click('准备推荐任务');
  await page.getByRole('button',{name:'批准生成推荐'}).waitFor();
  assert.equal(upstream.filter(([,p])=>p.endsWith('/approve')).length,0);
  await click('批准生成推荐');
  await click('查看本次推荐');
  await page.getByRole('heading',{name:'研究员推荐',exact:true}).waitFor();
  assert.equal(await page.locator('.dis-card').count(),2);
  await page.getByText('用评分和后续收益核对截面排序。',{exact:true}).waitFor();
  await choose('截面因子排序').check(); await choose('合成标的 A').check();
  const createUrl=base+'/api/research-runs';
  let failedOnce=false, submissions=0;
  await page.route(createUrl,async route=>{
    if(route.request().method()==='POST' && ++submissions===2){
      // Lose the reply AFTER the ledger committed this request.
      const made=await route.fetch();
      assert.equal(made.status(),201); failedOnce=true;
      return route.fulfill({status:502,json:{error:'测试中断：回执丢失'}});
    }
    return route.continue();
  });
  await click('核对并准备运行');
  await page.getByText('测试中断：回执丢失').waitFor(); assert.ok(failedOnce);
  await click('继续准备未创建项');
  await page.getByRole('button',{name:'确认并运行 2 项',exact:true}).waitFor();
  assert.equal(upstream.filter(([,p])=>p.startsWith('/v1/workspace/research/runs/') && p.endsWith('/approve')).length,0);
  const ids=await page.locator('.dis-runs li').evaluateAll(rows=>rows.map(row=>row.querySelector('code').textContent));
  assert.equal(new Set(ids).size,2);
  await click('确认并运行 2 项');
  await page.locator('.dis-runs li').filter({hasText:'截面因子排序'}).getByText(/Pearson IC 0\.9608/).waitFor({timeout:30000});
  const leg=page.locator('.dis-runs li').filter({hasText:'合成标的 A'});
  assert.equal(await leg.getByText(/时点 .* · (买入|卖出)/).count(),2);
  assert.equal(await leg.getByText(/净收益/).count(),0);
  assert.equal(await page.getByText('已完成',{exact:true}).count(),2);
  assert.equal(upstream.filter(([,p])=>p.startsWith('/v1/workspace/research/runs/') && p.endsWith('/approve')).length,2);
  if (process.env.ALPHA_DISCOVERY_SHOTS) await page.screenshot({path:path.join(process.env.ALPHA_DISCOVERY_SHOTS,'desktop.png'),fullPage:true});
  await page.reload();
  await click('读取最近任务'); await click('查看本次推荐');
  await choose('截面因子排序').check(); await choose('合成标的 A').check(); await click('核对并准备运行');
  await page.getByText('已完成',{exact:true}).first().waitFor();
  assert.equal(await page.getByRole('button',{name:/确认并运行/}).count(),0);
  const reread=await page.locator('.dis-runs li').evaluateAll(rows=>rows.map(row=>row.querySelector('code').textContent));
  assert.deepEqual(reread,ids);
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
  if (process.env.ALPHA_DISCOVERY_SHOTS) await page.screenshot({path:path.join(process.env.ALPHA_DISCOVERY_SHOTS,'mobile.png'),fullPage:true});
  await page.getByRole('link',{name:'运行记录'}).click();
  await page.waitForURL(base+'/research-runs');
  await page.getByLabel('运行 ID',{exact:true}).waitFor();
  return {source:'deterministic_researcher_process',real_model_turns:0,selection_size:2,
    submitted_runs:2,distinct_run_ids:2,research_approvals:2,older_receipts_reused_after_reload:true,
    lost_create_response_recovered:true,individual_fill_rows:2,rank_ic:1};
}
