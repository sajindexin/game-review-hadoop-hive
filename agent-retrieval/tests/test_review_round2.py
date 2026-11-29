"""PR #17 第二轮复审意见三项必修修复的回归测试（纯构造数据，不连 Hive）。

1. 主题变化按选定语种走 topic_windows，中文/英文给出不同结果；
   「减少」方向、条目情感明细的真实统计范围单独说明；
2. 三道原有问答路由回归：mixed / topic_change(减少) / announcement；
3. Hive 构建产出 main 兼容的 topic_stats.json，问答入口不再 unsupported。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.agent import Agent  # noqa: E402
from src.nlp import (  # noqa: E402
    NlpInsights, build_payload, build_topic_stats, compile_topic_windows,
    topic_windows_from_topic_stats,
)
from src.router import Router, topic_intent  # noqa: E402

PATCH = {
    "patch_id": "sdv15", "patch_name": "星露谷 1.5", "title_zh": "1.5",
    "release_date": "2020-12-21", "window_start": "2020-12-07",
    "window_end": "2021-01-04", "appid": "413150", "game": "星露谷物语",
    "source_url": "https://example.invalid/announcement",
}
PATCH_WINDOWS = [{
    "appid": "413150", "patch_id": "sdv15", "release_date": "2020-12-21",
    "window_start": "2020-12-07", "window_end": "2021-01-04",
}]

# 复刻审查意见里星露谷 1.5 的真实主题窗口分布：
#   中文 性能/优化/BUG 更新前 10 -> 更新后 67（增加最多）
#   英文 付费/氪金     更新前  1 -> 更新后 11（增加最多）
#   另外给一个「下降」主题用于验证 direction=decrease
DAILY_ROWS = [
    {"appid": "413150", "created_date": "2020-12-20", "aspect": "performance",
     "name_zh": "性能/优化/BUG", "sentiment": "negative", "n": 10, "language": "chinese"},
    {"appid": "413150", "created_date": "2020-12-22", "aspect": "performance",
     "name_zh": "性能/优化/BUG", "sentiment": "negative", "n": 67, "language": "chinese"},
    {"appid": "413150", "created_date": "2020-12-20", "aspect": "monetization",
     "name_zh": "付费/氪金", "sentiment": "negative", "n": 1, "language": "en"},
    {"appid": "413150", "created_date": "2020-12-22", "aspect": "monetization",
     "name_zh": "付费/氪金", "sentiment": "negative", "n": 11, "language": "en"},
    {"appid": "413150", "created_date": "2020-12-20", "aspect": "controls",
     "name_zh": "操作/手感/难度", "sentiment": "negative", "n": 9, "language": "chinese"},
    {"appid": "413150", "created_date": "2020-12-22", "aspect": "controls",
     "name_zh": "操作/手感/难度", "sentiment": "negative", "n": 2, "language": "chinese"},
    {"appid": "413150", "created_date": "2020-12-20", "aspect": "story",
     "name_zh": "剧情/叙事", "sentiment": "negative", "n": 8, "language": "en"},
    {"appid": "413150", "created_date": "2020-12-22", "aspect": "story",
     "name_zh": "剧情/叙事", "sentiment": "negative", "n": 1, "language": "en"},
]

# 条目情感明细（无语种列）：4 条中文评测，过去会被误当成英文统计
ITEM_ROWS = [
    {"patch_id": "sdv15", "item_id": "I1", "aspect": "content",
     "sentiment": "negative", "confidence": 0.7, "window_bucket": w}
    for w in ("pre_14d", "post_14d", "post_14d", "post_14d")
] + [
    {"patch_id": "sdv15", "item_id": "I1", "aspect": "content",
     "sentiment": "neutral", "confidence": 0.5, "window_bucket": "out_of_window"}
    for _ in range(759)
]

TOPIC_ROWS = [
    {"appid": "413150", "aspect": "performance", "name_zh": "性能/优化/BUG",
     "sentiment": "negative", "n": 41858, "language": "chinese"},
    {"appid": "413150", "aspect": "monetization", "name_zh": "付费/氪金",
     "sentiment": "negative", "n": 166779, "language": "en"},
]


def _payload() -> dict:
    return build_payload(
        ITEM_ROWS, TOPIC_ROWS, {"source": "test"},
        compile_topic_windows(DAILY_ROWS, PATCH_WINDOWS))


class AspectChangeByLanguageTest(unittest.TestCase):
    """审查 #1：主题变化必须按语种，不能用条目情感明细。"""

    def setUp(self) -> None:
        self.nlp = NlpInsights(_payload())

    def test_chinese_top_increase(self) -> None:
        rows = self.nlp.aspect_change("sdv15", language="chinese")
        self.assertEqual(rows[0]["aspect"], "performance")
        self.assertEqual(rows[0]["before_negative"], 10)
        self.assertEqual(rows[0]["after_negative"], 67)
        self.assertEqual(rows[0]["delta_negative"], 57)
        self.assertEqual(rows[0]["language"], "chinese")
        self.assertEqual(rows[0]["source"], "topic_windows")

    def test_english_top_increase(self) -> None:
        rows = self.nlp.aspect_change("sdv15", language="en")
        self.assertEqual(rows[0]["aspect"], "monetization")
        self.assertEqual(rows[0]["before_negative"], 1)
        self.assertEqual(rows[0]["after_negative"], 11)
        self.assertEqual(rows[0]["delta_negative"], 10)
        self.assertEqual(rows[0]["language"], "en")

    def test_language_changes_result(self) -> None:
        zh = self.nlp.aspect_change("sdv15", language="chinese")[0]
        en = self.nlp.aspect_change("sdv15", language="en")[0]
        self.assertNotEqual(zh["aspect"], en["aspect"])
        self.assertNotEqual(zh["delta_negative"], en["delta_negative"])

    def test_decrease_direction(self) -> None:
        rows = self.nlp.aspect_change("sdv15", language="chinese", direction="decrease")
        self.assertEqual(rows[0]["aspect"], "controls")     # 9 -> 2，下降最多
        self.assertEqual(rows[0]["delta_negative"], -7)
        en = self.nlp.aspect_change("sdv15", language="en", direction="decrease")
        self.assertEqual(en[0]["aspect"], "story")          # 8 -> 1

    def test_legacy_fallback_labels_source(self) -> None:
        legacy = NlpInsights(build_payload(ITEM_ROWS, TOPIC_ROWS, {"source": "test"}))
        rows = legacy.aspect_change("sdv15", language="en")
        self.assertEqual(rows[0]["source"], "item_sentiment_legacy")
        self.assertEqual(rows[0]["language"], "unspecified")


class _Catalog:
    games: list = []

    def patch(self, patch_id):
        return PATCH if patch_id == "sdv15" else None

    def game(self, appid):
        return {"appid": appid, "game_name": "星露谷物语"}

    def items_of(self, patch_id):
        return []

    def resolve_patch(self, question, appid):
        return PATCH

    def metrics_of(self, *args, **kwargs):
        return {"before": {"rate": 0.9}, "release": {"rate": 0.9},
                "after": {"rate": 0.8}, "delta_pp": -10.0, "lang": "all"}


class _FakeKB:
    def __init__(self, nlp, topic_stats=None):
        self.catalog = _Catalog()
        self.nlp = nlp
        self.topic_stats = topic_stats or {}
        self.meta = {}
        self.docs = []
        self.encoder_meta = {}

    def search_announcements(self, *args, **kwargs):
        return {"items": [], "status": "none"}


class _RouterTestCase(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "GRA_LLM_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.router = Router()


class RouteRegressionTest(_RouterTestCase):
    """审查 #2：三道原有问答的意图回归。"""

    def test_metric_plus_quote_is_mixed(self) -> None:
        r = self.router.route("更新后推荐率是多少？请给出玩家原话。", PATCH, [], None)
        self.assertEqual(r.intent, "mixed")

    def test_decrease_question_is_topic_change(self) -> None:
        r = self.router.route("更新后哪些方面的负面反馈减少了？", PATCH, [], None)
        self.assertEqual(r.intent, "topic_change")
        self.assertEqual(r.phases, ["before", "after"])

    def test_announcement_original_text(self) -> None:
        r = self.router.route("官方公告原文是什么？", PATCH, [], None)
        self.assertEqual(r.intent, "announcement")

    def test_first_round_fixes_preserved(self) -> None:
        for q, expected in (
            ("这次更新主要改动了哪些方面？", "announcement"),
            ("玩家讨论姜岛的原话有哪些？", "review"),
            ("更新后哪些方面的负面反馈增加了？", "topic_change"),
            ("玩家主要在讨论什么？", "topic"),
        ):
            self.assertEqual(self.router.route(q, PATCH, [], None).intent, expected, q)

    def test_topic_intent_helper(self) -> None:
        self.assertEqual(topic_intent("更新后哪些方面的负面反馈减少了？"), "topic_change")
        self.assertEqual(topic_intent("玩家主要在讨论什么？"), "topic")
        self.assertIsNone(topic_intent("官方公告原文是什么？"))

    def test_guard_overrides_llm_review(self) -> None:
        """即使 LLM 把题判成 review，_guard 也要按确定性规则纠正。"""
        from src.router import Route
        for q, expected in (
            ("更新后推荐率是多少？请给出玩家原话。", "mixed"),
            ("官方公告原文是什么？", "announcement"),
        ):
            fixed = Router._guard(q, Route(intent="review"))
            self.assertEqual(fixed.intent, expected, q)


class TopicStatsCompatTest(unittest.TestCase):
    """审查 #3：Hive 聚合结果转成 main 的 topic_stats.json 格式。"""

    def setUp(self) -> None:
        self.payload = _payload()
        self.windows = self.payload["topic_windows"]
        self.stats = build_topic_stats(self.windows, {"source": "hive"})

    def test_main_contract_fields(self) -> None:
        self.assertIn("method", self.stats)
        self.assertIn("chinese", self.stats["sources"])
        self.assertIn("en", self.stats["sources"])
        self.assertTrue(self.stats["rows"])
        required = {"patch_id", "language", "phase", "aspect", "name", "sentiment", "count"}
        for row in self.stats["rows"]:
            self.assertEqual(required & set(row), required)
            self.assertIn(row["phase"], ("before", "release", "after"))
            self.assertIn(row["language"], ("chinese", "en"))

    def test_rows_carry_review_numbers(self) -> None:
        by_key = {(r["language"], r["phase"], r["aspect"], r["sentiment"]): r["count"]
                  for r in self.stats["rows"]}
        self.assertEqual(by_key[("chinese", "before", "performance", "negative")], 10)
        self.assertEqual(by_key[("chinese", "after", "performance", "negative")], 67)
        self.assertEqual(by_key[("en", "before", "monetization", "negative")], 1)
        self.assertEqual(by_key[("en", "after", "monetization", "negative")], 11)

    def test_roundtrip_to_topic_windows(self) -> None:
        rebuilt = topic_windows_from_topic_stats(self.stats)
        nlp = NlpInsights({"meta": {"has_window_buckets": True},
                           "items": {}, "topics": {}, "topic_windows": rebuilt})
        self.assertEqual(nlp.aspect_change("sdv15", language="chinese")[0]["aspect"],
                         "performance")
        self.assertEqual(nlp.aspect_change("sdv15", language="en")[0]["aspect"],
                         "monetization")

    def test_out_of_window_excluded(self) -> None:
        self.assertFalse(any(r["phase"] == "out_of_window" for r in self.stats["rows"]))


class AgentTopicAnswerTest(unittest.TestCase):
    """Agent 回答层：按语种取数、英文不冒充中文条目明细、结构化 topic_stats。"""

    def setUp(self) -> None:
        self.agent = Agent(_FakeKB(NlpInsights(_payload())), router=Router())

    def _ask(self, question, language=None):
        return self.agent._topic_block(
            PATCH, "413150", question, 1, phases=["before", "after"],
            language=language, intent="topic_change")

    def test_chinese_change_answer(self) -> None:
        text, _, _, stats = self._ask("更新后哪些方面的负面反馈增加了？", "chinese")
        self.assertIn("性能/优化/BUG", text)
        self.assertIn("10 → 67", text)
        self.assertEqual(stats["rows"][0]["aspect"], "performance")
        self.assertEqual(stats["languages"], ["chinese"])

    def test_english_change_answer(self) -> None:
        text, _, _, stats = self._ask("更新后哪些方面的负面反馈增加了？", "en")
        self.assertIn("付费/氪金", text)
        self.assertIn("1 → 11", text)
        self.assertEqual(stats["rows"][0]["aspect"], "monetization")
        self.assertEqual(stats["languages"], ["en"])
        # 中文条目情感明细不能被标成英文统计
        self.assertEqual(stats["items"], [])
        self.assertIn("中文评测", text)

    def test_decrease_answer(self) -> None:
        text, _, _, stats = self._ask("更新后哪些方面的负面反馈减少了？", "chinese")
        self.assertEqual(stats["rows"][0]["aspect"], "controls")
        self.assertIn("操作/手感/难度", text)

    def test_topic_change_contract_fields(self) -> None:
        _, cits, _, stats = self._ask("更新后哪些方面的负面反馈增加了？", "en")
        for key in ("method", "languages", "phases", "rows"):
            self.assertIn(key, stats)
        self.assertEqual(cits[0]["type"], "topic")
        self.assertEqual(stats["item_language_scope"], "chinese_only_no_language_column")


class KnowledgeBaseCompatTest(unittest.TestCase):
    """只有 main 的 topic_stats.json、没有 nlp.json 时也能走主题问答。"""

    def test_fallback_from_topic_stats(self) -> None:
        # 不直接实例化 KnowledgeBase（需要 parquet 等重产物），验证反解函数即可
        stats = build_topic_stats(_payload()["topic_windows"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "topic_stats.json"
            path.write_text(json.dumps(stats, ensure_ascii=False), encoding="utf-8")
            loaded = json.loads(path.read_text("utf-8"))
        rebuilt = topic_windows_from_topic_stats(loaded)
        self.assertTrue(rebuilt.get("chinese"))
        self.assertTrue(rebuilt.get("en"))


if __name__ == "__main__":
    unittest.main()
