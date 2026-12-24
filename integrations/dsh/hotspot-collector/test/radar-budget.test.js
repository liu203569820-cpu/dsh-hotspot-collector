import assert from "node:assert/strict";
import test from "node:test";
import {mkdtempSync,rmSync} from "node:fs";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {openBudgetLedger,registerBudget,spendForDay} from "../lib/radar-budget.js";
import {makeFastReview} from "../lib/fast-review.js";
import {makeTopicSearch} from "../lib/topic-search.js";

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

test("radar model, Fast review, and DSH topic search share the same ¥0.50/day cap", async t => {
  const dir = mkdtempSync(join(tmpdir(), "shared-other-budget-"));
  const budgetFile = join(dir, "budget.sqlite3");
  const ledger = openBudgetLedger(budgetFile);
  t.after(() => { ledger.close(); rmSync(dir, {recursive:true, force:true}); });

  const dayTime = Date.parse("2026-12-07T07:00:00+08:00");
  // 1. 晨报研判先花掉 ¥0.45（45,000,000 units）
  const r1 = ledger.reserve(admission(dayTime, [step()], 45_000_000));
  ledger.settle(r1, counts(450_000), dayTime);

  // 2. DSH 联网发现消耗 2 次查询（每次 ¥0.02 = ¥0.04，合计 ¥0.49）
  let webCalls = 0;
  const search = makeTopicSearch(
    () => ({search: async () => { webCalls++; return {sources:[{url:"https://www.douyin.com/video/7710000000000000101"}]}; }}),
    async () => null,
    {ledgerFile: join(dir, "topic.sqlite3"), budget: ledger, now: () => dayTime}
  );
  const res = await search.find("考试报名", "req-search-1");
  assert.equal(webCalls, 2);
  assert.equal(res.query_count, 2);
  assert.equal(ledger.summary(dayTime).spent_cny_est, 0.49);

  // 3. 剩余仅 ¥0.01，再发新词联网搜索（需 ¥0.02）应被 429 拦截且不调用上游
  await assert.rejects(
    search.find("另一个新词", "req-search-2"),
    err => err.status === 429 && err.payload?.error?.code === "OTHER_DAILY_BUDGET_EXCEEDED"
  );
  assert.equal(webCalls, 2);

  // 4. Fast 深读仍受同一 ¥0.50 池约束：¥0.01 余量够跑 1 次小样本（实算 ¥0.0009），但超额则直接跳过
  let fastCalls = 0;
  const review = makeFastReview({
    now: () => dayTime,
    budget: ledger,
    getEvidence: async ({run_id}) => [{url:"https://www.douyin.com/video/7710000000000000101", comment_id:"c-" + run_id, text:"卡住了-" + run_id}],
    complete: async ({onUsage}) => {
      fastCalls++;
      onUsage?.(counts(500, 0, 100)); // 500*100 + 100*400 = 90,000 units (¥0.0009)
      return "卡点见 [1]";
    },
  });
  const okFast = await review({run_id: "r1"});
  assert.equal(okFast.state, "done");
  assert.equal(fastCalls, 1);

  // 5. 再补占 900,000 units（¥0.009，合计 ¥0.4999）后，新的 Fast 深读与晨报研判都会被拦在 ¥0.50 以内
  ledger.reserveOther({kind: "fast_review", time: dayTime, estimate: 900_000});
  const blockedFast = await review({run_id: "r2"});
  assert.equal(blockedFast.state, "skipped");
  assert.match(blockedFast.reason, /¥0\.50/);
  assert.equal(fastCalls, 1);

  const eventsAfter = [step(), reply(1, dayTime, counts(450_000)), step(2)];
  assert.throws(() => ledger.reserve(admission(dayTime, eventsAfter, 500_000)), /超过 ¥0\.50/);
  assert.ok(ledger.summary(dayTime).spent_cny_est <= 0.50);

  // 6. 北京时间次日自动重置为满额 ¥0.50
  const nextDay = Date.parse("2026-12-08T07:00:00+08:00");
  assert.equal(ledger.summary(nextDay).spent_cny_est, 0);
  assert.equal(ledger.summary(nextDay).remaining_cny_est, 0.5);
});
