import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {apply} from '../lib/index.js';
const name='热点与话术';
test('rc.5 client follows sidebar slot lifetime without duplicate panels',async()=>{
  let client,stop;
  vm.runInNewContext(readFileSync(new URL('../lib/client.js',import.meta.url),'utf8'),
    {queueMicrotask,window:{__ModuleLoader__:{load:value=>{client=value}}}});
  const callbacks=new Map(),slots=new Map();
  const plugin=client.factory(module=>{assert.equal(module,'react');return {}});
  plugin.apply({effect:fn=>{stop=fn()},slots:{
    inject:(key,callback)=>callbacks.set(key,callback),
    register:(row,component)=>{
      assert.equal(typeof component,'function');
      assert.ok(!slots.has(row.name));
      slots.set(row.name,row);
      return ()=>slots.delete(row.name);
    }
  }});
  assert.equal(slots.size,0);
  const disposeSidebar=callbacks.get('sidebar.panellist')();
  assert.equal(slots.get('main').key,slots.get('sidebar.panellist').id);
  assert.deepEqual([...slots.keys()],['main','sidebar.panellist']);
  disposeSidebar();
  stop();
  assert.equal(slots.size,0);
});

test('one name and one panel, retaining the existing package and all writing entry points',async()=>{
  const pkg=JSON.parse(readFileSync(new URL('../package.json',import.meta.url),'utf8'));
  let client;
  vm.runInNewContext(readFileSync(new URL('../lib/client.js',import.meta.url),'utf8'),
    {window:{__ModuleLoader__:{load:v=>{client=v}}}});
  assert.equal(pkg.displayName,name);
  assert.equal(client.id,pkg.name);
  const slots=new Set();
  let install,dispose;
  client.factory(()=>({})).apply({slots:{inject:(_,cb)=>{install=cb},register:row=>{slots.add(row);return ()=>slots.delete(row)}},effect:f=>{dispose=f()}});
  install();install();
  assert.equal(slots.size,2);
  assert.deepEqual([...slots].filter(s=>s.name==='sidebar.panellist').map(s=>s.label()),[name]);
  dispose();assert.equal(slots.size,0);
  const defs=new Map();
  const cleanups=[];
  apply({effect:f=>cleanups.push(f()),webServer:{register:()=>()=>{}},tools:{register:t=>{assert.ok(!defs.has(t.name));defs.set(t.name,t)},get:n=>defs.get(n)}});
  try{
    assert.equal((await defs.get('hotspot_help').execute({})).title,name+'使用方法');
    const usage=await defs.get('huashu_help').execute({});
    assert.equal(usage.title,name);
    assert.equal(usage.scenes.length,7);
    assert.ok(usage.start.includes('/huashu'));
    await assert.rejects(defs.get('huashu_trends').execute({messages:[]}));
    for(const [id,max] of [['hotspot_problem_batch',10],['hotspot_find',30]]){
      assert.deepEqual(defs.get(id).parameters.properties.limit.enum,Array.from({length:max},(_,i)=>i+1));
    }
    for(const n of [0,4]) {
      const row={finding:'测试',evidence_urls:['https://example.org']};
      for(const findings of [Array(n).fill(row),[{...row,evidence_urls:Array(n).fill('https://example.org')}]])
        await assert.rejects(defs.get('hotspot_radar_publish').execute({findings}),/引用均限/);
    }
    for(const [keyword,request_id] of [['A','id'],['词'.repeat(81),'id'],['关键词',''],['关键词','A'.repeat(97)]])
      await assert.rejects(defs.get('hotspot_topic_search').execute({keyword,request_id}),/搜索词或请求号无效/);
    await assert.rejects(defs.get('hotspot_topic_read').execute({topic_id:'invalid'}),/无效的选题编号/);
  }finally{for(const fn of cleanups.reverse())fn?.()}
});
