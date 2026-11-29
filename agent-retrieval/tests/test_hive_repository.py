"""Hive 取数层与构建器测试：不连真实 Hive，用假客户端 + 临时交付包。

覆盖：
- SQL 里的库/表名、max_rows、缓存参数；
- 值转义：不允许把外部字符串拼进 SQL；
- `aliases_zh` / `synonyms` 的 JSON 解析与词表合并；
- 语料排序 / doc_id / 类型归一，引文阶段与链接补齐；
- 行数口径与产物落盘。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.hive_repo import (  # noqa: E402
    DeliveryRepo, HiveRepo, as_bool, as_int, as_json_list, global_synonym_groups,
    identifier, literal, normalize_corpus, normalize_items, normalize_lexicon_items,
    normalize_metrics, normalize_patches, normalize_verified,
)
from tools import build_from_hive  # noqa: E402


class FakeClient:
    """替身客户端：记录 SQL，返回预设行。"""

    def __init__(self, rows: dict[str, list[dict]] | None = None) -> None:
        self.rows = rows or {}
        self.calls: list[tuple[str, int, float]] = []

    def query(self, sql: str, *, max_rows: int, cache_ttl: float = 0) -> list[dict]:
        self.calls.append((sql, max_rows, cache_ttl))
        for table, rows in self.rows.items():
            if table in sql:
                return rows
        return []


class ValueTest(unittest.TestCase):
    def test_literal_quotes_and_rejects_injection(self) -> None:
        self.assertEqual(literal("sdv_20201221_15"), "'sdv_20201221_15'")
        for bad in ("x' OR '1'='1", "a;DROP TABLE gr_patches", "a b", ""):
            with self.assertRaises(ValueError, msg=bad):
                literal(bad)

    def test_identifier_rejects_spaces(self) -> None:
        self.assertEqual(identifier("gr_patches"), "gr_patches")
        with self.assertRaises(ValueError):
            identifier("gr_patches; drop")

    def test_scalar_helpers(self) -> None:
        self.assertEqual(as_int(float("nan"), 7), 7)
        self.assertEqual(as_int("12"), 12)
        self.assertEqual(as_int("12.9"), 12)
        self.assertTrue(as_bool("true"))
        self.assertTrue(as_bool(1))
        self.assertFalse(as_bool(None))
        self.assertFalse(as_bool("no"))

    def test_json_list_accepts_string_and_list(self) -> None:
        self.assertEqual(as_json_list('["海浪", "水面"]'), ["海浪", "水面"])
        self.assertEqual(as_json_list(["a", "b"]), ["a", "b"])
        self.assertEqual(as_json_list(""), [])
        self.assertEqual(as_json_list(None), [])


class HiveRepoTest(unittest.TestCase):
    def test_patches_sql_is_qualified_and_projected(self) -> None:
        client = FakeClient({"gr_patches": [{"patch_id": "p1", "appid": 1}]})
        repo = HiveRepo(client=client, database="game_review_upload")
        repo.patches()
        sql, max_rows, ttl = client.calls[-1]
        self.assertIn("FROM game_review_upload.gr_patches", sql)
        # 列必须显式声明并起别名：Hive 的 SELECT * 会返回 `gr_patches.appid`
        self.assertIn("SELECT appid AS appid", sql)
        self.assertNotIn("SELECT *", sql)
        self.assertEqual(max_rows, 1000)
        self.assertEqual(ttl, 300)

    def test_corpus_is_chunked_by_doc_id(self) -> None:
        client = FakeClient({"agent_corpus_62007": [{"review_id": "1", "doc_id": 0}]})
        repo = HiveRepo(client=client)
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {"GRA_HIVE_CACHE_DIR": tmp}):
            rows = repo.corpus(chunk_size=8000)
            self.assertEqual(len(rows), 1)
            sql, max_rows, ttl = client.calls[-1]
            self.assertIn("game_review_upload.gr_agent_corpus_62007", sql)
            self.assertIn("text AS text", sql)
            self.assertIn("WHERE doc_id >= 0 AND doc_id < 8000", sql)
            self.assertEqual(max_rows, 8001)   # 块大小 + 1，超了就能发现
            self.assertEqual(ttl, 0)           # 大表不走客户端缓存
            self.assertNotIn("ORDER BY", sql)  # 排序交给 Python，避免起 Tez 作业

    def test_corpus_chunks_are_cached_for_resume(self) -> None:
        full = [{"review_id": str(i), "doc_id": i} for i in range(8000)]
        tail = [{"review_id": "x", "doc_id": 8000}]
        client = FakeClient()
        calls = {"n": 0}

        def query(sql, *, max_rows, cache_ttl=0):
            calls["n"] += 1
            client.calls.append((sql, max_rows, cache_ttl))
            return full if "doc_id >= 0 AND" in sql else tail

        client.query = query  # type: ignore[method-assign]
        repo = HiveRepo(client=client)
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.dict(os.environ, {"GRA_HIVE_CACHE_DIR": tmp}):
            self.assertEqual(len(repo.corpus(chunk_size=8000)), 8001)
            self.assertEqual(calls["n"], 2)
            # 第二次应直接命中磁盘缓存，不再打 Hive
            self.assertEqual(len(repo.corpus(chunk_size=8000)), 8001)
            self.assertEqual(calls["n"], 2)

    def test_table_prefix_override(self) -> None:
        repo = HiveRepo(client=FakeClient(), database="tmp_db")
        self.assertEqual(repo.table("verified"), "tmp_db.gr_verified_quotes")

    def test_game_counts_uses_reviews_table(self) -> None:
        client = FakeClient({"GROUP BY appid": [{"appid": 413150, "review_count": 400000}]})
        counts = HiveRepo(client=client).game_counts()
        self.assertEqual(counts, {"413150": 400000})
        self.assertIn("game_reviews.reviews_v1", client.calls[-1][0])

    def test_describe_lists_tables(self) -> None:
        info = HiveRepo(client=FakeClient()).describe()
        self.assertEqual(info["source"], "hive")
        self.assertEqual(info["corpus"], "game_review_upload.gr_agent_corpus_62007")


class NormalizeTest(unittest.TestCase):
    def test_items_decode_aliases_and_merge_lexicon(self) -> None:
        rows = [{"patch_id": "p1", "item_id": "D01", "appid": 252490, "title": "海浪",
                 "aliases_zh": '["水面", "浪花"]', "aliases_en": '["water"]'}]
        lexicon = normalize_lexicon_items([{"item_id": "D01", "patch_id": "p1",
                                            "synonyms": '["海浪改版"]', "negative": '["出海"]'}])
        items = normalize_items(rows, lexicon)
        self.assertEqual(items[0]["aliases_zh"], ["水面", "浪花"])
        self.assertEqual(items[0]["synonyms"], ["海浪改版"])
        self.assertEqual(items[0]["negative"], ["出海"])
        self.assertEqual(items[0]["appid"], 252490)

    def test_patches_drop_nan(self) -> None:
        patches = normalize_patches([{"patch_id": "p1", "appid": "413150",
                                      "release_date": "2021-01-04 00:00:00",
                                      "steam_news_gid": float("nan")}])
        self.assertEqual(patches[0]["appid"], 413150)
        self.assertEqual(patches[0]["release_date"], "2021-01-04")
        self.assertIsNone(patches[0]["steam_news_gid"])

    def test_corpus_sorted_and_typed(self) -> None:
        rows = [
            {"appid": 413150, "patch_id": "p1", "phase": "after", "review_id": "b",
             "language_std": "en", "voted_up": "true", "created_ts": "200", "votes_up": "3",
             "playtime_hours": "1.5", "text": "hello", "url": "u", "matched_items": "",
             "alias_hit": 0, "doc_id": 99},
            {"appid": "413150", "patch_id": "p1", "phase": "before", "review_id": "a",
             "language_std": "zh-Hans", "voted_up": 1, "created_ts": 100, "votes_up": 0,
             "playtime_hours": None, "text": None, "url": None, "matched_items": "D01",
             "alias_hit": "false", "doc_id": 5},
        ]
        frame = normalize_corpus(rows)
        self.assertEqual(frame["review_id"].tolist(), ["a", "b"])   # 按 created_ts 升序
        self.assertEqual(frame["doc_id"].tolist(), [0, 1])
        self.assertEqual(frame["appid"].tolist(), ["413150", "413150"])
        self.assertTrue(bool(frame["voted_up"].iloc[0]))
        self.assertEqual(frame["text"].iloc[0], "")
        self.assertEqual(frame["playtime_hours"].iloc[0], 0.0)
        self.assertEqual(list(frame.columns)[-1], "doc_id")

    def test_verified_phase_url_and_sort(self) -> None:
        rows = [
            {"review_id": 2, "appid": 252490, "patch_id": "p1", "item_id": "D02",
             "phase": "release_day", "created_ts": 1689078579, "voted_up": 0,
             "edited_after_window": 0, "before_review_edited_after_release": 0,
             "evidence": "text", "item_title": "拖船", "url": ""},
            {"review_id": 1, "appid": 252490, "patch_id": "p1", "item_id": "D01",
             "phase": "after", "created_ts": 1689078000, "voted_up": 1,
             "evidence": "text", "item_title": "海浪"},
        ]
        verified = normalize_verified(rows, {"2": "https://steamcommunity.com/profiles/1/recommended/252490/"})
        self.assertEqual([v["item_id"] for v in verified], ["D01", "D02"])   # 按 item_id 排序
        by_id = {v["review_id"]: v for v in verified}
        self.assertEqual(by_id["2"]["phase"], "release")                     # release_day -> release
        self.assertIn("/profiles/", by_id["2"]["url"])                       # 用语料补的链接
        self.assertEqual(by_id["2"]["created_at"], "2023-07-11 12:29:39")    # 由 created_ts 推
        self.assertEqual(by_id["1"]["url"], "https://store.steampowered.com/app/252490/")
        self.assertEqual(by_id["2"]["matched_items"], ["D02"])
        self.assertFalse(by_id["2"]["voted_up"])

    def test_metrics_filter_language_group(self) -> None:
        rows = [
            {"appid": 1, "patch_id": "p1", "language_group": "all", "before_reviews": "10",
             "before_rate": "0.5", "change_percentage_points": "-1.25"},
            {"appid": 1, "patch_id": "p1", "language_group": "other", "before_reviews": 3},
        ]
        metrics = normalize_metrics(rows)
        self.assertEqual(len(metrics), 1)                                    # 只保留 all/chinese/en
        self.assertEqual(metrics[0]["before_reviews"], 10)
        self.assertAlmostEqual(metrics[0]["change_percentage_points"], -1.25)

    def test_global_synonym_groups(self) -> None:
        groups = global_synonym_groups([
            {"canonical": "crash", "term": "闪退"}, {"canonical": "crash", "term": "crash"},
            {"canonical": "perf", "term": "卡顿"}, {"canonical": "crash", "term": "闪退"},
        ])
        self.assertEqual([g["canonical"] for g in groups["groups"]], ["crash", "perf"])
        self.assertEqual(groups["groups"][0]["terms"], ["闪退", "crash"])


class DeliveryRepoTest(unittest.TestCase):
    def test_reads_corpus_and_game_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "04_agent").mkdir(parents=True)
            pd.DataFrame([{"review_id": "1", "patch_id": "p1"},
                          {"review_id": "2", "patch_id": "p1"}]).to_parquet(
                root / "04_agent" / "agent_corpus_62007.parquet", index=False)
            (root / "game_counts.csv").write_text(
                "appid,game_name,v1_cleaned_rows\n413150,SDV,400000\n", encoding="utf-8")
            repo = DeliveryRepo(root)
            self.assertEqual(len(repo.corpus()), 2)
            self.assertEqual(repo.game_counts(), {"413150": 400000})

    def test_missing_dir_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            DeliveryRepo(Path(tempfile.gettempdir()) / "no-such-delivery-dir-42")


class FakeRepo:
    """构建器集成测试用的最小后端。"""

    name = "fake"

    def patches(self) -> list[dict]:
        return [{"appid": 413150, "patch_id": "p1", "patch_name": "1.5", "release_date": "2021-01-04",
                 "game": "星露谷物语", "window_start": "2020-12-21", "window_end": "2021-01-18"}]

    def items(self) -> list[dict]:
        return [{"patch_id": "p1", "item_id": "S1", "appid": 413150, "title": "姜岛",
                 "title_en": "Ginger Island", "description": "新地图",
                 "aliases_zh": '["姜岛"]', "aliases_en": '["ginger island"]'}]

    def lexicon_items(self) -> list[dict]:
        return [{"item_id": "S1", "patch_id": "p1", "synonyms": '["火山地牢"]', "negative": "[]"}]

    def lexicon_global(self) -> list[dict]:
        return [{"canonical": "crash", "term": "闪退"}, {"canonical": "crash", "term": "崩溃"}]

    def metrics_compare(self) -> list[dict]:
        return [{"appid": 413150, "patch_id": "p1", "language_group": "all",
                 "before_reviews": 10, "before_recommended": 9, "before_rate": 0.9,
                 "release_reviews": 2, "release_recommended": 2, "release_rate": 1.0,
                 "after_reviews": 10, "after_recommended": 8, "after_rate": 0.8,
                 "change_percentage_points": -10.0}]

    def verified_quotes(self) -> list[dict]:
        return [{"review_id": "r1", "appid": 413150, "patch_id": "p1", "item_id": "S1",
                 "item_title": "姜岛", "phase": "after", "language_std": "zh-Hans",
                 "voted_up": True, "created_ts": 1609459200, "evidence": "姜岛真好玩"}]

    def corpus(self) -> list[dict]:
        return [
            {"appid": 413150, "patch_id": "p1", "phase": "before", "review_id": "r0",
             "language_std": "zh-Hans", "voted_up": True, "created_ts": 1609000000,
             "created_at": "2020-12-27 00:00:00", "votes_up": 1, "playtime_hours": 3.0,
             "text": "姜岛还没开，先玩农场", "url": "https://example.invalid/a",
             "matched_items": "", "alias_hit": False, "doc_id": 1},
            {"appid": 413150, "patch_id": "p1", "phase": "after", "review_id": "r1",
             "language_std": "zh-Hans", "voted_up": True, "created_ts": 1609459200,
             "created_at": "2021-01-01 00:00:00", "votes_up": 2, "playtime_hours": 9.0,
             "text": "姜岛真好玩，火山地牢有点绕", "url": "https://example.invalid/b",
             "matched_items": "S1", "alias_hit": True, "doc_id": 0},
        ]

    def game_counts(self) -> dict[str, int]:
        return {"413150": 400000}

    def describe(self) -> dict[str, str]:
        return {"source": "fake"}


class BuildTest(unittest.TestCase):
    def test_build_writes_all_artifacts(self) -> None:
        original = build_from_hive.open_repo
        build_from_hive.open_repo = lambda *a, **k: FakeRepo()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "data_hive"
                with contextlib.redirect_stdout(io.StringIO()):
                    meta = build_from_hive.build(out, "hive", None, "v1", True, None)
                for name in ("catalog.json", "corpus.parquet", "bm25.pkl", "dense.npz",
                             "verified.json", "verified_bm25.pkl", "lexicon_global.json",
                             "meta.json"):
                    self.assertTrue((out / name).exists(), name)
                self.assertEqual(meta["docs"], 2)
                self.assertEqual(meta["patches"], 1)
                self.assertEqual(meta["items"], 1)
                self.assertEqual(meta["metrics_rows"], 1)
                self.assertEqual(meta["verified"]["count"], 1)
                catalog = json.loads((out / "catalog.json").read_text("utf-8"))
                self.assertEqual(catalog["games"][0]["review_count"], 400000)
                self.assertEqual(catalog["items"][0]["synonyms"], ["火山地牢"])
                frame = pd.read_parquet(out / "corpus.parquet")
                self.assertEqual(frame["doc_id"].tolist(), [0, 1])
        finally:
            build_from_hive.open_repo = original

    def test_build_refuses_partial_by_default(self) -> None:
        original = build_from_hive.open_repo
        build_from_hive.open_repo = lambda *a, **k: FakeRepo()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        build_from_hive.build(Path(tmp) / "d", "hive", None, "v1", False, None)
        finally:
            build_from_hive.open_repo = original


if __name__ == "__main__":
    unittest.main()
