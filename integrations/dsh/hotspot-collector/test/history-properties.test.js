import assert from "node:assert/strict";
import test from "node:test";
import {DatabaseSync} from "node:sqlite";
import {mkdtempSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {makeFastReview, offPeakWindow} from "../lib/fast-review.js";
import {makeTopicSearch} from "../lib/topic-search.js";
import {openBudgetLedger, pricedUsage, spendForDay} from "../lib/radar-budget.js";

// Fixed products, no wall clock, no user data or network. Amounts are 10^-8 CNY.
const cap = 50_000_000;
const bj = stamp => Date.parse(stamp + "+08:00");
const last = bj("2026-12-07T23:59:59.999");
const usage = (inputTokens, outputTokens=0, cacheReadTokens=0, cacheWriteTokens=0) =>
  ({inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens});
const source = {provider:"deepseek-official", model:"deepseek-flash"};
const step = {type:"step/start", seq:0, data:{turn:1, step:1}};
const admit = (sessionId, estimate, time=last, events=[step]) =>
  ({sessionId, estimate, time, events, startSeq:events.length});
const event = (tokens, time=last) => ({
  type:"assistant/message", seq:1, time, data:{turn:1, step:1, message:{source}, usage:usage(tokens)}
});
const charge = (estimate, kind="topic_search", time=last) => ({estimate, kind, time});
function checkLedger(check) {
  const db = openBudgetLedger(":memory:");
  try { check(db); } finally { db.close(); }
}

test("P1 Beijing window at both ends of every minute and the two guard intervals", () => {
  for (const day of ["2026-12-07", "2026-12-05", "2026-02-17", "2027-06-09"]) {
    for (let m=0; m<1440; m++) {
      const allowed = day !== "2026-12-07" || !(m >= 539 && m < 720 || m >= 839 && m < 1080);
      const time = bj(day + "T00:00:00") + m * 60000;
      assert.equal(offPeakWindow(time), allowed, day + " minute " + m);
      assert.equal(offPeakWindow(new Date(time+59999)), allowed, day + " minute end " + m);
    }
  }
  for (const value of [NaN, Infinity, new Date(NaN)]) assert.equal(offPeakWindow(value), false);
});

test("P2 integer tariff, single final receipt and dispatch day across midnight", () => {
  for (const i of [0,1,1001]) for (const o of [0,1,384,1024])
    for (const r of [0,3,128]) for (const w of [0,7]) {
      const counts = {...usage(i,o,r,w), totalTokens:i+o+r+w};
      const expected = 100*(i+w) + 400*o + 2*r;
      assert.equal(pricedUsage(counts, last), expected);
      assert.equal(pricedUsage(counts, bj("2026-12-07T08:59:00")), 2*expected);
      assert.equal(pricedUsage({...counts, totalTokens:counts.totalTokens+1}, last), null);
      const receipt = event(0,last+1);
      receipt.data.usage = counts;
      receipt.data.stream = [{chunk:{type:"usage", usage:counts}}];
      const row = {day:"2026-12-07", started:last, startSeq:1, turn:1, step:1, cost:null};
      assert.equal(spendForDay([receipt], [row], row.day), expected);
      assert.equal(spendForDay([receipt], [row], "2026-12-08"), 0);
    }
  for (const bad of [-1, 0.5, Infinity, Number.MAX_SAFE_INTEGER]) assert.equal(pricedUsage(usage(bad), last), null);
});

test("P3 settled and pending radar costs share the cap with both other kinds and other sessions", () => {
  for (const amount of [5_000_000, 5_000_100, 25_000_000, 49_999_900, cap])
    for (const settled of [false,true]) for (const kind of ["topic_search","fast_review","radar"]) {
      checkLedger(db => {
        const id = db.reserve(admit("s1", amount));
        if (settled) db.settle(id, usage(amount/100), last);
        const reserve = n => kind === "radar" ? db.reserve(admit("s2", n)) : db.reserveOther(charge(n,kind));
        const detail = JSON.stringify({amount,settled,kind});
        assert.throws(() => reserve(cap-amount+1), /超过/, detail);
        assert.ok(reserve(cap-amount), detail);
        assert.equal(db.summary(last).spent_cny_est, 0.5, detail);
        assert.equal(db.summary(last+1).spent_cny_est, 0, detail);
      });
    }
});

test("P4 duplicate or missing settlements cannot reduce known costs, even at tariff changes", () => {
  for (const kind of ["topic_search","fast_review","radar"]) checkLedger(db => {
    const id = kind === "radar" ? db.reserve(admit("s", cap)) : db.reserveOther(charge(cap,kind));
    for (const n of [cap, cap, undefined, 0]) {
      if (kind === "radar") db.settle(id, n === undefined ? undefined : usage(n/100), last);
      else db.settleOther(id, n);
      assert.throws(() => db.reserveOther(charge(1)), {status:429}, kind + " " + n);
    }
  });
  checkLedger(db => {
    const peak = bj("2026-12-07T17:59:59.999");
    const id = db.reserve(admit("s", cap, peak));
    db.settle(id, usage(250000), peak+1);
    assert.equal(db.summary(peak).spent_cny_est, 0.5);
    db.settle(id, usage(250050), peak+1);
    assert.equal(db.summary(peak).spent_cny_est, 0.5001);
    assert.equal(db.summary(peak).remaining_cny_est, 0);
  });
});

test("P5 imported receipts survive denied reservations, repeated reads and compaction", () => {
  for (const type of ["assistant/message","assistant/attempt"]) checkLedger(db => {
    const terminal = {...event(200000), type};
    const history = [step, terminal, {...step,seq:2}];
    for (const log of [[...history,structuredClone(terminal)], history, [history.at(-1)]]) {
      assert.throws(() => db.reserve(admit("s",30_000_001,last,log)), /超过/);
      assert.equal(db.summary(last).spent_cny_est, 0.2);
      assert.throws(() => db.reserveOther(charge(30_000_001)), {status:429});
    }
    assert.ok(db.reserveOther(charge(30_000_000)));
  });
  assert.throws(() => spendForDay([event(1), event(2)], [], "2026-12-07"), /冲突/);
  checkLedger(db => {
    db.reserve(admit("s", 8_000_000));
    const log = [step,event(470000,last+1),{...step,seq:2}];
    assert.ok(db.reserve(admit("s",cap,last+1,log)));
    assert.equal(db.summary(last).spent_cny_est, 0.47);
    assert.equal(db.summary(last+1).spent_cny_est, 0.5);
  });
});

const samples = n => Array.from({length:n}, (_,i) => ({url:"https://www.douyin.com/video/70000000000000"+i}));
const aliases = ["AI 报名", "ａｉ　报名", " ＡI   报名 ", "ai\t报名"];
const conflict = code => err => err.status === 409 && err.payload?.error?.code === code;

test("P6 normalized concurrent searches, first-five cutoff, partial results, request and day scope", async () => {
  for (const size of [0,1,4,5,6]) for (const failSecond of [false,true]) {
    let time=last, calls=0;
    const perDay = size >= 5 ? 1 : 2;
    const client = makeTopicSearch(() => ({search:async () => {
      calls++;
      if (failSecond && perDay===2 && calls%2===0) throw Error("offline");
      return {sources:samples(size)};
    }}), async () => null, {now:()=>time});
    const results = await Promise.all(aliases.map((word,i) => client.find(word,"req-"+i)));
    assert.equal(calls,perDay);
    assert.deepEqual(results.map(r=>r.query_count), [perDay,0,0,0]);
    assert.equal(results[0].candidates.length,size);
    time++;
    const replay = await client.find(aliases[2],"req-0");
    assert.equal(replay.index_day,"2026-12-07");
    assert.equal(replay.index_state, failSecond && size<5 ? "partial" : "complete");
    await assert.rejects(client.find("其他选题","req-0"), conflict("REQUEST_CONFLICT"));
    assert.equal((await client.find(aliases[0],"next")).index_day,"2026-12-08");
    assert.equal(calls,2*perDay);
  }
});

test("P7 a failure releases the key only before dispatch, with no extra charge on replay", async () => {
  for (const phase of ["lookup","ready","sent"]) {
    const budget = openBudgetLedger(":memory:");
    let calls=0, first=true;
    try {
      const client = makeTopicSearch(() => ({
        searchReady:async () => !(first && phase==="ready"),
        search:async () => { calls++; if (first) throw Error("lost"); return {sources:samples(5)}; }
      }), async () => { if (first && phase==="lookup") throw Error("absent"); return null; }, {budget,now:()=>last});
      await assert.rejects(client.find(aliases[0],"id"), phase==="lookup" ? /absent/ : {status:503});
      first=false;
      if (phase==="sent") {
        for (const id of ["id","new"]) await assert.rejects(client.find(aliases[1],id),conflict("SEARCH_ALREADY_DISPATCHED"));
      } else assert.equal((await client.find(aliases[1],"id")).query_count,1);
      assert.equal(calls,1);
      assert.equal(budget.summary(last).spent_cny_est,0.02);
    } finally { budget.close(); }
  }
});

test("P8 Fast rechecks time after reading, joins concurrent evidence and never retries automatically", async () => {
  for (const n of [1,2,5,8]) for (const result of ["peak","error","bad","ok"]) {
    let now=last, calls=0;
    const review = makeFastReview({now:()=>now, getEvidence:async () => {
      if (result==="peak") now=bj("2026-12-08T13:59:00");
      return samples(n).flatMap(row => [row,row]).map(row=>({...row,comment_id:"same",text:"提交失败"}));
    }, complete:async () => {
      calls++;
      if (result==="error") throw Error("offline");
      return result==="bad" ? "[6]" : "[1]";
    }});
    const out = await Promise.allSettled([review({run_id:"a"}),review({run_id:"b"})]);
    assert.equal(calls,result==="peak" ? 0 : 1);
    for (const item of out) {
      if (result==="error") assert.equal(item.reason.status,502);
      else if (result==="ok") assert.equal(item.value.refs.length, Math.min(n,5));
      else assert.equal(item.value.state,"skipped");
    }
    if (result==="error") {
      await assert.rejects(review({run_id:"a"}),{status:502});
      assert.equal(calls,2);
    }
  }
});

test("P9 upgrade old rows, share a hold across connections and settle after close", t => {
  const root = mkdtempSync(join(tmpdir(), "synthetic-radar-"));
  const file = join(root, "fixture.sqlite3");
  t.after(() => rmSync(root,{recursive:true,force:true}));
  const old = new DatabaseSync(file);
  try {
    old.exec(`CREATE TABLE radar_requests(id INTEGER PRIMARY KEY, session TEXT, day TEXT, started INTEGER,
      startSeq INTEGER, turn INTEGER, step INTEGER, cost INTEGER);
      INSERT INTO radar_requests VALUES (1,'s','2026-12-07',0,0,1,1,5000000)`);
  } finally { old.close(); }
  const first = openBudgetLedger(file), second = openBudgetLedger(file);
  try {
    let pending;
    try {
      first.reserve(admit("other",30_000_000));
      assert.throws(() => second.reserveOther(charge(15_000_001)), {status:429});
      second.reserveOther(charge(2_000_000));
      pending = first.reserveOther(charge(3_000_000,"fast_review"));
    } finally { first.close(); }
    first.settleOther(pending,1_000_000);
    assert.deepEqual(second.summary(last), {
      day:"2026-12-07", cap_cny:0.5, spent_cny_est:0.38, remaining_cny_est:0.12,
      breakdown_cny:{radar_model:0.35, topic_search:0.02, fast_review:0.01}
    });
  } finally { second.close(); }
});
