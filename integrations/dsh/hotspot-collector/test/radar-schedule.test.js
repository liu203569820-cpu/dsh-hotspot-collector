import assert from "node:assert/strict";
import {mkdtemp, rm} from "node:fs/promises";
import {join} from "node:path";
import {tmpdir} from "node:os";
import test from "node:test";
import {ensureDailySchedule} from "../lib/radar-schedule.js";

const makeTask = (cwd, fields={}) => ({
  id:"schedule-test",title:"微程热点晨报",prompt:"雷达",status:"active",kind:"cron",expression:"0 7 * * *",
  timeZone:"Asia/Shanghai",scheduledAt:new Date(Date.now()+86400000).toISOString(),
  target:{kind:"new_once",sessionId:"session-test",create:{cwd}},...fields
});
async function fixture(t) {
  const cwd = await mkdtemp(join(tmpdir(),"weicheng-schedule-test-"));
  t.after(()=>rm(cwd,{recursive:true,force:true}));
  const rows = [], records = [], calls = [];
  const service = {
    list:async({offset,limit})=>({items:rows.slice(offset,offset+limit),total:rows.length}),
    create:async(req)=>{
      calls.push("create");
      assert.deepEqual(req.timing,{kind:"cron",cron:{expression:"0 7 * * *",time_zone:"Asia/Shanghai"}});
      assert.deepEqual(req.target,{kind:"new_once",create:{cwd}});
      const task = makeTask(cwd); rows.push(task); return task;
    },
    view:async({id})=>rows.find(v=>v.id===id),
    history:async()=>({records:[...records],earlierRecordsPruned:false,earlierRecordsUnavailable:false}),
    run:async()=>{
      calls.push("run");
      const task = rows[0];
      task.target={kind:"session",sessionId:"session-test"};
      records.push({scheduledAt:new Date().toISOString(),deliveredAt:new Date().toISOString(),targetSessionId:"session-test",prompt:"sensitive-text"});
      return task;
    }
  };
  return {cwd,rows,records,calls,service,invoke:(args={})=>ensureDailySchedule({schedule:service},{cwd,prompt:"雷达",...args})};
}
test("fresh Host creates dedicated schedule, reports read-back before run, verifies native history",async t=>{
  const f = await fixture(t);
  const got = await f.invoke({runNow:true,onSaved:r=>{assert.equal(r.status,"active_verified");assert.deepEqual(f.calls,["create"]);}});
  assert.equal(got.status,"inbox_delivery_verified"); assert.equal(got.sessionId,"session-test");
  assert.ok(got.nextAt); assert.equal(got.history.length,1); assert.ok(!JSON.stringify(got).includes("sensitive-text"));
  const retry = await f.invoke({runNow:true}); assert.equal(retry.status,"delivered_today"); assert.deepEqual(f.calls,["create","run"]);
});
test("read back only by default; prior completed target must match its recorded binding",async t=>{
  const f = await fixture(t); assert.equal((await f.invoke()).status,"active_verified");
  f.rows[0].target={kind:"session",sessionId:"someone-else"};
  assert.equal((await f.invoke({runNow:true})).status,"conflict_target"); assert.deepEqual(f.calls,["create"]);
});
test("multiple titles, unrelated targets, and mismatched prompts never create or deliver",async t=>{
  const f=await fixture(t);
  f.rows.push(makeTask(f.cwd),makeTask(f.cwd,{id:"duplicate"}));
  assert.equal((await f.invoke({runNow:true})).status,"conflict_multiple_titles");
  f.rows.pop(); f.rows[0].target.create.cwd=join(f.cwd,"other");
  assert.equal((await f.invoke({runNow:true})).status,"conflict_target");
  f.rows[0]=makeTask(f.cwd,{prompt:"other"}); assert.equal((await f.invoke({runNow:true})).status,"conflict_readback");
  assert.deepEqual(f.calls,[]);
});
test("an already bound external session requires independently verified target identity",async t=>{
  const f=await fixture(t); f.rows.push(makeTask(f.cwd,{target:{kind:"session",sessionId:"session-test"}}));
  assert.equal((await f.invoke()).status,"conflict_target");
  assert.equal((await f.invoke({expectedSessionId:"session-test"})).status,"active_verified"); assert.deepEqual(f.calls,[]);
});
test("delivery history pagination detects an already delivered run before calling run",async t=>{
  const f=await fixture(t); f.rows.push(makeTask(f.cwd));
  f.service.history=async ({before})=>before
    ? {records:[{deliveredAt:new Date().toISOString(),scheduledAt:new Date().toISOString(),targetSessionId:"session-test"}]}
    : {records:[],nextBefore:"next-page"};
  assert.equal((await f.invoke({runNow:true})).status,"delivered_today"); assert.deepEqual(f.calls,[]);
});
test("in-flight, unavailable history, or near scheduled tick avoid duplicate manual run",async t=>{
  const f=await fixture(t); f.rows.push(makeTask(f.cwd,{executionActive:true}));
  assert.equal((await f.invoke({runNow:true})).status,"delivery_pending");
  delete f.rows[0].executionActive;
  f.rows[0].scheduledAt=new Date(Date.now()+1000).toISOString();
  assert.equal((await f.invoke({runNow:true})).status,"scheduled_occurrence_pending");
  f.service.history=async()=>({records:[],earlierRecordsUnavailable:true});
  assert.equal((await f.invoke({runNow:true})).status,"history_incomplete"); assert.deepEqual(f.calls,[]);
});
