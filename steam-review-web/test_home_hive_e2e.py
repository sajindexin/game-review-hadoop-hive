"""用真实 HTTP 请求验证首页 Hive 链路。

分两组：

- `HiveEndToEndTest`：注入一个假 Hive 客户端（返回和真 Hive 一样的类型：
  date、Decimal、0~1 的 float），走完整 `Handler` → `dispatch_get` → `HomeAPI` 链路，
  断言响应形状、百分数换算、ETag 协商缓存、以及前端能消费的字段。
- `HiveUnreachableTest`：不发 Hive 连接，验证 auto 回退标识与熔断窗口。

真 Hive 的 SQL 已在 `test_home_api.py` 用 DuckDB 同名 schema 跑过，
这里补的是「序列化 + HTTP + 缓存」这一层。
"""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from decimal import Decimal
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import server
from backend import dataset, routes
from pathlib import Path


class FakeHive:
    """按表名返回固定的行，类型刻意用 Hive 会返回的 date / Decimal。"""

    def __init__(self):
        self.calls = []

    def query(self, sql, params=None, *, max_rows=None, cache_ttl=0):
        self.calls.append(sql)
        # 首页三条查询按关键片段识别，不依赖具体空白
        if "steam_dw.dim_patch p" in sql:
            return [
                # 星露谷 1.5：与报告口径对齐 97.45 / 98.42 → +0.97
                dict(
                    patch_id="sdv_20201221_15", appid="413150", game="星露谷物语",
                    patch_name="1.5 Content Update", title_zh="1.5 内容更新",
                    release_date=date(2020, 12, 21),
                    before_rate=0.9745, after_rate=0.9842,
                    before_reviews=Decimal("3041"), release_reviews=Decimal("130"),
                    after_reviews=Decimal("2905"),
                ),
                # CS2 更新：验证 delta 为负、rate=0 不被当缺失
                dict(
                    patch_id="steam_730_20240207", appid="730", game="Counter-Strike 2",
                    patch_name="A Call to Arms", title_zh="军备竞赛回归",
                    release_date=date(2024, 2, 7),
                    before_rate=0.8165, after_rate=0.8455,
                    before_reviews=Decimal("6061"), release_reviews=Decimal("435"),
                    after_reviews=Decimal("6051"),
                ),
                # 缺对比行的版本：LEFT JOIN 后 rate 为 None，要能容忍
                dict(
                    patch_id="sdv_20191126_14", appid="413150", game="星露谷物语",
                    patch_name="1.4 Content Update", title_zh="1.4 内容更新",
                    release_date=date(2019, 11, 26),
                    before_rate=None, after_rate=None,
                    before_reviews=None, release_reviews=None, after_reviews=None,
                ),
            ]
        if "game_reviews.reviews_v1" in sql:
            return [
                {"appid": "413150", "reviews_total": Decimal("400000")},
                {"appid": "730", "reviews_total": Decimal("497646")},
            ]
        if "steam_dw.dim_item" in sql:
            return [
                {"patch_id": "sdv_20201221_15", "item_count": Decimal("5")},
                {"patch_id": "steam_730_20240207", "item_count": Decimal("2")},
            ]
        return []


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 回退分支要读 data/，测试里显式绑定，别依赖 server.main()
        dataset.configure(Path(__file__).resolve().parent / "data")
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def request(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            resp = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as exc:
            resp = exc
        with resp:
            body = resp.read()
            return resp.status, dict(resp.headers), body


class HiveEndToEndTest(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fake = FakeHive()
        cls._orig = routes.HOME_SOURCE
        routes.configure_home_source("hive")
        # 让 get_hive() 返回假客户端，其余链路都是真的
        cls._patcher = patch.object(routes, "get_hive", lambda: cls.fake)
        cls._patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls._patcher.stop()
        routes.configure_home_source(cls._orig)
        super().tearDownClass()

    def get_json(self, path):
        status, headers, body = self.request(path)
        self.assertEqual(status, 200, body[:200])
        return json.loads(body), headers

    def test_index_shape_from_hive(self):
        d, _ = self.get_json("/api/index")
        self.assertEqual(d["source"]["engine"], "hive")
        self.assertEqual(d["source"]["games"], 2)
        self.assertEqual(d["source"]["patches"], 3)
        for table in ("steam_dw.dim_patch", "game_reviews.reviews_v1"):
            self.assertIn(table, d["source"]["tables"])
        self.assertNotIn("fallback", d["source"])

    def test_rate_converted_and_delta_recomputed(self):
        d, _ = self.get_json("/api/index")
        sdv = next(g for g in d["games"] if g["appid"] == "413150")
        p = next(x for x in sdv["patches"] if x["patch_id"] == "sdv_20201221_15")
        self.assertAlmostEqual(p["before_rate"], 97.45, places=2)
        self.assertAlmostEqual(p["after_rate"], 98.42, places=2)
        self.assertAlmostEqual(p["delta_pp"], 0.97, places=2)
        self.assertEqual(p["window_reviews"], 6076)
        self.assertEqual(p["item_count"], 5)

    def test_decimal_and_date_serialized(self):
        """date / Decimal 必须变成 JSON 原生类型，不能是对象或字符串数字。"""
        d, _ = self.get_json("/api/index")
        all_patches = [p for g in d["games"] for p in g["patches"]]
        for p in all_patches:
            self.assertIsInstance(p["window_reviews"], int)
            self.assertIsInstance(p["item_count"], int)
            if p["release_date"] is not None:
                self.assertRegex(p["release_date"], r"^\d{4}-\d{2}-\d{2}$")
        sdv = next(g for g in d["games"] if g["appid"] == "413150")
        self.assertIsInstance(sdv["reviews_total"], int)
        self.assertEqual(sdv["reviews_total"], 400000)

    def test_missing_comparison_row_is_tolerated(self):
        """缺对比行的版本要保留，rate 为 null，不能整条丢掉或算成 0%。"""
        d, _ = self.get_json("/api/index")
        sdv = next(g for g in d["games"] if g["appid"] == "413150")
        old = next(x for x in sdv["patches"] if x["patch_id"] == "sdv_20191126_14")
        self.assertIsNone(old["before_rate"])
        self.assertIsNone(old["after_rate"])
        self.assertIsNone(old["delta_pp"])
        self.assertEqual(old["window_reviews"], 0)

    def test_game_sorted_by_reviews_desc(self):
        d, _ = self.get_json("/api/index")
        totals = [g["reviews_total"] for g in d["games"]]
        self.assertEqual(totals, sorted(totals, reverse=True))
        self.assertEqual(d["games"][0]["name"], "Counter-Strike 2")

    def test_meta_patches_are_ids(self):
        d, _ = self.get_json("/api/meta")
        self.assertEqual(d["source"]["engine"], "hive")
        for g in d["games"]:
            for pid in g["patches"]:
                self.assertIsInstance(pid, str)
        sdv = next(g for g in d["games"] if g["appid"] == "413150")
        self.assertIn("sdv_20201221_15", sdv["patches"])

    def test_etag_304_without_requery(self):
        """同一缓存窗口内 ETag 稳定，第二次带 If-None-Match 应拿到 304 空体。"""
        _, headers = self.get_json("/api/index")
        etag = headers.get("ETag")
        self.assertTrue(etag)

        before = len(self.fake.calls)
        status, headers2, body = self.request("/api/index", {"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        self.assertEqual(len(self.fake.calls), before, "304 不该重新查 Hive")

    def test_rejects_query_params(self):
        status, _, body = self.request("/api/index?appid=730")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_request")


class HiveUnreachableTest(ServerCase):
    """auto 模式：失败一次后进入熔断窗口，后续请求不再等超时。"""

    def setUp(self):
        self._orig = routes.HOME_SOURCE
        routes.configure_home_source("auto")

    def tearDown(self):
        routes.configure_home_source(self._orig)

    def test_fallback_then_cooldown(self):
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("Hive connection or transport timed out")

        with patch.object(routes, "get_hive", boom):
            status, _, body = self.request("/api/index")
            self.assertEqual(status, 200)
            d = json.loads(body)
            self.assertEqual(d["source"]["engine"], "static")
            self.assertTrue(d["source"]["fallback"])
            self.assertIn("timed out", d["source"]["fallback_reason"])
            self.assertEqual(len(calls), 1)

            # 熔断窗口内：不再调用 Hive，直接回退，仍带同样的原因
            status, _, body = self.request("/api/index")
            self.assertEqual(status, 200)
            d2 = json.loads(body)
            self.assertTrue(d2["source"]["fallback"])
            self.assertEqual(len(calls), 1, "熔断窗口内不应再次尝试 Hive")
            self.assertEqual(
                d2["source"]["fallback_reason"], d["source"]["fallback_reason"]
            )


if __name__ == "__main__":
    unittest.main()
