import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,readFileSync,writeFileSync,mkdirSync} from 'node:fs';
import {join} from 'node:path';
import { fixtureTempDir } from './fixture-temp.js';
import {createLeads} from '../lib/writing/sticker-leads.js';
import {stickerTools} from '../lib/writing/sticker-tools.js';
import {prepare} from '../lib/writing/prepare.js';
import {queryTrends} from '../lib/writing/trends.js';

const day=86400000;
function sample(){
  const root=mkdtempSync(join(fixtureTempDir(),'free-leads-'));
  const d=join(root,'中文梗图试选');mkdirSync(d);
  writeFileSync(join(d,'候选资料.json'),JSON.stringify([{id:1,title:'锁乙呢',group:'等下文',keys:'所以呢',query:'锁乙呢',
    source:'https://www.bilibili.com/video/abc',intent:'等后续',avoid:'严肃求助',status:'review_only',send_allowed:false}]));
  const time={now:1e12};
  return {root,time,db:createLeads(root,()=>time.now)};
}
const file=(s,mode,p)=>({type:'blob',sha:s.repeat(40),mode,path:'008HappyDuck_开心鸭BQB/'+p});
const remote={truncated:false,sha:'d'.repeat(40),tree:[
  file('a','100644','开心鸭00001-刚下班鸭.jpg'),file('b','100755','开心鸭00002-下班啦.gif'),file('a','100644','开心鸭00003-下班啦.jpg'),
  file('c','120000','软链接下班.png'),file('f','100755','../下班.png'),file('e','100644','下班.exe')
]};
const reply=x=>new Response(JSON.stringify(x));
const request={term:'下班',scope:'public'};
test('fixed catalogue fetch coalesces queries, accepts both regular git modes and never transmits a search term',async t=>{
  const {db,time,root}=sample(),calls=[];
  t.mock.method(globalThis,'fetch',async(...args)=>{calls.push(args);return reply(remote)});
  const [a,b]=await Promise.all([db.lookup(request),db.lookup({...request,term:'所以呢'})]);
  assert.equal(calls.length,1);
  assert.equal(calls[0][0],'https://api.github.com/repos/zhaoolee/ChineseBQB/git/trees/master?recursive=1');
  assert.equal(calls[0][1].credentials,'omit');assert.equal(calls[0][1].redirect,'error');
  assert.doesNotMatch(JSON.stringify(calls),/下班|所以呢/);
  assert.equal(a.coverage.public,2);assert.equal(a.total,2);assert.equal(b.total,1);
  assert.equal(b.leads[0].meaning,'等后续');assert.equal(b.leads[0].ref,'trial-1');
  assert.ok(a.leads.every(x=>!x.path&&x.source.includes('/blob/'+remote.sha+'/')&&!x.send_allowed&&x.status==='review_only'));
  assert.deepEqual(a.items,[]);assert.equal(a.send_allowed,false);
  assert.equal((await db.lookup(request)).update,'cached');assert.equal(calls.length,1);
  assert.doesNotMatch(readFileSync(join(root,'中文梗图索引.json'),'utf8'),/所以呢/);
  time.now+=day;
  await db.lookup(request);assert.equal(calls.length,2);
});
test('truncation, rate limit, invalid and oversized downloads preserve last good archive and back off',async t=>{
  const {db,time,root}=sample();let count=0,body=()=>reply(remote);
  t.mock.method(globalThis,'fetch',async()=>{count++;return body()});
  await db.lookup(request);
  const index=join(root,'中文梗图索引.json'),original=readFileSync(index);
  for(const fail of [()=>reply({...remote,truncated:true}),()=>new Response('',{status:429}),()=>reply({}),()=>new Response('x'.repeat(5_000_001)),()=>{throw Error('private')} ]){
    body=fail;time.now+=day;const before=count;
    const result=await db.lookup(request);
    assert.equal(result.status,'partial');assert.equal(result.update,'unavailable');assert.equal(result.total,2);
    await db.lookup(request);assert.equal(count,before+1);
    assert.deepEqual(readFileSync(index),original);
  }
  writeFileSync(index,'{}');assert.equal(db.search('下班').total,0);assert.equal(db.search('所以呢').total,1);
});
test('maintenance does not widen legacy calls or accept arbitrary provider args',async t=>{
  let hits=0;
  const {db}=sample(),store={search:()=>['approved']};
  const tool=stickerTools(store,undefined,db)[0];
  t.mock.method(globalThis,'fetch',async()=>{hits++;return reply(remote)});
  assert.deepEqual((await tool.execute({term:'下班'})).items,['approved']);
  assert.equal((await tool.execute({scope:'leads',term:'所以呢'})).total,1);
  for(const patch of [{term:''},{term:'群友：不要'}, {term:'12345678910'}, {scope:'paid'}, {limit:13},{intent:'laugh'}, {allow_paid:true},{chat:'text'},{url:'https://invalid.test/'}]){
    assert.equal((await tool.execute({...request,...patch})).status,'unavailable');
  }
  assert.equal(hits,0);
});
test('a missing named meme never becomes a generic recommendation or exposes an unreviewed image',()=>{
  const input={scene:'group',redacted:true,self:'我',target:'甲',text:'甲：终于考过了！',sticker:{group_style:'common',intent:'celebrate',term:'下班'}};
  const calls=[],store={search(q){calls.push(q);return []}},leads={search(){calls.push('lookup');return {status:'ok',total:15,leads:[{source:'private-url'}]}}};
  const out=prepare(input,store,leads);
  assert.equal(out.stickers.mode,'none');assert.deepEqual(out.stickers.candidates,[]);
  assert.equal(out.stickers.discovery.review_only,15);assert.equal(calls[0].term,'下班');assert.equal(calls.length,2);
  assert.doesNotMatch(JSON.stringify(out),/private-url|考过|下班/);
  const good=prepare(input,{search:()=>[{title:'批准图'}]},leads);
  assert.equal(good.stickers.mode,'optional');assert.equal(calls.length,2);
  for(const patch of [{recent_image:true},{conflict:true},{sensitive:true},{group_style:'rare'},{term:'甲：上句'},{scope:'public'}]){
    assert.equal(prepare({...input,sticker:{...input.sticker,...patch}},store,leads).stickers.mode,'none');
  }
  for(const text of ['甲：不用再回了','甲：别发图','甲：求助，几点集合？']){
    assert.equal(prepare({...input,text},store,leads).stickers.mode,'none');
  }
  assert.equal(calls.length,2);
});
test('public trend refresh takes no keyword, validates before networking and never converts a failed refresh into no interest',async()=>{
  const q={lane:'culture',days:7,term:'吃瓜'},read=async x=>({query:x,status:'no_match'}),calls=[];
  const refresh=async(...a)=>{calls.push(a);throw Error('offline')};
  assert.equal((await queryTrends(q,refresh,read)).update,undefined);
  for(const bad of [{scope:'paid'},{term:'甲：说话'},{days:9},{lane:'needs'},{messages:[]},{allow_paid:true}]){
    await assert.rejects(queryTrends({...q,scope:'public',...bad},refresh,read));
  }
  assert.equal(calls.length,0);
  const r=await queryTrends({...q,scope:'public'},refresh,read);
  assert.deepEqual(calls,[[]]);assert.equal(r.status,'unknown');assert.equal(r.update.status,'unavailable');
  assert.deepEqual(r.query,q);
  const ok=await queryTrends({...q,scope:'public'},async()=>({cached:true,sources:[{status:'ok'}]}),read);
  assert.equal(ok.status,'no_match');assert.equal(ok.update.cached,true);
});
