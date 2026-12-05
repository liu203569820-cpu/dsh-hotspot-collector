"""A single official video-get request for choosing works before reading comments."""
import json
import re
import subprocess

from douyin_cli import _envelopes, _excerpt, _executable, _failure, _published_at


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def fetch_metadata(ids, *, timeout=45):
    """Return available details. Missing counts stay unknown. No per-work retries."""
    keys = list(dict.fromkeys(str(v) for v in ids))
    if len(keys) > 20 or any(not re.fullmatch(r"[1-9][0-9]{14,18}", key) or int(key) > 2**63-1 for key in keys):
        raise ValueError("Expected up to 20 positive int64 Douyin work IDs.")
    out = {"state": "empty", "works": {}, "missing_ids": keys.copy(), "request_count": 0, "code": None}
    if not keys:
        return out
    binary = _executable()
    if not binary:
        return {**out, "state": "unavailable", "code": "CLI_NOT_FOUND"}
    payload = json.dumps({"VideoIds": [int(key) for key in keys], "PackLevel": 2}, separators=(",", ":"))
    try:
        proc = subprocess.run([binary, "video", "get", "--data", payload], stdin=subprocess.DEVNULL,
                              capture_output=True, shell=False, check=False, timeout=timeout)
        out["request_count"] = 1
        doc = json.loads(proc.stdout or proc.stderr)
    except subprocess.TimeoutExpired:
        return {**out, "state": "unavailable", "code": "CLI_TIMEOUT", "request_count": 1}
    except OSError:
        return {**out, "state": "unavailable", "code": "CLI_UNAVAILABLE"}
    except (ValueError, UnicodeDecodeError):
        return {**out, "state": "invalid_response", "code": "CLI_INVALID_JSON"}
    if not isinstance(doc, dict):
        return {**out, "state": "invalid_response", "code": "CLI_INVALID_ENVELOPE"}
    error = _failure(doc, proc.returncode)
    if error:
        return {**out, "state": error[0], "code": error[1]}
    envelope = next((obj for obj in _envelopes(doc) if "VideoInfo" in obj or "NotExistVideos" in obj), None)
    if envelope is None or not isinstance(envelope.get("VideoInfo", {}), dict):
        return {**out, "state": "invalid_response", "code": "VIDEO_INFO_MISSING"}
    for key, raw in envelope.get("VideoInfo", {}).items():
        if key not in keys:
            continue
        info = _object(_object(raw).get("ItemInfo"))
        base = _object(info.get("BaseInfo"))
        stats = _object(info.get("StatisticsInfo"))
        if not (base or stats) or str(base.get("Id", key)) != key:
            continue
        count = stats.get("CommentCountI64")
        count = int(count) if re.fullmatch(r"[0-9]{1,18}", str(count)) else None
        out["works"][key] = {"title": _excerpt(base.get("ItemTitle") or base.get("Desc") or base.get("Caption")),
                             "published_at": _published_at(base.get("CreateTime")), "comment_count": count}
    out["missing_ids"] = [key for key in keys if key not in out["works"]]
    if out["works"]:
        out["state"] = "partial" if out["missing_ids"] else "ok"
    return out
