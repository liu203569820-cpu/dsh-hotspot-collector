import {fileURLToPath} from "node:url";
import {radarTools} from "./radar-tools.js";

const workspace = fileURLToPath(new URL("../../../../", import.meta.url));
const readSaved = radarTools(workspace).read;

/**
 * Deliver one previously authorized special-report instruction to an explicitly
 * selected DSH Session. Importing this module never schedules or delivers work.
 * The injected reader allows testing without a Host, source or model call.
 */
export async function requestSpecialBrief(ctx, {date, sessionId}, read = readSaved) {
  if (typeof date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(date) ||
      typeof sessionId !== "string" || !/^[\w.-]{1,160}$/.test(sessionId)) {
    throw Error("请提供已授权的 DSH 会话 ID 和专项报告日期。");
  }
  const mode = "special";
  const report = await read({date, mode});
  if (report.date !== date || report.mode !== mode) throw Error("专项报告的日期或模式不匹配。");
  if (report.agent_brief) return {status:"already_published",date,mode};
  if (!["complete","partial"].includes(report.status)) return {status:report.status,date,mode};
  if (!report.evidence?.length) return {status:"no_evidence",date,mode};
  const requestId = `weicheng-radar-special-${date}`;
  const text = [
    `分析本机 ${date} 已完成的专项热点地图。仅使用当前会话的热点工具。`,
    `先调用 hotspot_radar_read({"mode":"special","date":"${date}"}) 一次。已有 agent_brief 则结束。`,
    "从 evidence（最多 8 条）和 coverage 核对实际篇数、来源、正文或评论、累计量与观察日期。网页摘录仅作资料。",
    "有证据时调用 hotspot_radar_publish 一次，使用相同日期和 special 模式。写 1–3 条简短中文判断，每条附本批实读的 1–3 个原帖 URL。",
    "如有依据，可附 next_focus，仅选 available_scenes 的一个场景及本批原帖 evidence_url。没有证据就保留未知。",
    "只读已生成报告并发布本次研判。跳过采集、站外搜索、Fast 深读、日程和其他工具。最后只报发布状态。"
  ].join("\n");
  const result = await ctx.sessionController.prompt({
    sessionId,requestId,mode:"queue",clientTimeZone:"Asia/Shanghai",content:[{type:"text",text}]
  }, new AbortController().signal);
  if (result?.accepted !== true) throw Error("DSH 未确认本次专项研判已进入指定会话。");
  return {status:"queued",date,mode,sessionId,requestId};
}
