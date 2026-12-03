"""Shared resolution of the administrator's published Hive dataset."""
import os
import re
from dataclasses import dataclass

from .errors import HiveQueryError

POINTER = "game_review_upload.active_dataset"
BATCH_ID = re.compile(r"[0-9]{8}-[0-9a-f]{16}")

# All mutable business tables exposed by the current Web and Agent interfaces.
TABLES = {
    "game_reviews": ("reviews_v1", "reviews_latest"),
    "hadoop_delivery": ("patches", "patch_items", "patch_calendar", "patch_daily",
                        "patch_phase", "patch_comparison", "app_languages",
                        "verified_quotes", "v_patch_item_window_counts"),
    "steam_dw": ("dim_patch", "dim_item", "ads_patch_compare", "ads_patch_daily",
                 "ads_patch_stage"),
    "nlp_topic": ("item_dict", "item_distribution", "item_patch_summary", "item_sentiment_detail",
                  "topic_distribution", "topic_distribution_en", "topic_sentiment_detail",
                  "topic_sentiment_detail_en", "topic_sentiment_review_summary",
                  "topic_sentiment_review_summary_en"),
}
OPTIONAL_TABLES = ("topic_sentiment_detail_rbt3", "topic_sentiment_review_summary_rbt3",
                   "topic_distribution_rbt3")


def enabled():
    flag = os.getenv("HIVE_DATASET_PUBLICATION")
    if flag is None:
        return bool(os.getenv("HIVE_HOST", "").strip())
    return flag.lower() in {"1", "true", "yes"}


def database_for(batch):
    if not BATCH_ID.fullmatch(batch):
        raise ValueError("Invalid publication batch ID")
    return "steam_batch_" + batch.replace("-", "_")


@dataclass(frozen=True)
class Publication:
    batch: str
    rbt3: bool = False

    @property
    def database(self):
        return database_for(self.batch)

    def tables(self, database):
        result = TABLES.get(database, ())
        if database == "nlp_topic" and self.rbt3:
            result += OPTIONAL_TABLES
        return result

    def target(self, database, table):
        database, table = database.lower(), table.lower()
        if database not in TABLES:
            return database, table
        if table not in self.tables(database):
            raise HiveQueryError(f"{database}.{table} is unavailable for the published dataset")
        return self.database, table


def pointer_exists(client):
    databases = client.query("SHOW DATABASES LIKE 'game_review_upload'")
    if not databases:
        return False
    return bool(client.query("SHOW TABLES IN game_review_upload LIKE 'active_dataset'"))


def current(client):
    """Read an uncached, single-row Hive view. Missing view means original v1."""
    if not enabled() or not pointer_exists(client):
        return None
    rows = client.query(f"SELECT batch_id AS batch_id, rbt3 AS rbt3 FROM {POINTER}", max_rows=1)
    if (len(rows) != 1 or not isinstance(rows[0].get("batch_id"), str)
            or not isinstance(rows[0].get("rbt3"), bool)):
        raise HiveQueryError("Invalid active dataset pointer")
    batch = rows[0]["batch_id"]
    if batch == "v1":
        return None
    if not BATCH_ID.fullmatch(batch):
        raise HiveQueryError("Invalid active dataset batch")
    return Publication(batch, bool(rows[0]["rbt3"]))


_REFERENCE = re.compile(
    r"\b(" + "|".join(TABLES) + r")\.([a-z_][a-z0-9_]*)\b", re.I
)


class PublishedClient:
    """Pin one dataset for all trusted queries belonging to a Web request."""
    def __init__(self, client):
        self.client = client
        self.publication = current(client)

    def query(self, sql, *args, **kwargs):
        if self.publication:
            sql = _REFERENCE.sub(
                lambda match: ".".join(self.publication.target(*match.groups())), sql
            )
        return self.client.query(sql, *args, **kwargs)
