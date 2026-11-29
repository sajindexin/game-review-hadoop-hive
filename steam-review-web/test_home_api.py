"""首页 Hive 数据源的测试。

`HomeAPI` 的三条 SQL 是给 Hive 写的，但当前开发机没有 Tailscale、连不上 HiveServer2，
所以这里用 DuckDB 读同一批 parquet（`hive_warehouse/` 与 `team_package_v1/` 的清洗评测），
建出 `steam_dw.dim_patch`、`game_reviews.reviews_v1` 等同名 schema 和视图，
让 SQL **原样**跑一遍。

能验证：字段名、JOIN 条件、聚合口径、百分数换算、delta 重算、分组排序。
不能验证：Hive 特有语法差异（本模块的 SQL 只用标准 JOIN/GROUP BY/ORDER BY）。
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from backend.home import HomeAPI

WORKSPACE = Path(__file__).resolve().parents[2]          # 大作业/
WAREHOUSE = WORKSPACE / "hive_warehouse"
REVIEWS = WORKSPACE / "team_package_v1" / "游戏评论交付" / "releases" / "v1" / "data" / "cleaned_reviews.parquet"


def _duckdb_available() -> bool:
    try:
        import duckdb  # noqa: F401
    except ImportError:
        return False
    return True


class DuckHiveClient:
    """把 DuckDB 包成 hive_service 的形状：只要一个 query()。"""

    def __init__(self, con):
        self.con = con

    def query(self, sql, params=None, *, max_rows=None, cache_ttl=0):
        rows = self.con.sql(sql).fetchall()
        cols = [d[0] for d in self.con.sql(sql).description]
        if max_rows is not None and len(rows) > max_rows:
            raise AssertionError(f"结果 {len(rows)} 行超过 max_rows={max_rows}")
        return [dict(zip(cols, r)) for r in rows]


@unittest.skipUnless(_duckdb_available(), "需要 duckdb")
@unittest.skipUnless(WAREHOUSE.is_dir(), "需要本地 hive_warehouse")
class HomeApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import duckdb

        cls.con = duckdb.connect()
        # 建出 Hive 里的同名库表，SQL 不用改一个字
        cls.con.sql("CREATE SCHEMA steam_dw")
        cls.con.sql("CREATE SCHEMA game_reviews")
        cls.con.sql(
            f"CREATE VIEW steam_dw.dim_patch AS SELECT * FROM read_parquet('{WAREHOUSE}/dim/dim_patch/dim_patch.parquet')"
        )
        cls.con.sql(
            "CREATE VIEW steam_dw.ads_patch_compare AS SELECT * FROM read_parquet("
            f"'{WAREHOUSE}/ads/ads_patch_compare/ads_patch_compare.parquet')"
        )
        cls.con.sql(
            f"CREATE VIEW steam_dw.dim_item AS SELECT * FROM read_parquet('{WAREHOUSE}/dim/dim_item/dim_item.parquet')"
        )
        if REVIEWS.is_file():
            cls.con.sql(
                "CREATE VIEW game_reviews.reviews_v1 AS "
                f"SELECT appid FROM read_parquet('{REVIEWS}')"
            )
        else:
            # 没有原始评测时用广告层的行数近似，只为跑通 SQL 结构
            cls.con.sql(
                "CREATE VIEW game_reviews.reviews_v1 AS SELECT appid FROM steam_dw.dim_patch"
            )
        cls.api = HomeAPI(lambda: DuckHiveClient(cls.con))
        cls.payload = cls.api.index()

    def test_top_level_shape(self):
        p = self.payload
        self.assertEqual(p["source"]["engine"], "hive")
        self.assertEqual(p["source"]["games"], 12)
        self.assertEqual(p["source"]["patches"], 26)
        self.assertEqual(len(p["games"]), 12)
        self.assertIn("tables", p["source"])

    def test_game_fields(self):
        """每款游戏要有名称、AppID、评测总数和三个派生字段。"""
        for g in self.payload["games"]:
            self.assertTrue(g["appid"])
            self.assertTrue(g["name"])
            self.assertIsInstance(g["reviews_total"], int)
            self.assertIn("patches", g)
            self.assertIn("avg_delta", g)
            self.assertIn("latest", g)
            self.assertIn("first", g)

    def test_patch_fields(self):
        """26 个版本都要有发布时间和前后推荐率。"""
        patches = [p for g in self.payload["games"] for p in g["patches"]]
        self.assertEqual(len(patches), 26)
        for p in patches:
            self.assertTrue(p["patch_id"])
            self.assertTrue(p["release_date"], p["patch_id"])
            self.assertIsNotNone(p["before_rate"], p["patch_id"])
            self.assertIsNotNone(p["after_rate"], p["patch_id"])
            self.assertIsNotNone(p["delta_pp"], p["patch_id"])

    def test_rate_scale_is_percent(self):
        """接口输出的是 0~100 的百分数，不是 0~1 小数。"""
        rates = [p["before_rate"] for g in self.payload["games"] for p in g["patches"]]
        self.assertTrue(all(0 <= r <= 100 for r in rates), rates)
        self.assertGreater(max(rates), 50, "若是 0~1 小数，最大值不会超过 1")

    def test_delta_is_recomputed_from_rates(self):
        """delta 必须等于 after-before，两处四舍五入不能各算各的。"""
        for g in self.payload["games"]:
            for p in g["patches"]:
                expected = round(p["after_rate"] - p["before_rate"], 2)
                self.assertAlmostEqual(p["delta_pp"], expected, places=2, msg=p["patch_id"])

    def test_game_ordering_and_derived(self):
        """游戏按评测总数降序；latest/first 取发布时间首尾。"""
        totals = [g["reviews_total"] for g in self.payload["games"]]
        self.assertEqual(totals, sorted(totals, reverse=True))
        for g in self.payload["games"]:
            ids = [p["patch_id"] for p in g["patches"]]
            self.assertEqual(g["latest"], ids[-1])
            self.assertEqual(g["first"], ids[0])
            dates = [p["release_date"] for p in g["patches"]]
            self.assertEqual(dates, sorted(dates))

    def test_starraew_valley_numbers(self):
        """拿星露谷 1.5 对账：报告里写的是 97.5% → 98.4%。"""
        sdv = next(g for g in self.payload["games"] if "星露谷" in g["name"])
        p15 = next(p for p in sdv["patches"] if p["patch_id"] == "sdv_20201221_15")
        self.assertAlmostEqual(p15["before_rate"], 97.45, places=2)
        self.assertAlmostEqual(p15["after_rate"], 98.42, places=2)
        self.assertAlmostEqual(p15["delta_pp"], 0.97, places=2)
        # 窗口评论 = 更新前 + 更新当天 + 更新后
        self.assertEqual(p15["window_reviews"], 6076)

    def test_meta_matches_index(self):
        meta = self.api.meta()
        self.assertEqual(len(meta["games"]), 12)
        index_by_app = {g["appid"]: g for g in self.payload["games"]}
        for g in meta["games"]:
            self.assertEqual(g["patches"], [p["patch_id"] for p in index_by_app[g["appid"]]["patches"]])

    def test_generated_at_is_bucketed(self):
        """同一缓存窗口内 generated_at 不变，否则 ETag 恒变、协商缓存失效。"""
        again = self.api.index()
        self.assertEqual(again["generated_at"], self.payload["generated_at"])


class HomeSourceFallbackTest(unittest.TestCase):
    """auto 模式回退、hive 模式直报错。"""

    def setUp(self):
        from backend import dataset, routes

        dataset.configure(Path(__file__).resolve().parent / "data")
        self.routes = routes
        self._orig = routes.HOME_SOURCE

    def tearDown(self):
        self.routes.configure_home_source(self._orig)

    def test_static_mode_marks_engine(self):
        self.routes.configure_home_source("static")
        payload, cacheable = self.routes.dispatch_get("/api/index")
        self.assertTrue(cacheable)
        self.assertEqual(payload["source"]["engine"], "static")
        self.assertNotIn("fallback", payload["source"])

    def test_auto_mode_falls_back_with_reason(self):
        self.routes.configure_home_source("auto")
        # 不给 HIVE_HOST，客户端初始化就会失败，走回退分支
        saved = {k: os.environ.pop(k, None) for k in ("HIVE_HOST",)}
        try:
            payload, _ = self.routes.dispatch_get("/api/index")
            self.assertEqual(payload["source"]["engine"], "static")
            self.assertTrue(payload["source"]["fallback"])
            self.assertTrue(payload["source"]["fallback_reason"])
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_hive_mode_does_not_fall_back(self):
        self.routes.configure_home_source("hive")
        saved = {k: os.environ.pop(k, None) for k in ("HIVE_HOST",)}
        try:
            with self.assertRaises(Exception) as ctx:
                self.routes.dispatch_get("/api/index")
            # 回退模式才会被吞掉，这里必须真的抛出来
            self.assertFalse(isinstance(ctx.exception, AssertionError))
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
