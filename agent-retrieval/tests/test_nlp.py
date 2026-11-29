"""NLP 汇总与主题问答测试：不连 Hive，用构造行验证聚合、路由与作答口径。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.nlp import NlpInsights, build_payload  # noqa: E402
from src.router import Router  # noqa: E402

ITEM_ROWS = [
    {"patch_id": "p1", "item_id": "I1", "aspect": "content", "sentiment": "positive", "confidence": 0.8},
    {"patch_id": "p1", "item_id": "I1", "aspect": "content", "sentiment": "negative", "confidence": 0.6},
    {"patch_id": "p1", "item_id": "I1", "aspect": "controls", "sentiment": "negative", "confidence": 0.5},
    {"patch_id": "p1", "item_id": "I2", "aspect": "content", "sentiment": "neutral", "confidence": 0.4},
    {"patch_id": "p2", "item_id": "J1", "aspect": "story", "sentiment": "positive", "confidence": 0.9},
]

TOPIC_ROWS = [
    {"appid": "413150", "aspect": "performance", "name_zh": "性能/优化/BUG", "sentiment": "negative", "n": 30},
    {"appid": "413150", "aspect": "performance", "name_zh": "性能/优化/BUG", "sentiment": "neutral", "n": 10},
    {"appid": "413150", "aspect": "multiplayer", "name_zh": "联机/服务器", "sentiment": "positive", "n": 60},
    {"appid": "999", "aspect": "graphics", "name_zh": "画质/美术", "sentiment": "positive", "n": 5},
]


class PayloadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = build_payload(ITEM_ROWS, TOPIC_ROWS, {"source": "test"})
        self.nlp = NlpInsights(self.payload)

    def test_item_buckets(self) -> None:
        item = self.nlp.item("p1", "I1")
        self.assertIsNotNone(item)
        self.assertEqual(item["overall"]["total"], 3)
        self.assertEqual(item["overall"]["negative"], 2)
        self.assertAlmostEqual(item["overall"]["negative_share"], 2 / 3, places=3)
        self.assertEqual(item["aspects"]["content"]["positive"], 1)

    def test_patch_summary_sorted_by_volume(self) -> None:
        rows = self.nlp.patch_summary("p1")
        self.assertEqual([r["item_id"] for r in rows], ["I1", "I2"])   # 3 条 > 1 条
        self.assertEqual(rows[0]["top_aspect"], "content")              # 负面条数并列时看总量
        self.assertEqual(rows[0]["top_aspect_label"], "内容 / 玩法")

    def test_topic_totals_and_shares(self) -> None:
        rows = self.nlp.game_topics("413150", limit=1)
        self.assertEqual(rows[0]["label"], "联机/服务器")
        self.assertEqual(rows[0]["count"], 60)          # 默认按总条数排序
        perf = [r for r in self.nlp.game_topics("413150", limit=5) if r["aspect"] == "performance"][0]
        self.assertEqual(perf["total"], 40)
        self.assertAlmostEqual(perf["negative_share"], 0.75, places=2)

    def test_topic_negative_focus(self) -> None:
        rows = self.nlp.game_topics("413150", limit=1, sentiment="negative")
        self.assertEqual(rows[0]["aspect"], "performance")   # 只看负面时性能类最多
        self.assertEqual(rows[0]["count"], 30)

    def test_empty_and_missing(self) -> None:
        empty = NlpInsights({})
        self.assertFalse(empty.available)
        self.assertEqual(empty.patch_summary("p1"), [])
        self.assertEqual(empty.game_topics("413150"), [])
        self.assertEqual(NlpInsights.load(ROOT / "no-such-nlp.json").items, {})

    def test_meta_counts(self) -> None:
        self.assertEqual(self.payload["meta"]["item_rows"], 5)
        self.assertEqual(self.payload["meta"]["patches"], 2)
        self.assertEqual(self.payload["meta"]["games"], 2)


class TopicRouteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.router = Router()

    def test_topic_questions(self) -> None:
        for q in ("玩家主要在讨论什么？", "差评主要集中在哪些方面？", "玩家关注哪些方面？",
                  "这次更新的玩家反馈主题是什么？"):
            route = self.router.route(q, None, [], None)
            self.assertEqual(route.intent, "topic", q)

    def test_metric_questions_stay_metric(self) -> None:
        for q in ("更新后推荐率是多少？", "哪个版本更新前推荐率最高？", "为什么玩家吐槽联机？"):
            route = self.router.route(q, None, [], None)
            self.assertNotEqual(route.intent, "topic", q)


if __name__ == "__main__":
    unittest.main()
