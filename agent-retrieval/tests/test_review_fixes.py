"""PR #17 审查意见四项必修修复的回归测试（纯构造数据，不连 Hive）。

1. 条目情感按 window_bucket 分阶段，默认排除窗口外；
2. 主题统计按中 / 英两套词表分别取数并标注统计范围；
3. 公告、原文查询不再被误判为 topic，新增 topic_change 与结构化 topic_stats；
4. start.bat 使用 GRA_DATA_DIR，与 CLI / API 一致。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.agent import Agent  # noqa: E402
from src.nlp import NlpInsights, build_payload, compile_topic_windows  # noqa: E402
from src.router import Router  # noqa: E402

PATCH = {
    "patch_id": "p1", "patch_name": "星露谷 1.5", "title_zh": "1.5",
    "release_date": "2020-12-21", "window_start": "2020-12-07",
    "window_end": "2021-01-04", "appid": "413150", "game": "星露谷物语",
    "source_url": "https://example.invalid/announcement",
}


def _item_rows() -> list[dict]:
    """复刻审查意见里星露谷 1.5 的真实分布：更新前 1 / 发布当天 0 / 更新后 4 / 窗口外 759。"""
    rows = [
        {"patch_id": "p1", "item_id": "I1", "aspect": "performance",
         "sentiment": "neutral", "confidence": 0.5, "window_bucket": "out_of_window"}
        for _ in range(759)
    ]
    rows.append({"patch_id": "p1", "item_id": "I1", "aspect": "content",
                 "sentiment": "positive", "confidence": 0.8, "window_bucket": "pre_14d"})
    rows.append({"patch_id": "p1", "item_id": "I1", "aspect": "performance",
                 "sentiment": "negative", "confidence": 0.7, "window_bucket": "post_14d"})
    rows.extend(
        {"patch_id": "p1", "item_id": "I1", "aspect": "performance",
         "sentiment": "neutral", "confidence": 0.5, "window_bucket": "post_14d"}
        for _ in range(3)
    )
    return rows


# 星露谷主题明细：中文 41,858 条 / 英文 166,779 条（审查意见给出的真实量级）
TOPIC_ROWS = [
    {"appid": "413150", "aspect": "performance", "name_zh": "性能/优化/BUG",
     "sentiment": "negative", "n": 1000, "language": "chinese"},
    {"appid": "413150", "aspect": "performance", "name_zh": "性能/优化/BUG",
     "sentiment": "neutral", "n": 40858, "language": "chinese"},
    {"appid": "413150", "aspect": "content", "name_zh": "内容/玩法",
     "sentiment": "positive", "n": 166779, "language": "en"},
]

DAILY_ROWS = [
    {"appid": "413150", "created_date": "2020-12-20", "aspect": "performance",
     "name_zh": "性能/优化/BUG", "sentiment": "negative", "n": 2, "language": "chinese"},
    {"appid": "413150", "created_date": "2020-12-22", "aspect": "performance",
     "name_zh": "性能/优化/BUG", "sentiment": "negative", "n": 7, "language": "chinese"},
    {"appid": "413150", "created_date": "2020-12-22", "aspect": "content",
     "name_zh": "内容/玩法", "sentiment": "positive", "n": 5, "language": "en"},
]

PATCH_WINDOWS = [{
    "appid": "413150", "patch_id": "p1", "release_date": "2020-12-21",
    "window_start": "2020-12-07", "window_end": "2021-01-04",
}]


def _payload() -> dict:
    return build_payload(_item_rows(), TOPIC_ROWS, {"source": "test"},
                         compile_topic_windows(DAILY_ROWS, PATCH_WINDOWS))


class WindowBucketTest(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = _payload()
        self.nlp = NlpInsights(self.payload)

    def test_window_counts_match_hive(self) -> None:
        self.assertEqual(self.payload["meta"]["item_rows_by_window"],
                         {"pre_14d": 1, "release_day": 0, "post_14d": 4,
                          "out_of_window": 759})

    def test_phase_filter_changes_result(self) -> None:
        after = self.nlp.patch_summary("p1", phases=["after"])
        before = self.nlp.patch_summary("p1", phases=["before"])
        self.assertEqual(after[0]["total"], 4)
        self.assertEqual(before[0]["total"], 1)
        self.assertEqual(after[0]["windows"], ["post_14d"])
        self.assertEqual(after[0]["excluded_out_of_window"], 759)
        self.assertNotEqual(after[0]["total"], before[0]["total"])

    def test_default_excludes_out_of_window(self) -> None:
        rows = self.nlp.patch_summary("p1")
        self.assertEqual(rows[0]["total"], 5)          # 1 + 0 + 4，不含 759 条窗口外
        self.assertEqual(rows[0]["excluded_out_of_window"], 759)
        self.assertNotIn("out_of_window", rows[0]["windows"])

    def test_include_out_of_window_is_explicit(self) -> None:
        rows = self.nlp.patch_summary("p1", phases=["after"], include_out_of_window=True)
        self.assertEqual(rows[0]["total"], 763)        # 4 + 759

    def test_item_with_only_out_of_window_is_not_padded(self) -> None:
        """只有窗口外明细的条目不能被回退成全量、冒充「更新后」的反馈。"""
        rows = _item_rows()
        rows.append({"patch_id": "p1", "item_id": "I2", "aspect": "story",
                     "sentiment": "negative", "confidence": 0.6,
                     "window_bucket": "out_of_window"})
        nlp = NlpInsights(build_payload(rows, TOPIC_ROWS, {"source": "test"}))
        self.assertTrue(nlp.has_window_buckets)
        after = nlp.patch_summary("p1", phases=["after"])
        self.assertEqual([r["item_id"] for r in after], ["I1"])
        self.assertEqual(after[0]["total"], 4)
        self.assertEqual(nlp.patch_out_of_window_rows("p1"), 760)

    def test_legacy_payload_without_window_bucket(self) -> None:
        """上游完全没给 window_bucket 时按旧产物退回全量，并如实标注 legacy。"""
        legacy_rows = [{"patch_id": "p1", "item_id": "I1", "aspect": "content",
                        "sentiment": "negative", "confidence": 0.7}]
        nlp = NlpInsights(build_payload(legacy_rows, TOPIC_ROWS, {"source": "test"}))
        self.assertFalse(nlp.has_window_buckets)
        rows = nlp.patch_summary("p1", phases=["after"])
        self.assertEqual(rows[0]["total"], 1)
        self.assertTrue(rows[0]["legacy"])


class LanguageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.nlp = NlpInsights(_payload())

    def test_language_isolation(self) -> None:
        zh = self.nlp.game_topics("413150", language="chinese")
        en = self.nlp.game_topics("413150", language="en")
        self.assertEqual(zh[0]["count"], 41858)
        self.assertEqual(zh[0]["language"], "chinese")
        self.assertEqual(zh[0]["language_label"], "中文（简中 + 繁中）")
        self.assertEqual(en[0]["count"], 166779)
        self.assertEqual(en[0]["aspect"], "content")
        self.assertEqual(en[0]["language"], "en")
        self.assertEqual(en[0]["language_label"], "英文")

    def test_all_language_combines_both(self) -> None:
        rows = self.nlp.game_topics("413150", language="all")
        self.assertEqual(sum(r["count"] for r in rows), 208637)
        self.assertEqual({r["language"] for r in rows}, {"all"})

    def test_meta_reports_language_rows(self) -> None:
        self.assertEqual(self.nlp.meta["topic_rows_by_language"],
                         {"chinese": 41858, "en": 166779})


class TopicWindowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.nlp = NlpInsights(_payload())

    def test_topic_window_scoped_to_phase(self) -> None:
        after = self.nlp.game_topics("413150", language="chinese",
                                     patch_id="p1", phases=["after"])
        before = self.nlp.game_topics("413150", language="chinese",
                                      patch_id="p1", phases=["before"])
        self.assertEqual(after[0]["count"], 7)
        self.assertEqual(before[0]["count"], 2)
        self.assertEqual(after[0]["window_scope"], "patch_window")
        self.assertEqual(after[0]["window_buckets"], ["post_14d"])

    def test_topic_window_language(self) -> None:
        rows = self.nlp.game_topics("413150", language="en", patch_id="p1", phases=["after"])
        self.assertEqual(rows[0]["aspect"], "content")
        self.assertEqual(rows[0]["count"], 5)


class _Catalog:
    games: list = []

    def patch(self, patch_id):
        return PATCH if patch_id == "p1" else None

    def game(self, appid):
        return {"appid": appid, "game_name": "星露谷物语"}

    def items_of(self, patch_id):
        return []

    def resolve_patch(self, question, appid):
        return PATCH

    def metrics_of(self, *args, **kwargs):
        return None


class _FakeKB:
    def __init__(self, nlp):
        self.catalog = _Catalog()
        self.nlp = nlp
        self.meta = {}
        self.docs = []
        self.encoder_meta = {}


class _RouterTestCase(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "GRA_LLM_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.router = Router()


class RouteCompatTest(_RouterTestCase):
    def test_announcement_and_review_not_hijacked_by_topic(self) -> None:
        for question, expected in (
            ("这次更新主要改动了哪些方面？", "announcement"),
            ("玩家讨论姜岛的原话有哪些？", "review"),
            ("官方公告里改了什么？", "announcement"),
        ):
            self.assertEqual(self.router.route(question, PATCH, [], None).intent,
                             expected, question)

    def test_topic_change_intent(self) -> None:
        route = self.router.route("更新后哪些方面的负面反馈增加了？", PATCH, [], None)
        self.assertEqual(route.intent, "topic_change")
        # 对齐 main：topic_change 是前后对比，phases 固定 before + after
        self.assertEqual(route.phases, ["before", "after"])

    def test_topic_stays_topic(self) -> None:
        for question in ("更新后玩家主要在讨论什么？", "玩家关注哪些方面？",
                         "玩家情绪如何？"):
            self.assertEqual(self.router.route(question, PATCH, [], None).intent,
                             "topic", question)

    def test_explicit_metric_not_topic_change(self) -> None:
        route = self.router.route("更新后差评率上升了多少？", PATCH, [], None)
        self.assertNotIn(route.intent, ("topic", "topic_change"))

    def test_english_language_routed(self) -> None:
        route = self.router.route("英文玩家主要在讨论什么？", PATCH, [], None)
        self.assertEqual(route.intent, "topic")
        self.assertEqual(route.language, "en")


class ContractTest(_RouterTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.agent = Agent(_FakeKB(NlpInsights(_payload())), router=Router())

    def test_topic_block_returns_structured_stats(self) -> None:
        text, cits, nums, stats = self.agent._topic_block(
            PATCH, "413150", "更新后玩家主要在讨论什么？", 1,
            phases=["after"], language="en", intent="topic")
        self.assertEqual(stats["language"], "en")
        self.assertEqual(stats["window_buckets"], ["post_14d"])
        self.assertEqual(stats["excluded_out_of_window_rows"], 759)
        self.assertEqual(stats["topic_scope"], "patch_window")
        self.assertTrue(stats["rows"])
        self.assertEqual(stats["item_rows_in_scope"], 4)
        self.assertEqual(cits[0]["type"], "topic")
        self.assertIn("英文", text)
        self.assertIn("窗口外 759", text)

    def test_ask_exposes_topic_stats_and_route_intent(self) -> None:
        # 假 KB 只有 nlp.json 形态的 topic_windows，正好覆盖「旧索引运行时回退」：
        # _answer_topics 会现场把 topic_windows 转成 main 的行式格式。
        res = self.agent.ask("更新后哪些方面的负面反馈增加了？",
                             appid="413150", patch_id="p1")
        self.assertEqual(res["route"]["intent"], "topic_change")
        self.assertIn("topic_stats", res)
        # 合并 main 后主题问答统一走 _answer_topics / topic_stats.json，
        # 结构化返回改为 main 契约（method / languages / phases / rows）。
        self.assertEqual(res["topic_stats"]["phases"], ["before", "after"])
        self.assertEqual(res["topic_stats"]["languages"], ["chinese", "en"])
        self.assertTrue(res["topic_stats"]["rows"])
        self.assertTrue(any(c["type"] == "topic" for c in res["citations"]))


class StartScriptTest(unittest.TestCase):
    def test_start_bat_uses_gra_data_dir(self) -> None:
        text = (ROOT / "start.bat").read_text(encoding="utf-8")
        self.assertIn("GRA_DATA_DIR", text)
        self.assertIn('--data "%DATA_DIR%"', text)
        self.assertNotIn('if not exist "data\\meta.json"', text)


if __name__ == "__main__":
    unittest.main()
