import {strict as assert} from "node:assert";
import test from "node:test";
import {radarTools} from "../lib/radar-tools.js";

test("two scheduler calls share one daily collection and read its saved evidence", async () => {
  let count = 0, ready = false;
  const api = radarTools(".", async (_root, script, args) => {
    assert.ok(args.includes("daily"));
    if (script === "hotspot_radar.py") { assert.ok(args.includes("--allow-network")); count++; ready = true; }
    return {status:ready ? "complete" : "not_found"};
  }, true);
  const [a,b] = await Promise.all([api.collect(), api.collect()]);
  assert.equal(a.status, "complete");
  assert.deepEqual(a,b);
  await api.collect();
  assert.equal(count,1);
});

test("reading a special report does not submit another collection; publishing uses bounded findings over stdin", async () => {
  const calls = [];
  const api = radarTools(".", async (_root,script,args,input) => {
    calls.push({script,args,input}); return {status:"published"};
  });
  const key = {date:"2026-12-05",mode:"special"};
  await api.read(key);
  const findings = [{finding:"一条有出处的观察",evidence_urls:["https://example.org/original"]}];
  await api.publish({...key,findings});
  assert.ok(calls.every(c => c.script === "hotspot_radar_brief.py"));
  assert.deepEqual(calls[1].input, {findings});
  assert.throws(() => api.read({mode:"other"}));
  await assert.rejects(api.publish({...key,findings:[]}));
});

test("scheduled read waits for its pending daily worker without polling the model", async () => {
  let started, finish;
  const start = new Promise(resolve => { started = resolve; });
  const release = new Promise(resolve => { finish = resolve; });
  let reads = 0, done = false;
  const api = radarTools(".", async (_root, script) => {
    if (script === "hotspot_radar.py") {
      started();
      await release;
      done = true;
      return {status:"complete"};
    }
    reads++;
    return {status:done ? "complete" : "not_found"};
  }, true);
  const first = api.collect();
  await start;
  const second = api.read({});
  finish();
  assert.equal((await second).status, "complete");
  assert.deepEqual(await first, await second);
  assert.equal(reads, 2);
});


test("without network permission a missing report cannot start a collection", async () => {
  const calls = [];
  const api = radarTools(".", async (_root, script) => {
    calls.push(script);
    return {status:"not_found"};
  }, false);
  await assert.rejects(api.collect(), /HOTSPOT_RADAR_NETWORK/);
  assert.deepEqual(calls, ["hotspot_radar_brief.py"]);
});

test("an unrequested schedule does not register host hooks even if an old approval was copied", async t => {
  const {mkdtemp, mkdir, rm, writeFile} = await import("node:fs/promises");
  const {join} = await import("node:path");
  const {tmpdir} = await import("node:os");
  const {activateRadarSetup} = await import("../lib/radar-deployment.js");
  const {activateRadarBudget} = await import("../lib/radar-budget.js");
  const root = await mkdtemp(join(tmpdir(), "radar-opt-in-"));
  t.after(() => rm(root, {recursive:true, force:true}));
  const output = join(root, "outputs", "hotspot-radar-deployment");
  await mkdir(output, {recursive:true});
  await writeFile(join(output, "approved.json"), JSON.stringify({action:"enable_daily_7", verifyNow:true}));
  const old = process.env.HOTSPOT_RADAR_SCHEDULE;
  delete process.env.HOTSPOT_RADAR_SCHEDULE;
  try {
    const host = {inject:() => assert.fail("idle install registered an automatic hook")};
    activateRadarSetup(host, root);
    activateRadarBudget(host, root, () => assert.fail("idle install started collection"));
  } finally {
    if (old !== undefined) process.env.HOTSPOT_RADAR_SCHEDULE = old;
  }
});
