import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,mkdirSync,writeFileSync,readFileSync,readdirSync} from 'node:fs';
import {join} from 'node:path';
import { fixtureTempDir } from './fixture-temp.js';
import {refreshCulture} from '../lib/writing/culture.js';
import {readTrends} from '../lib/writing/trends.js';
import {scheduleModel} from '../lib/radar-deployment.js';
import {makeHandler} from '../lib/index.js';
import {wordEvidence} from '../lib/writing/context.js';
const start=Date.parse('2026-12-13T09:00:00+08:00'), window=7200000;
const iso=t=>new Date(t).toISOString(),tmp=()=>mkdtempSync(join(fixtureTempDir(),'culture-'));
const vid=i=>({bvid:'BV'+String(i).padStart(10,'0'),aid:i,tid:i,pubdate:start/1000-100,title:'晚风跑团 '+i});
const c=text=>({content:{message:text},ctime:start/1000-45});
function fake(order=[1,2,3],calls=[]){
  return async url=>{
    calls.push(url);
    if(url.includes('popular?'))return {data:{list:order.map(vid)}};
    if(url.includes('x/v2/reply?'))return {code:0,data:{replies:[{...c('我只跑半份甜品'),member:{uid:'PRIVATE'},replies:[c('别再刷甜品了'),c('甜 品是什么梗'),c('今晚的甜品🍰') ]},c('请加群'),c('打 1 3 8 1 2 3 4 5 6 7 8')]}};
    if(url.includes('baidu.com'))return {data:{cards:[{content:[{word:'只在榜上'}]}]}};
    return [{url:'https://www.v2ex.com/t/123',title:'终端怎么配',created:start/1000-35}];
  }
}
test('fixed public reads, PII reduction, time-slot reuse and source isolation',async()=>{
 const dir=tmp(),calls=[];
 const opts={dir,get:fake(undefined,calls),clock:()=>start};
 const s=await refreshCulture(opts);
 assert.equal(calls.length,5);assert.equal(s.comments,8);
 assert.equal((await refreshCulture(opts)).cached,true);assert.equal(calls.length,5);
 const raw=readFileSync(join(dir,readdirSync(dir)[0]),'utf8');
 assert.doesNotMatch(raw,/PRIVATE|请加群|1 3 8/);
 const r=await readTrends({lane:'culture'},tmp(),start,dir);
 assert.equal(r.eligible,3);assert.equal(r.board.length,4);assert.ok(r.board.every(x=>x.change===null));
 assert.equal(r.examples[0].context.parent,'我只跑半份甜品');
 const t=await readTrends({term:'甜品'},tmp(),start,dir);
 assert.equal(t.usage.contexts,1);assert.equal(t.usage.negative,1);assert.equal(t.usage.explanation,1);
 assert.equal((await readTrends({term:'🍰'},tmp(),start,dir)).matching,2);
 assert.equal((await readTrends({lane:'needs'},tmp(),start,dir)).eligible,1);
 assert.equal((await readTrends({lane:'culture',term:'只在榜上'},tmp(),start,dir)).status,'leads');
});
test('only compare positions of same origin, future sampling cannot change earlier cues',async()=>{
 const dir=tmp(),root=tmp();
 const go=(i,order)=>refreshCulture({dir,get:fake(order),clock:()=>start+i*window});
 await go(0,[1,2,3]);const orig=await readTrends({},root,start,dir);
 await go(1,[3,2,1]);assert.deepEqual(await readTrends({},root,start,dir),orig);
 const r=await readTrends({},root,start+window,dir);
 assert.equal(r.board[0].change,2);assert.equal(r.eligible,4);
 await go(5,[2,1,3]);assert.ok((await readTrends({},root,start+5*window,dir)).board.every(x=>x.change===null));
});
test('a blocked platform is unavailable, partial comments stop there, no automatic retry',async()=>{
 const dir=tmp();let replies=0;
 const get=async url=>{
   if(url.includes('reply?')){replies++;throw Error('do-not-echo')}
   if(url.includes('popular?'))return fake()(url);throw Error('do-not-echo')
 };
 const receipt=await refreshCulture({dir,clock:()=>start,get});
 assert.equal(replies,1);assert.deepEqual(receipt.sources.map(x=>x.status),['partial','unavailable','unavailable']);
 assert.doesNotMatch(JSON.stringify(receipt),/do-not-echo/);
 const out=await readTrends({},tmp(),start,dir);
 assert.equal(out.health.filter(s=>s.last==='unavailable').length,2);
});
test('reposts, aliases, unknown and old dates, future replies, explicit channel boundaries',async()=>{
 for(const n of [1,2,12,100]){
   const dir=tmp(),folder=join(dir,'2026-12-13','daily');mkdirSync(folder,{recursive:true});
   const rows=Array.from({length:n},(_,i)=>({platform:'weibo',id:i,url:'https://weibo.com/12345/'+i,title:i%2?'某话，题！':'某话题',
     observed_at:iso(start),status:'ok',published_at:iso(start-864000000),comments:[{text:'某话题火啦',published_at:iso(start+1)}]}));
   const items=[...rows,{...rows[0],url:'https://www.zhihu.com/question/123',platform:'zhihu',title:'日期未知',published_at:null},
    {...rows[0],platform:'qqchannel'}, {...rows[0],platform:'dcloud'}];
   writeFileSync(join(folder,'report.json'),JSON.stringify({date:'2026-12-13',mode:'daily',status:'complete',inspected:items.length,items,
    sources:[{platform:'douyin',status:'unavailable'}],finished_at:iso(start)}));
   const r=await readTrends({term:'某话题'},dir,start);
   assert.equal(r.eligible,n+1);assert.equal(r.matching,n);assert.equal(r.uniqueCues,1);assert.equal(r.recent,0);
   assert.equal(r.examples[0].context,undefined);assert.equal(r.health[0].last,'unavailable');
   assert.equal((await readTrends({term:'火啦'},dir,start)).matching,0);
 }
});
test('no silent model takeover, even when the user selects a model during lookup',async()=>{
 for(const model of ['local','chat-other','deepseek-flash']){
   assert.equal(await scheduleModel({model:{current:()=>({model}),select:assert.fail}},{resolveCallConfig:assert.fail}),'session_model');
 }
 let current,chosen=0;
 const agent={model:{current:()=>current,select:x=>{current=x;chosen++}}};
 assert.equal(await scheduleModel(agent,{resolveCallConfig(){current={model:'caller'}}}),'session_model');
 assert.equal(chosen,0);current=undefined;
 assert.equal(await scheduleModel(agent,{resolveCallConfig(){}}),'dedicated_flash_off');
 assert.equal(current.model,'deepseek-flash');
});
test('shared expression needs more than a quotation, an explanation, or a copy',()=>{
 for(const text of ['甲：甜品啊\n乙：甜品啊','甲：「甜品」\n乙：甜品是什么','甲：甜品啊\n我：甜品来了'])
   assert.match(wordEvidence(text,'甜品'),/未见/);
 assert.match(wordEvidence('甲：几份甜品？\n乙：半份甜品','甜品'),/2 人/);
 assert.match(wordEvidence('甲：几份甜品？\n乙：半份甜品\n丙：别再玩甜品了','甜品'),/反感/);
});
test('refresh only accepts a guarded fixed body, never a chat payload',async()=>{
 let calls=0;
 for(const [body,origin,code] of [['{}','local.test',400],['{"scope":"public","chat":"x"}','local.test',400],
   ['{"scope":"public"}','evil.test',403],['{"scope":"public"}','local.test',200]]){
   const handler=makeHandler(()=>({requestRejection(){}}),()=>{},undefined,undefined,undefined,async()=>{calls++;return {}});
   const request={url:'/api/hotspot-collector/api/writing/refresh',method:'POST',headers:{host:'local.test',origin:'https://'+origin,'content-type':'application/json'},async *[Symbol.asyncIterator](){yield Buffer.from(body)}};
   const res={setHeader(){},writeHead(status){this.status=status},end(){}};
   await handler(request,res);assert.equal(res.status,code);
 }
 assert.equal(calls,1);
});
