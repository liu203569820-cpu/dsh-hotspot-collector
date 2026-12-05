"""共用热点卡。输入是带原始出处的结构化观察，输出两个计划各自的建议。"""

from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from engine import FETCH_OK_NO_MATCH, classify_fetch_observation


def timestamp(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return stamp


def source_key(url):
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"需要可追溯的 HTTP(S) 来源：{url}")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/",
                       urlencode(query), ""))


def route_signal(signal, as_of):
    now = timestamp(as_of)
    first_seen = timestamp(signal["first_seen"])
    if now < first_seen:
        raise ValueError("评估时间早于首次发现时间")
    deadline = signal.get("deadline")
    expired = bool(deadline and now >= timestamp(deadline))
    entries, origins = set(), set()
    usable = []
    records = []
    for observation in signal["observations"]:
        if observation.get("observed_at") and timestamp(observation["observed_at"]) > now:
            continue
        entry = source_key(observation["url"])
        original = source_key(observation["origin_url"])
        entries.add(entry)
        origins.add(original)
        detail = observation["detail"].strip()
        label = "可核实行为" if detail else "待核"
        if observation.get("manipulated"):
            label = "已知操纵"
        elif observation.get("unverified") or observation["kind"] == "announcement":
            label = "待核需求"
        rewarded = bool(observation.get("rewarded"))
        records.append({**observation, "original": original, "evidence_status": label,
                        "incentive": "激励" if rewarded else "未标明激励"})
        if label == "可核实行为" and not rewarded:
            usable.append(observation)

    health = [classify_fetch_observation(event) for event in signal.get("fetches", [])]
    # 一轮中同一来源可以先成功、随后限流。用于决策的是最后一次状态。
    latest = {h["source_id"]: h for h in health}
    search = latest.get("peer-search", {})
    checked_alternatives = search.get("fetch_status") == FETCH_OK_NO_MATCH
    kinds = {o["kind"] for o in usable}
    work_sessions = {o["session"] for o in usable if o["kind"] == "organizing_work" and o.get("session")}
    peer_events = [o for o in usable if o["kind"] == "peer_event"]
    sessions = {o["session"] for o in peer_events if o.get("session")}
    repeated = len(sessions) >= 2 and any(o.get("member_initiated") is True for o in peer_events)
    if "help" in kinds:
        micro = "验证需求"
        micro_why = "已有具体求助，可联系目标用户在线复现任务。"
    elif len(work_sessions) >= 2:
        micro = "验证需求"
        micro_why = "不同场次重复出现手工组织工作，可比较现有免费解法。"
    else:
        micro = "待观察"
        micro_why = "尚缺具体求助或跨场次重复劳动证据。"
    if expired:
        channel, channel_why = "继续观察", "本轮已过截止时间，保留线索供比较。"
    elif repeated and checked_alternatives and "existing_community" not in kinds:
        channel, channel_why = "值得试建", "已有多场活动、成员主动发起，且已查找现有去处。"
    elif "meetup" in kinds:
        channel, channel_why = "本轮可发帖", "当前有具体约伴需求，可以在现有频道回应。"
    else:
        channel = "继续观察"
        channel_why = ("已有活跃同类频道承接，撤回新建建议。" if "existing_community" in kinds
                       else "尚缺可回应的活动或持续且未被接住的社区需求。")
    validation = None
    if micro == "验证需求":
        help_items = [o["detail"] for o in usable if o["kind"] == "help"]
        validation = {
            "target": signal.get("audience") or ("提出该问题的用户及同类项目开发者" if help_items else "反复手工配对的活动组织者"),
            "task": ("用可公开样本复现并与现有方案对照：" + help_items[0] if help_items
                     else "取两场配对样表，对比手工操作与免费替代品。"),
            "missing": "仍需本产品的实际试用、付费和维护成本证据。",
        }
    return {
        "headline": signal["headline"], "first_seen": signal["first_seen"], "as_of": as_of,
        "deadline": deadline, "expired": expired, "entry_count": len(entries),
        "origin_count": len(origins), "origins": sorted(origins), "evidence": records,
        "health": health, "source_counts": {k: h["raw_count"] for k, h in latest.items()},
        "search_index": signal.get("search_index"), "micro": micro, "micro_reason": micro_why,
        "validation": validation, "channel": channel, "channel_reason": channel_why,
        "development_approved": False, "actions": [],
    }
