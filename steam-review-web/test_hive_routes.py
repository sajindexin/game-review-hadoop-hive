import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import server
from backend import routes


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def request(self, path, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read()

    def assert_json(self, path, expected_status, payload=None):
        status, headers, body = self.request(path, payload)
        self.assertEqual(status, expected_status)
        self.assertEqual(headers.get_content_type(), "application/json")
        return json.loads(body)

    def test_unknown_api_and_unexpected_query(self):
        self.assertEqual(self.assert_json("/api/unknown", 404)["error"]["code"], "not_found")
        self.assertEqual(self.assert_json("/api/health/hive?lang=zh", 400)["error"]["code"], "invalid_request")

    def test_health_uses_hive_without_cache(self):
        hive = Mock()
        hive.query.return_value = [{"ok": 1}]
        with patch.object(routes, "get_hive", return_value=hive):
            self.assertEqual(self.assert_json("/api/health/hive", 200), {"status": "ok", "source": "hive"})
        hive.query.assert_called_once_with("SELECT 1 AS ok", max_rows=1)

    def test_hive_errors_mapped_to_http(self):
        try:
            from hive_service import HiveConfigurationError, HiveQueryError, HiveTimeout, HiveUnavailable
        except ImportError:
            self.skipTest("install the shared Hive package to check Hive exception mapping")
        for error, status, code in ((HiveConfigurationError, 503, "hive_unavailable"),
                                    (HiveUnavailable, 503, "hive_unavailable"),
                                    (HiveTimeout, 504, "hive_timeout"),
                                    (HiveQueryError, 500, "hive_query_failed")):
            with self.subTest(error=error), patch.object(routes, "get_hive", side_effect=error):
                self.assertEqual(self.assert_json("/api/health/hive", status)["error"]["code"], code)

    def test_review_list_uses_hive_and_paginates(self):
        version = {
            "appid": 413150, "patch_id": "sdv_20201221_15",
            "window_start": date(2020, 12, 7), "release_date": date(2020, 12, 21),
            "window_end": date(2021, 1, 4),
        }
        rows = [
            {
                "review_id": str(review_id), "steamid": "76561198000000001",
                "created_ts": 1608595200 + review_id, "created_at": "2020-12-22 00:00:00",
                "language": "zh-Hans", "text": "中文评测", "voted_up": False,
                "votes_up": 19, "votes_funny": 0, "playtime_hours": 42.5,
            }
            for review_id in (3, 2, 1)
        ]
        hive = Mock()
        hive.query.side_effect = [[version], rows, [{"lang_group": "all"}, {"lang_group": "zh-Hans"}]]
        path = "/api/versions/sdv_20201221_15/reviews"
        query = "?appid=413150&phase=after&verdict=down&language_group=chinese&limit=2&offset=10"
        with patch.object(routes, "get_hive", return_value=hive):
            status, headers, body = self.request(path + query)
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("ETag"))
        result = json.loads(body)
        self.assertEqual(result["source"], "hive")
        self.assertEqual(result["available_language_groups"], ["all", "zh-Hans"])
        self.assertEqual(result["offset"], 10)
        self.assertTrue(result["has_more"])
        self.assertEqual([row["review_id"] for row in result["reviews"]], ["3", "2"])
        first = result["reviews"][0]
        self.assertEqual(first["phase"], "after")
        self.assertEqual(first["text"], "中文评测")
        self.assertFalse(first["voted_up"])
        self.assertEqual(first["votes_up"], 19)
        self.assertEqual(first["url"], "https://steamcommunity.com/profiles/76561198000000001/recommended/413150/")
        sql, params = hive.query.call_args_list[1].args
        self.assertIn("FROM game_reviews.reviews_v1", sql)
        self.assertIn("created_ts >= %s AND created_ts < %s", sql)
        self.assertIn("language_std IN (%s, %s) AND voted_up = %s", sql)
        self.assertIn("ORDER BY created_ts DESC, review_id DESC LIMIT %s OFFSET %s", sql)
        self.assertEqual(params, ("413150", 1608595200, 1609804800, "zh-Hans", "zh-Hant", False, 3, 10))
        self.assertEqual(hive.query.call_args_list[1].kwargs["max_rows"], 3)

    def test_review_list_validation(self):
        path = "/api/versions/sdv_20201221_15/reviews"
        with patch.object(routes, "get_hive") as get_hive:
            for query in ("phase=invalid", "verdict=bad", "limit=0", "offset=-1",
                          "language_group=en&language_group=zh-Hans", "language_group="):
                with self.subTest(query=query):
                    self.assertEqual(self.assert_json(path + "?" + query, 400)["error"]["code"], "invalid_request")
            get_hive.assert_not_called()
        with patch.object(routes, "get_hive") as get_hive:
            get_hive.return_value.query.return_value = []
            self.assertEqual(self.assert_json(path, 404)["error"]["code"], "version_not_found")

    def test_review_list_utc_window_and_empty_page(self):
        version = {
            "appid": 413150, "patch_id": "sdv_20201221_15",
            "window_start": "2020-12-07", "release_date": "2020-12-21",
            "window_end": "2021-01-04",
        }
        for phase, lower, upper in (
            ("all", 1607299200, 1609804800),
            ("before", 1607299200, 1608508800),
            ("release", 1608508800, 1608595200),
            ("after", 1608595200, 1609804800),
        ):
            with self.subTest(phase=phase):
                hive = Mock()
                hive.query.side_effect = [[version], [], [{"lang_group": "en"}]]
                with patch.object(routes, "get_hive", return_value=hive):
                    result, cacheable = routes.dispatch_get(
                        "/api/versions/sdv_20201221_15/reviews",
                        f"phase={phase}&verdict=up&language_group=en&limit=10",
                    )
                self.assertFalse(cacheable)
                self.assertFalse(result["has_more"])
                self.assertEqual(result["reviews"], [])
                self.assertEqual(hive.query.call_args_list[1].args[1],
                                 ("413150", lower, upper, "en", True, 11, 0))

    def test_existing_static_pages_and_local_ask(self):
        for path in ("/index.html", "/patch.html", "/nlp.html", "/ask.html", "/data/index.js"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 200)
        payload = {"patch_id": "sdv_20201221_15", "question": "评论量峰值出现在哪一天？"}
        with patch.object(server, "AGENT_BASE", None):
            result = self.assert_json("/api/ask", 200, payload)
        self.assertEqual(result["intent"], "trend")
        self.assertEqual(result["source"], "local-rules")
        self.assertIn("2020-12-22", result["answer"])

    def test_agent_proxy_preserves_fallback(self):
        payload = {"patch_id": "sdv_20201221_15", "question": "中文玩家怎么评价姜岛探索？"}
        with (
            patch.object(server, "AGENT_BASE", "http://localhost:8000"),
            patch.object(server, "call_agent", side_effect=urllib.error.URLError("offline")),
        ):
            result = self.assert_json("/api/ask", 200, payload)
        self.assertEqual(result["source"], "local-rules")
        self.assertTrue(result["fallback"])

    def test_agent_proxy_forwards_and_adapts_response(self):
        calls = []

        class AgentHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                calls.append((self.path, json.loads(body)))
                result = {"status": "answered", "answer": "更新后推荐率为 98.42%",
                          "numbers": [{"label": "更新后推荐率", "value": 0.9842, "unit": "%"}]}
                response = json.dumps(result).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        payload = {"patch_id": "sdv_20201221_15", "question": "这次更新后推荐率是多少？"}
        try:
            with patch.object(server, "AGENT_BASE", f"http://127.0.0.1:{upstream.server_port}"):
                result = self.assert_json("/api/ask", 200, payload)
        finally:
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join()
        self.assertEqual(calls, [("/api/agent/ask", {**payload, "appid": "413150"})])
        self.assertEqual(result["source"], "agent-retrieval")
        self.assertFalse(result["fallback"])
        self.assertEqual(result["stats"]["after_rate"], 98.42)


if __name__ == "__main__":
    unittest.main()
