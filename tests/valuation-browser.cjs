// Real account-asset component with controlled observations; no real data or writes.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const esbuild=require('esbuild'),postcss=require('postcss'),tailwind=require('tailwindcss'),ts=require('typescript');
const {chromium}=require('@playwright/test');
const root=path.resolve(__dirname,'..');
(async()=>{
 const fixture=`import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import HoldingsView from '@/components/views/HoldingsView';import FireView from '@/components/views/FireView';import IndexTicker from '@/components/IndexTicker';import {accountHoldingPrice} from '@/lib/accountCash';
 const records=[{id:'usd',market:'US',code:'AAPL',name:'Synthetic USD',qty:10,cost:20,price:25,group:'Synthetic',accountMarket:'US'}, {id:'cny',market:'CN',code:'600000',name:'Synthetic CNY',qty:5,cost:15,price:location.search.includes('missing=1')?0:20,group:'Synthetic',accountMarket:'CN'}];
 const editingFixture=location.search.includes('editFlow');
 const planYear=Number(new Intl.DateTimeFormat('en-US',{year:'numeric',timeZone:'Asia/Shanghai'}).format(new Date()));
 const seededEditPlan={baseCurrency:'CNY',fireTargetBase:14000,annualExpense:7000,currentInput:'7000',originalInput:'3500',passiveInput:'700',yearsInput:'4',tableRows:[{year:planYear+2,original:'3500',current:'7000',extra:'700',profit:'2800',rate:'25',target:'14000',progress:'50'}]};
 const saved=editingFixture?JSON.parse(sessionStorage.getItem('test.saved-edit-plan')||'null'):null;
 window.fixtureRates=editingFixture?{USD:1,CNY:7}:{USD:1};window.planWrites=0;window.planRevision=saved?.revision??3;window.receiptReads=0;
 window.fetch=async(input,init={})=>{
   const url=String(input);
   if(init.method&&init.method!=='GET'){
     if(url==='/api/fire-settings'){
       window.planWrites++;const body=JSON.parse(init.body);
       if(init.headers.get('x-csrf-token')!=='test-binding'||init.headers.get('X-Alcor-Expected-Account')!=='test-owner'||body.expectedRevision!==window.planRevision)return Response.json({error:'规划已变化，请重新读取'},{status:409});
       if(window.slowSave)await new Promise(resolve=>window.releaseSave=resolve);
       window.savedPlan=body;
       window.receipt={revision:++window.planRevision,state:'completed',requestId:body.requestId,assetHistory:[]};
       if(editingFixture)sessionStorage.setItem('test.saved-edit-plan',JSON.stringify({revision:window.planRevision,fire:body.fire}));
       if(window.dropReply){window.dropReply=false;throw new TypeError('response lost');}
       return Response.json(window.receipt);
     }
     return Response.json({});
   }
   if(url.startsWith('/api/fire-settings/operations/')){window.receiptReads++;return Response.json(window.receipt);}
   if(url==='/api/fire-settings')return Response.json({revision:window.planRevision,fire:editingFixture?(saved?.fire??seededEditPlan):{baseCurrency:'CNY',fireTargetBase:12000,additionalField:'retained',tableRows:location.search.includes('oldRows')?[{year:2022,current:25000,target:'40000'}]:undefined}});
   return Response.json(url==='/api/fire/ticker'?{items:[{key:'index',market:'US',secid:'100.DJIA',price:100,source:'controlled',sourceRevision:'fixture',observedAt:'2026-11-12T00:00:00Z'}]}:url==='/api/rates'?{base:'USD',rates:window.fixtureRates,quoted:Object.keys(window.fixtureRates),updatedAt:null}:url.includes('/funds')?{data:{balances:{USD:0,CNY:0}}}:url.includes('/assets')?{assets:[]}:{settings:{}});
 };
 function Harness(){const[collapsed,setCollapsed]=useState(false);return <><header className="app-shell-header"><div className="app-shell-header-inner flex"><div className="app-shell-ticker"><IndexTicker configuration={{items:[{key:'index',label:'示例指数',secid:'100.DJIA',market:'US'}],interval:5}}/></div></div></header><div className="records-app" data-sidebar-collapsed={collapsed}><button onClick={()=>setCollapsed(v=>!v)}>Toggle sidebar</button>{location.search.includes('fire=1')?<FireView csrf="test-binding" ownerId="test-owner" records={records} quotes={{}} livePrice={r=>accountHoldingPrice(r,{})}/>:<HoldingsView records={records} quotes={{}} livePrice={r=>accountHoldingPrice(r,{})} onAddMatch={async()=>{}} onUpdate={async()=>true} onRemove={async()=>{}} groups={[]} markets={['US','CN']} marketLabels={[]} marketOptions={[]} initialFundBalances={{USD:0,CNY:0}} valuationReady={true}/>}</div></>;}createRoot(document.getElementById('root')).render(<Harness/>);`;
 const workspace=`export const useWorkspaceActive=()=>true;export const useWorkspaceSearchParams=()=>new URLSearchParams(location.search);export const useWorkspaceLocationGuard=()=>()=>true;export const useWorkspaceScrollRef=()=>({current:null});export const useWorkspaceState=()=>null;`;
 const js=await esbuild.build({stdin:{contents:fixture,resolveDir:root,loader:'tsx'},bundle:true,write:false,outfile:'valuation.js',jsx:'automatic',alias:{'@':root},define:{'process.env.NODE_ENV':'"production"'},plugins:[{name:'context',setup(b){b.onResolve({filter:/^(?:@\/lib\/workspacePanel|.*\/workspacePanel)$/},()=>({path:'workspace',namespace:'mock'}));b.onResolve({filter:/^next\/navigation$/},()=>({path:'next',namespace:'mock'}));b.onLoad({filter:/.*/,namespace:'mock'},args=>({contents:args.path==='workspace'?workspace:`export const useRouter=()=>({push:()=>{},replace:()=>{},refresh:()=>{}});export const useSearchParams=()=>new URLSearchParams(location.search);export const usePathname=()=>location.pathname;`,loader:'js'}));}}]});
 const mod={exports:{}};new Function('exports','require',ts.transpileModule(fs.readFileSync('tailwind.config.ts','utf8'),{compilerOptions:{module:1}}).outputText)(mod.exports,require);
 const css=await postcss([tailwind({...mod.exports.default,content:[path.join(root,'components/**/*.{tsx,ts}')]})]).process(fs.readFileSync('app/globals.css','utf8'),{from:path.join(root,'app/globals.css')});
 const styled=await esbuild.build({stdin:{contents:css.css,resolveDir:path.join(root,'app'),loader:'css'},bundle:true,write:false,external:['*.woff2','*.woff','*.svg','*.png','*.webp','*.jpg']});
 const server=http.createServer((req,res)=>{if(req.url==='/app.js'){res.setHeader('Content-Type','text/javascript');res.end(js.outputFiles.find(file=>file.path.endsWith('.js')).contents);}else if(req.url==='/app.css'){res.setHeader('Content-Type','text/css');res.end(Buffer.concat([styled.outputFiles[0].contents,...js.outputFiles.filter(file=>file.path.endsWith('.css')).map(file=>file.contents)]));}else{res.setHeader('Content-Type','text/html');res.end('<html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/app.css"><body><main style="max-width:1100px;margin:auto;padding:16px"><div id="root"></div></main><script src="/app.js"></script></body></html>');}});
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));let browser;
 try{
  browser=await chromium.launch({headless:true,executablePath:process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined});
  const page=await browser.newPage({viewport:{width:1280,height:900},reducedMotion:'reduce'});const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const base='http://127.0.0.1:'+server.address().port;
  const card=label=>page.locator('.card').filter({has:page.getByText(label,{exact:true})}).first();
  await page.goto(base+'/?market=US');await page.getByText('Synthetic USD',{exact:true}).waitFor();
  assert((await card('持仓市值').innerText()).includes('250.00'));
  assert((await card('持仓盈亏').innerText()).includes('50.00'));
  assert((await card('当日盈亏').innerText()).includes('—'),'missing daily change is not zero');
  await page.getByText('示例指数',{exact:true}).waitFor();
  await page.waitForFunction(()=>document.querySelector('.ticker-item')?.title.includes('controlled'));
  assert((await page.locator('.ticker-item').getAttribute('title')).includes('2026-11-12T00:00:00Z'));
  assert(await page.evaluate(()=>Object.keys(sessionStorage).some(key=>key.includes('ticker')&&JSON.parse(sessionStorage.getItem(key)).readAt>0)));
  const expanded=await page.locator('.ticker-item').boundingBox();
  await page.getByRole('button',{name:'Toggle sidebar',exact:true}).click();
  const collapsed=await page.locator('.ticker-item').boundingBox();
  assert.equal(Math.round(expanded.x-collapsed.x),176,'left-aligned ticker follows the 240/64 sidebar widths');
  assert.equal(await page.locator('.app-shell-ticker').evaluate(el=>Math.round(el.querySelector('.ticker-item').getBoundingClientRect().left-el.getBoundingClientRect().left)),0,'ticker starts at the content edge');
  await page.goto(base+'/?market=CN');await page.getByText('Synthetic CNY',{exact:true}).waitFor();
  assert((await card('持仓市值').innerText()).includes('100.00'),'native CNY value needs no exchange rate');
  assert((await card('持仓盈亏').innerText()).includes('25.00'));
  await page.goto(base+'/?market=TOTAL');await page.getByText('Synthetic CNY',{exact:true}).waitFor();
  assert((await card('持仓市值').innerText()).includes('—'),'incomplete FX cannot produce a complete cross-currency total');
  assert(!(await card('持仓市值').innerText()).includes('…'),'a completed partial read is not still loading');
  for(const width of [1280,390,320])for(const dark of [false,true]){
   await page.setViewportSize({width,height:900});await page.evaluate(d=>document.documentElement.classList.toggle('dark',d),dark);
   assert(!(await page.locator('body').innerText()).includes('NaN'));
   if(process.env.UI_CAPTURE_DIR){fs.mkdirSync(process.env.UI_CAPTURE_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,`valuation-${width}-${dark?'dark':'light'}.png`),fullPage:true});}
  }
  assert.equal(await page.locator('.holdings-sankey-module').count(),0,'incomplete FX keeps the chart unmounted');
  await page.setViewportSize({width:1280,height:900});
  await page.evaluate(()=>{window.fixtureRates={USD:1,CNY:7};window.dispatchEvent(new Event('fire:rates-updated'));});
  await page.locator('.holdings-pnl-sankey-canvas canvas').first().waitFor({timeout:12000});
  console.log('PASS lazy holdings chart appears after complete FX');
  await page.goto(base+'/?market=CN&missing=1');await page.getByText('Synthetic CNY',{exact:true}).waitFor();assert(!/NaN|Infinity|[+−]—/.test(await page.locator('body').innerText()),'missing mark cells do not render invalid rates or signed placeholders');
  await page.evaluate(()=>{localStorage.setItem('fire:fire-current-ovr','987654');localStorage.setItem('fire:fire-asset-history','[{"amountBase":25,"amountUsd":5,"currency":"CNY","recordedAt":"2020-09-01T00:00:00Z"}]');});
  await page.goto(base+'/?fire=1');await page.getByText('当前资产',{exact:true}).first().waitFor();
  assert(!(await page.locator('body').innerText()).includes('987654'));
  await page.getByText('此浏览器的旧规划',{exact:true}).click();
  const downloaded=page.waitForEvent('download');await page.getByRole('button',{name:'导出本机旧规划'}).click();
  const backup=JSON.parse(fs.readFileSync(await (await downloaded).path(),'utf8'));
  const localPlan=JSON.parse(backup.data.userSettings[0].fire);
  assert.equal(backup.format,'fire-site-backup');assert.equal(localPlan.currentInput,'987654');assert.equal(localPlan.assetHistory[0].amountUsd,5);
  assert.equal(await page.evaluate(()=>localStorage.getItem('fire:fire-current-ovr')),'987654');
  await page.waitForTimeout(900);assert.equal(await page.evaluate(()=>window.planWrites),0,'missing FX must not overwrite a saved FIRE plan');assert(!(await page.locator('body').innerText()).includes('NaN'));assert((await page.locator('body').innerText()).includes('暂无汇率'));
  await page.evaluate(()=>{window.fixtureRates={USD:1,CNY:7};window.dispatchEvent(new Event('fire:rates-updated'));});await page.getByText('¥1,850.00',{exact:true}).first().waitFor();
  await page.getByRole('button',{name:'编辑',exact:true}).click();
  await page.evaluate(()=>window.dropReply=true);
  await page.getByRole('button',{name:'保存',exact:true}).click();
  await page.waitForFunction(()=>window.savedPlan?.expectedRevision===3 && window.receiptReads===1);
  const plan=await page.evaluate(()=>window.savedPlan);
  assert.equal(plan.fire.currentInput,null);assert(!('assetHistory' in plan.fire));assert.equal(plan.fire.additionalField,'retained');
  assert.equal(await page.evaluate(()=>window.planWrites),1);assert(!JSON.stringify(plan).includes('NaN'));

  await page.getByRole('button',{name:'编辑',exact:true}).click();
  await page.evaluate(()=>window.planRevision++);
  await page.getByRole('button',{name:'保存',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'规划已变化'}).waitFor();
  await page.goto(base+'/?fire=1&oldRows=1');
  await page.getByText('已冻结',{exact:true}).first().waitFor();
  assert((await page.locator('tbody').last().innerText()).includes('2022'));
  await page.getByRole('button',{name:'切换显示币种'}).click();
  assert(await page.getByTitle('已保存的历史年份固定了主货币').first().isDisabled());
  await page.goto(base+'/?fire=1&editFlow');
  const metric=label=>page.locator('label').filter({hasText:new RegExp('^'+label+'$')}).locator('..');
  const usd=page.getByRole('button',{name:/USD 美元/});
  const currencyMenu=page.getByRole('button',{name:'切换显示币种'});
  const chooseUsdBase=async()=>{await currencyMenu.click();await usd.locator('..').getByTitle('设为默认/主货币').click();};
  await metric('当前资产').getByText('¥7,000.00',{exact:true}).waitFor();
  await currencyMenu.click();await usd.click();
  assert((await metric('当前资产').innerText()).includes('$1,000.00'));
  assert((await metric('年被动收入').innerText()).includes('$100.00'),'manual passive income follows the display currency');
  await chooseUsdBase();
  assert.equal(await metric('当前资产').locator('input').inputValue(),'1000','changing the base preserves the manual asset value');
  assert.equal(await metric('年支出').locator('input').inputValue(),'1000');
  await page.getByRole('button',{name:'取消',exact:true}).click();
  assert.equal(await page.evaluate(()=>window.planWrites),0);
  assert((await metric('当前资产').innerText()).includes('$1,000.00'),'cancel restores the previous display currency and amount');
  await chooseUsdBase();
  await page.evaluate(()=>window.slowSave=true);
  await page.getByRole('button',{name:'保存',exact:true}).click();
  await page.waitForFunction(()=>typeof window.releaseSave==='function');
  assert(await page.getByRole('button',{name:'取消',exact:true}).isDisabled());
  assert(await metric('年支出').locator('input').isDisabled());
  await page.evaluate(()=>window.releaseSave());
  await page.getByRole('button',{name:'编辑',exact:true}).waitFor();
  const written=await page.evaluate(()=>window.savedPlan);
  assert.equal(written.assetRecord,undefined,'a currency change creates no new historical observation');
  assert.equal(written.fire.baseCurrency,'USD');assert.equal(written.fire.fireTargetBase,2000);
  assert.equal(written.fire.originalInput,'500');assert.equal(written.fire.passiveInput,'100');
  const future=written.fire.tableRows.find(row=>row.extra==='100');
  assert.deepEqual([future.original,future.current,future.profit,future.target,future.rate,future.progress],['500','1000','400','2000','25','50']);
  assert.equal(written.fire.yearsInput,'4');
  await page.reload();await metric('当前资产').getByText('$1,000.00',{exact:true}).waitFor();
  assert((await metric('年被动收入').innerText()).includes('$100.00'));
  const currentYear=Number(new Intl.DateTimeFormat('en-US',{year:'numeric',timeZone:'Asia/Shanghai'}).format(new Date()));
  const currentYearRow=page.locator('.fire-yearly-table tbody tr').filter({has:page.locator('td:first-child').filter({hasText:String(currentYear)})});
  await page.getByRole('button',{name:'编辑',exact:true}).click();
  await currentYearRow.locator('td').nth(4).locator('input').fill('1400');
  assert.equal(await metric('当前资产').locator('input').inputValue(),'1400','this-year and summary editors use one draft');
  await metric('当前资产').locator('input').fill('1500');
  assert.equal(await currentYearRow.locator('td').nth(4).locator('input').inputValue(),'1500');
  await page.getByRole('button',{name:'取消',exact:true}).click();
  assert.equal(await page.evaluate(()=>window.planWrites),0);
  assert((await metric('当前资产').innerText()).includes('$1,000.00'));
  await page.getByRole('button',{name:'编辑',exact:true}).click();
  await currentYearRow.locator('td').nth(4).locator('input').fill('1600');
  await page.getByRole('button',{name:'保存',exact:true}).click();
  await page.getByRole('button',{name:'编辑',exact:true}).waitFor();
  const fromTable=await page.evaluate(()=>window.savedPlan);
  assert.deepEqual(fromTable.assetRecord,{currency:'USD',amountBase:1600,amountUsd:1600});
  assert.equal(fromTable.fire.tableRows.find(row=>row.year===currentYear).current,'1600');
  await page.reload();await metric('当前资产').getByText('$1,600.00',{exact:true}).waitFor();
  assert.deepEqual(errors,[]);console.log('PASS native USD/CNY values, unavailable daily observations/FX totals, settled loading, 320/390/1280 dark/light rendering, local-only legacy backup, frozen plan currency, idempotent save receipt, revision conflict, display/base currency changes, edit cancellation, in-flight controls, annual amounts and persisted observations');
 }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1;});
