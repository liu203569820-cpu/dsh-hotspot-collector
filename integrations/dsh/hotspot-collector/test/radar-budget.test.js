import assert from "node:assert/strict";
import test from "node:test";
import {mkdtempSync,rmSync} from "node:fs";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {openBudgetLedger,registerBudget,spendForDay} from "../lib/radar-budget.js";

const morning=Date.parse("2026-12-05T07:00:00+08:00");
const route={provider:"deepseek-official",model:"deepseek-flash",reasoningEffort:"off"};
const step=(seq=0)=>({type:"step/start",seq,data:{turn:1,step:1}});
const counts=(input,cache=0,output=0)=>({inputTokens:input,cacheReadTokens:cache,cacheWriteTokens:0,outputTokens:output,totalTokens:input+cache+output});
const reply=(seq,time,usage)=>({type:"assistant/message",seq,time,data:{turn:1,step:1,message:{source:route},usage}});
const admission=(time,events,estimate)=>({sessionId:"s",time,events,startSeq:events.length,estimate});

test("import real usage shape, count the final receipt once, distinguish cache hits and unknown",()=>{
  const usage=counts(34242,58880,1023);
  const event=reply(1,morning,usage);
  event.data.stream=[{type:"chunk",chunk:{type:"usage",usage}}];
  assert.equal(spendForDay([event],[],"2026-12-05"),3951160);
  assert.equal(spendForDay([event],[],"2026-12-06"),0);
  event.data.usage.totalTokens++;
  assert.throws(()=>spendForDay([event],[],"2026-12-05"),/未知/);
});

test("two DB connections cannot spend in parallel; persists on reopen, respects Beijing day and unknown usage",t=>{
  const dir=mkdtempSync(join(tmpdir(),"radar-budget-test-"));
  t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const file=join(dir,"ledger.sqlite3");
  const one=openBudgetLedger(file),two=openBudgetLedger(file);
  const first=one.reserve(admission(morning,[step()],2_000_000));
  assert.throws(()=>two.reserve(admission(morning,[step()],2_000_000)),/进行中/);
  one.settle(first,counts(80_000),morning);
  one.close();
  const firstLog=[step(),reply(1,morning,counts(80_000)),step(2)];
  // ¥0.08 is already on disk: reopening the ledger leaves ¥0.42 for today.
  assert.throws(()=>two.reserve(admission(morning,firstLog,42_000_001)),/超过 ¥0\.50/);
  const second=two.reserve(admission(morning,firstLog,42_000_000));
  two.settle(second,undefined,morning);
  assert.throws(()=>two.reserve(admission(morning,firstLog,1)),/未知/);
  assert.ok(two.reserve(admission(morning+86_400_000,firstLog,50_000_000)));
  two.close();
});

test("a call spanning midnight is charged to its dispatch day, even after a crash",t=>{
  const ledger=openBudgetLedger(":memory:"); t.after(()=>ledger.close());
  const last=Date.parse("2026-12-05T23:59:58+08:00");
  ledger.reserve(admission(last,[step()],2_000_000));
  const nextDay=last+5_000;
  const events=[step(),reply(1,nextDay,counts(70_000)),step(2)];
  assert.ok(ledger.reserve(admission(nextDay,events,48_000_000)));
});

test("a small current request is admissible after same-day compaction or a large previous day", async t=>{
  for (const previousTime of [morning-1, morning-86_400_000]) {
    const ledger = openBudgetLedger(":memory:"); t.after(()=>ledger.close());
    const events = [reply(0,previousTime,counts(500,250_000)),step(1)];
    const session = {id:"s", ownEvents:()=>events, seq:events.length};
    const hooks = {};
    registerBudget({on(k,fn){hooks[k]=fn;},sessions:{get:()=>session}},
      {sessionId:"s",ledger,now:()=>morning,collect:()=>{}});
    const config=await hooks["agent/request"]({agent:{session}},()=>route);
    const options={...config,sessionId:"s",messages:[{role:"user",content:[{type:"text",text:"继续"}]}]};
    let calls=0;
    const stream=hooks["llm/stream"](options,async function*(){calls++;yield {type:"usage",usage:counts(50)};yield {type:"finish"};});
    for await (const chunk of stream) assert.ok(chunk.type);
    assert.equal(calls,1);
  }
});

test("actual stream boundary clamps output, isolates other chats and starts free collection only for a blocked scheduled turn",async t=>{
  const callbacks={}, session={id:"s",ownEvents:()=>events,get seq(){return events.length;}};
  const ledger=openBudgetLedger(":memory:"); t.after(()=>ledger.close());
  const events=[step()];
  let calls=0, collects=0;
  registerBudget({on(key,cb){callbacks[key]=cb;},sessions:{get:()=>session}}, {
    sessionId:"s", ledger, collect:()=>{collects++;},now:()=>morning
  });
  const config=await callbacks["agent/request"]({agent:{session}},async()=>({...route,maxTokens:64000}));
  assert.equal(config.maxTokens,1024);
  assert.equal((await callbacks["agent/request"]({agent:{session:{id:"other"}}},async()=>({...route,maxTokens:64000}))).maxTokens,64000);
  const opt={...config,sessionId:"s",messages:[],tools:[]};
  const next=async function*(){calls++;yield {type:"usage",usage:counts(498_000)}; yield {type:"finish"};};
  for await(const chunk of callbacks["llm/stream"](opt,next)) assert.ok(chunk.type);
  assert.equal(calls,1);
  events.push(reply(1,morning,counts(498_000)),{type:"turn/start",seq:2,data:{turn:2}},step(3));
  assert.throws(()=>callbacks["llm/stream"](opt,next),/超过/);
  assert.equal(collects,0);
  events.push({type:"user/message",seq:4,data:{source:{kind:"schedule"}}});
  assert.throws(()=>callbacks["llm/stream"](opt,next),/超过/);
  await Promise.resolve();
  assert.equal(collects,1);
  assert.equal(calls,1);
  assert.equal(callbacks["llm/stream"]({...opt,sessionId:"other"},()=>42),42);
});
