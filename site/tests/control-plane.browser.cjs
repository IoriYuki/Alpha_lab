// Local built-site test. Install Playwright's Chromium or set ALPHA_BROWSER_EXECUTABLE.
(async()=>{
  const {chromium} = await import('playwright');
  const {default:assert} = await import('node:assert/strict');
  const fs = await import('node:fs');
  const path = await import('node:path');
  const base='http://127.0.0.1:4173';
  const out=path.resolve('.sites-runtime/integration-test');fs.mkdirSync(out,{recursive:true});
  const snapshot=fs.readFileSync(process.env.ALPHA_SNAPSHOT_FILE || path.resolve('examples/control-plane/snapshot.synthetic.json'),'utf8');
  const fixture=path.join(out,'snapshot.json');fs.writeFileSync(fixture,snapshot);
  const browser=await chromium.launch({headless:true, chromiumSandbox:true, ...(process.env.ALPHA_BROWSER_EXECUTABLE ? {executablePath:process.env.ALPHA_BROWSER_EXECUTABLE} : {})});
  try {
    const context=await browser.newContext({viewport:{width:1280,height:900}});
    const page=await context.newPage(); const requests=[]; const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await context.route('**/*',async route=>{
      const req=route.request(); const url=new URL(req.url());
      if(url.origin!==base) return route.abort();
      requests.push({path:url.pathname,method:req.method()});
      return route.continue();
    });
    await page.goto(base+'/control-plane');
    await page.getByTestId('connection-state').filter({hasText:'未连接'}).waitFor();
    assert.equal(await page.getByTestId('control-task').count(),0);
    await page.getByRole('button',{name:'读取实时控制面'}).click();
    await page.getByRole('link',{name:'使用 ChatGPT 登录'}).waitFor();
    assert.match(await page.getByRole('alert').textContent(),/登录/);
    // Synthetic local dispatch headers only. No remote auth or production access.
    await context.setExtraHTTPHeaders({'oai-authenticated-user-id':'synthetic-browser-user',
      'oai-authenticated-user-email':'synthetic@example.invalid'});
    await page.getByRole('button',{name:'读取实时控制面'}).click();
    await page.getByRole('alert').filter({hasText:'实时服务尚未配置'}).waitFor();
    await page.getByLabel('导入合成快照').setInputFiles(fixture);
    await page.getByTestId('control-task').nth(5).waitFor();
    assert.equal(await page.getByTestId('control-task').count(),6);
    assert.deepEqual(await page.getByLabel('筛选角色').locator('option').allTextContents(),
      ['全部角色','研究（researcher）','架构（architect）','审查（reviewer）','实现（implementer）','验证（validator）','量化（quant）']);
    await page.getByLabel('筛选角色').selectOption('quant');
    assert.equal(await page.getByTestId('control-task').count(),1);
    await page.getByText('查看合成结果与校验和').click();
    assert.match(await page.locator('pre').textContent(),/2.5/);
    await page.getByLabel('筛选角色').selectOption('all');
    await page.screenshot({path:path.join(out,'control-plane-desktop.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),true);
    await page.screenshot({path:path.join(out,'control-plane-mobile.png'),fullPage:true});
    await page.getByRole('button',{name:'清除快照'}).click();
    assert.equal(await page.getByTestId('control-task').count(),0);
    await page.getByLabel('导入合成快照').setInputFiles({name:'bad.json',mimeType:'application/json',buffer:Buffer.from('{}')});
    await page.getByRole('alert').waitFor();
    assert.equal(await page.getByTestId('control-task').count(),0);
    // Browser reload must not silently keep or auto-import a previous snapshot.
    await page.getByLabel('导入合成快照').setInputFiles(fixture);
    await page.getByTestId('control-task').nth(5).waitFor();
    await page.reload();await page.getByTestId('connection-state').filter({hasText:'未连接'}).waitFor();
    const write=await context.request.post(base+'/api/control-plane',{data:{action:'approve'}});
    assert.equal(write.status(),405);
    assert.equal(requests.filter(r=>r.path==='/api/lab').length,0);
    assert.deepEqual(errors,[]);
    const result={provenance:'RECONSTRUCTED_FROM_CHAT',scope:'LOCAL_SYNTHETIC_BROWSER',passed:true,
      checks:['anonymous401','unconfigured503','import-six-roles','responsibility-role-options','role-filter','result-details','clear','invalid-file',
        'reload-clears-state','mobile-no-overflow','write405','no-lab-requests','no-page-errors'],
      lab_requests:0,site_deployed:false};
    fs.writeFileSync(path.join(out,'browser-result.json'),JSON.stringify(result,null,2)+'\n');
    console.log(JSON.stringify(result,null,2));
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
