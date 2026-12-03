"""Hive-backed payloads for the existing NLP visualization."""
from collections import defaultdict
from datetime import date, datetime

from .topics import ASPECTS, SENTIMENTS

PHASES = ("before", "release", "after")
BUCKETS = ("pre_14d", "release_day", "post_14d", "out_of_window")
NAMES = dict(zip(ASPECTS, (
    "内容", "关卡设计", "多人联机", "画面", "性能", "剧情", "操作",
    "付费", "外挂作弊", "音效", "社区",
)))


def blank():
    return dict.fromkeys(SENTIMENTS, 0)


def add(mapping, row):
    mapping.setdefault(row["aspect"], blank())[row["sentiment"]] += int(row["n"])


class NlpOverview:
    def __init__(self, client):
        self.client = client

    def rows(self, sql):
        result = self.client.query(sql, max_rows=10000, cache_ttl=300)
        return [{k: v.isoformat() if isinstance(v, (date, datetime)) else v for k, v in row.items()}
                for row in result]

    def patches(self):
        return {row["patch_id"]: {**row, "appid": str(row["appid"])} for row in self.rows("""
            SELECT appid AS appid, patch_id AS patch_id, game AS game, patch_name AS patch_name,
                   title_zh AS title_zh, release_date AS release_date, window_start AS window_start,
                   window_end AS window_end FROM hadoop_delivery.patches
        """)}

    def topics(self, patches):
        names = dict(NAMES)
        global_dist, sources, by_game, by_patch = {}, {}, defaultdict(dict), defaultdict(dict)
        for language, suffix in (("zh", ""), ("en", "_en")):
            table = "nlp_topic.topic_sentiment_detail" + suffix
            global_dist[language] = {}
            sources[language] = 0
            for row in self.rows(f"""SELECT appid AS appid, aspect AS aspect, sentiment AS sentiment,
                         MAX(name_zh) AS name_zh, COUNT(*) AS n
                         FROM {table} GROUP BY appid, aspect, sentiment"""):
                if row["aspect"] not in ASPECTS or row["sentiment"] not in SENTIMENTS:
                    continue
                names[row["aspect"]] = row["name_zh"] or names[row["aspect"]]
                add(by_game[str(row["appid"])].setdefault(language, {}), row)
                add(global_dist[language], row)
                sources[language] += int(row["n"])
            for row in self.rows(f"""
                SELECT patch_id AS patch_id, aspect AS aspect, sentiment AS sentiment,
                       phase AS phase, COUNT(*) AS n FROM (
                    SELECT p.patch_id AS patch_id, d.aspect AS aspect, d.sentiment AS sentiment,
                           CASE WHEN d.created_date < CAST(p.release_date AS STRING) THEN 'before'
                             WHEN d.created_date = CAST(p.release_date AS STRING) THEN 'release'
                             ELSE 'after' END AS phase
                    FROM {table} d JOIN hadoop_delivery.patches p ON d.appid = CAST(p.appid AS STRING)
                    WHERE d.created_date BETWEEN CAST(p.window_start AS STRING) AND CAST(p.window_end AS STRING)
                ) hits GROUP BY patch_id, aspect, sentiment, phase
            """):
                if row["aspect"] not in ASPECTS or row["sentiment"] not in SENTIMENTS:
                    continue
                group = by_patch[row["patch_id"]].setdefault(language, {})
                add(group.setdefault(row["phase"], {}), row)
                add(group.setdefault("all", {}), row)
        return {"aspects": [{"id": a, "name_zh": names[a]} for a in sorted(names)],
                "sentiments": list(SENTIMENTS), "phases": list(PHASES), "sources": sources,
                "global": global_dist, "by_game": dict(by_game), "by_patch": dict(by_patch),
                "patch_meta": patches}

    def items(self, patches):
        stats = defaultdict(lambda: {"sentiment": blank(), "bucket": dict.fromkeys(BUCKETS, 0)})
        for row in self.rows("""SELECT item_id AS item_id, sentiment AS sentiment,
                    window_bucket AS window_bucket, COUNT(*) AS n
                    FROM nlp_topic.item_sentiment_detail GROUP BY item_id, sentiment, window_bucket"""):
            if row["sentiment"] in SENTIMENTS and row["window_bucket"] in BUCKETS:
                entry = stats[row["item_id"]]
                entry["sentiment"][row["sentiment"]] += int(row["n"])
                entry["bucket"][row["window_bucket"]] += int(row["n"])
        items = []
        for row in self.rows("""SELECT appid AS appid, patch_id AS patch_id, item_id AS item_id,
                    title AS title, title_en AS title_en, section AS section FROM hadoop_delivery.patch_items"""):
            meta = patches[row["patch_id"]]
            entry = stats[row["item_id"]]
            items.append({**row, "appid": str(row["appid"]), "game": meta["game"],
                          "patch_name": meta["patch_name"], "patch_title_zh": meta["title_zh"],
                          "release_date": meta["release_date"], "aspect": row["section"],
                          **entry, "total": sum(entry["sentiment"].values())})
        items.sort(key=lambda item: (-item["total"], item["item_id"]))
        return {"total_items": len(items), "hit_items": sum(item["total"] > 0 for item in items),
                "items": items}
