"""nlp_summary 单元测试：Mock Hive 客户端，验证 /api/nlp/topics|items 的
聚合形状、层级识别（GROUPING SETS NULL 标记）与零值补齐逻辑。"""

import unittest
from unittest.mock import patch

from backend import nlp_summary, routes
from backend.common import ApiError


def _row(**kw):
    base = {"aspect": None, "sentiment": None, "appid": None,
            "patch_id": None, "window_bucket": None, "n": 0}
    base.update(kw)
    return base


ZH_ROWS = [
    _row(n=100),  # () 层级 -> sources.zh
    _row(aspect="content", sentiment="positive", n=30),          # global
    _row(aspect="content", sentiment="negative", n=10),
    _row(aspect="content", sentiment="positive", appid=413150, n=12),  # by_game
    _row(aspect="content", sentiment="positive", patch_id="sdv_20201221_15",
         window_bucket="post_14d", n=7),                          # by_patch
    _row(aspect="content", sentiment="positive", patch_id="sdv_20201221_15",
         window_bucket="pre_14d", n=2),
    _row(aspect="content", sentiment="positive", patch_id="",
         window_bucket="out_of_window", n=99),                    # 窗口外，必须被排除
]
EN_ROWS = [_row(n=50), _row(aspect="content", sentiment="positive", n=8)]
PATCH_META = [
    {"appid": "413150", "patch_id": "sdv_20201221_15", "game": "星露谷物语",
     "patch_name": "Stardew Valley 1.5", "title_zh": "1.5 内容更新",
     "release_date": "2020-12-21", "window_start": "2020-12-07",
     "window_end": "2021-01-04"},
]


class FakeHive:
    """按 SQL 特征分发罐头数据。"""

    def __init__(self):
        self.queries = []

    def query(self, sql, params=None, *, max_rows=None, cache_ttl=0):
        self.queries.append(sql)
        if "GROUPING SETS" in sql and "topic_sentiment_detail_en" in sql:
            return [dict(r) for r in EN_ROWS]
        if "GROUPING SETS" in sql:
            return [dict(r) for r in ZH_ROWS]
        if "patch_items" in sql:
            return [{"item_id": "S15_01", "title": "姜岛探索", "title_en": "Ginger Island",
                     "appid": "413150", "section": "New world area",
                     "game": "星露谷物语", "patch_name": "Stardew Valley 1.5",
                     "patch_title_zh": "1.5 内容更新", "release_date": "2020-12-21",
                     "patch_id": "sdv_20201221_15"}]
        if "patches" in sql:
            return [dict(r) for r in PATCH_META]
        if "GROUP BY item_id, sentiment" in sql:
            return [{"item_id": "S15_01", "sentiment": "positive", "n": 214},
                    {"item_id": "S15_01", "sentiment": "neutral", "n": 348}]
        if "GROUP BY item_id, window_bucket" in sql:
            return [{"item_id": "S15_01", "window_bucket": "pre_14d", "n": 1},
                    {"item_id": "S15_01", "window_bucket": "post_14d", "n": 2}]
        if "review_id IN" in sql:
            return [{"total": 1593, "zh": 1585, "en": 8}]
        raise AssertionError("意外 SQL: " + sql[:120])


class NlpTopicsTests(unittest.TestCase):
    def setUp(self):
        self.hive = FakeHive()

    def test_shape_and_levels(self):
        payload = nlp_summary.nlp_topics(self.hive)
        self.assertEqual(set(payload), {"generated_at", "aspects", "sentiments", "phases",
                                        "sources", "global", "by_game", "by_patch",
                                        "patch_meta"})
        self.assertEqual(payload["sources"], {"zh": 100, "en": 50})
        self.assertEqual(len(payload["aspects"]), 11)
        self.assertEqual(payload["phases"], ["before", "release", "after"])
        # global 层级
        self.assertEqual(payload["global"]["zh"]["content"]["positive"], 30)
        self.assertEqual(payload["global"]["zh"]["content"]["negative"], 10)
        self.assertEqual(payload["global"]["zh"]["content"]["neutral"], 0)  # 零值补齐
        # by_game 层级（appid 转字符串键）
        self.assertEqual(payload["by_game"]["413150"]["zh"]["content"]["positive"], 12)
        # by_patch 层级（phase 映射 post_14d -> after；窗口外排除）
        self.assertEqual(
            payload["by_patch"]["sdv_20201221_15"]["zh"]["after"]["content"]["positive"], 7)
        self.assertEqual(
            payload["by_patch"]["sdv_20201221_15"]["zh"]["before"]["content"]["positive"], 2)
        self.assertNotIn("", payload["by_patch"])
        # patch_meta
        meta = payload["patch_meta"]["sdv_20201221_15"]
        self.assertEqual(meta["appid"], "413150")
        self.assertEqual(meta["release_date"], "2020-12-21")

    def test_route_dispatches_to_hive(self):
        with patch.object(routes, "get_hive", return_value=self.hive):
            payload, cacheable = routes.dispatch_get("/api/nlp/topics", "")
        self.assertFalse(cacheable)
        self.assertIn("sources", payload)
        with patch.object(routes, "get_hive", return_value=self.hive):
            payload, cacheable = routes.dispatch_get("/api/nlp/items", "")
        self.assertFalse(cacheable)
        self.assertEqual(payload["total_items"], 1)

    def test_route_rejects_query_params(self):
        with self.assertRaises(ApiError):
            routes.dispatch_get("/api/nlp/topics", "appid=413150")


class NlpItemsTests(unittest.TestCase):
    def setUp(self):
        self.hive = FakeHive()

    def test_shape_and_zero_fill(self):
        payload = nlp_summary.nlp_items(self.hive)
        self.assertEqual(set(payload), {"generated_at", "total_items", "hit_items",
                                        "note", "items"})
        self.assertEqual(payload["total_items"], 1)
        self.assertEqual(payload["hit_items"], 1)
        item = payload["items"][0]
        self.assertEqual(item["item_id"], "S15_01")
        self.assertEqual(item["sentiment"],
                         {"positive": 214, "negative": 0, "neutral": 348})  # 零值补齐
        self.assertEqual(item["total"], 562)
        self.assertEqual(item["bucket"], {"pre_14d": 1, "release_day": 0,
                                          "post_14d": 2, "out_of_window": 0})
        self.assertEqual(item["aspect"], "New world area")  # section 作为条目维度
        self.assertEqual(item["appid"], "413150")

    def test_note_mentions_language_split(self):
        payload = nlp_summary.nlp_items(self.hive)
        self.assertIn("1,585 / 1,593", payload["note"])
        self.assertIn("英文仅 8 条", payload["note"])


if __name__ == "__main__":
    unittest.main()
