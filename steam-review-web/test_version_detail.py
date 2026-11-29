import unittest
from unittest.mock import Mock

from backend.common import ApiError
from backend.versions import VersionAPI


class VersionDetailTests(unittest.TestCase):
    def setUp(self):
        self.version = {"appid": 7, "patch_id": "v1", "release_date": "2021-05-01"}
        self.daily = [
            {**self.version, "day_offset": day, "reviews": 0, "recommended": 0}
            for day in range(-14, 15)
        ]
        for offset, reviews, recommended in ((-2, 10, 9), (-1, 1, 0), (0, 2, 2), (1, 4, 3)):
            self.daily[offset + 14].update(reviews=reviews, recommended=recommended)
        client = Mock()
        client.query.side_effect = self.query
        self.api = VersionAPI(lambda: client)

    def query(self, sql, params, *, cache_ttl):
        table = sql.split(" FROM ")[1].split()[0]
        if table == "hadoop_delivery.patch_daily":
            if params == ("en",):
                return [dict(row, reviews=0, recommended=0) for row in self.daily]
            return self.daily
        tables = {
            "hadoop_delivery.patches": [{"appid": 7, "patch_id": "v0", "release_date": "2019-07-01"}, self.version],
            "hadoop_delivery.v_patch_item_window_counts": [
                {**self.version, "item_id": item, "aliases_zh": "[]", "aliases_en": "[]",
                 "zh_rule_hits": hits, "verified_quote_count": quotes}
                for item, hits, quotes in (("A", 6, 0), ("B", 0, 1))
            ],
            "hadoop_delivery.verified_quotes": [
                {**self.version, "item_id": "B", "review_id": "9", "phase": "release_day",
                 "day_offset": 0, "steam_review_url": "https://steamcommunity.com/profiles/17/recommended/7/"},
            ],
        }
        return tables[table]

    def test_detail_uses_counts_and_preserves_quotes_independently_of_mentions(self):
        result = self.api.get("/api/versions/v1/page", "appid=7")
        self.assertEqual(result["source"], "hive")
        self.assertEqual(set(result["statistics"]), {"all", "chinese", "en"})
        all_stats = result["statistics"]["all"]
        self.assertEqual([row["day_offset"] for row in all_stats["daily"]], list(range(-14, 15)))
        self.assertEqual(all_stats["phases"]["before"], {"reviews": 11, "recommended": 9, "rate": 9 / 11})
        self.assertAlmostEqual(all_stats["change_percentage_points"], (3 / 4 - 9 / 11) * 100)
        self.assertIsNone(result["statistics"]["en"]["change_percentage_points"])
        self.assertIsNone(result["statistics"]["en"]["phases"]["release"]["rate"])
        self.assertEqual([(row["item_id"], row["mentions"]) for row in result["changes"]], [("A", 6), ("B", 0)])
        self.assertEqual([(row["zh_rule_hits"], row["verified_quote_count"]) for row in result["changes"]],
                         [(6, 0), (0, 1)])
        self.assertEqual(result["quotes"][0]["phase"], "release")
        self.assertEqual(result["quotes"][0]["item_id"], "B")
        self.assertTrue(result["quotes"][0]["steam_review_url"].endswith("/recommended/7/"))

    def test_missing_day_is_reported(self):
        self.daily.pop()
        with self.assertRaises(ApiError) as error:
            self.api.get("/api/versions/v1/page", "")
        self.assertEqual(error.exception.status, 503)

    def test_wrong_game_does_not_match_version(self):
        with self.assertRaises(ApiError) as error:
            self.api.get("/api/versions/v1/page", "appid=9")
        self.assertEqual(error.exception.status, 404)

    def test_latest_resolves_to_most_recent_hive_version(self):
        result = self.api.get("/api/versions/latest/page", "")
        self.assertEqual(result["version"]["patch_id"], "v1")
        self.assertEqual(result["game_version_count"], 2)
