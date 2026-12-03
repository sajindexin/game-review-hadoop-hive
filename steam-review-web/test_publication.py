"""Exercise upload, build, activation and all consumers with an isolated SQL engine.

DuckDB executes the Hive SELECT/CTAS logic translated by sqlglot. Only the
HiveServer2 transport, Hive storage DDL and WebHDFS transport are substituted.
"""
import csv
import gzip
import io
import json
import os
import re
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

from backend import routes
from backend.admin import Admin
from backend.data_import import ImportProblem, ImportStore
from hive_service import HiveQueryError
from hive_service.publication import PublishedClient, current
from test_admin_import import MemoryHdfs

try:
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq
    import sqlglot
except ImportError:
    duckdb = None


class LocalHive:
    def __init__(self, fs):
        self.fs = fs
        self.con = duckdb.connect()
        self.lock = Lock()
        for db in ("game_reviews", "hadoop_delivery", "nlp_topic", "steam_dw", "game_review_upload"):
            self.con.execute(f"CREATE SCHEMA {db}")

    def rows(self, table, rows):
        self.con.register("source_rows", pa.Table.from_pylist(rows))
        self.con.execute(f"CREATE TABLE {table} AS SELECT * FROM source_rows")
        self.con.unregister("source_rows")

    def execute_dataset_ddl(self, sql):
        if sql.startswith("CREATE EXTERNAL TABLE "):
            name = sql.split()[3]
            location = re.search(r"LOCATION '([^']+)'", sql)[1]
            contents = next(data for path, data in self.fs.files.items()
                            if path.rsplit("/", 1)[0] == location)
            self.con.register("source_rows", pq.read_table(io.BytesIO(contents)))
            self.con.execute(f"CREATE TABLE {name} AS SELECT * FROM source_rows")
            self.con.unregister("source_rows")
            return
        sql = sql.replace("DROP DATABASE ", "DROP SCHEMA ").replace("CREATE DATABASE ", "CREATE SCHEMA ")
        if sql.startswith("ALTER VIEW "):
            sql = sql.replace("ALTER VIEW ", "CREATE OR REPLACE VIEW ", 1)
        sql = sql.replace(" STORED AS ORC", "")
        self.con.execute(sqlglot.transpile(sql, read="hive", write="duckdb")[0])

    def query(self, sql, params=None, **kwargs):
        if sql.startswith("SHOW DATABASES"):
            return [{"database_name": "game_review_upload"}]
        if sql.startswith("SHOW TABLES IN "):
            database = sql.split()[3]
            rows = self.con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ?",
                                    [database]).fetchall()
            if "LIKE 'active_dataset'" in sql:
                rows = [row for row in rows if row[0] == "active_dataset"]
            return [{"tab_name": name} for name, in rows]
        sql = sql.replace("%s", "?")
        with self.lock:
            cursor = self.con.execute(sqlglot.transpile(sql, read="hive", write="duckdb")[0], params or [])
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]


@unittest.skipUnless(duckdb is not None, "requires DuckDB, pyarrow and sqlglot")
class PublicationTests(unittest.TestCase):
    batch = "20261203-0123456789abcdef"
    failed_batch = "20261203-fedcba9876543210"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fs = MemoryHdfs()
        self.store = ImportStore(self.fs, "/datasets/test-imports", "http://namenode:9870", self.tmp.name)
        self.admin = Admin("test", self.store)
        self.admin.sessions["test-token"] = time.monotonic() + 60
        self.client = LocalHive(self.fs)
        self.addCleanup(self.client.con.close)
        for target, replacement in (
            ("backend.publication.get_hive", lambda: self.client),
            ("backend.routes.get_hive", lambda: self.client),
        ):
            mocked = patch(target, replacement)
            mocked.start()
            self.addCleanup(mocked.stop)
        env = patch.dict(os.environ, {"HIVE_DATASET_PUBLICATION": "1"})
        env.start()
        self.addCleanup(env.stop)
        release = date(2026, 1, 15)
        version = {"appid": 730, "patch_id": "test_patch", "game": "CS2", "patch_name": "Test",
                   "title_zh": "测试更新", "release_date": release.isoformat(),
                   "window_start": (release - timedelta(days=14)).isoformat(),
                   "window_end": (release + timedelta(days=14)).isoformat(),
                   "platform": "Steam", "date_precision": "day", "source_url": "https://example.test",
                   "changelog_url": "", "steam_news_gid": "", "steam_announcement_url": "",
                   "steam_announcement_utc": "", "selection_note": ""}
        self.client.rows("hadoop_delivery.patches", [version])
        items = [{"appid": 730, "patch_id": "test_patch", "item_id": item_id, "title": item_id,
                  "title_en": item_id, "section": "performance", "description": "", "source_url": "",
                  "aliases_zh": json.dumps(["性能"]), "aliases_en": json.dumps(["performance"]),
                  "annotation_note": ""} for item_id in ("item1", "item2")]
        self.client.rows("hadoop_delivery.patch_items", items)
        self.client.rows("nlp_topic.item_dict", [{"item_id": item["item_id"], "appid": 730,
                         "title": item["title"], "game": "CS2", "aspect": "performance"} for item in items])
        self.reviews = []
        for index, (offset, language, positive) in enumerate(
            [(-1, "zh-Hans", True), (1, "en", False), (20, "zh-Hant", False)], 1
        ):
            day = release + timedelta(days=offset)
            timestamp = (day - date(1970, 1, 1)).days * 86400
            self.reviews.append({"appid": "730", "review_id": str(index), "steamid": "76561198000000001",
                                 "review_text": "performance evidence", "created_date": day.isoformat(),
                                 "created_at": day.isoformat(), "language_std": language, "created_ts": timestamp,
                                 "updated_ts": timestamp, "voted_up": positive, "votes_up": 1,
                                 "votes_funny": 0, "playtime_hours": 1.5})
        r = self.reviews[0]
        quote = {"appid": 730, "patch_id": "test_patch", "item_id": "item1", "item_title": "item1",
                 "review_id": r["review_id"], "language_std": r["language_std"], "phase": "before",
                 "created_ts": r["created_ts"], "updated_ts": r["updated_ts"], "voted_up": True,
                 "day_offset": -1, "edited_after_window": False, "before_review_edited_after_release": False,
                 "evidence": "evidence", "verification": "manual", "source_url": "", "steam_review_url": ""}
        self.client.rows("hadoop_delivery.verified_quotes", [quote, {**quote, "review_id": "missing"}])

    @staticmethod
    def parquet(rows):
        buffer = io.BytesIO()
        pq.write_table(pa.Table.from_pylist(rows), buffer)
        return buffer.getvalue()

    @staticmethod
    def csv_bytes(rows):
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        return gzip.compress(buffer.getvalue().encode("utf-8"))

    def upload(self, batch, bad=False, partial=False):
        def common(review):
            return {k: review[k] for k in ("appid", "review_id", "created_date")} | {
                "game_name": "CS2", "game_version": ""}

        inputs = [("cleaned_reviews.parquet", self.parquet(self.reviews))]
        for suffix, reviews in (("", [self.reviews[0], self.reviews[2]]), ("_en", [self.reviews[1]])):
            summary = []
            for r in reviews:
                has_topic = r["review_id"] != "3"
                summary.append({**common(r), "voted_up": r["voted_up"], "n_aspects": int(has_topic),
                                "pos_aspects": int(has_topic and r["voted_up"]),
                                "neg_aspects": int(has_topic and not r["voted_up"]),
                                "primary_sentiment": ("positive" if r["voted_up"] else "negative") if has_topic else "none",
                                "aspects_json": "[]"})
            r = reviews[0]
            detail = {**common(r), "aspect": "performance", "name_zh": "性能",
                      "sentiment": "positive" if r["voted_up"] else "negative",
                      "confidence": 0.8, "sentiment_word": "", "evidence": "evidence"}
            if bad:
                detail["created_date"] = "2020-01-01"
            inputs.append((f"topic_sentiment_detail{suffix}.csv.gz", self.csv_bytes([detail])))
            inputs.append((f"topic_sentiment_review_summary{suffix}.parquet", self.parquet(summary)))
        item = {**common(self.reviews[0]), "patch_id": "test_patch", "window_bucket": "pre_14d",
                "item_id": "item1", "item_title": "item1", "aspect": "performance", "sentiment": "positive",
                "confidence": 0.9, "matched_term": "performance", "evidence": "evidence"}
        inputs.append(("item_sentiment_detail.parquet", self.parquet([item])))
        if partial:
            inputs = inputs[:2]
        data = b"".join(content for _, content in inputs)
        self.store.import_batch(batch, [{"name": name, "size": len(content)} for name, content in inputs],
                                len(data), io.BytesIO(data))

    def admin_request(self, path, method="GET", authenticated=True):
        headers = {"Authorization": "Bearer test-token"} if authenticated else {}
        return self.admin.dispatch(SimpleNamespace(path="/api/admin" + path, command=method, headers=headers))

    def test_upload_build_publish_and_consume(self):
        self.upload(self.batch)
        self.assertIsNone(current(self.client))
        with self.assertRaisesRegex(ImportProblem, "管理员密码"):
            self.admin_request(f"/imports/{self.batch}/prepare", "POST", authenticated=False)
        ready = self.admin_request(f"/imports/{self.batch}/prepare", "POST")
        self.assertEqual(ready["rows"]["reviews_v1"], 3)
        self.assertEqual(ready["daily_rows"], 87)
        self.assertIsNone(current(self.client))
        self.assertEqual(self.store.publication(self.batch, "prepare"), ready)
        self.admin_request(f"/imports/{self.batch}/activate", "POST")
        self.assertEqual(current(self.client).batch, self.batch)
        self.assertIsNone(routes.home_etag("/api/index"))
        index, _ = routes.dispatch_get("/api/index")
        self.assertEqual(index["source"]["batch"], self.batch)
        self.assertEqual(index["games"][0]["reviews_total"], 3)
        self.assertEqual(index["games"][0]["patches"][0]["delta_pp"], -100)
        page, _ = routes.dispatch_get("/api/versions/test_patch/page")
        self.assertEqual(page["statistics"]["all"]["phases"]["after"]["reviews"], 1)
        self.assertEqual(page["statistics"]["chinese"]["phases"]["after"]["reviews"], 0)
        self.assertEqual(len(page["quotes"]), 1)
        self.assertEqual(page["changes"][0]["zh_rule_hits"], 1)
        reviews, _ = routes.dispatch_get("/api/versions/test_patch/reviews", "phase=after")
        self.assertEqual(reviews["batch"], self.batch)
        self.assertEqual([r["review_id"] for r in reviews["reviews"]], ["2"])
        overview, _ = routes.dispatch_get("/api/nlp/overview")
        self.assertEqual(overview["batch"], self.batch)
        self.assertEqual(overview["topics"]["by_patch"]["test_patch"]["zh"]["before"]["performance"]["positive"], 1)
        self.assertEqual(overview["items"]["items"][0]["bucket"]["pre_14d"], 1)
        self.assertEqual(overview["items"]["items"][1]["total"], 0)

        from data_service.config import Settings
        from data_service.hive_tools import HiveTools
        settings = Settings("test", Path(self.tmp.name), frozenset({"game_reviews", "nlp_topic", "hadoop_delivery"}),
                            frozenset(), "", "", "/datasets/agent", ("/datasets",))
        agent = HiveTools(settings, lambda: self.client)
        rows, batch = agent.query_with_batch(
            "WITH q AS (SELECT review_id FROM game_reviews.reviews_v1) SELECT COUNT(*) AS n FROM q"
        )
        self.assertEqual((rows, batch), ([{"n": 3}], self.batch))
        self.assertIn({"tab_name": "topic_sentiment_detail_en"}, agent.tables("nlp_topic"))
        self.assertNotIn({"tab_name": "topic_sentiment_detail_rbt3"}, agent.tables("nlp_topic"))
        with self.assertRaises(HiveQueryError):
            agent.query("SELECT * FROM hadoop_delivery.candidate_scores")
        from data_service.api import create_app
        from fastapi.testclient import TestClient
        api = TestClient(create_app(settings, hive=agent), headers={"Authorization": "Bearer test"})
        response = api.post("/hive/query", json={"sql": "SELECT COUNT(*) AS n FROM game_reviews.reviews_v1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["batch"], self.batch)

        pinned = PublishedClient(self.client)
        self.upload(self.failed_batch, bad=True)
        with self.assertRaisesRegex(ImportProblem, "不一致"):
            self.store.publication(self.failed_batch, "prepare")
        self.assertEqual(current(self.client).batch, self.batch)
        with self.assertRaises(ImportProblem):
            self.store.publication(self.failed_batch, "activate")
        with self.assertRaises(ImportProblem):
            self.store.change_batch(self.batch, "trash")
        self.admin_request("/publication/restore-v1", "POST")
        self.assertIsNone(current(self.client))
        self.assertEqual(pinned.query("SELECT COUNT(*) AS n FROM game_reviews.reviews_v1"), [{"n": 3}])
        self.store.publication(self.batch, "activate")
        self.assertEqual(current(self.client).batch, self.batch)

    def test_incomplete_batch_cannot_publish(self):
        self.upload(self.batch, partial=True)
        self.assertIn("topic_sentiment_detail_en", self.store.publication(self.batch, "status")["missing"])
        with self.assertRaisesRegex(ImportProblem, "缺少"):
            self.store.publication(self.batch, "prepare")
        self.assertIsNone(current(self.client))
