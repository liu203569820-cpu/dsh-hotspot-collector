import assert from "node:assert/strict";
import test from "node:test";
import {requestSpecialBrief} from "../lib/radar-followup.js";

const target = {date:"2026-12-05",sessionId:"session-dedicated"};
const receipt = {date:target.date,mode:"special",status:"partial",evidence:[{index:1}]};

test("special followup addresses only the selected Session with one stable queue request ID", async () => {
  const requests = [];
  const ctx = {sessionController:{prompt(input,signal) {
    assert.equal(signal.aborted,false);
    requests.push(input);
    return {accepted:true};
  }}};
  const read = async (args) => {
    assert.deepEqual(args,{date:target.date,mode:"special"});
    return receipt;
  };
  const first = await requestSpecialBrief(ctx,target,read);
  assert.equal(first.status,"queued");
  assert.deepEqual(await requestSpecialBrief(ctx,target,read),first);
  assert.deepEqual(requests[0],requests[1]);
  assert.equal(requests[0].sessionId,target.sessionId);
  assert.equal(requests[0].mode,"queue");
  assert.match(requests[0].content[0].text,/hotspot_radar_read/u);
  assert.match(requests[0].content[0].text,/hotspot_radar_publish/u);
});

test("no prompt for a pending, empty, published or mismatched special report", async () => {
  for (const [override,expected] of [
    [{status:"not_found"},"not_found"], [{status:"in_progress"},"in_progress"],
    [{evidence:[]},"no_evidence"], [{agent_brief:{source:"DSH"}},"already_published"]
  ]) {
    const result = await requestSpecialBrief({},target,async () => ({...receipt,...override}));
    assert.equal(result.status,expected);
  }
  await assert.rejects(requestSpecialBrief({},target,async () => ({...receipt,mode:"daily"})),/不匹配/u);
  await assert.rejects(requestSpecialBrief({},{...target,sessionId:""},async () => receipt),/会话 ID/u);
});
