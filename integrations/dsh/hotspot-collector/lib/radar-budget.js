import {existsSync, readFileSync, mkdirSync, writeFileSync, renameSync} from "node:fs";
import {join} from "node:path";
import {DatabaseSync} from "node:sqlite";
import {isDeepStrictEqual} from "node:util";
import {offPeakWindow} from "./fast-review.js";
import policy from "./radar-policy.json" with {type:"json"};

// One unit = ¥0.00000001. Official Flash rates per million are ¥1 / ¥0.02 / ¥4
// at off-peak, double at peak. Use integer units until formatting for a user.
export const unitsPerYuan = 100_000_000;
const limit = Math.round(policy.daily_estimate_cny * unitsPerYuan);
export const topicSearchQueryUnits = Math.round((policy.topic_search_query_estimate_cny ?? 0.02) * unitsPerYuan);
const minimumHold = 5_000_000; // Keep the previous ¥0.05 cushion where the balance permits.
const maxOutput = 1024;
const dayOf = time => new Date(time + 8*3600_000).toISOString().slice(0,10);
const count = value => Number.isSafeInteger(value) && value >= 0;
const flash = route => route?.provider === "deepseek-official" && route.model === "deepseek-flash";
const stop = reason => new Error("热点其他付费项预算：" + reason);

export function pricedUsage(usage, time) {
  if (!usage || ![usage.inputTokens, usage.outputTokens, usage.cacheReadTokens].every(count)) return null;
  // Some adapters omit an empty cache-write bucket. A known total must agree.
  const write = usage.cacheWriteTokens ?? 0;
  const total = usage.inputTokens + usage.outputTokens + usage.cacheReadTokens + write;
  if (!count(write) || !count(total) || (usage.totalTokens !== undefined && usage.totalTokens !== total)) return null;
  const cost = (offPeakWindow(time) ? 1 : 2) *
    ((usage.inputTokens + write) * 100 + usage.cacheReadTokens * 2 + usage.outputTokens * 400);
  return count(cost) ? cost : null;
}

export function estimateFastReviewUnits(messages, maxTokens, time) {
  const bytes = Buffer.byteLength(JSON.stringify(messages ?? []));
  const input = Math.ceil(bytes / 3) + 128;
  const out = Number.isSafeInteger(maxTokens) && maxTokens > 0 ? maxTokens : 384;
  return (offPeakWindow(time) ? 1 : 2) * (input * 100 + out * 400);
}

// Import previously paid calls from the Host's own event log. A terminal
// assistant event contains the final usage or a stream copy, never count both.
// Ledger rows have priority for calls admitted by us (including a call that
// crosses midnight, whose day belongs to the dispatch).
export function spendForDay(events, rows, day, record = () => {}) {
  const bySeq = new Map();
  for (const event of events) {
    if (event.type !== "assistant/message" && event.type !== "assistant/attempt") continue;
    if (bySeq.has(event.seq) && !isDeepStrictEqual(bySeq.get(event.seq), event))
      throw stop("同一序号的历史回执互相冲突。");
    bySeq.set(event.seq,event);
  }
  const terminals = [...bySeq.values()];
  const accounted = new Set();
  let spent = 0;
  for (const row of rows) {
    const terminal = terminals.find(e => !accounted.has(e.seq) &&
      (row.receiptSeq == null ? e.seq >= row.startSeq : e.seq === row.receiptSeq) &&
      e.data.turn === row.turn && e.data.step === row.step);
    if (terminal) accounted.add(terminal.seq);
    const settlement = row.cost ?? usageAt(terminal, row.started);
    if (terminal && settlement != null && (row.receiptSeq == null || row.cost == null))
      record(row, terminal, settlement);
    if (row.day !== day) continue;
    if (settlement == null) throw stop("同日有进行中或用量未知的调用，暂停新的付费请求。");
    spent += settlement;
  }
  let route;
  for (const event of events) {
    if (event.type === "request/header") route = event.data.header?.config;
    if (!["assistant/message","assistant/attempt"].includes(event.type) || accounted.has(event.seq)) continue;
    if (!Number.isFinite(event.time)) throw stop("已有调用的计费日期未知。");
    if (dayOf(event.time) !== day) continue;
    const price = flash(event.data.message?.source ?? route) ? usageAt(event,event.time) : null;
    if (price == null) throw stop("当日已有调用的型号或用量未知。");
    record(null, event, price);
    accounted.add(event.seq);
    spent += price;
  }
  return spent;
}
function usageAt(event, time) {
  if (!event) return null;
  const usage = event.data.usage ?? event.data.stream?.findLast(frame => frame.chunk?.type === "usage")?.chunk.usage;
  return pricedUsage(usage, time);
}

export function openBudgetLedger(file) {
  const db = new DatabaseSync(file);
  try {
    db.exec(`PRAGMA busy_timeout=2000;
    BEGIN IMMEDIATE;
    CREATE TABLE IF NOT EXISTS radar_requests (
      id INTEGER PRIMARY KEY, session TEXT NOT NULL, day TEXT NOT NULL, started INTEGER NOT NULL,
      startSeq INTEGER NOT NULL, turn INTEGER NOT NULL, step INTEGER NOT NULL, cost INTEGER,
      estimate INTEGER, receiptSeq INTEGER
    );
    CREATE TABLE IF NOT EXISTS other_charges (
      id INTEGER PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL, started INTEGER NOT NULL,
      estimate INTEGER NOT NULL, cost INTEGER
    )`);
    const columns = new Set(db.prepare("PRAGMA table_info(radar_requests)").all().map(c => c.name));
    if (!columns.has("estimate")) db.exec("ALTER TABLE radar_requests ADD COLUMN estimate INTEGER");
    if (!columns.has("receiptSeq")) db.exec("ALTER TABLE radar_requests ADD COLUMN receiptSeq INTEGER");
    db.exec("COMMIT");
  } catch (error) {
    db.close(); // An uncommitted migration is rolled back on close.
    throw error;
  }
  const read = db.prepare("SELECT * FROM radar_requests WHERE session=? AND day>=? AND day<=? ORDER BY id");
  const add = db.prepare(`INSERT INTO radar_requests (session,day,started,startSeq,turn,step,estimate,cost,receiptSeq)
    VALUES (?,?,?,?,?,?,?,?,?)`);
  const reconcile = db.prepare("UPDATE radar_requests SET receiptSeq=?,cost=? WHERE id=?");
  const otherTotal = db.prepare("SELECT COALESCE(SUM(COALESCE(cost, estimate)), 0) AS total FROM other_charges WHERE day=?");
  // Legacy in-flight rows lack an estimate. Hold the day's cap until a receipt arrives.
  const radarTotal = db.prepare("SELECT COALESCE(SUM(COALESCE(cost, estimate, ?)), 0) AS total FROM radar_requests WHERE day=?");
  const spentToday = day => radarTotal.get(limit, day).total + otherTotal.get(day).total;
  const otherByKind = db.prepare("SELECT kind, COALESCE(SUM(COALESCE(cost, estimate)), 0) AS total, COUNT(*) AS cnt FROM other_charges WHERE day=? GROUP BY kind");
  const addOther = db.prepare("INSERT INTO other_charges (day,kind,started,estimate,cost) VALUES (?,?,?,?,NULL)");
  function settleCharge(id, usage, radar) {
    if (id == null || (!db.isOpen && file === ":memory:")) return;
    const connection = db.isOpen ? db : new DatabaseSync(file);
    try {
      const started = radar && connection.prepare("SELECT started FROM radar_requests WHERE id=?").get(id)?.started;
      const cost = radar ? pricedUsage(usage, started) : usage;
      if (!count(cost)) return;
      // Replayed callbacks may confirm an upward correction, never erase a recorded charge.
      const sql = radar ? "UPDATE radar_requests SET cost=? WHERE id=? AND (cost IS NULL OR cost < ?)"
        : "UPDATE other_charges SET cost=? WHERE id=? AND (cost IS NULL OR cost < ?)";
      connection.prepare(sql).run(cost,id,cost);
    } finally { if (connection !== db) connection.close(); }
  }
  return {
    reserve({sessionId, events, startSeq, time, estimate}) {
      const day = dayOf(time);
      const current = events.findLast(e => e.type === "step/start")?.data;
      if (!count(current?.turn) || !count(current.step)) throw stop("没有可核对的模型步骤。");
      db.exec("BEGIN IMMEDIATE");
      try {
        const rows = read.all(sessionId,dayOf(time-86_400_000),day);
        // Match only this session's events, but charge every session to the same day.
        spendForDay(events,rows,day,(row,event,cost) => {
          if (![event.seq,event.data.turn,event.data.step].every(count)) throw stop("历史回执缺少步骤或序号。");
          if (row) reconcile.run(event.seq,cost,row.id);
          else add.run(sessionId,day,event.time,event.seq,event.data.turn,event.data.step,null,cost,event.seq);
        });
        const remaining = limit - spentToday(day);
        if (!count(estimate) || estimate > remaining) {
          db.exec("COMMIT"); // Confirmed prior charges survive denial of this new request.
          throw stop("当日累计加本次预估超过 ¥" + policy.daily_estimate_cny.toFixed(2) + "，跳过本次研判。");
        }
        const hold = Math.max(estimate, Math.min(remaining, minimumHold));
        const row = add.run(sessionId,day,time,startSeq,current.turn,current.step,hold,null,null);
        db.exec("COMMIT");
        return row.lastInsertRowid;
      } catch (error) {
        if (db.isTransaction) db.exec("ROLLBACK");
        throw error;
      }
    },
    settle(id, usage, _time) {
      settleCharge(id, usage, true); // Price by the persisted dispatch time.
    },
    reserveOther({kind, time = Date.now(), estimate}) {
      if (!["fast_review", "topic_search"].includes(kind)) throw stop("未知的非抖音计费类型。");
      if (!count(estimate)) throw stop("本次预估费用无效。");
      const day = dayOf(time);
      db.exec("BEGIN IMMEDIATE");
      try {
        const spent = spentToday(day);
        if (spent + estimate > limit) {
          throw Object.assign(
            stop("当日非抖音付费项（晨报研判/Fast深读/联网发现）累计将超过 ¥" + policy.daily_estimate_cny.toFixed(2) + " 上限，已拦截本次请求。"),
            {status: 429, code: "OTHER_DAILY_BUDGET_EXCEEDED"}
          );
        }
        const row = addOther.run(day, kind, time, estimate);
        db.exec("COMMIT");
        return row.lastInsertRowid;
      } catch (error) {
        db.exec("ROLLBACK");
        throw error;
      }
    },
    settleOther(id, actualCostUnits) {
      settleCharge(id, actualCostUnits, false);
    },
    summary(time = Date.now(), includeStatus = false) {
      const day = dayOf(time);
      const radarUnits = radarTotal.get(limit, day).total;
      const kinds = {radar_model: radarUnits, fast_review: 0, topic_search: 0};
      for (const row of otherByKind.all(day)) {
        if (row.kind in kinds) kinds[row.kind] = Number(row.total ?? 0);
      }
      const spentUnits = kinds.radar_model + kinds.fast_review + kinds.topic_search;
      const remainingUnits = Math.max(0, limit - spentUnits);
      return {
        day,
        cap_cny: policy.daily_estimate_cny,
        spent_cny_est: Number((spentUnits / unitsPerYuan).toFixed(4)),
        remaining_cny_est: Number((remainingUnits / unitsPerYuan).toFixed(4)),
        ...(includeStatus ? {exhausted: spentUnits >= limit} : {}),
        breakdown_cny: {
          radar_model: Number((kinds.radar_model / unitsPerYuan).toFixed(4)),
          fast_review: Number((kinds.fast_review / unitsPerYuan).toFixed(4)),
          topic_search: Number((kinds.topic_search / unitsPerYuan).toFixed(4)),
        },
      };
    },
    close() { db.close(); }
  };
}

function estimateCall(options, events, time) {
  if (!flash(options) || options.reasoningEffort !== "off" ||
      !Number.isSafeInteger(options.maxTokens) || options.maxTokens < 1 || options.maxTokens > maxOutput)
    throw stop("未核实官方 Flash 路线、关闭思考及输出上限。");
  if (!Array.isArray(options.messages) || !Array.isArray(options.tools ?? [])) throw stop("请求长度未知。");
  // An estimate, not provider tokenization. Assume no cache hits on the next
  // call and reserve its entire allowed output (Chinese bytes and tool schemas
  // included). Only calibrate against a comparably sized request from today.
  const messages = options.messages.map(({role,content}) => {
    if (!Array.isArray(content) || content.some(block=>block.type === "image")) throw stop("非文本输入的费用未核实。");
    // The Host retains provider replay metadata, source and delivery receipts
    // beside each message. The model only receives its content.
    return {role,content};
  });
  const bytes = Buffer.byteLength(JSON.stringify([messages, options.tools ?? []]));
  const current = Math.ceil(bytes / 3) + 256;
  const today = dayOf(time);
  const previous = events.findLast(e=>e.type === "assistant/message" && Number.isFinite(e.time) &&
    dayOf(e.time) === today && e.data.usage)?.data.usage;
  const measured = previous ? previous.totalTokens - previous.outputTokens : 0;
  const input = count(measured) && measured <= Math.ceil(current * 1.3) ? Math.max(current,measured) : current;
  return input * 100 + options.maxTokens * 400;
}

function scheduledDailyTurn(events) {
  const start = events.findLastIndex(event => event.type === "turn/start");
  return start >= 0 && events.slice(start).some(event => event.type === "user/message" && event.data.source?.kind === "schedule");
}

export function registerBudget(host,{sessionId,matchSession=id=>id === sessionId,ledger,collect,now=Date.now}) {
  host.on("agent/request", async ({agent},next) => {
    const config = await next();
    if (!matchSession(agent.session.id)) return config;
    return {...config, maxTokens:Math.min(config.maxTokens ?? maxOutput,maxOutput)};
  }, {global:true, prepend:true});
  // A synchronous refusal here happens before the provider stream starts.
  // Host retries also come back through this boundary.
  host.on("llm/stream", (options,next) => {
    if (!options.sessionId || !matchSession(options.sessionId)) return next();
    const sessionId = options.sessionId;
    const time = now();
    const session = host.sessions.get(sessionId);
    const events = session?.ownEvents();
    if (!Array.isArray(events)) throw stop("专用会话历史未就绪。");
    let id;
    try {
      if (!offPeakWindow(time)) throw stop("高峰时段跳过。");
      id = ledger.reserve({sessionId,events,startSeq:session.seq,time,estimate:estimateCall(options,events,time)});
    } catch (error) {
      // A schedule prompt normally asks the model to start the free, idempotent
      // collector. Preserve that part even when the first model request is denied.
      if (scheduledDailyTurn(events)) void Promise.resolve().then(collect).catch(() => {
        host.logger?.warn("晨报模型预算已暂停，免费采集未能取得回执。");
      });
      throw error;
    }
    return (async function* () {
      let usage;
      let finished = false;
      try {
        for await (const chunk of next()) {
          if (chunk.type === "usage") usage = chunk.usage;
          if (chunk.type === "finish") finished = true;
          yield chunk;
        }
      } finally {
        // Missing provider receipts stay outstanding. A later durable event can
        // reconcile the row after an interrupted stream or a process restart.
        ledger.settle(id, finished ? usage : undefined, time);
      }
    })();
  }, {global:true, prepend:true});
}

export function activateRadarBudget(ctx, root, collect, sharedLedger) {
  // Tool-only harnesses do not host an agent loop.
  if (typeof ctx.inject !== "function") return;
  const bindingFile = join(root,"outputs","dsh-radar-schedule-binding.json");
  const requested = process.env.HOTSPOT_RADAR_SCHEDULE === "1" && process.env.HOTSPOT_RADAR_NETWORK === "1";
  if (!requested && !existsSync(bindingFile)) return;
  ctx.inject(["sessions","llm"], host => {
    const dir = join(root,"outputs","hotspot-radar-deployment");
    mkdirSync(dir,{recursive:true});
    const ledger = sharedLedger ?? openBudgetLedger(join(dir,"budget.sqlite3"));
    if (!sharedLedger) host.effect(() => () => ledger.close());
    let sessionId;
    function boundSession() {
      if (sessionId) return sessionId;
      let binding;
      try { binding = JSON.parse(readFileSync(bindingFile,"utf8")); }
      catch (error) { if (error.code === "ENOENT") return; throw error; }
      if (!/^session-[\w-]+$/.test(binding.sessionId ?? "")) throw stop("专用会话绑定无效。");
      const receipt = join(dir,"budget-active.json");
      writeFileSync(receipt + "." + process.pid, JSON.stringify({loadedAt:new Date().toISOString(),pid:process.pid,
        sessionId:binding.sessionId,dailyEstimateCny:policy.daily_estimate_cny,maxOutputTokens:maxOutput,hooks:["agent/request","llm/stream"]}));
      renameSync(receipt + "." + process.pid,receipt);
      return sessionId = binding.sessionId;
    }
    registerBudget(host,{matchSession:id=>id === boundSession(),ledger,collect});
    boundSession();
  });
}
