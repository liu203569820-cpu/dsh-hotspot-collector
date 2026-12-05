"""Offline wire fixtures for the read-only adapter; these never call the live Douyin CLI."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import douyin_cli as dy


def response(data, code=0):
    return subprocess.CompletedProcess([], code, json.dumps(data).encode(), b"")


class DouyinCliTests(unittest.TestCase):
    def sample(self, responses, **options):
        with patch.object(dy, "_executable", return_value="douyin-open-cli.exe"), patch.object(
            dy.subprocess, "run", side_effect=responses
        ) as cli:
            report = dy.collect_douyin("PDF 合并", **options)
        return report, cli

    def test_bounded_windows_calls_and_safe_fields(self):
        root = {"cid": "11", "text": "想一次合并文件 @昵称 13312345678", "reply_comment_total": 1,
                "user": {"uid": "3456789", "nickname": "隐私测试"}}
        child = {"cid": 12, "text": "我也需要", "user": {"uid": "3456789"}}
        report, cli = self.sample([
            response({"ok": True, "data": {"video_list": [{"aweme_id": "7100", "desc": "合并文件"}]}}),
            response({"ok": True, "data": {"data": [{"aweme_info": {"aweme_id": "7100"}}]}}),
            response({"data": {"comments": [root, root]}}),
            response({"data": {"comments": [child]}}),
        ])
        self.assertEqual("ok", report["state"])
        self.assertEqual(["7100"], [v["video_id"] for v in report["works"]])
        self.assertEqual(2, report["sampled_comment_count"])
        self.assertEqual(1, report["distinct_commenters"])
        self.assertEqual([None, "11"], [c["parent_id"] for c in report["comments"]])
        self.assertEqual(["search video", "search image-text", "comment list",
                          "comment reply-list"], [c["operation"] for c in report["checks"]])
        self.assertEqual(["--comment-id", "11"], cli.call_args.args[0][-2:])
        self.assertEqual(["--keyword", "PDF 合并", "--count", "5"], cli.call_args_list[0].args[0][3:])
        for call in cli.call_args_list:
            self.assertIs(call.kwargs["shell"], False)
            self.assertIs(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertNotIn("--yes", call.args[0])
        public = json.dumps(report, ensure_ascii=False)
        for secret in ("3456789", "隐私测试", "13312345678", "昵称"):
            self.assertNotIn(secret, public)

    def test_explicit_empty_and_malformed_success_are_different(self):
        for raw, expected, count in [
            ({"data": {"video_list": []}}, "empty", 0),
            ({"ok": True}, "invalid_response", None),
            ({"data": {"video_list": [{}]}}, "invalid_response", None),
            ({"data": {"video_list": [{"aweme_id": "1"}, {}]}}, "partial", 1),
        ]:
            with self.subTest(raw=raw):
                result, _ = self.sample([response(raw)], search_types=("video",), comment_limit=0)
                self.assertEqual(expected, result["state"])
                self.assertEqual(count, result["checks"][0]["count"])

    def test_deep_sample_uses_server_cursor_deduplicates_and_probes_one_reply_thread(self):
        result, cli = self.sample([
            response({"video_list": [{"item_id": "7"}]}),
            response({"data": {"comments": [{"cid": "10", "text": "第一页"}], "cursor": 137, "has_more": 1}}),
            response({"data": {"comments": [{"cid": "10", "text": "重复"}, {"cid": "11", "text": "第二页", "reply_count": 1}],
                               "cursor": 999, "has_more": 1}}),
            response({"comments": [{"cid": "12", "text": "楼中楼"}]}),
        ], search_types=("video",), comment_pages=2)
        self.assertEqual([r["comment_id"] for r in result["comments"]], ["10", "11", "12"])
        self.assertEqual(result["comments"][2]["parent_id"], "11")
        self.assertEqual([c["page"] for c in result["checks"] if "page" in c], [1, 2])
        args = cli.call_args_list[2].args[0]
        self.assertEqual(args[args.index("--page-token") + 1], "137")
        self.assertEqual(cli.call_count, 4)

    def test_deep_sample_does_not_guess_a_missing_cursor_or_page_past_the_end(self):
        for paging, state in [({"cursor": 0, "has_more": 1}, "partial"),
                              ({"has_more": 1}, "partial"), ({"cursor": 137, "has_more": 0}, "ok")]:
            with self.subTest(paging=paging):
                result, cli = self.sample([response({"video_list": [{"item_id": "7"}]}),
                                           response({"comments": [{"cid": "10", "text": "第一页"}], **paging})],
                                          search_types=("video",), comment_pages=2, reply_limit=0)
                self.assertEqual(result["state"], state)
                self.assertEqual(cli.call_count, 2)

    def test_research_samples_distinct_pain_threads_and_stops_at_recycled_text(self):
        roots = [{"cid": 11, "text": "太棒了", "reply_count": 5},
                 {"cid": 12, "text": "报名上传20KB怎么总失败？", "reply_count": 2},
                 {"cid": 13, "text": "尺寸不能改怎么办", "reply_count": 1},
                 {"cid": 15, "text": "联系我包过，报名上传总失败？", "reply_count": 90},
                 {"cid": 16, "text": "保存照片只能重新裁剪", "reply_count": 1}]
        pages = [response({"comments": roots, "cursor": 51, "has_more": 1}),
                 response({"comments": [{"cid": 14, "text": "太棒了[鼓掌]"}], "cursor": 87, "has_more": 1})]
        threads = [response({"comments": [{"cid": cid, "text": text}]}) for cid, text in
                   ((22, "改成20KB就通过了"), (23, "只能重新调尺寸"), (26, "是的"))]
        with patch.object(dy, "_executable", return_value="cli"), patch.object(
                dy.subprocess, "run", side_effect=pages + threads) as cli:
            report = dy.collect_douyin("1000000000000000401", comment_limit=15, comment_pages=4, reply_threads=3, reply_limit=4)
        self.assertEqual(report["state"], "ok")
        self.assertEqual(cli.call_count, 5)
        self.assertEqual([c["parent_id"] for c in report["checks"] if "parent_id" in c], ["12", "13", "16"])
        self.assertEqual(report["stops"][0]["root_stop"], "no_new_text")
        self.assertEqual(report["stops"][0]["reply_stop"], "thread_budget")
        from douyin_discovery import summarize_samples
        from douyin_evidence import compact_research
        _, discovery = summarize_samples([report], {"source_id": "test", "source_tier": "S4"})
        compact = compact_research(discovery)
        self.assertEqual(compact["request_counts"], {"root_pages": 2, "reply_threads": 3, "total": 5})
        self.assertEqual(compact["stored_text_counts"], {"roots": 6, "replies": 3})
        self.assertEqual(compact["stops"], report["stops"])
        thread = next(t for t in compact["short_threads"] if t["parent"]["comment_id"] == "12")
        self.assertEqual(thread["replies"][0]["text"], "改成20KB就通过了")
        self.assertTrue(thread["url"].endswith("/1000000000000000401"))
        self.assertNotIn("包过", str(compact["short_threads"]))

    def test_research_keeps_prior_evidence_and_stops_after_reply_rate_limit(self):
        roots = [{"cid": cid, "text": "照片上传失败" + str(cid), "reply_count": 2} for cid in range(10, 13)]
        with patch.object(dy, "_executable", return_value="cli"), patch.object(
                dy.subprocess, "run", side_effect=[response({"comments": roots, "has_more": 0}),
                                                    response({"err_no": 28003018}, 1)]) as cli:
            report = dy.collect_douyin("1000000000000000401", comment_pages=4, reply_threads=3)
        self.assertEqual(cli.call_count, 2)
        self.assertEqual(report["state"], "partial")
        self.assertEqual(report["stops"][0]["root_stop"], "source_exhausted")
        self.assertEqual(report["stops"][0]["reply_stop"], "rate_limited")

    def test_direct_link_fetches_comments_only_and_strips_tracking(self):
        link = "https://www.douyin.com/note/1000000000000000401?tracking=private"
        with patch.object(dy, "_executable", return_value="cli"), patch.object(dy.subprocess, "run", return_value=
                response({"comments": [{"cid": "11", "text": "如何保存文件", "reply_count": 0}]})) as cli:
            result = dy.collect_douyin(link)
        self.assertEqual(cli.call_count, 1)
        self.assertEqual(cli.call_args.args[0][1:3], ["comment", "list"])
        self.assertEqual(result["state"], "ok")
        self.assertEqual(result["works"][0]["origin"], "provided_url")
        self.assertNotIn("tracking", str(result))
        self.assertEqual(result["works"][0]["kind"], "image-text")

    def test_direct_read_failure_does_not_count_known_target_as_a_live_observation(self):
        with patch.object(dy, "_executable", return_value="cli"), patch.object(dy.subprocess, "run", return_value=
                response({"ok": False, "err_no": 28003018}, 1)):
            result = dy.collect_douyin("1000000000000000401")
        self.assertEqual(result["state"], "rate_limited")
        self.assertEqual(result["works"], [])
        for link in ["https://www.douyin.com.example.org/video/1000000000000000401",
                     "https://user@www.douyin.com/video/1000000000000000401"]:
            with self.assertRaises(ValueError):
                dy.collect_douyin(link)

    def test_service_errors_are_not_empty_even_when_cli_exits_zero(self):
        for raw, state in [
            ({"ok": True, "data": {"video_list": [], "extra": {"error_code": 403}}}, "access_denied"),
            ({"ok": False, "error": {"code": "AUTH_REQUIRED"}}, "auth_required"),
            ({"ok": False, "error": {"code": "RATE_LIMITED"}}, "rate_limited"),
            ({"data": {"BaseResp": {"StatusCode": 9}}}, "error"),
        ]:
            with self.subTest(raw=raw):
                result, cli = self.sample([response(raw)], search_types=("video",))
                self.assertEqual(state, result["state"])
                self.assertIsNone(result["checks"][0]["count"])
                self.assertEqual(1, cli.call_count)

    def test_local_failures_stop_calls(self):
        for err, state in [(FileNotFoundError(), "unavailable"),
                           (subprocess.TimeoutExpired("dummy", 1), "unavailable"),
                           (response({"ok": False, "error": {"code": "AUTH_REQUIRED"}}, 1), "auth_required")]:
            result, cli = self.sample([err])
            self.assertEqual(state, result["state"])
            self.assertEqual(1, cli.call_count)

    def test_comment_permissions_affect_only_that_evidence(self):
        report, cli = self.sample([
            response({"data": {"video_list": [{"item_id": "7", "title": "example"}]}}),
            response({"data": {"error_code": 403, "comments": []}}),
        ], search_types=("video",))
        self.assertEqual("partial", report["state"])
        self.assertEqual("access_denied", report["checks"][1]["state"])
        self.assertIsNone(report["checks"][1]["count"])
        self.assertEqual(2, cli.call_count)
        self.assertIsNone(report["distinct_commenters"])

    def test_mixed_author_coverage_and_dedup_scope(self):
        report, _ = self.sample([
            response({"video_list": [{"aweme_id": "1"}, {"aweme_id": "2"}]}),
            response({"comments": [{"cid": "5", "text": "a", "user": {"uid": "4"}}]}),
            response({"comments": [{"cid": "5", "text": "b", "user": {"nickname": "name"}}]}),
        ], search_types=("video",), reply_limit=0)
        self.assertEqual(2, report["sampled_comment_count"])
        self.assertIsNone(report["distinct_commenters"])

    def test_nontxt_known_rows_are_counted_separately(self):
        root_page = [{"cid": 9, "aweme_id": 7, "text": "", "user": {"nickname": "redacted"}},
                     {"cid": 10, "aweme_id": 7, "image_list": [{}]}]
        result, cli = self.sample([response({"video_list": [{"item_id": "7"}]}),
                                   response({"comments": root_page})], search_types=("video",))
        self.assertEqual("ok", result["state"])
        self.assertEqual(2, result["checks"][1]["nontext_count"])
        self.assertEqual(0, result["sampled_comment_count"])
        self.assertEqual(2, cli.call_count)

    def test_unknown_shape_with_valid_cid_is_still_reported(self):
        result, _ = self.sample([response({"video_list": [{"item_id": "7"}]}),
                                 response({"comments": [{"cid": 8, "unknown": "value"}]})], search_types=("video",))
        self.assertEqual("invalid_response", result["checks"][1]["state"])

    def test_reply_probe_prefers_known_replies_and_falls_back_to_one_root(self):
        for inline, expected in (([{"cid": "30"}], "22"), ([], "21")):
            roots = [{"cid": 21, "text": "a"}, {"cid": 22, "text": "b", "reply_comment": inline}]
            result, cli = self.sample([response({"video_list": [{"item_id": "7"}]}),
                                       response({"comments": roots}), response({"comments": []})],
                                      search_types=("video",))
            self.assertEqual(3, cli.call_count)
            self.assertEqual(["--comment-id", expected], cli.call_args.args[0][-2:])
            self.assertEqual("empty", result["checks"][2]["state"])

    def test_known_zero_reply_total_avoids_extra_call(self):
        result, cli = self.sample([response({"video_list": [{"item_id": "7"}]}),
                                   response({"comments": [{"cid": 9, "text": "a", "reply_count": 0}]})],
                                  search_types=("video",))
        self.assertEqual("ok", result["state"])
        self.assertEqual(2, cli.call_count)

    def test_fair_sampling_and_explicit_opt_out_of_comments(self):
        report, cli = self.sample([
            response({"video_list": [{"video_id": 1}, {"video_id": 2}]}),
            response({"data": {"data": [{"item_id": 3}]}}),
        ], limit=2, comment_limit=0)
        self.assertEqual(["1", "3"], [w["video_id"] for w in report["works"]])
        self.assertEqual("https://www.douyin.com/note/3", report["works"][1]["url"])
        self.assertEqual(2, cli.call_count)

    def test_args_rejected_before_any_subprocess(self):
        for options in ({"limit": 0}, {"comment_limit": 51}, {"search_types": ["publish"]},
                        {"reply_limit": -1}, {"timeout": float("nan")}, {"publish_time": 30},
                        {"sort_type": 3}, {"publish_time": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.sample([], **options)

    def test_time_filtered_video_and_no_unfiltered_note_leak(self):
        report, cli = self.sample([response({"video_list": [{"item_id": "7", "create_time": 1704067200}]})],
                                  publish_time=7, sort_type=2, comment_limit=0)
        self.assertEqual(1, cli.call_count)
        self.assertEqual(["--publish-time", "7", "--sort-type", "2"], cli.call_args.args[0][-4:])
        self.assertEqual("2024-01-01T00:00:00+00:00", report["works"][0]["published_at"])
        self.assertEqual("unsupported_filter", report["checks"][-1]["state"])
        self.assertEqual("partial", report["state"])

    def test_unbounded_sort_on_both_search_kinds(self):
        report, cli = self.sample([response({"video_list": []}), response({"data": []})],
                                  publish_time=0, sort_type=1)
        self.assertEqual("empty", report["state"])
        self.assertIn("--publish-time", cli.call_args_list[0].args[0])
        note_args = cli.call_args_list[1].args[0]
        self.assertNotIn("--publish-time", note_args)
        self.assertEqual(["--sort-type", "1"], note_args[-2:])

    def test_optional_time_is_timezone_aware(self):
        for ts, expected in ((1704067200000, "2024-01-01T00:00:00+00:00"),
                             ("2024-01-01T08:00:00+08:00", "2024-01-01T00:00:00+00:00"),
                             ("2024-01-01", None), ("171234ABCDE", None), (0, None), (None, None)):
            with self.subTest(ts=ts):
                self.assertEqual(expected, dy._published_at(ts))

    def test_installer_path_supported_without_path_change(self):
        with tempfile.TemporaryDirectory() as root:
            exe = Path(root, "douyin-open-cli", "bin", "douyin-open-cli.exe")
            exe.parent.mkdir(parents=True)
            exe.touch()
            with patch.dict(os.environ, {"LOCALAPPDATA": root}), patch.object(dy.shutil, "which") as which:
                self.assertEqual(str(exe), dy._executable())
                which.assert_not_called()

    def test_sampling_keeps_release_with_work_details_and_comments(self):
        with tempfile.TemporaryDirectory() as root:
            releases = Path(root, "douyin-open-cli", "releases")
            for version in ("1.0.10", "1.0.12"):
                exe = releases / version / "unpacked" / "douyin-open-cli.exe"
                exe.parent.mkdir(parents=True)
                exe.touch()
            with patch.dict(os.environ, {"LOCALAPPDATA": root}):
                self.assertEqual(str(releases / "1.0.10" / "unpacked" / "douyin-open-cli.exe"), dy._executable())

    def test_unavailable_comment_or_metadata_commands_are_reported_explicitly(self):
        for command in ("comment", "get", "reply-list"):
            with self.subTest(command=command):
                error = {"code": "INVALID_ARGUMENT", "message": f'unknown command "{command}"'}
                self.assertEqual(("command_unavailable", "INVALID_ARGUMENT"), dy._failure({"ok": False, "error": error}, 1))


if __name__ == "__main__":
    unittest.main()
