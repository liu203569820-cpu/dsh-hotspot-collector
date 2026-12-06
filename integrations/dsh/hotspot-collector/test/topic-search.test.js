import assert from "node:assert/strict";
import {mkdtempSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {makeTopicSearch} from "../lib/topic-search.js";

function ledger(t) {
  const directory = mkdtempSync(join(tmpdir(), "hotspot-topic-"));
  t.after(() => rmSync(directory, {recursive:true, force:true}));
  return join(directory, "search.sqlite3");
}

test("daily receipt survives restart, normalizes equivalent words and preserves partial status", async t => {
  const file = ledger(t);
  let clock = Date.parse("2026-12-05T15:55:00Z");
  let calls = 0;
  const host = () => makeTopicSearch(() => ({search:async () => {
    if (++calls % 2 === 0) throw Error("provider offline");
    return {sources:[{url:"https://www.douyin.com/video/7710000000000000101"}]};
  }}), async () => null, {ledgerFile:file, now:() => clock});

  const first = await host().find("ＡＩ　报名","request-1");
  assert.equal(first.index_state,"partial");
  assert.equal(first.query_count,2);
  assert.equal(first.candidates.length,1);
  assert.equal((await host().find("ai  报名","request-2")).query_count,0);
  clock += 10 * 60_000;
  const replay = await host().find("AI 报名","request-1");
  assert.equal(replay.index_day,"2026-12-05");
  assert.equal(replay.index_state,"partial");
  assert.equal(calls,2);
  await assert.rejects(host().find("其他问题","request-1"), e => e.status === 409);
  assert.equal((await host().find("ai 报名","request-3")).index_day,"2026-12-06");
  assert.equal(calls,4);
});

test("concurrent hosts and repeated clicks never dispatch a second unresolved lookup", async t => {
  const file = ledger(t);
  let start, fail, calls = 0;
  const started = new Promise(resolve => {start=resolve;});
  const host = () => makeTopicSearch(() => ({search:() => {
    calls++;
    start();
    return new Promise((resolve,reject) => {fail=reject;});
  }}), async () => null, {ledgerFile:file});
  const owner = host().find("查询失败","failed-1");
  await started;
  await assert.rejects(host().find("查询失败","failed-2"), e => e.status === 409);
  fail(Error("unknown provider result"));
  await assert.rejects(owner,e => e.status === 503);
  await assert.rejects(host().find("查询失败","failed-3"),e => e.status === 409);
  assert.equal(calls,1);
});
