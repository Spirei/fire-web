// Real account-asset component with controlled observations; no real data or financial writes.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const esbuild=require('esbuild'),postcss=require('postcss'),tailwind=require('tailwindcss'),ts=require('typescript');
const {chromium}=require('@playwright/test');
const root=path.resolve(__dirname,'..');
(async()=>{
 const fixture=`import React,{useState,useCallback} from 'react';import {createRoot} from 'react-dom/client';import QuotesView from '@/components/views/QuotesView';import FxConverter from '@/components/FxConverter';import AssetPnlAnalysis from '@/components/AssetPnlAnalysis';import AssetAnalysisView from '@/components/views/AssetAnalysisView';import {FUND_CURRENCIES} from '@/lib/fundCurrencies';import {quoteInstrumentKey} from '@/lib/quoteBatches';import {intradayCacheKey} from '@/lib/intradayCache';import {useInvestmentDirectoryPages} from '@/lib/useInvestmentDirectoryPages';import OrderHistory from '@/components/OrderHistory';import InvestmentSnapshotHoldings from '@/components/InvestmentSnapshotHoldings';import InvestmentDataManager from '@/components/InvestmentDataManager';import DataManagementView from '@/components/views/DataManagementView';
 window.chartReads=0;window.rateReads=0;window.reads=0;window.investmentReads=[];window.writes=0;window.writePaths=[];window.fundFailure=true;window.chartMode='ready';window.rateMode='ready';window.fixtureRates={USD:1};window.owner='owner-uuid';
 const record={id:'row-uuid',market:'HK',code:'00700',name:'Synthetic Holding',qty:10,cost:10,price:20,type:'holdings',watchlist:true,group:'Synthetic',updatedAt:'2026-10-01T00:00:00Z'};
 const order={id:'archive-fill',orderNo:'1000000042',recordId:'aapl',market:'US',code:'AAPL',name:'Daily Archive Apple Class A Fund',side:'buy',status:'filled',qty:10,price:15.0068,amount:150.068,fees:1,currency:'USD',settlementCurrency:'USD',settlementAmount:151.068,positionQtyBefore:0,positionQtyAfter:10,broker:'示例券商',createdAt:'2026-11-13T16:00:00Z',tradedAt:'2026-11-13T16:00:00Z',executionModel:'app_native_ledger',apiManaged:true,actualFeeKnown:true,orderType:'limit',orderPrice:15.0068,executedPrice:15.0068,filledQty:10,orderActivity:[{id:'fill',kind:'filled',timestamp:'2026-11-13T16:00:00Z',quantity:10,price:15.0068}]};
 window.archiveOrder=order;
 Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.snapshotCopy=text;}}});
 const positions=[...Array.from({length:24},(_,i)=>({recordId:'fixture-'+i,market:'US',code:'TEST'+i,name:'Synthetic Holding '+i,quantity:'1',cost:'10',value:'10',close:{value:'10',currency:'USD'}})),
  {recordId:'aapl',market:'US',code:'AAPL',name:'Daily Archive Apple Class A Fund',quantity:'10',cost:'15',value:'200',close:{value:'20',currency:'USD'}}];
 const chart={date:'2026-11-12',source:'controlled',points:[{time:'09:30',price:10},{time:'09:31',price:15}]};
 localStorage.setItem(intradayCacheKey(window.owner),JSON.stringify({version:2,owner:'another-account',entries:{'row-uuid':{instrument:quoteInstrumentKey(record),chart,readAt:Date.now()}}}));
 window.fetch=async(input,init={})=>{window.reads++;const url=String(input);if(url.startsWith("/api/fire/snapshot-position-orders?")||url.startsWith("/api/personal-data-transfer/")||url.startsWith("/api/v1/orders?"))window.investmentReads.push(url);if(init.method==='POST'&&['/api/v1/portfolio-series/prepare','/api/kline/prepare'].includes(url))return Response.json({error:'history preparation is not available in this fixture'},{status:405});if(init.method&&init.method!=='GET'&&!['/api/charts','/api/quotes'].includes(url)){window.writes++;window.writePaths.push(url);return Response.json({error:'test has no financial writes'},{status:405});}
 if(url==='/api/charts'){window.chartReads++;const mode=window.chartMode;if(mode==='hold')return await new Promise(resolve=>window.releaseChart=()=>resolve(Response.json({charts:{'row-uuid':chart}})));if(mode==='denied')return Response.json({error:'已撤销'},{status:403});return Response.json({charts:mode==='empty'?{}:{'row-uuid':chart}});}
 if(url==='/api/quotes')return Response.json({quotes:{}});
 if(url==='/api/rates'){window.rateReads++;const data={base:'USD',rates:window.fixtureRates,quoted:Object.keys(window.fixtureRates),updatedAt:null};if(window.rateMode==='hold')return new Promise(resolve=>window.releaseRates=()=>{window.releaseRates=null;resolve(Response.json(data));});if(window.rateMode==='failed')return Response.json({message:'汇率服务暂时不可用'},{status:503});return Response.json(data);}
 if(url.includes('/funds')){if(window.fundFailure)return Response.json({message:'资金暂时无法读取'},{status:503});const balances=Object.fromEntries(FUND_CURRENCIES.map(c=>[c,c==='USD'?null:0]));const data={balances,cardCash:{USD:0},summaries:Object.fromEntries(FUND_CURRENCIES.map(c=>[c,{openingAsset:0,cashNetFlow:0,stockNetFlow:0,otherNetFlow:0}])),transactions:[],pagination:{total:0}};return Response.json(url==='/api/fire/funds'?{...data,exactBalances:{USD:'50.000000000000001'}}:{code:0,data});}
 if(url.startsWith('/api/fire/snapshot-position-orders?')){const headers=new Headers(init.headers);if(headers.get('X-Alcor-Expected-Account')!==window.owner||headers.get('X-CSRF-Token')!=='fixture-binding')return Response.json({detail:'请先登录'},{status:401});return Response.json({orders:[window.archiveOrder],coverage:{truncated:false,unknownDates:0}});}
 if(url.startsWith('/api/v1/orders?')){const owner=new Headers(init.headers).get('X-Alcor-Expected-Account');if(owner!==window.owner)return Response.json({message:'账号已变化'},{status:403});const reviewed=url.includes('includeReviewedHistory=1')?window.reviewedStatementOrders??[]:[];const orders=[window.archiveOrder,...(window.extraArchiveOrders??[]),...reviewed];if(url.includes('download=json'))return Response.json({schema:1,orders},{headers:{'content-disposition':'attachment; filename="fire-orders.json"'}});return Response.json({code:0,data:{orders,coverage:{truncated:false}}});}
 if(url.startsWith('/api/personal-data-transfer/daily-results')){
  const params=new URL(url,location.origin).searchParams;
  const preciseAmounts={pnl:'5.123412341234123412341234123412341234123412341234123412341234123412341234',equity:'200.987654321987654321',priorEquity:'195.864242073645313297',externalFlow:'0'};
  const day={day:'2026-11-13',revision:1,state:'complete',...preciseAmounts,currency:'USD'};
  if(params.get('day')==='2026-10-31')return Response.json({day:'2026-10-31',equity:'100',positions:[]});
  if(params.has('day')&&window.denyFile)return new Promise(resolve=>{
    window.releaseDeniedFile=()=>resolve(Response.json({error:'此快照的权限已变更'},{status:409}));
  });
  if(params.has('day'))return Response.json({...day,...(params.get('report')==='true'?{pnl:'5.12',equity:'200.99',priorEquity:'195.86',externalFlow:'0.00',summaryAmountDecimals:2}:{}),cutoff:'2026-11-14T00:00:00Z',capturedAt:'2026-11-14T00:30:00Z',revisions:[1],positions,cashPostings:[],cashOpenings:[],fx:{HKD:{rate:params.get('report')==='true'?'7.81234568':'7.81234567891234567891234567891234567891234567891234',basis:'native_per_usd'}},verifiedPositionDailyRows:[{recordId:'aapl',currency:'USD',profit:'5.12',capital:'195.88'}],missing:[{reason:'unattributed_position_change',recordId:'fixture-1'}]});
  if(params.get('kind')==='simulated')return Response.json({items:[],next:null});
  if(params.has('folders'))return Response.json({items:params.has('year')?[{year:2026,month:11,count:1}]:[{year:2026,count:1}],next:null});
  if(params.has('month'))return Response.json({items:[day],next:null});
  return Response.json(params.has('before')?{items:[{...day,day:'2026-11-12',pnl:null,state:'partial'}],next:null}:{items:[day],next:day.day});
 }
 if(url.startsWith('/api/personal-data-transfer/records')){
  const params=new URL(url,location.origin).searchParams;
  const position={id:'aapl',type:'position',at:'2026-11-13T16:00:00Z',data:{name:'Apple Position',code:'AAPL',market:'US',qty:'10.125',cost:'15.0068'}};
  const deposit={id:'fixture-deposit',type:'cash',at:'2026-11-13T16:00:00Z',data:{kind:'external_deposit',amount:'25.00000001',currency:'USD'}};
  const native={id:'fixture-native',type:'nativeCash',at:'2026-11-12T16:00:00Z',data:{revision:'2',event:{kind:'trade',cash:[{currency:'USD',balanceBefore:'25.00000001',balanceAfter:'0'},{currency:'HKD',brokerAccountId:'fixture-broker',balanceBefore:null,balanceAfter:'-12.3456789'}]}}};
  const moreFunds=window.longFunds?Array.from({length:20},(_,i)=>({...deposit,id:'extra-cash-'+i,data:{...deposit.data,amount:String(100+i)}})):[];
  if(params.has('id')){const row=[position,deposit,native,...moreFunds].find(item=>item.id===params.get('id'));return row?Response.json({...row,links:[]}):Response.json({error:'没有这条记录'},{status:404});}
  if(params.get('section')==='positions')return Response.json({items:params.has('groupBy')?[{market:'US',count:1}]:[position],next:null});
  if(params.get('section')==='funds')return Response.json({items:[deposit,native,...moreFunds],next:null});
  return Response.json({items:[],next:null});
 }
 if(url.includes('/portfolio-series'))return Response.json({closes:{'row-uuid':[{d:'2026-10-01',c:10},{d:'2026-10-02',c:20}]},orders:[],days:330,at:Date.now()});
 if(url.includes('/kline/full'))return Response.json({items:[]});
 if(url.includes('/watch-groups'))return Response.json({groups:[],revision:0,initialized:false});
 if(url.includes('/settings'))return Response.json({settings:{}});
 if(url.includes('/assets'))return Response.json({assets:[]});
 if(url==='/api/records')return Response.json([record]);return Response.json({code:0,data:[],items:[]});};
 function Directory(){
   const [foreground,setForeground]=useState(true);
   const [stamp,setStamp]=useState(0);
   window.showDirectory=setForeground;
   window.expireDirectory=()=>window.dispatchEvent(new Event('fire:records-updated'));
   const read=useCallback(async ()=>{
     if(window.directoryDenied) throw Object.assign(new Error('账号已变化'),{status:403});
     if(!window.directoryHold)return '2026';
     return new Promise(resolve=>window.releaseDirectory=()=>resolve('2027'));
   },[]);
   const {page,error}=useInvestmentDirectoryPages({path:'/daily-results?folders=true',foreground,read,resetPage:useCallback(()=>setStamp(v=>v+1),[])});
   return <div hidden={!foreground} data-attempt={stamp}>{error||page||'正在读取文件列表'}</div>;
 }
 function Snapshots() {
  const [activity,setActivity]=useState([{id:'fill',timestamp:'2026-11-13T12:02:56Z',quantity:150,price:11,kind:'filled'}]);
  window.appendRevision=()=>setActivity(current=>[{id:'edit',timestamp:'2026-11-14T15:00:00Z',tradeTime:'2026-11-13T20:00:00Z',quantity:125,price:11.25,kind:'amended'},...current]);
  return <><OrderHistory order={{market:'US',orderActivity:activity}}/><InvestmentSnapshotHoldings
    positions={[
      {recordId:'aapl', market:'US', name:'示例苹果', code:'AAPL', quantity:'10', cost:'12.25', value:'200.765127', close:{value:'20',currency:'USD',tradeDay:'2026-11-13',source:'controlled'}},
      {recordId:'amzn', market:'US', name:'示例亚马逊', code:'AMZN', quantity:'2', cost:'10', value:'60', close:{value:'30',currency:'USD'}},
      {recordId:'hk', market:'HK', name:'示例港股', code:'00700', quantity:'10', cost:'12', value:'240.111', close:{value:'24',currency:'HKD'}},
      {recordId:'connect', market:'HK', name:'示例港股通', code:'00700', quantity:'10', cost:'12', value:'120.239', close:{value:'12',currency:'HKD'}},
    ]}
    stockConnectRecordIds={['connect']}
    calendar={{rows:[{recordId:'aapl',market:'US',currency:'USD',profit:'5',capital:'100'}]}} onOpen={id=>window.openedSnapshotRecord=id} onProfit={id=>window.openedProfitRecord=id}/></>;
 }
 function Harness(){const[rows,setRows]=useState([record]);window.changeCode=()=>setRows([{...record,code:'00005'}]);window.changeOwner=()=>setRows([{...record,name:'Changed'}]);const onAdd=useCallback(async()=>true,[]);return <div className="records-app"><div className="records-content"><div className="tab-panel" data-workspace={location.search.includes('datawidth')?'data-management':'assets'}>{location.search.includes('datawidth')?<DataManagementView ownerId={window.owner} sessionCsrf="fixture-binding" admin={false} recordsCount={0} onExport={onAdd}/>:location.search.includes('dailyfile')?<InvestmentDataManager ownerId={window.owner} sessionCsrf="fixture-binding"/>:location.search.includes('snapshots')?<Snapshots/>:location.search.includes('directory')?<Directory/>:location.search.includes('fx')?<FxConverter/>:location.search.includes('dashboard')?<AssetAnalysisView records={rows} quotes={{}} livePrice={r=>r.price} user={{id:window.owner,username:'synthetic',role:'user'}}/>:location.search.includes('pnl')?<AssetPnlAnalysis ownerId={window.owner} initialRecords={rows} initialQuotes={{}}/>:<QuotesView ownerId={window.owner} initialNow={Date.now()} records={rows} quotes={{}} quoteAt="" refreshing={false} refreshQuotes={()=>{}} onAddMatch={onAdd} groups={[]} onToggleWatch={onAdd}/>}</div></div></div>;}createRoot(document.getElementById('root')).render(<Harness/>);`;
 const workspace=`export const useWorkspaceActive=()=>true;export const useWorkspaceSearchParams=()=>new URLSearchParams(location.search);export const useWorkspaceLocationGuard=()=>()=>true;export const useWorkspaceScrollRef=()=>({current:null});export const useWorkspaceState=()=>null;`;
 const js=await esbuild.build({stdin:{contents:fixture,resolveDir:root,loader:'tsx'},bundle:true,write:false,outfile:'fixture.js',jsx:'automatic',alias:{'@':root},define:{'process.env.NODE_ENV':'"production"'},plugins:[{name:'context',setup(b){b.onResolve({filter:/^(?:@\/lib\/workspacePanel|.*\/workspacePanel)$/},()=>({path:'workspace',namespace:'mock'}));b.onResolve({filter:/^next\/navigation$/},()=>({path:'next',namespace:'mock'}));b.onLoad({filter:/.*/,namespace:'mock'},args=>({contents:args.path==='workspace'?workspace:`export const useRouter=()=>({push:()=>{},replace:()=>{},refresh:()=>{}});export const useSearchParams=()=>new URLSearchParams(location.search);export const usePathname=()=>location.pathname;`,loader:'js'}));}}]});
 const mod={exports:{}};new Function('exports','require',ts.transpileModule(fs.readFileSync('tailwind.config.ts','utf8'),{compilerOptions:{module:1}}).outputText)(mod.exports,require);
 const css=await postcss([tailwind({...mod.exports.default,content:[path.join(root,'components/**/*.{tsx,ts}')]})]).process(fs.readFileSync('app/globals.css','utf8')+'\n'+fs.readFileSync('styles/palettes.css','utf8')+'\n'+fs.readFileSync('styles/capsules.css','utf8'),{from:path.join(root,'app/globals.css')});
 const paletteModule={exports:{}};
 new Function('exports',ts.transpileModule(fs.readFileSync('lib/palettes.ts','utf8'),{compilerOptions:{module:1}}).outputText)(paletteModule.exports);
 const paletteCss=Object.entries(paletteModule.exports.paletteVariables('meta')).map(([key,value])=>key+':'+value).join(';');
 const styled=await esbuild.build({stdin:{contents:css.css,resolveDir:path.join(root,'app'),loader:'css'},bundle:true,write:false,external:['*.woff2','*.woff','*.svg','*.png','*.webp','*.jpg']});
 const server=http.createServer((req,res)=>{if(req.url==='/app.js'){res.setHeader('Content-Type','text/javascript');res.end(js.outputFiles.find(file=>file.path.endsWith('.js')).contents);}else if(req.url==='/app.css'){res.setHeader('Content-Type','text/css');res.end(styled.outputFiles[0].text+'\n'+(js.outputFiles.find(file=>file.path.endsWith('.css'))?.text??''));}else{res.setHeader('Content-Type','text/html');res.end('<html data-palette="meta" data-platform-align="left" style="--platform-content-width:960px;'+paletteCss+'"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/app.css"><body><main style="width:100%;padding:16px"><div id="root"></div></main><script src="/app.js"></script></body></html>');}});
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));let browser;
 try{
  browser=await chromium.launch({headless:true,executablePath:process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':undefined});
  const page=await browser.newPage({viewport:{width:1280,height:900},reducedMotion:'reduce'});const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const base='http://127.0.0.1:'+server.address().port;
  await page.goto(base+'/?snapshots');
  await page.getByText('已成交',{exact:true}).waitFor();
  await page.evaluate(()=>window.appendRevision());
  await page.getByText('已修改',{exact:true}).waitFor();
  assert((await page.getByRole('table').first().innerText()).includes('07:02:56 美东'));
  assert((await page.getByRole('table').first().innerText()).includes('11.2500'));
  assert((await page.getByRole('table').first().innerText()).includes('成交于 2026/11/13'));
  assert((await page.getByRole('row').filter({hasText:'示例苹果'}).innerText()).includes('+5.00%'));
  assert((await page.getByRole('row').filter({hasText:'示例亚马逊'}).innerText()).includes('待核对'));
  assert(await page.getByText('260.77 USD',{exact:true}).isVisible(), 'market heading rounds monetary totals to cents');
  assert(await page.getByText('120.24 HKD',{exact:true}).isVisible());
  assert.equal(await page.getByRole('table',{name:'港股通持仓'}).getByText('示例港股通',{exact:true}).count(),1);
  assert.equal(await page.getByRole('table',{name:'港股持仓'}).getByText('示例港股',{exact:true}).count(),1);
  const usHoldings=page.getByRole('table',{name:'美股持仓'});
  await usHoldings.getByRole('button',{name:'市值/数量',exact:true}).click();
  assert.equal(await usHoldings.getByRole('columnheader',{name:'市值/数量'}).getAttribute('aria-sort'),'descending');
  await page.getByRole('button',{name:/示例苹果/}).click();
  await page.getByRole('button',{name:'盈亏',exact:true}).click();
  assert.equal(await page.evaluate(()=>window.openedProfitRecord),'aapl');
  await page.getByRole('button',{name:'查看持仓记录'}).click();
  assert.equal(await page.evaluate(()=>window.openedSnapshotRecord),'aapl');
  for(const width of [1280,390,320])for(const dark of [false,true]){
   await page.setViewportSize({width,height:900});await page.evaluate(d=>document.documentElement.classList.toggle('dark',d),dark);
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'order history and holdings fit the viewport');
   if(dark){
    const ink=el=>getComputedStyle(el).color;
    assert.equal(await page.getByRole('heading',{name:'持仓分布',exact:true}).evaluate(ink),'rgb(237, 241, 246)');
    assert.equal(await page.getByRole('button',{name:/示例苹果/}).evaluate(ink),'rgb(237, 241, 246)');
    assert.equal(await page.getByRole('cell').filter({hasText:'200.77'}).evaluate(ink),'rgb(237, 241, 246)');
   }
   if(process.env.UI_CAPTURE_DIR && width===390 && dark){
    fs.mkdirSync(process.env.UI_CAPTURE_DIR,{recursive:true});
    await page.getByRole('region',{name:'日终持仓分布'}).screenshot({path:path.join(process.env.UI_CAPTURE_DIR,'snapshot-holdings-dark.png')});
   }
  }
  await page.setViewportSize({width:1280,height:900});
  await page.setViewportSize({width:390,height:680});
  await page.goto(base+'/?dailyfile');
  const dailyQuery=page.getByRole('region',{name:'盈亏查询'});
  await dailyQuery.getByRole('button',{name:/2026-11-13/}).waitFor();
  assert.match(await dailyQuery.getByRole('button',{name:/2026-11-13/}).innerText(),/\+5\.12\s+USD/);
  assert.deepEqual(await page.evaluate(()=>window.investmentReads),['/api/personal-data-transfer/daily-results?kind=real'],'first paint loads the flat daily query only');
  if(process.env.UI_CAPTURE_DIR)await dailyQuery.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,'daily-query.png')});
  await dailyQuery.getByRole('button',{name:'下一页'}).click();
  await dailyQuery.getByRole('button',{name:/2026-11-12.*待补依据/}).waitFor();
  assert(await dailyQuery.evaluate(el=>document.activeElement===el),'paging focuses the query results');
  await page.getByRole('button',{name:'文件目录',exact:true}).click();
  await page.getByRole('button',{name:/2026 年/}).waitFor();
  await page.getByRole('button',{name:'盈亏查询',exact:true}).click();
  await dailyQuery.getByRole('button',{name:'第 2 页',exact:true}).waitFor();
  await dailyQuery.getByRole('button',{name:/2026-11-12.*待补依据/}).waitFor();
  await dailyQuery.getByRole('navigation',{name:'查询结果分页'}).getByText(/共 2 页/).waitFor();
  await dailyQuery.getByLabel('跳转页码').fill('1');
  await dailyQuery.getByLabel('跳转页码').press('Enter');
  await dailyQuery.getByRole('button',{name:/2026-11-13/}).click();
  await page.getByRole('heading',{name:/2026-11-13/}).waitFor();
  await page.getByRole('button',{name:'返回列表',exact:true}).click();
  await dailyQuery.getByRole('button',{name:'账户类型'}).click();
  await page.getByRole('option',{name:'模拟账户'}).click();
  await dailyQuery.getByText('暂无已保存的日终快照').waitFor();
  await dailyQuery.getByRole('button',{name:'账户类型'}).click();
  await page.getByRole('option',{name:'真实账户'}).click();
  await page.getByRole('button',{name:'文件目录',exact:true}).click();
  const yearFolder=page.getByRole('button',{name:/2026 年/});
  await yearFolder.waitFor();
  await page.waitForTimeout(400);
  assert.equal(await page.evaluate(()=>window.investmentReads.filter(url=>url.includes('kind=real&folders=true')).length),1,'the directory loads when opened');
  await yearFolder.hover();
  await page.waitForFunction(()=>window.investmentReads.some(url=>url.includes('folders=true&year=2026')));
  await yearFolder.click();
  await page.getByRole('button',{name:/11 月/}).click();
  const archiveFile=page.getByRole('button',{name:/20261113.json/});
  await archiveFile.getByText('5.12',{exact:true}).waitFor();
  const fileReads=()=>page.evaluate(()=>window.investmentReads.filter(url=>url.includes('day=2026-11-13&revision=1')).length);
  await archiveFile.click();
  await page.getByRole('button',{name:/Daily Archive Apple/}).waitFor();
  for(const amount of ['5.12','200.99','195.86','0.00']) {
    await page.getByText(amount,{exact:true}).filter({visible:true}).first().waitFor();
  }
  assert.equal(await page.evaluate(()=>window.investmentReads.filter(url=>url.includes('folders=true&year=2026')).length),1,'opening a warmed directory shares its GET');
  assert.equal(await fileReads(),1);
  await page.getByRole('button',{name:'返回列表',exact:true}).click();
  await archiveFile.click();
  await page.getByRole('button',{name:/Daily Archive Apple/}).waitFor();
  assert.equal(await fileReads(),1,'reopening a recent file uses the same response');
  assert.equal(await page.getByText('读取文件…',{exact:true}).count(),0);
  const gains = page.getByRole('region',{name:'日终持仓分布'});
  assert.match(await gains.getByRole('row').filter({hasText:'Daily Archive Apple'}).innerText(),/\+5\.12/);
  await gains.getByRole('row').filter({hasText:'Synthetic Holding 1'}).first().getByText('待核对',{exact:true}).waitFor();
  assert.equal(await page.getByLabel('JSON 文件内容').count(),0);
  assert.equal(await page.getByRole('navigation',{name:'文件视图'}).evaluate(nav=>getComputedStyle(nav.parentElement).marginBottom),'15px');
  await page.getByRole('button',{name:'快照 JSON',exact:true}).click();
  await page.getByLabel('JSON 文件内容').waitFor();
  assert((await page.getByLabel('JSON 文件内容').textContent()).includes('"recordId": "fixture-0"'));
  const rawSnapshot=await page.getByLabel('JSON 文件内容').textContent();
  assert(rawSnapshot.includes('"pnl": "5.12"') && rawSnapshot.includes('"equity": "200.99"'));
  assert(rawSnapshot.includes('"priorEquity": "195.86"') && rawSnapshot.includes('"externalFlow": "0.00"'));
  assert(!rawSnapshot.includes('1234123412341234'));
  assert(!rawSnapshot.includes('verifiedPositionDailyRows'));
  await page.getByRole('button',{name:'复制 JSON',exact:true}).click();
  await page.waitForFunction(()=>!!window.snapshotCopy);
  assert.equal(await page.evaluate(()=>JSON.parse(window.snapshotCopy).priorEquity),'195.86');
  assert.equal(await page.evaluate(()=>JSON.parse(window.snapshotCopy).fx.HKD.rate),'7.81234568');
  assert(await page.evaluate(()=>window.investmentReads.some(url=>url.includes('day=2026-11-13&revision=1&report=true'))));
  await page.getByRole('button',{name:'持仓视图',exact:true}).click();
  await page.getByRole('button',{name:/Daily Archive Apple/}).click();
  const profitTrigger=page.getByRole('button',{name:'盈亏',exact:true});
  await profitTrigger.scrollIntoViewIfNeeded();
  const mobilePosition=await page.evaluate(()=>scrollY);
  assert(mobilePosition>800,'fixture reaches a holding well below the fold');
  await profitTrigger.click();
  const profit=page.getByRole('region',{name:'个股盈亏详情'});
  const profitBack=profit.getByRole('button',{name:'返回持仓视图'});
  const positionTitle=profit.getByRole('heading',{name:/Daily Archive Apple Class A Fund AAPL/});
  await positionTitle.waitFor();
  assert(await positionTitle.evaluate(el=>el===document.activeElement),'opening the P&L focuses the title');
  assert(await profitBack.evaluate(el=>{const box=el.getBoundingClientRect();return box.top>=0&&box.bottom<=innerHeight;}),'opening from a lower holding shows the P&L header');
  await profit.getByRole('heading',{name:'累计盈亏 (USD)'}).waitFor();
  assert.equal(await profit.getByText('请先登录',{exact:true}).count(),0);
  assert.equal(await page.evaluate(()=>window.investmentReads.filter(url=>url.includes('snapshot-position-orders?recordId=aapl')).length),1);
  await profit.getByText('+48.93',{exact:true}).first().waitFor();
  assert(await profit.getByRole('row').filter({hasText:'买入费用'}).isVisible());
  assert(await profit.getByText('15.0068',{exact:true}).isVisible(),'fractional prices retain their recorded precision');
  await profit.getByRole('button',{name:'本月',exact:true}).click();
  await profit.getByText('+48.93',{exact:true}).first().waitFor();
  await profit.getByRole('button',{name:'自定义起始日期'}).click();
  await profit.getByLabel('开始日期').fill('2026-11-13');
  await profit.getByText('待核对',{exact:true}).waitFor();
  await profit.getByRole('button',{name:'全部',exact:true}).click();
  await profit.getByText('+48.93',{exact:true}).first().waitFor();
  for(const width of [390,320]){
   await page.setViewportSize({width,height:680});
   await page.evaluate(()=>document.documentElement.classList.add('dark'));
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'P&L fits mobile');
   assert.equal(await profit.locator('strong').evaluate(el=>getComputedStyle(el).color),'rgb(255, 117, 77)');
   assert(await positionTitle.getByText('AAPL',{exact:true}).evaluate(el=>el.scrollWidth<=el.clientWidth&&el.getBoundingClientRect().right<=el.parentElement.getBoundingClientRect().right),'long title leaves the symbol visible');
   assert.equal(await profit.getByRole('button',{name:'返回持仓视图'}).evaluate(el=>getComputedStyle(el).borderRadius),'50%');
   if(process.env.UI_CAPTURE_DIR && width===390){
    await page.setViewportSize({width,height:980});
    await profit.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,'snapshot-profit-dark.png')});
   }
  }
  await page.setViewportSize({width:390,height:680});
  await profitBack.click();
  await profitTrigger.waitFor();
  assert(await profitTrigger.evaluate(el=>el===document.activeElement),'returning focuses the same holding action');
  assert(Math.abs((await page.evaluate(()=>scrollY))-mobilePosition)<=2,'returning restores the document scroll');
  await page.setViewportSize({width:1280,height:660});
  await profitTrigger.scrollIntoViewIfNeeded();
  const desktopScroller=page.locator('.records-content');
  const desktopPosition=await desktopScroller.evaluate(el=>el.scrollTop);
  assert(desktopPosition>800,'desktop fixture scrolls its workspace');
  await profitTrigger.click();
  assert(await profit.evaluate(el=>Math.abs(el.getBoundingClientRect().left-el.parentElement.getBoundingClientRect().left)<=1
    && Math.abs(el.getBoundingClientRect().right-el.parentElement.getBoundingClientRect().right)<=1),'desktop P&L aligns with the preview');
  await profitBack.click();
  await profitTrigger.waitFor();
  assert(Math.abs((await desktopScroller.evaluate(el=>el.scrollTop))-desktopPosition)<=2,'returning restores workspace scroll');
  await page.getByRole('button',{name:'快照 JSON',exact:true}).click();
  assert.equal(await page.getByLabel('JSON 文件内容').textContent(),rawSnapshot,'visual drill-down leaves the original JSON byte-for-byte unchanged');
  await page.evaluate(()=>{window.denyFile=true;window.dispatchEvent(new Event('fire:records-updated'));});
  await page.waitForFunction(()=>typeof window.releaseDeniedFile==='function');
  assert.equal(await page.getByLabel('JSON 文件内容').textContent(),rawSnapshot,'a pending recheck keeps the existing preview visible');
  await page.evaluate(()=>window.releaseDeniedFile());
  await page.getByRole('alert').filter({hasText:'此快照的权限已变更'}).waitFor();
  assert.equal(await page.getByLabel('JSON 文件内容').count(),0,'denied files are retired from the visible cache');
  assert.equal(await fileReads(),2,'an account change revalidates the selected snapshot');
  await page.setViewportSize({width:390,height:900});
  await page.getByRole('button',{name:'成交与订单',exact:true}).click();
  await page.getByRole('button',{name:'历史订单',exact:true}).click();
  const orderFilters=page.getByRole('button',{name:'订单筛选'});
  assert.equal(await orderFilters.getAttribute('aria-expanded'),'false');
  await orderFilters.click();
  const resetFilter=page.getByRole('button',{name:'重置筛选'});
  await resetFilter.waitFor();
  assert(await resetFilter.locator('svg.tabler-icon-filter-off').isVisible());
  await orderFilters.click();
  assert.equal(await page.getByRole('button',{name:'重置筛选'}).count(),0);
  const orderSearch=page.getByRole('textbox',{name:'搜索证券名称或代码'});
  await orderSearch.fill('AAPL');
  await orderSearch.press('Enter');
  await orderSearch.blur();
  const archivedOrder=page.getByRole('button',{name:/查看 Daily Archive Apple Class A Fund 订单详情/});
  await archivedOrder.waitFor();
  const query=page.getByRole('region',{name:'成交与订单',exact:true});
  const queryCard=query.getByRole('region',{name:'订单列表'});
  const queryNav=query.getByRole('navigation',{name:'成交与订单视图'});
  const statusFilter=queryCard.getByRole('button',{name:'全部',exact:true});
  const searchField=orderSearch.locator('..');
  const orderRefresh=queryCard.getByRole('button',{name:'刷新订单'});
  const background=el=>getComputedStyle(el).backgroundColor;
  await page.mouse.move(0,0);
  for(const width of [390,320])for(const dark of [false,true]){
   await page.setViewportSize({width,height:900});
   await page.evaluate(d=>document.documentElement.classList.toggle('dark',d),dark);
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'order query fits mobile');
   const [navBox,cardBox,searchBox,statusBox,refreshBox,filterBox]=await Promise.all([queryNav,queryCard,searchField,statusFilter,orderRefresh,orderFilters].map(item=>item.boundingBox()));
   assert(cardBox.y-(navBox.y+navBox.height)>=14,'order navigation leaves a gap above the card');
   assert.equal(refreshBox.height,searchBox.height,'refresh and search share a height');
   assert.equal(statusBox.height,filterBox.height,'status and advanced filters share a height');
   const expected=dark?'rgb(38, 52, 64)':'rgb(245, 247, 250)';
   assert.equal(await statusFilter.evaluate(background),expected,'status chip switches appearance without a grey intermediate frame');
   assert.equal(await orderFilters.evaluate(background),expected);
   assert.equal(await searchField.evaluate(background),expected);
   assert.equal(await orderRefresh.evaluate(background),expected);
   assert.equal(await archivedOrder.getByText('Daily Archive Apple Class A Fund').evaluate(el=>getComputedStyle(el).webkitLineClamp),'2');
   assert(await archivedOrder.getByText('15.0068',{exact:true}).isVisible());
   if(process.env.UI_CAPTURE_DIR && width===390)await query.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,`order-query-${dark?'dark':'light'}.png`),animations:'disabled'});
  }
  await page.setViewportSize({width:390,height:900});
  await statusFilter.click();
  await queryCard.getByRole('button',{name:'已失效',exact:true}).click();
  await queryCard.getByText(/没有匹配的订单/).waitFor();
  await queryCard.getByRole('button',{name:'已失效',exact:true}).click();
  await queryCard.getByRole('button',{name:'全部',exact:true}).click();
  await archivedOrder.click();
  const detail=page.getByRole('dialog',{name:'订单详情'});
  await detail.getByRole('heading',{name:'交易信息',exact:true}).waitFor();
  assert(await detail.getByRole('heading',{name:'费用明细',exact:true}).isVisible());
  assert(await detail.getByText('USD 1.00',{exact:true}).isVisible());
  assert.equal(await detail.getByRole('button',{name:/编辑|撤单|删除/}).count(),0);
  await page.evaluate(()=>{window.archiveOrder={...window.archiveOrder,qty:12,price:15,orderPrice:15,executedPrice:15,filledQty:12,amount:180,settlementAmount:181,orderActivity:[{id:'edit',kind:'amended',timestamp:'2026-11-14T12:00:00Z',quantity:12,price:15},...window.archiveOrder.orderActivity]};window.dispatchEvent(new Event('fire:records-updated'));});
  await detail.getByText('已修改',{exact:true}).waitFor();
  assert.equal(await detail.getByText('已修改',{exact:true}).evaluate(el=>getComputedStyle(el).color),'rgb(255, 208, 116)');
  assert.equal(await detail.locator('.app-modal-panel').evaluate(el=>getComputedStyle(el).backgroundColor),'rgb(19, 21, 23)');
  assert.equal(await detail.getByRole('button',{name:'关闭'}).evaluate(el=>getComputedStyle(el).borderRadius),'50%');
  if(process.env.UI_CAPTURE_DIR){
   await page.setViewportSize({width:390,height:980});
   await detail.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,'order-detail-dark.png')});
  }
  await detail.getByRole('button',{name:'关闭'}).click();
  await detail.waitFor({state:'hidden'});
  assert(await archivedOrder.evaluate(el=>el===document.activeElement),'closing the order restores focus to the order row');
  await page.getByRole('button',{name:'策略订单',exact:true}).click();
  await page.getByText(/股票定投策略保存在 App 本机/).waitFor();
  await page.getByRole('button',{name:'文件目录',exact:true}).click();
  await page.getByText('暂无记录',{exact:true}).waitFor();
  const allOrderReads=()=>page.evaluate(()=>window.investmentReads.filter(url=>url.startsWith('/api/v1/orders?')&&!url.includes('recordId=')).length);
  assert.equal(await allOrderReads(),2,'initial order query and App order refresh each make one request');
  await page.getByRole('button',{name:'订单查询',exact:true}).click();
  await page.getByRole('button',{name:'历史订单',exact:true}).click();
  await archivedOrder.waitFor();
  assert.equal(await allOrderReads(),2,'returning to the order query reuses the last result');
  assert.equal(await page.getByText('正在加载订单…',{exact:true}).count(),0);
  await page.getByRole('button',{name:'刷新订单',exact:true}).click();
  await page.waitForFunction(()=>window.investmentReads.filter(url=>url.startsWith('/api/v1/orders?')&&!url.includes('recordId=')).length===3);
  await orderSearch.fill('');
  await orderSearch.press('Enter');
  await page.evaluate(()=>{
   window.extraArchiveOrders=Array.from({length:12},(_,i)=>({...window.archiveOrder,id:'extra-'+i,name:'示例订单 '+i,code:'TEST'+i}));
   window.dispatchEvent(new Event('fire:orders-updated'));
  });
  await queryCard.getByText('共 13 笔',{exact:true}).waitFor();
  assert.equal(await queryCard.getByRole('button',{name:/查看.*订单详情/}).count(),10);
  await archivedOrder.hover();
  assert.equal(await archivedOrder.evaluate(el=>getComputedStyle(el,'::before').borderRadius),'9px');
  assert.equal(await archivedOrder.evaluate(el=>getComputedStyle(el,'::before').opacity),'1');
  if(process.env.UI_CAPTURE_DIR)await archivedOrder.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,'order-query-hover.png')});
  await queryCard.getByRole('button',{name:'下一页'}).click();
  await queryCard.getByText('共 13 笔',{exact:true}).waitFor();
  assert.equal(await queryCard.getByRole('button',{name:/查看.*订单详情/}).count(),3);
  await page.evaluate(()=>{
   window.extraArchiveOrders=Array.from({length:84},(_,i)=>({...window.archiveOrder,id:'extra-'+i,name:'示例订单 '+i,code:'TEST'+i}));
   window.dispatchEvent(new Event('fire:orders-updated'));
  });
  await queryCard.getByText('共 85 笔',{exact:true}).waitFor();
  const orderPager=queryCard.getByRole('navigation',{name:'订单分页'});
  const pageButtons=orderPager.getByRole('button',{name:/^第 \d+ 页$/});
  await page.setViewportSize({width:320,height:560});
  assert(await pageButtons.count() >= 3,'the narrow order card offers page numbers');
  assert(await orderPager.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'mobile pagination fits within the card');
  await orderPager.getByLabel('跳转页码').fill('3');
  await orderPager.getByLabel('跳转页码').press('Enter');
  assert.equal(await orderPager.locator('[aria-current="page"]').textContent(),'3');
  assert(await queryCard.getByRole('region',{name:'订单结果'}).evaluate(el=>el===document.activeElement && el.getBoundingClientRect().top>=0 && el.getBoundingClientRect().top<innerHeight/2),'paging scrolls to the order results');
  await page.setViewportSize({width:1280,height:800});
  assert.equal(await pageButtons.count(),5,'the wide order card shows boundaries and pages near the selected page');
  await page.evaluate(()=>{
   window.reviewedStatementOrders=Array.from({length:61},(_,i)=>({...window.archiveOrder,
    id:'statement-'+i,recordId:'statement-cn',orderNo:'',relatedOrderNos:i===0?['synthetic-broker-order']:[],market:'CN',code:'600019',name:'宝钢股份',
    currency:'CNY',settlementCurrency:'CNY',settlementAmount:151.07,fees:1,actualFeeKnown:true,feeCurrency:'CNY',
    createdAt:null,tradedAt:'2025-09-05T00:00:00+08:00',orderType:null,orderPrice:null,orderActivity:null,
    reviewedExecution:{sourceId:'file-id',eventId:'event-'+i,dateOnly:true,sortAt:'2025-09-05T00:00:00+08:00',cashDate:null}}));
   window.dispatchEvent(new Event('fire:orders-updated'));
  });
  for(const keyword of ['宝钢','600019']){
   await orderSearch.fill(keyword);
   await orderSearch.press('Enter');
   await queryCard.getByText('共 61 笔',{exact:true}).waitFor();
   assert.equal(await queryCard.getByRole('button',{name:/查看 宝钢股份 订单详情/}).count(),10);
  }
  await queryCard.getByRole('button',{name:/查看 宝钢股份 订单详情/}).first().click();
  const reviewedDetail=page.getByRole('dialog',{name:'账单成交详情'});
  await reviewedDetail.getByText('2025/09/05',{exact:true}).waitFor();
  assert(await reviewedDetail.getByText('CNY 1.00',{exact:true}).isVisible());
  assert.doesNotMatch(await reviewedDetail.innerText(),/00:00:00/);
  await reviewedDetail.getByRole('button',{name:'关闭'}).click();
  const [orderFile]=await Promise.all([page.waitForEvent('download'),queryCard.getByRole('button',{name:'下载订单 JSON'}).click()]);
  assert.equal(orderFile.suggestedFilename(),'fire-orders.json');
  const parsedOrderFile=JSON.parse(fs.readFileSync(await orderFile.path(),'utf8'));
  assert.equal(parsedOrderFile.orders.filter(row=>row.code==='600019').length,61);
  await orderSearch.fill('synthetic-broker-order');
  await orderSearch.press('Enter');
  await queryCard.getByRole('button',{name:/查看 宝钢股份 订单详情/}).waitFor();
  assert.equal(await queryCard.getByRole('button',{name:/查看 宝钢股份 订单详情/}).count(),1);
  await page.getByRole('button',{name:'持仓',exact:true}).click();
  const positionQuery=page.getByRole('region',{name:'持仓查询'});
  await positionQuery.getByText('10.125',{exact:true}).waitFor();
  const positionRow=positionQuery.getByRole('button',{name:/Apple Position.*15\.01/});
  await positionRow.waitFor();
  await positionQuery.getByRole('button',{name:'持仓市场'}).click();
  await page.getByRole('option',{name:'美股'}).click();
  await page.waitForFunction(()=>window.investmentReads.some(url=>url.includes('section=positions&market=US')));
  if(process.env.UI_CAPTURE_DIR)await positionQuery.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,'position-query.png')});
  await positionRow.click();
  await page.getByText('单位成本',{exact:true}).last().waitFor();
  await page.getByRole('button',{name:'记录 JSON',exact:true}).click();
  assert((await page.getByLabel('JSON 文件内容').textContent()).includes('15.0068'));
  await page.getByRole('button',{name:'返回列表',exact:true}).click();
  assert(await positionRow.evaluate(el=>el===document.activeElement));
  await page.getByRole('button',{name:'资金流水',exact:true}).click();
  const fundsQuery=page.getByRole('region',{name:'流水查询'});
  const depositRow=fundsQuery.getByRole('button',{name:/入金.*\+25\.00 USD/});
  await depositRow.waitFor();
  assert.doesNotMatch(await depositRow.innerText(),/25\.00000001/);
  await depositRow.click();
  await page.getByRole('region',{name:'文件预览'}).getByText('25.00000001',{exact:true}).waitFor();
  await page.getByRole('button',{name:'返回列表',exact:true}).click();
  await fundsQuery.getByRole('button',{name:/交易资金变动.*USD.*HKD/}).click();
  const changes=page.getByRole('table',{name:'原币余额变动'});
  await changes.getByRole('cell',{name:'-12.3456789'}).waitFor();
  assert(await changes.getByRole('cell',{name:'0',exact:true}).isVisible());
  assert(await changes.getByRole('cell',{name:'—',exact:true}).isVisible());
  await page.getByRole('button',{name:'返回列表',exact:true}).click();
  for(const width of [1280,320])for(const dark of [false,true]){
   await page.setViewportSize({width,height:900});
   await page.evaluate(d=>document.documentElement.classList.toggle('dark',d),dark);
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'fund query fits the viewport');
   if(process.env.UI_CAPTURE_DIR)await fundsQuery.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,`fund-query-${width}-${dark?'dark':'light'}.png`)});
  }
  await page.evaluate(()=>{window.longFunds=true;window.dispatchEvent(new Event('fire:funds-updated'));});
  const distantFund=fundsQuery.getByRole('button',{name:/入金.*\+119\.00 USD/});
  await distantFund.waitFor();
  const scrollPosition=()=>page.evaluate(()=>({page:scrollY,workspace:document.querySelector('.records-content').scrollTop}));
  for(const width of [390,1280]){
   await page.setViewportSize({width,height:590});
   await distantFund.scrollIntoViewIfNeeded();
   const before=await scrollPosition();
   assert(Math.max(before.page,before.workspace)>500,'the fixture reaches a deeply scrolled row');
   await distantFund.click();
   await page.getByRole('region',{name:'文件预览'}).getByText('119',{exact:true}).waitFor();
   await page.getByRole('button',{name:'返回列表',exact:true}).click();
   const after=await scrollPosition();
   assert(Math.abs(after.page-before.page)<=2 && Math.abs(after.workspace-before.workspace)<=2,'returning restores document and workspace scroll positions');
   assert(await distantFund.evaluate(el=>document.activeElement===el),'returning restores focus to the originating row');
  }
  assert.equal(await page.evaluate(()=>window.writes),0,JSON.stringify(await page.evaluate(()=>window.writePaths)));
  await page.setViewportSize({width:1280,height:900});
  await page.goto(base+'/?directory');
  await page.getByText('2026',{exact:true}).waitFor();
  await page.evaluate(()=>window.showDirectory(false));
  await page.getByText('2026',{exact:true}).waitFor({state:'hidden'});
  await page.evaluate(()=>{window.directoryHold=true;window.expireDirectory();window.showDirectory(true);});
  await page.waitForFunction(()=>typeof window.releaseDirectory==='function');
  assert(await page.getByText('2026',{exact:true}).isVisible(),'re-entering while a stale directory refreshes keeps the last page visible');
  assert.equal(await page.getByText('正在读取文件列表',{exact:true}).count(),0);
  await page.evaluate(()=>window.releaseDirectory());await page.getByText('2027',{exact:true}).waitFor();
  await page.evaluate(()=>{window.directoryDenied=true;window.expireDirectory();});
  await page.getByText('账号已变化',{exact:true}).waitFor();
  assert.equal(await page.getByText('2027',{exact:true}).count(),0,'denied access retires the cached page');
  await page.goto(base);await page.getByText('Synthetic Holding',{exact:true}).waitFor();
  await page.waitForFunction(()=>window.chartReads===1);await page.locator('.mini-trend-line').waitFor();
  assert.equal(await page.locator('.mini-trend-line').count(),1);
  await page.evaluate(()=>{window.chartMode='hold';window.changeCode();});
  await page.waitForFunction(()=>!!window.releaseChart);assert.equal(await page.locator('.mini-trend-line').count(),0,'editing one row never displays the old security chart');
  await page.evaluate(()=>{window.chartMode='empty';window.dispatchEvent(new Event('fire:settings-updated'));window.releaseChart();});
  await page.waitForFunction(()=>window.chartReads>=3);await page.waitForTimeout(100);assert.equal(await page.locator('.mini-trend-line').count(),0,'withdrawn and late observations stay withdrawn');
  await page.evaluate(()=>{window.chartMode='ready';window.dispatchEvent(new Event('fire:settings-updated'));});await page.locator('.mini-trend-line').waitFor();
  await page.evaluate(()=>{window.chartMode='denied';window.dispatchEvent(new Event('fire:settings-updated'));});await page.waitForFunction(()=>window.chartReads>=5);await page.waitForTimeout(100);assert.equal(await page.locator('.mini-trend-line').count(),0,'denied history cannot revive cached chart');
  await page.goto(base+'/?fx');await page.waitForFunction(()=>window.rateReads>0);await page.evaluate(()=>{window.fixtureRates={USD:1,EUR:.9};window.dispatchEvent(new Event('fire:settings-updated'));});await page.waitForFunction(()=>[...document.querySelectorAll('input')].some(el=>el.value==='90.00'||el.value==='90'));
  await page.evaluate(()=>{window.rateMode='hold';window.fixtureRates={USD:1,EUR:.8};window.dispatchEvent(new Event('fire:settings-updated'));});
  await page.waitForFunction(()=>typeof window.releaseRates==='function');
  assert((await page.locator('input').evaluateAll(inputs=>inputs.map(input=>input.value))).some(value=>Number(value)===90),'ordinary settings revalidation keeps the displayed observation while a replacement is pending');
  await page.evaluate(()=>window.releaseRates());await page.waitForFunction(()=>[...document.querySelectorAll('input')].some(el=>Number(el.value)===80));
  await page.evaluate(()=>{window.dispatchEvent(new CustomEvent('fire:settings-updated',{detail:{fxSourceChanged:true}}));});
  await page.waitForFunction(()=>typeof window.releaseRates==='function');
  assert(!(await page.locator('input').evaluateAll(inputs=>inputs.map(input=>input.value))).some(value=>Number(value)===80),'an explicitly changed FX provider cannot retain the old provider result');
  await page.evaluate(()=>window.releaseRates());await page.waitForFunction(()=>[...document.querySelectorAll('input')].some(el=>Number(el.value)===80));
  await page.evaluate(()=>{window.rateMode='failed';window.dispatchEvent(new Event('fire:settings-updated'));});await page.getByRole('alert').waitFor();
  assert((await page.locator('input').evaluateAll(inputs=>inputs.map(input=>input.value))).some(value=>Number(value)===80),'a failed ordinary revalidation keeps the last same-source observation');
  await page.evaluate(()=>{window.rateMode='ready';});
  await page.evaluate(()=>{window.fixtureRates={USD:1};window.dispatchEvent(new Event('fire:settings-updated'));});await page.waitForFunction(()=>![...document.querySelectorAll('input')].some(el=>[80,90].includes(Number(el.value))));
  await page.goto(base+'/?pnl');await page.getByText('股票累计盈亏',{exact:true}).waitFor();await page.waitForTimeout(150);
  assert((await page.getByText('股票累计盈亏',{exact:true}).locator('..').innerText()).includes('—'),'missing FX cannot be counted at 1:1');
  await page.evaluate(()=>{window.fixtureRates={USD:1,HKD:8};window.dispatchEvent(new Event('fire:rates-updated'));});
  await page.waitForFunction(()=>[...document.querySelectorAll('strong')].some(el=>el.textContent==='+$12.50'));
  await page.goto(base+'/?dashboard');await page.getByText('资金暂时无法读取',{exact:true}).waitFor();
  assert((await page.locator('.asset-account-card').innerText()).includes('—'));
  await page.evaluate(()=>{window.fundFailure=false;window.fixtureRates={USD:1,HKD:8};window.dispatchEvent(new Event("fire:rates-updated"));});await page.locator('.funds-panel').getByRole('button',{name:'重试',exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector('.funds-panel [role="status"]'));
  await page.waitForFunction(()=>document.querySelector('.asset-account-card').textContent.includes('75.00'));assert((await page.locator('.funds-panel').innerText()).includes('75.00'),'the same observed FX and recovered cash produce matching 75 USD totals');
  await page.evaluate(()=>{window.rateMode='hold';window.dispatchEvent(new Event('fire:settings-updated'));});await page.waitForFunction(()=>typeof window.releaseRates==='function');
  assert((await page.locator('.asset-account-metrics').innerText()).includes('25.00'),'asset-analysis holding valuation survives ordinary settings revalidation before FX returns');
  await page.evaluate(()=>{window.rateMode='ready';window.releaseRates();});await page.waitForFunction(()=>document.querySelector('.asset-account-card').textContent.includes('75.00'));
  const sections=['账户资产','账户总览','持仓分布','资金系统','盈亏日历'];for(const text of sections)assert((await page.getByText(text,{exact:true}).count())>0,text+' module renders');
  await page.setViewportSize({width:1630,height:1000});
  const sizes=await page.evaluate(()=>{const q=s=>document.querySelector(s).getBoundingClientRect().width;return{page:q('.asset-analysis-page'),left:q('.asset-analysis-split>aside'),right:q('.asset-analysis-split>main')}});
  assert(sizes.page>1100&&sizes.left>=340&&sizes.right>700,'right side gains space without shrinking the left');
  for(const width of [1630,1280,390,320])for(const dark of [false,true]){
   await page.setViewportSize({width,height:1000});await page.evaluate(d=>{document.documentElement.classList.toggle('dark',d);document.querySelector('.records-content').scrollTop=0;window.scrollTo(0,0);},dark);
   assert(!/NaN|Infinity|[+−]—/.test(await page.locator('body').innerText()),'financial placeholders remain neutral and readable');
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'page does not overflow');
   if(process.env.UI_CAPTURE_DIR){fs.mkdirSync(process.env.UI_CAPTURE_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.UI_CAPTURE_DIR,`analysis-${width}-${dark?'dark':'light'}.png`),fullPage:true});}
  }
  await page.setViewportSize({width:1630,height:1000});
  await page.goto(base+'/?datawidth');
  const dataWidth=page.getByRole('button',{name:'调整数据管理页面宽度'});
  const dataFrame=page.locator('.data-management-frame');
  const rightPane=page.getByRole('region',{name:'每日盈亏'});
  await dataWidth.waitFor();
  const defaultWidth=(await dataFrame.boundingBox()).width;
  const defaultRight=await rightPane.boundingBox();
  const nav=page.getByRole('navigation',{name:'投资数据分类'});
  const navWidth=(await nav.boundingBox()).width;
  const grip=dataWidth.locator('i');
  const grab=await grip.boundingBox();
  const handleBox=await dataWidth.boundingBox();
  assert(Math.abs((grab.y+grab.height/2)-(handleBox.y+handleBox.height/2))<2,'the grip is centered on the right edge');
  await page.mouse.move(grab.x+grab.width/2,grab.y+grab.height/2);
  await page.mouse.down();
  await page.mouse.move(grab.x+grab.width/2+140,grab.y+grab.height/2,{steps:8});
  await page.mouse.up();
  const expanded=(await dataFrame.boundingBox()).width;
  assert(expanded>=defaultWidth+135,'dragging right enlarges the frame');
  assert((await rightPane.boundingBox()).width>=defaultRight.width+135,'the right content gains the space');
  assert.equal((await nav.boundingBox()).width,navWidth,'the category rail retains its width');
  await page.reload();
  await dataWidth.waitFor();
  assert.equal((await dataFrame.boundingBox()).width,expanded,'reload restores the width');
  await dataWidth.press('ArrowRight');
  assert.equal((await dataFrame.boundingBox()).width,expanded+32,'keyboard expands the pane');
  await dataWidth.press('End');
  const fullWidth=(await dataFrame.boundingBox()).width;
  assert(fullWidth>expanded+32);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'maximum width fits the viewport');
  await page.setViewportSize({width:1280,height:900});
  assert((await dataFrame.boundingBox()).width<fullWidth,'a wide preference is bounded by a smaller desktop');
  await page.setViewportSize({width:1630,height:1000});
  assert.equal((await dataFrame.boundingBox()).width,fullWidth,'returning to a larger desktop restores its width');
  if(process.env.UI_CAPTURE_DIR)await page.locator('.data-management-page').screenshot({path:path.join(process.env.UI_CAPTURE_DIR,'data-management-wide.png')});
  await grip.dblclick();
  assert.equal((await dataFrame.boundingBox()).width,defaultWidth,'double-click restores the platform default');
  await dataWidth.evaluate(handle=>handle.addEventListener('pointerdown',event=>{window.fixtureDragPointer=event.pointerId;},{once:true}));
  const cancelStart=await grip.boundingBox();
  await page.mouse.move(cancelStart.x+cancelStart.width/2,cancelStart.y+cancelStart.height/2);
  await page.mouse.down();
  await page.mouse.move(cancelStart.x+cancelStart.width/2+75,cancelStart.y+cancelStart.height/2,{steps:4});
  const pointerId=await page.evaluate(()=>window.fixtureDragPointer);
  await dataWidth.dispatchEvent('pointercancel',{pointerId});
  await page.mouse.up();
  assert.equal((await dataFrame.boundingBox()).width,defaultWidth,'a cancelled drag restores its prior width');
  await page.evaluate(()=>document.documentElement.dataset.platformAlign='center');
  const centerStart=await grip.boundingBox();
  await page.mouse.move(centerStart.x+centerStart.width/2,centerStart.y+centerStart.height/2);
  await page.mouse.down();
  await page.mouse.move(centerStart.x+centerStart.width/2+50,centerStart.y+centerStart.height/2,{steps:5});
  await page.mouse.up();
  assert.equal((await dataFrame.boundingBox()).width,defaultWidth+100,'the handle follows the pointer in center alignment');
  await dataWidth.press('Home');
  assert.equal((await dataFrame.boundingBox()).width,defaultWidth);
  await page.setViewportSize({width:390,height:850});
  await dataWidth.waitFor({state:'hidden'});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'the narrow layout remains contained');
  assert.equal(await page.evaluate(()=>window.writes),0,JSON.stringify(await page.evaluate(()=>window.writePaths)));assert.deepEqual(errors,[]);console.log('PASS actual watchlist chart retirement, FX/P&L recovery, analysis, resizable Data Management and cached directory, snapshot and order reads');
 }finally{await browser?.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1;});
