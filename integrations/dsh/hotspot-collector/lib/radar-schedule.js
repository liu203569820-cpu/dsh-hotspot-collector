import {mkdir, readFile, writeFile} from "node:fs/promises";
import {join, resolve} from "node:path";

const title = "微程热点晨报";
const timeZone = "Asia/Shanghai";
const expression = "0 7 * * *";
const dayFormatter = new Intl.DateTimeFormat("en-CA", {timeZone, year:"numeric", month:"2-digit", day:"2-digit"});
const hostSlot = Symbol.for("weicheng.hotspot.schedule.provisioners");
const hosts = globalThis[hostSlot] ??= new WeakSet();

function samePath(a, b) {
  if (!a || !b) return false;
  const left = resolve(a), right = resolve(b);
  return process.platform === "win32" ? left.toLowerCase() === right.toLowerCase() : left === right;
}
function targetMatches(task, cwd, sessionId) {
  const target = task?.target;
  if (!target?.sessionId) return false;
  if (target.kind === "new_once") return samePath(target.create?.cwd, cwd) && (!sessionId || target.sessionId === sessionId);
  // The Host replaces new_once with session at its first delivery and no longer exposes the cwd.
  return target.kind === "session" && target.sessionId === sessionId;
}
function scheduleMatches(task, prompt) {
  return task.status === "active" && task.title === title && task.prompt === prompt && task.timeZone === timeZone &&
    ((task.kind === "cron" && task.expression === expression) || (task.kind === "daily" && task.time === "07:00:00.000"));
}
function receipt(status, task, history=[]) {
  return {status, taskId:task?.id ?? null, nextAt:task?.scheduledAt ?? null, sessionId:task?.target?.sessionId ?? null, history};
}
async function matchingRows(service) {
  let total;
  const rows = [];
  for (let offset = 0;;) {
    const page = await service.list({limit:100, offset});
    if (!Array.isArray(page?.items) || !Number.isInteger(page.total) || page.total < 0 ||
        total !== undefined && total !== page.total) throw Error("schedule_catalog_changed");
    total = page.total;
    rows.push(...page.items.filter(row=>row.title === title));
    offset += page.items.length;
    if (offset >= total) return rows;
    if (!page.items.length) throw Error("schedule_catalog_incomplete");
  }
}
async function readBinding(file) {
  try {
    const parsed = JSON.parse(await readFile(file, "utf8"));
    if (typeof parsed.taskId !== "string" || typeof parsed.sessionId !== "string") throw Error("schedule_binding_invalid");
    return parsed;
  } catch (error) { if (error.code === "ENOENT") return null; throw error; }
}
async function saveBinding(file, binding) {
  try { await writeFile(file, JSON.stringify(binding), {encoding:"utf8", flag:"wx"}); }
  catch (error) {
    if (error.code !== "EEXIST") throw error;
    const saved = await readBinding(file);
    if (saved?.taskId !== binding.taskId || saved?.sessionId !== binding.sessionId) throw Error("schedule_binding_conflict");
  }
}
async function historyForDay(service, id, date) {
  const today = dayFormatter.format(date);
  const seen = new Set(), records = [];
  let before;
  do {
    const page = await service.history({id,limit:100,...(before && {before})});
    if (!Array.isArray(page?.records)) throw Error("schedule_history_missing");
    for (const entry of page.records) {
      const delivered = new Date(entry.deliveredAt);
      if (!Number.isFinite(delivered.getTime())) throw Error("schedule_history_invalid");
      if (dayFormatter.format(delivered) === today) records.push({
        scheduledAt:entry.scheduledAt, deliveredAt:entry.deliveredAt, sessionId:entry.targetSessionId
      });
    }
    before = page.nextBefore;
    if (!before) return {records, incomplete:!records.length && !!(page.earlierRecordsUnavailable || page.earlierRecordsPruned)};
    if (seen.has(before)) throw Error("schedule_history_cursor_repeated");
    seen.add(before);
  } while (before);
}

/** Host-only native Schedule API. Importing this module never registers a task. */
export async function ensureDailySchedule(ctx, {cwd, prompt, runNow=false, onSaved, expectedSessionId}={}) {
  const service = ctx.schedule;
  if (!service || !["list","create","view","history","run"].every(key=>typeof service[key] === "function"))
    return receipt("schedule_service_unavailable");
  if (typeof cwd !== "string" || !cwd.trim() || typeof prompt !== "string" || !prompt.trim())
    return receipt("invalid_configuration");
  if (hosts.has(service)) return receipt("installer_busy");
  hosts.add(service);
  let task;
  try {
    prompt = prompt.trim();
    const dir = join(resolve(cwd),"outputs");
    const bindingFile = join(dir,"dsh-radar-schedule-binding.json");
    const binding = await readBinding(bindingFile);
    if (binding && expectedSessionId && expectedSessionId !== binding.sessionId) return receipt("conflict_binding");
    const expected = expectedSessionId || binding?.sessionId;
    const existing = await matchingRows(service);
    if (existing.length > 1) return receipt("conflict_multiple_titles");
    task = existing[0];
    if (binding && task?.id !== binding.taskId) return receipt("conflict_binding",task);
    if (task && !targetMatches(task,cwd,expected)) return receipt("conflict_target",task);
    if (!task) {
      if (expected) return receipt("expected_schedule_missing");
      task = await service.create({title,prompt,timing:{kind:"cron",cron:{expression,time_zone:timeZone}},
        target:{kind:"new_once",create:{cwd:resolve(cwd)}}});
      if (!task?.id) return receipt("create_unconfirmed");
      const after = await matchingRows(service);
      if (after.length !== 1 || after[0].id !== task.id) return receipt("conflict_after_create",task);
    }
    const sessionId = expected || task.target?.sessionId;
    const id = task.id;
    task = await service.view({id});
    if (task?.id !== id || !scheduleMatches(task,prompt) || !targetMatches(task,cwd,sessionId))
      return receipt("conflict_readback",task);
    await mkdir(dir,{recursive:true});
    await saveBinding(bindingFile,{taskId:id,sessionId});
    if (onSaved) await onSaved(receipt("active_verified",task));
    const now = new Date();
    const history = await historyForDay(service,id,now);
    if (history.records.length) return receipt("delivered_today",task,history.records);
    if (history.incomplete) return receipt("history_incomplete",task);
    if (!runNow) return receipt("active_verified",task);
    if (task.executionActive || Date.parse(task.deliveryFloorEndsAt) > now.getTime()) return receipt("delivery_pending",task);
    // Let a due/in-flight scheduled tick win its slot. A second provisioning call must never force another delivery.
    const nextMs = Date.parse(task.scheduledAt);
    if (!Number.isFinite(nextMs) || nextMs <= now.getTime() + 30_000) return receipt("scheduled_occurrence_pending",task);
    const delivered = await service.run({id});
    if (delivered?.code === "schedule_execution_pending") return receipt("delivery_pending",task);
    if (!delivered || delivered.code) return receipt("run_unconfirmed",task);
    const final = await service.view({id});
    if (final?.id !== id || !targetMatches(final,cwd,sessionId)) return receipt("run_unconfirmed",task);
    const saved = await historyForDay(service,id,new Date());
    return receipt(saved.records.some(row => row.sessionId === sessionId) ? "inbox_delivery_verified" : "run_unconfirmed",final,saved.records);
  } catch {
    return receipt("host_result_unknown_check_before_retry",task);
  } finally { hosts.delete(service); }
}
