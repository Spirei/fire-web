const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),ts=require('typescript');
let network=async()=>{throw Error('Unexpected request')},proofCalls=0,preparationCalls=0,now=Date.now();const events=new EventTarget(), modules=new Map();
class Clock extends Date {static now(){return now}}
function load(name){if(modules.has(name))return modules.get(name);const exports={};modules.set(name,exports);const code=ts.transpileModule(fs.readFileSync('lib/'+name+'.ts','utf8'),{compilerOptions:{module:1,target:ts.ScriptTarget.ES2022}}).outputText;vm.runInNewContext(code,{exports,require:id=>id.endsWith('/adminProof')?{requestAdminProof:async()=>{proofCalls++;return{password:'synthetic-proof',code:''}}}:load(id.replace(/^@\/lib\//,'').replace(/^\.\//,'')),fetch:(url,init)=>url.includes('/kline/preparations/')?Response.json({requestId:url.split('/').pop(),pending:false,failed:false,unavailable:[]}):url.endsWith('/prepare')?(preparationCalls++,assert.equal(init.method,'POST'),assert.match(JSON.parse(init.body).requestId,/^[0-9a-f-]{36}$/),Response.json({state:'accepted'})):network(url,init),URLSearchParams,crypto:require("node:crypto").webcrypto,Headers,Response,AbortController,DOMException,setTimeout,clearTimeout,Date:Clock,Event,CustomEvent,window:events});return exports;}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const fixture=(n=10)=>({closes:{row:[{d:'2026-10-01',c:n},{d:'2026-10-02',c:n+1}]},orders:[],days:330,at:now});
(async()=>{
 const {fetchPortfolioBundle,peekPortfolioBundle,fetchBenchmarkKline,normalizeCloses}=load('portfolioSeries');let calls=0;
 network=async(url,init)=>{calls++;assert.equal(init.headers.get('X-Alcor-Expected-Account'),'42');return Response.json(fixture())};
 const scope={ownerId:'42',signature:'US:AAPL'};assert.equal((await fetchPortfolioBundle(scope)).closes.row[0].c,10);await fetchPortfolioBundle(scope);assert.equal(calls,1);
 const firstPreparations=preparationCalls;
 network=async()=>Response.json({ ...fixture(), closes:{row:[{d:new Date(now).toISOString().slice(0,10),c:10}]}, migration:{coverage:{missing:[]}} });
 const freshScope={...scope,signature:"recent observation"};
 await fetchPortfolioBundle(freshScope);
 assert.equal(preparationCalls,firstPreparations,"current authorized observations do not submit duplicate collection");
 await fetchPortfolioBundle({...freshScope,force:true});
 assert.equal(preparationCalls,firstPreparations+1,"an explicit refresh can request collection");
 network=async()=>Response.json({...fixture(),pending:true});
 await fetchPortfolioBundle({...scope,signature:"pending observation"});
 assert.equal(preparationCalls,firstPreparations+1,"existing observations render while collection is already pending");
 assert.equal(peekPortfolioBundle(330,{...scope,ownerId:'some-uuid'}),null);assert.equal(peekPortfolioBundle(330,{...scope,signature:'US:MSFT'}),null);assert.equal(peekPortfolioBundle(),null);
 events.dispatchEvent(new Event('fire:records-updated'));assert.equal(peekPortfolioBundle(330,scope),null);
 let release;network=()=>{calls++;return new Promise(resolve=>release=resolve)};const controller=new AbortController(),first=fetchPortfolioBundle({...scope,signal:controller.signal}),second=fetchPortfolioBundle(scope);await tick();controller.abort();await assert.rejects(first,/Abort/);release(Response.json(fixture(20)));assert.equal((await second).closes.row[0].c,20,'one leaving observer cannot cancel another');
 network=async()=>Response.json({error:'retired'},{status:403});await assert.rejects(fetchPortfolioBundle({...scope,force:true}),error=>error.status===403);assert.equal(peekPortfolioBundle(330,scope),null,'denial never restores old private data');
 const deferred=[];network=()=>new Promise(resolve=>deferred.push(resolve));const old=fetchPortfolioBundle(scope);await tick();const fresh=fetchPortfolioBundle({...scope,force:true});await tick();deferred[1](Response.json(fixture(50)));assert.equal((await fresh).closes.row[0].c,50);deferred[0](Response.json(fixture(30)));assert.equal(await old,null);assert.equal(peekPortfolioBundle(330,scope).closes.row[0].c,50,'late reads cannot replace a forced refresh');
 events.dispatchEvent(new Event('fire:settings-updated'));const superseded=fetchPortfolioBundle(scope);await tick();events.dispatchEvent(new Event('fire:settings-updated'));deferred[2](Response.json(fixture(999)));assert.equal(await superseded,null);assert.equal(peekPortfolioBundle(330,scope),null);
 network=async()=>Response.json(fixture());for(let i=0;i<5;i++)await fetchPortfolioBundle({...scope,signature:'s'+i});assert.equal(peekPortfolioBundle(330,{...scope,signature:'s0'}),null,'bounded financial cache');
 now+=300001;assert.equal(peekPortfolioBundle(330,{...scope,signature:'s4'}),null,'expired snapshots are not restored');
 assert.deepEqual(Array.from(normalizeCloses([{d:'2026-01-01',c:10},{d:'2026-01-01',c:11},{d:'2026-01-02',c:null},{d:'2026-01-03',c:0},{d:'2026-01-04',c:12}]).map(p=>p.d)),['2026-01-04']);
 assert.deepEqual(Array.from(normalizeCloses([{d:'2026-02-30',c:12},{d:'0000-01-01',c:12},{d:'2026-02-28',c:true},{d:'2024-02-29',c:12}]).map(p=>p.d)),['2024-02-29'],'only real calendar dates and observed numbers enter history');
 const {verifiedAssetDays,buildVerifiedAssetTrend,settledPnlCalendar}=load('assetAnalysisTrend');
 const settled={accountId:'42',basis:'settled_real_ledger_v1',items:[
   {day:'2026-10-06',equity:'0',prior:null,pnl:null,retired:false,rates:{HKD:8}},
   {day:'2026-10-05',equity:'450',prior:'260',pnl:'190',retired:true,rates:{HKD:8}},
   {day:'2026-10-04',equity:'260',prior:'220',pnl:'22',retired:false,rates:{}},
   {day:'2026-10-03',equity:'220',prior:'100',pnl:'20',retired:false,rates:{HKD:7.8}},
   {day:'2026-10-02',equity:'100',prior:null,pnl:null,retired:false,rates:{HKD:7.5}},
 ]};
 assert.throws(()=>verifiedAssetDays(settled,'other'),/响应无效/);
 const verified=verifiedAssetDays(settled,'42');
 const calendar=settledPnlCalendar(verified,2026,10,'month');
 assert.equal(calendar.days.find(cell=>cell?.day===3).pnl,20);
 assert.equal(calendar.days.find(cell=>cell?.day===2).available,false);
 assert(Number.isNaN(calendar.months[9].pnl),'incomplete months cannot be presented as a total');
 assert.equal(settledPnlCalendar(verified,2026,11,'month'),null);
 const index=[{d:'2026-10-01',c:100},{d:'2026-10-04',c:120}];
 const daily=buildVerifiedAssetTrend(verified,index,'2026-10-01','2026-10-06','HKD','time');
 assert.deepEqual(Array.from(daily.absolute.portfolio),[750,1716,null,null,0],'frozen FX, retired days, and known zero are distinct');
 assert.deepEqual(Array.from(daily.relative.missingStart),[0,0,null,null]);
 assert.deepEqual(Array.from(daily.relative.portfolio.slice(0,2)),[null,0]);
 assert(Math.abs(daily.returnRate-.32)<1e-10,'verified profit excludes deposits from time-weighted return');
 assert(Math.abs(daily.benchmarkDifference-.12)<1e-10,'comparison uses the same latest usable date');
 const holiday=buildVerifiedAssetTrend(verified,[{d:'2026-10-02',c:100},{d:'2026-10-03',c:110}],'2026-10-01','2026-10-06','USD','time');
 assert.equal(holiday.relative.benchmark[0],null,'the period start must not invent an early benchmark quote');
 assert.equal(holiday.comparisonDay,'2026-10-03','the comparison falls back to the most recent shared session');
 assert(Math.abs(holiday.benchmarkDifference-.10)<1e-10);
 assert(Number.isNaN(daily.cumulative),'one missing frozen rate leaves monetary profit unknown');
 const simple=buildVerifiedAssetTrend(verified,index,'2026-10-01','2026-10-06','USD','simple');
 assert(Math.abs(simple.returnRate-(42/218))<1e-10);
 assert.equal(simple.cumulative,42);
 const benchmarkOnly=buildVerifiedAssetTrend([],index,'2026-10-01','2026-10-06','USD','time');
 assert.deepEqual(Array.from(benchmarkOnly.relative.dates),['2026-10-01','2026-10-04']);
 assert.equal(benchmarkOnly.relative.benchmark[0],0);
 assert(benchmarkOnly.relative.portfolio.every(value=>value===null));
 const gap=buildVerifiedAssetTrend(verified.filter(row=>row.day!=='2026-10-05'),[],'2026-10-01','2026-10-06','USD','time');
 assert.equal(gap.absolute.portfolio[3],null,'missing day breaks total-asset curve');
 let finalSignal,finishLast,departCalls=0;network=async(url,init)=>{departCalls++;finalSignal=init.signal;return new Promise(resolve=>finishLast=resolve)};
 const lastController=new AbortController(),lastObserver=fetchPortfolioBundle({...scope,signature:'depart',signal:lastController.signal});await tick();lastController.abort();await assert.rejects(lastObserver,/Abort/);assert(finalSignal.aborted,'last observer releases the underlying request');
 const reentered=fetchPortfolioBundle({...scope,signature:'depart'});await tick();assert.equal(departCalls,2,'a reentered view does not join a cancelled read');finishLast(Response.json(fixture(60)));assert.equal((await reentered).closes.row[0].c,60);
 let concurrent=0;network=async()=>{concurrent++;return new Promise(()=>{})};const controls=Array.from({length:10},()=>new AbortController()),bounded=controls.map((c,i)=>fetchPortfolioBundle({...scope,signature:'active'+i,signal:c.signal}));await tick();assert.equal(concurrent,4,'active portfolio loads are bounded');controls.forEach(c=>c.abort());await Promise.allSettled(bounded);
 const charts=load('intradayCache'),record={id:'42',market:'US',code:'AAPL'},chart={date:'2026-11-12',source:'futu',points:[{time:'09:30',price:10},{time:'09:31',price:11}]};
 const entries={'42':{instrument:load('quoteBatches').quoteInstrumentKey(record),chart,readAt:now}};const encoded=charts.encodeIntradayCache('owner',entries,[record]);assert(charts.intradayFor(charts.readIntradayCache(encoded,'owner',[record],now),record));assert.equal(Object.keys(charts.readIntradayCache(encoded,'other',[record],now)).length,0);assert.equal(Object.keys(charts.readIntradayCache(encoded,'owner',[{...record,code:'MSFT'}],now)).length,0);assert.equal(charts.intradayFor(entries,{...record,market:'HK'}),undefined);assert(!charts.validIntraday({...chart,points:[{price:NaN},{price:0}]}));
 assert(!charts.validIntraday({...chart,date:'2026-02-30'}));
 const {GlobalSettingsEditor,mergeVisibleOrder}=load('globalSettingsEditor');assert.deepEqual(Array.from(mergeVisibleOrder(['US','HK','CN','JP'],['CN','US'])),['CN','HK','US','JP']);let puts=0,pendingId;let current={markets:['US','HK','CN']};
 network=async(url,init)=>{assert.equal(init.headers.get('X-Alcor-Expected-Account'),'owner');if(url.includes('/operations/'))return Response.json({requestId:pendingId,state:'completed'});if(init.method==='PUT'){puts++;const body=JSON.parse(init.body);pendingId=body.requestId;current={markets:body.markets};return Response.json({error:'lost response'},{status:503})}return Response.json({settings:current,revision:1})};
 const editor=new GlobalSettingsEditor('owner');await assert.rejects(editor.save({markets:['CN','US','HK']}));const recovered=await editor.save({markets:['HK','US','CN']});assert.equal(puts,1,'an uncertain global setting write is receipt-only');assert.equal(recovered.recovered,true);assert.deepEqual(Array.from(recovered.settings.markets),['CN','US','HK']);assert.equal(proofCalls,1);
 const quoteReader=load('quoteBatches');network=async()=>Response.json({error:'permission changed'},{status:403});const retired=await quoteReader.readQuoteBatches([record],undefined,{ownerId:'owner'});assert(retired.completed.has(record.id));assert.equal(Object.keys(quoteReader.applyQuoteBatches({[record.id]:{price:10}},retired,[record],[record])).length,0,'denied quote batches withdraw old snapshots');
 const loaded=new Set([quoteReader.quoteInstrumentKey(record)]),withdrawn=quoteReader.applyQuoteBatches({[record.id]:{price:10}},retired,[record],[record]);
 assert(!quoteReader.hasLoadedQuote(record,withdrawn,loaded),'a previously loaded quote withdrawn by authorization must be eligible for rereading even while its market is closed');
 const observedQuote={price:10,change:1,time:'2026-11-12T14:20:00Z',source:'futu',session:'PRE',cached:false};
 network=async()=>Response.json({quotes:{}});const emptyQuotes=await quoteReader.readQuoteBatches([record]);const kept=quoteReader.applyQuoteBatches({[record.id]:observedQuote},emptyQuotes,[record],[record]);assert.equal(kept[record.id].price,10,'a temporary empty response keeps the actual observation');assert.equal(kept[record.id].time,observedQuote.time,'retention never refreshes source time');assert.equal(kept[record.id].session,'PRE');assert.equal(kept[record.id].source,'futu');assert.equal(kept[record.id].cached,true);assert.equal(kept[record.id].displayStale,true);
 assert(quoteReader.hasLoadedQuote(record,kept,loaded),'retaining an actual observation does not reactivate a closed market on every tick');
 assert.equal(Object.keys(quoteReader.applyQuoteBatches({[record.id]:observedQuote},emptyQuotes,[record],[{...record,code:'MSFT'}])).length,0,'a different security cannot inherit retained prices');
 network=async()=>Response.json({quotes:{[record.id]:{...observedQuote,price:11,time:'2026-11-12T14:21:00Z'}}});const nextQuotes=await quoteReader.readQuoteBatches([record]);assert.equal(quoteReader.applyQuoteBatches(kept,nextQuotes,[record],[record])[record.id].price,11,'new actual observations replace retained quotes');
 const cash=load('accountCash');assert.equal(cash.convertAccountAmount(0,'HKD',{USD:1},'USD'),0);assert(Number.isNaN(cash.convertAccountAmount(10,'HKD',{USD:1},'USD')));
 const {usdCap,fmtUsd,multiCurrencyCap}=load('currency');assert.equal(usdCap('HK',800,{USD:1,HKD:8}),100);assert(Number.isNaN(usdCap('HK',800,{USD:1})));assert.equal(fmtUsd(NaN),'—');assert.equal(multiCurrencyCap('HK',800,{USD:1}).HKD,800);assert(Number.isNaN(multiCurrencyCap('HK',800,{USD:1}).USD));
 const fx=load('fxRatesClient');let fxCalls=0,finishFx;network=async()=>{fxCalls++;return new Promise(resolve=>finishFx=resolve)};const gone=new AbortController(),one=fx.readFxRates(false,gone.signal),two=fx.readFxRates();gone.abort(Error('leave FX'));await assert.rejects(one,/leave FX/);finishFx(Response.json({base:'USD',rates:{USD:1,EUR:.9},quoted:['EUR'],updatedAt:123}));assert.equal((await two).rates.EUR,.9);assert.equal(fxCalls,1,'converter and valuation share one read without cancelling each other');
 network=async()=>({status:200,ok:true,json:()=>new Promise(()=>{})});await assert.rejects(fx.readFxRates(false,undefined,25),/超时/,'FX body reads are bounded too');
 let releaseRefresh;load('fxRefreshCommand').refreshFxObservation=async()=>new Promise(resolve=>releaseRefresh=resolve);let fxGets=0;network=async()=>{fxGets++;return Response.json({base:'USD',rates:{USD:1,EUR:.8},quoted:['EUR'],updatedAt:456})};const refreshing=fx.readFxRates(true),following=fx.readFxRates();releaseRefresh();assert.equal((await refreshing).rates.EUR,.8);assert.equal((await following).rates.EUR,.8);assert.equal(fxGets,1,'ordinary reads join a pending explicit refresh rather than returning the old source');
 console.log('PASS private account/security caches, revocation, cancellation, forced read races, bounded storage, observed FX and global setting receipts');
})().catch(error=>{console.error(error);process.exitCode=1});
