import test from 'node:test';
import assert from 'node:assert/strict';
import {mergedBudget, makeHandler} from '../lib/index.js';
test('only a guarded read with a fixed window can reach writing samples',async()=>{
 const calls=[];
 const registry={get:name=>({execute:args=>{calls.push({name,args});return {examples:[]}}})};
 for(const [method,query,denial,status] of [['GET','days=3',401,401],['POST','days=3',undefined,405],['GET','days=1',undefined,400],['GET','days=7&text=secret',undefined,400],['GET','days=3',undefined,200],['GET','days=7',undefined,200]]){
  const handler=makeHandler(()=>({requestRejection:()=>denial}),()=>registry);
  const res={setHeader(){},writeHead(code,headers){this.code=code;this.headers=headers},end(){}};
  await handler({method,url:'/api/hotspot-collector/api/writing/trends?'+query},res);
  assert.equal(res.code,status);assert.equal(res.headers['cache-control'],'no-store');
 }
 assert.deepEqual(calls,[3,7].map(days=>({name:'huashu_trends',args:{days}})));
});
test('use the current shared holds while the legacy Python process remains up',()=>{
 const day='2026-12-13',report={day,douyin:{day,cap_cny:.5,spent_cny_est:.2},other:{day,spent_cny_est:.05}};
 const joint=mergedBudget(report,{day,cap_cny:.5,spent_cny_est:.37,remaining_cny_est:.13});
 assert.deepEqual(joint.total,{cap_cny:1,spent_cny_est:.57,remaining_cny_est:.43});
 assert.equal(report.other.spent_cny_est,.05);
 assert.throws(()=>mergedBudget(report,{day:'2026-12-14'}),/day_changed/);
});
