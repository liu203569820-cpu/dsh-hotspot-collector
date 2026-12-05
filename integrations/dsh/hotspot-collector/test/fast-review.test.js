import assert from "node:assert/strict";
import test from "node:test";
import {makeFastReview, offPeakWindow} from "../lib/fast-review.js";

const beijing = time => Date.parse(time + "+08:00");
const weekend = beijing("2026-12-05T10:00:00");
const url = "https://www.douyin.com/note/1000000000000000101";
const row = {url, comment_id:"7610000000000000001", text:"重新报名后仍然删不掉旧材料。", parent_text:"可以替换吗？"};
const run = {run_id:"real_recent_20261204"};

test("uses Beijing peak boundaries, guard interval, weekends and statutory holidays", () => {
  for (const time of ["2026-12-07T08:58:59","2026-12-07T12:00:00","2026-12-07T18:00:00",
      "2026-12-05T10:00:00","2026-02-17T15:00:00","2027-06-09T10:00:00"]) {
    assert.equal(offPeakWindow(beijing(time)),true,time);
  }
  for (const time of ["2026-12-07T08:59:00","2026-12-07T09:00:00","2026-12-07T11:59:59",
      "2026-12-07T13:59:00","2026-12-07T14:00:00","2026-12-07T17:59:59","2028-02-01T10:00:00"]) {
    assert.equal(offPeakWindow(beijing(time)),false,time);
  }
  assert.equal(offPeakWindow(NaN),false);
});

test("invalid IDs, empty evidence and a peak window never dispatch", async () => {
  let reads = 0, calls = 0;
  let clock = weekend;
  const review = makeFastReview({now:()=>clock, getEvidence:async () => {reads++; return [];},
    complete:async () => {calls++; return "[1]";}});
  for (const args of [null,{}, {run_id:"../x"}, {topic_id:"other"}, {...run,topic_id:"topic_x"}, {...run,prompt:"x"}])
    await assert.rejects(review(args), e => e.status === 422);
  assert.equal(reads,0);
  clock = beijing("2026-12-07T10:00:00");
  assert.equal((await review(run)).state,"skipped");
  clock = weekend;
  assert.equal((await review(run)).state,"skipped");
  assert.equal(calls,0);
});

test("time is checked after evidence retrieval and again at provider dispatch", async () => {
  let clock = weekend, calls = 0;
  const review = makeFastReview({now:()=>clock,getEvidence:async()=>{
    clock=beijing("2026-12-07T10:30:00"); return [row];
  },complete:async()=>{calls++; return "[1]";}});
  assert.equal((await review(run)).state,"skipped");
  assert.equal(calls,0);
  clock = weekend;
  const deferred = makeFastReview({now:()=>clock,getEvidence:async()=>[row],
    complete:async ({checkWindow})=>{
      clock=beijing("2026-12-07T13:59:45");
      assert.equal(checkWindow(),false);
      return {state:"skipped",reason:"时段已变化"};
    }});
  assert.equal((await deferred(run)).state,"skipped");
});

test("sends only numbered bounded excerpts, masks contact details, attaches local refs", async () => {
  const lines=Array.from({length:7},(_,i)=>({...row,comment_id:String(11111+i),nickname:"昵称不外发",
    text:"微信号:abc_123 邮箱 test@example.net 138 1234 5678 99000000000000000X https://test.invalid/marketing t.cn/abcd @某路人 "+ "失效".repeat(150)}));
  let sent;
  const review=makeFastReview({now:()=>weekend,getEvidence:async()=>lines,complete:async args=>{
    sent=args; return "具体卡点来自反馈 [1]，后续结果待核。";
  }});
  const result=await review({topic_id:"topic_demo"});
  assert.equal(result.state,"done");
  assert.equal(result.refs.length,5);
  assert.equal(result.refs[0].url,url); assert.equal(result.refs[0].comment_id,"11111");
  const payload=JSON.stringify(sent.messages);
  for (const forbidden of [url,"11111","昵称不外发","abc_123","test@example.net","138 1234 5678",
    "99000000000000000X","test.invalid","t.cn/abcd","某路人"]) assert.ok(!payload.includes(forbidden),forbidden);
  const excerpts=JSON.parse(sent.messages[1].content);
  assert.deepEqual(excerpts.map(x=>x.n),[1,2,3,4,5]);
  assert.deepEqual(excerpts.map(x=>x.work),[1,1,1,1,1]);
  assert.equal(excerpts[0].text,result.refs[0].text);
  assert.equal(excerpts[0].parent_text,row.parent_text);
  assert.ok(excerpts[0].text.length<=160);
  assert.equal(sent.maxTokens,384);
});

test("concurrent equal evidence shares one completion; cache binds to actual excerpts",async()=>{
  let calls=0, change=false, release;
  const ready=new Promise(resolve=>{release=resolve;});
  const review=makeFastReview({now:()=>weekend,getEvidence:async()=>[change?{...row,text:"已解决"}:row],
    complete:async()=>{calls++; await ready; return "反馈见 [1]";}});
  const a=review(run),b=review({topic_id:"topic_demo"});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls,1);
  release();
  assert.equal((await a).state,"done"); assert.equal((await b).state,"done");
  assert.equal((await review(run)).cached,true);
  change=true;
  assert.equal((await review(run)).cached,false); assert.equal(calls,2);
});

test("bad references and provider failures never cause automatic retries or a success cache entry",async()=>{
  let calls=0;
  const review=makeFastReview({now:()=>weekend,getEvidence:async()=>[row],complete:async()=>{
    calls++;
    if(calls===1) throw new Error("provider unavailable");
    return calls===2 ? "证据 [9]" : "参考 [1]";
  }});
  await assert.rejects(review(run));
  assert.equal(calls,1);
  assert.equal((await review(run)).state,"skipped");
  assert.equal((await review(run)).state,"done");
  assert.equal(calls,3);
});
