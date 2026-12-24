import test from 'node:test';
import assert from 'node:assert/strict';
import {apply,makeHandler} from '../lib/index.js';
import {publicUrl} from '../lib/writing/public.js';
function setup(t){
  const tools=new Map(),close=[];
  apply({tools:{register:d=>tools.set(d.name,d),get:n=>tools.get(n)},effect:f=>close.push(f()),webServer:{register:()=>()=>{}},get(){assert.fail('external service')}});
  t.after(()=>{for(const fn of close.reverse())fn?.()});
  return tools;
}
test('billing tools explain their cost before any provider call, including legacy scripts',async t=>{
  const tools=setup(t);
  const fetch=t.mock.method(globalThis,'fetch',()=>assert.fail('unexpected fetch'));
  const routes=['hotspot_topic_search','hotspot_collect'].map(n=>[n,{keyword:'考试报名'}]);
  for(const platform of ['xiaohongshu','twitter','reddit']){
    routes.push(['hotspot_source_read',{platform,post_id:'item'}],['hotspot_source_search',{platform,query:'报名'}]);
  }
  for(const [key,args] of routes)for(const value of [undefined,false,null,'true',1,{},[]]){
    const tool=tools.get(key);
    const a={...args,request_id:'case-001',...(value===undefined?{}:{allow_paid:value})};
    const v=await tool.execute(a);
    assert.equal(v.status,'confirmation_required');assert.equal(v.charged,false);
    assert.match(JSON.parse(tool.output.render(a,v)[0].text).message,/¥0.50/);
  }
  assert.equal(fetch.mock.callCount(),0);
});
async function post(handler,path,data,headers={}){
  const req={url:'/api/hotspot-collector/api/'+path,method:'POST',headers:{'content-type':'application/json',...headers},
    async *[Symbol.asyncIterator](){yield Buffer.from(JSON.stringify(data))}};
  const res={setHeader(){},writeHead(status){this.status=status},end(s){this.body=JSON.parse(s)}};
  await handler(req,res);return res;
}
test('stale panel requests are stopped before any dispatch',async t=>{
  const denied=()=>assert.fail('unexpected dispatch');
  const fetch=t.mock.method(globalThis,'fetch',denied);
  const h=makeHandler(()=>({requestRejection(){}}),denied,denied,denied);
  const paths=['runs','topic-search','fast-review',...['twitter','reddit','xiaohongshu'].flatMap(s=>['read','search'].map(a=>'problems/sources/'+s+'/'+a))];
  for(const path of paths){
    for(const suffix of ['','?v=1'])assert.equal((await post(h,path+suffix,{allow_paid:true})).status,428);
    assert.equal((await post(h,path,{}, {'sec-fetch-site':'cross-site'})).status,403);
  }
  assert.equal(fetch.mock.callCount(),0);
});
test('search only accepts fixed scopes and no conversation fields',async()=>{
  const invoked=[];
  const h=makeHandler(()=>({requestRejection(){}}),()=>({get(n){
    assert.equal(n,'hotspot_search');return {execute(args){invoked.push(args);return {scope:args.scope}}};
  }}));
  for(const args of [{messages:['hi']},{keyword:'报名',allow_paid:true},{keyword:'报名',scope:'paid'}])
    assert.equal((await post(h,'search',args)).status,422);
  assert.equal((await post(h,'search?scope=public',{keyword:'报名'})).status,404);
  assert.equal((await post(h,'search',{keyword:'报名',scope:'local'})).status,200);
  assert.deepEqual(invoked,[{keyword:'报名',scope:'local'}]);
});
test('only canonical mobile and article URLs are retained',()=>{
  for(const [source,url] of [['weibo','https://m.weibo.cn/detail/123'],['zhihu','https://www.zhihu.com/answer/123'],['zhihu','https://zhuanlan.zhihu.com/p/123']]){
    assert.equal(publicUrl(source,url+'?ref=x#fragment'),url);
    assert.equal(publicUrl(source,url+'/more'),undefined);
  }
});
