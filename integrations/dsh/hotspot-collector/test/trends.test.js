import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {mkdtempSync,writeFileSync,mkdirSync,readFileSync,symlinkSync} from 'node:fs';
import {join,dirname} from 'node:path';
import { fixtureTempDir } from './fixture-temp.js';
import {readTrends,trendsTool} from '../lib/writing/trends.js';
const now=Date.parse('2026-12-13T00:10:00+08:00'), date='2026-12-12', observed_at='2026-12-12T23:50:00+08:00';
const fixture=()=>mkdtempSync(join(fixtureTempDir(),'trends-'));
const item=(id,n,other={})=>({platform:'dcloud',id,url:'https://github.com/test/demo/issues/'+n+'?utm_source=ignore',status:'ok',title:'原帖'+n,observed_at,...other});
function save(root,items,key=date,mode='daily',extra={}) {
  const path=join(root,key,mode,'report.json');
  mkdirSync(dirname(path),{recursive:true});
  writeFileSync(path,JSON.stringify({date:key,mode,items,inspected:items.length,status:'complete',finished_at:observed_at,...extra}));
  return path;
}
test('An absent window stays unknown. No chat, arbitrary input path, or date overrun', async()=>{
  assert.equal((await readTrends({},fixture(),now)).status,'unknown');
  for(const v of [null,[],{days:0},{days:8},{days:1.5},{path:'other'},{term:'小明：昨天'}, {term:'13800138000'},{term:'../'}, {messages:[]}])
    await assert.rejects(trendsTool.execute(v));
});
test('Fixed window, timezone, corrupt, partial, future, bad mode, late arrivals, private rows and no rewriting',async()=>{
  const root=fixture();
  const path=save(root,[item('a',1,{observed_at:'2026-12-12T16:01:00Z'}),item('b',2,{platform:'qqchannel'}),
    item('c',3,{observed_at:'2026-12-14T11:00:00Z'}),item('d',4,{title:'加群 13800138000'}),
    item('e',5,{url:'https://bad@github.com/test/demo/issues/5'}),item('f',6,{url:'https://github.com.evil.invalid/test/demo/issues/6'})],
    date,'daily',{status:'partial',finished_at:'2026-12-12T16:02:00Z'});
  const before=readFileSync(path);
  save(root,[],date,'special',{inspected:9});
  save(root,[], '2026-12-13','daily',{finished_at:'2027-01-01T00:00:00Z'});
  writeFileSync(save(root,[],'2026-12-13','special'),'{');
  save(root,[],'2026-12-11','daily',{mode:'special'});
  const result=await readTrends({},root,now);
  assert.equal(result.rejected.length,4);
  assert.equal(result.reports[0].status,'partial');
  assert.equal(result.matching,1);
  assert.equal(result.examples[0].observedDay,'2026-12-13');
  assert.equal(result.examples[0].url,'https://github.com/test/demo/issues/1');
  assert.deepEqual(readFileSync(path),before);
  assert.equal((await readTrends({days:1},root,now)).matching,1);
  assert.equal((await readTrends({term:'周末'},root,now)).status,'no_match');
});
test('Fixed root refuses archive junctions to other directories',async()=>{
  const root=fixture(),outside=fixture();
  save(outside,[item(1,2)]);
  symlinkSync(join(outside,date),join(root,date),'junction');
  const result=await readTrends({},root,now);
  assert.equal(result.eligible,0);
  assert.equal(result.status,'unknown');
});
test('all permutations of alias chains across modes count a term once, excludes leads',async()=>{
  const a=item('a',1), b=item('b',2,{comments:[{text:'甜品留到明天'},'甜品留到明天']}),c=item('a',2);
  for(const order of [[a,b,c],[a,c,b],[b,c,a],[b,a,c],[c,a,b],[c,b,a]])for(const i of [0,1,2,3]) {
    const root=fixture();
    save(root,order.slice(0,i));
    save(root,[...order.slice(i),item('z',3)],date,'special',{leads:[item('x',4,{title:'甜品'})]});
    const r=await readTrends({term:'甜品'},root,now);
    assert.equal(r.matching,1);assert.equal(r.eligible,2);
    assert.equal(r.examples[0].field,'comment');
    assert.equal(r.examples[0].publishedDay,null);
  }
});
test('counts never limited by example budget, replay never doubles, truncated source never implies zero',async()=>{
  for(let n=1;n<=15;n++) {
    const root=fixture(),items=Array.from({length:n},(_,i)=>item(i,i));
    save(root,items);
    save(root,items,date,'special');
    const r=await readTrends({},root,now);
    assert.equal(r.examples.length,Math.min(5,n));
    assert.equal(r.matching,n);
    assert.equal(r.eligible,n);
  }
});
