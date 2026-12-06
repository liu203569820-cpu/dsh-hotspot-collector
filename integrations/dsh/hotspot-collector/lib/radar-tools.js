import {spawn} from "node:child_process";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";

function beijingDay() {
  return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
}

function selection({date = beijingDay(), mode = "daily"} = {}) {
  if (!["daily", "special"].includes(mode) || !/^\d{4}-\d{2}-\d{2}$/.test(date))
    throw Error("mode 应为 daily 或 special，date 应为北京时间 YYYY-MM-DD。");
  return {date, mode};
}

function invoke(root, script, args, input) {
  const python = process.platform === "win32"
    ? join(root, ".venv", "Scripts", "python.exe")
    : join(root, ".venv", "bin", "python");
  const child = spawn(python, ["-B", "-X", "utf8", join(root, "pipeline", script), ...args],
    {cwd:root, windowsHide:true, shell:false, stdio:["pipe", "pipe", "ignore"]});
  child.stdin.on("error", () => {});
  child.stdin.end(input === undefined ? undefined : JSON.stringify(input));
  return new Promise((resolve, reject) => {
    let output = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", chunk => { if (output.length <= 50000) output += chunk; });
    child.once("error", () => reject(Error("未能启动本机雷达程序。")));
    child.once("close", code => {
      try {
        const result = JSON.parse(output);
        if (result && typeof result.status === "string") return resolve(result);
      } catch { /* A subprocess exception may include local paths or source material. */ }
      reject(Error(code === 3 ? "该批次正在执行，请按原日期读取。" : "未收到雷达回执，请查看本机采集器。"));
    });
  });
}

export function radarTools(root, run = invoke, allowNetwork = process.env.HOTSPOT_RADAR_NETWORK === "1") {
  const dailyJobs = new Map();
  function readSaved(args) {
    const {date, mode} = selection(args);
    return run(root, "hotspot_radar_brief.py", ["--mode", mode, "--date", date]);
  }
  async function awaitReceipt(job, args) {
    const timer = new AbortController();
    try {
      return await Promise.race([job, delay(45000, {status:"in_progress",...args,
        next:"稍后用 hotspot_radar_read 读取同一天的 daily 回执。"}, {signal:timer.signal})]);
    } finally { timer.abort(); }
  }
  return {
    read(args) {
      const choice = selection(args);
      const running = choice.mode === "daily" && dailyJobs.get(choice.date);
      return running ? awaitReceipt(running, choice) : readSaved(choice);
    },
    async collect() {
      const date = beijingDay(), args = {date, mode:"daily"};
      const existing = await readSaved(args);
      if (!["not_found", "in_progress"].includes(existing.status)) return existing;
      if (!allowNetwork) throw Error("热点日报联网采集未启用。可读已有报告；要启动新批次，请在本机设置 HOTSPOT_RADAR_NETWORK=1 后重新启动 DSH。");
      let job = dailyJobs.get(date);
      if (!job) {
        job = run(root, "hotspot_radar.py", ["--allow-network", "--mode", "daily", "--date", date])
          .then(() => readSaved(args)).finally(() => dailyJobs.delete(date));
        dailyJobs.set(date, job);
      }
      // Leave the bounded worker running if the host tool turn finishes first.
      return awaitReceipt(job, args);
    },
    async publish(args) {
      const {date, mode} = selection(args);
      if (!Array.isArray(args.findings) || args.findings.length < 1 || args.findings.length > 3)
        throw Error("每次提交一至三条判断，并附同批原帖链接。");
      if (JSON.stringify(args.findings).length > 7000) throw Error("晨报超过可接受的篇幅。");
      return run(root, "hotspot_radar_brief.py", ["--mode", mode, "--date", date, "--brief-stdin"],
        {findings:args.findings, ...(args.next_focus ? {next_focus:args.next_focus} : {})});
    },
  };
}
