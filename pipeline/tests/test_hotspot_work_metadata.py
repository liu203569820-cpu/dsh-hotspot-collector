import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotspot_work_metadata as metadata


IDS = ["7710000000000000001", "7710000000000000002", "7710000000000000003"]


def wire(payload):
    return subprocess.CompletedProcess([], 0, json.dumps(payload).encode(), b"")


def test_fetch_batches_exact_int64_and_discards_account_info(monkeypatch):
    first, second, third = IDS
    row = {"ItemInfo": {"BaseInfo": {"Id": int(first), "Desc": "上传不通过", "CreateTime": 1762157570},
                        "StatisticsInfo": {"CommentCountI64": "0"}}, "RelatedUserInfo": {"name": "DO-NOT-STORE"}}
    other = {"ItemInfo": json.dumps({"BaseInfo": {"Id": int(second), "ItemTitle": "压缩照片"}})}
    monkeypatch.setattr(metadata, "_executable", lambda: "cli.exe")
    def run(command, **kwargs):
        assert command[:4] == ["cli.exe", "video", "get", "--data"]
        assert json.loads(command[4]) == {"VideoIds": [int(k) for k in IDS], "PackLevel": 2}
        assert not kwargs["shell"]
        return wire({"data": {"data": {"VideoInfo": {first: row, second: other}, "NotExistVideos": [int(third)]}}})
    monkeypatch.setattr(metadata.subprocess, "run", run)
    result = metadata.fetch_metadata(IDS + [second])
    assert result["request_count"] == 1 and result["state"] == "partial"
    assert result["works"][first]["comment_count"] == 0 and result["works"][second]["comment_count"] is None
    assert result["works"][first]["published_at"].endswith("+00:00")
    assert result["missing_ids"] == [third] and "DO-NOT-STORE" not in str(result)


def test_limits_and_empty_are_handled_locally(monkeypatch):
    monkeypatch.setattr(metadata, "_executable", lambda: pytest.fail("local rejection accessed the CLI"))
    assert metadata.fetch_metadata([])["request_count"] == 0
    for ids in [["bad"], ["9" * 19], [str(7100000000000000000 + i) for i in range(21)]]:
        with pytest.raises(ValueError):
            metadata.fetch_metadata(ids)


def test_invalid_payload_or_official_error_stays_unknown(monkeypatch):
    monkeypatch.setattr(metadata, "_executable", lambda: "cli.exe")
    for response, expected in [({"data": {}}, "invalid_response"), ({"err_no": 28003018}, "rate_limited")]:
        monkeypatch.setattr(metadata.subprocess, "run", lambda *a, **kw: wire(response))
        res = metadata.fetch_metadata(IDS)
        assert res["state"] == expected and res["works"] == {} and res["request_count"] == 1
