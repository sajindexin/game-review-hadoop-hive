"""Hive 取数层：把 `game_review_upload.gr_*` 读成构建器能直接用的行 / DataFrame。

设计约束（对应交接文档第 5 部分）：

1. 只读。库名、表名、列名全部来自受控常量，查询值一律经 `literal()` 转义，
   不接受外部拼接；
2. 不把主机、端口、账号、密码写进代码：连接参数由 `hive_service` 从环境变量读取；
3. 另外提供 `DeliveryRepo`，用 Parquet 交付包复现同一批表（表名、列名、行数一致），
   方便没有 Tailscale / 连不上 HiveServer2 的环境核对产物。

正常路径是 `HiveRepo`；`DeliveryRepo` 只用于离线核对，接口完全一致。
"""
from __future__ import annotations

import csv
import getpass
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_HIVE_DATABASE = "game_review_upload"
DEFAULT_REVIEWS_DATABASE = "game_reviews"
DEFAULT_REVIEWS_TABLE = "reviews_v1"

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SAFE_LITERAL = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")

# 逻辑名 -> Hive 表名（前缀默认 gr_，可用 GRA_HIVE_TABLE_PREFIX 调整）
TABLES: dict[str, str] = {
    "patches": "patches",
    "items": "items",
    "window_coverage": "window_coverage",
    "metrics_compare": "metrics_patch_compare",
    "metrics_phase": "metrics_phase",
    "metrics_daily": "metrics_daily",
    "verified": "verified_quotes",
    "corpus": "agent_corpus_62007",
    "lexicon_items": "lexicon_items",
    "lexicon_global": "lexicon_global",
    "nlp_item_sentiment": "nlp_item_sentiment_detail",
    "nlp_topic_detail": "nlp_topic_detail_zh",
    # 英文主题明细与中文同构（review_id/appid/.../name_zh/sentiment/...），
    # 由 nlp-topic-sentiment 模块的英文词表单独标注，行数不同，不能混用。
    "nlp_topic_detail_en": "nlp_topic_detail_en",
}

# 交付包里的相对路径（DeliveryRepo 用）
DELIVERY_FILES: dict[str, str] = {
    "patches": "01_catalog/patches.parquet",
    "items": "01_catalog/items.parquet",
    "window_coverage": "01_catalog/window_coverage.parquet",
    "metrics_compare": "02_metrics/metrics_patch_compare.parquet",
    "metrics_phase": "02_metrics/metrics_phase.parquet",
    "metrics_daily": "02_metrics/metrics_daily.parquet",
    "corpus": "04_agent/agent_corpus_62007.parquet",
    "verified": "04_agent/verified_quotes.parquet",
    "lexicon_items": "04_agent/lexicon_items.parquet",
    "lexicon_global": "04_agent/lexicon_global.parquet",
    "nlp_item_sentiment": "06_nlp/nlp_item_sentiment_detail.parquet",
    "nlp_topic_detail": "06_nlp/nlp_topic_detail_zh.parquet",
    "nlp_topic_detail_en": "06_nlp/nlp_topic_detail_en.parquet",
}

# Hive 里 `SELECT *` 会把列名带成 `表名.列名`（还会撞同名列），所以逐列显式声明 + 别名。
TABLE_COLUMNS: dict[str, list[str]] = {
    "patches": ["appid", "patch_id", "patch_name", "release_date", "release_day", "date_precision",
                "source_url", "game", "title_zh", "platform", "changelog_url", "window_start",
                "window_end", "selection_note", "steam_announcement_url", "steam_announcement_utc",
                "steam_news_gid"],
    "items": ["patch_id", "item_id", "title", "description", "section", "source_url", "appid",
              "title_en", "aliases_zh", "aliases_en", "annotation_note"],
    "window_coverage": ["appid", "game", "patch_id", "release_date", "before_days", "before_reviews",
                        "release_days", "release_reviews", "after_days", "after_reviews"],
    "metrics_compare": ["appid", "game", "patch_id", "patch_name", "release_date", "language_group",
                        "before_reviews", "before_recommended", "before_rate", "release_reviews",
                        "release_recommended", "release_rate", "after_reviews", "after_recommended",
                        "after_rate", "change_percentage_points"],
    "metrics_phase": ["appid", "patch_id", "language_group", "phase", "window_days", "covered_days",
                      "reviews", "recommended", "recommendation_rate", "edited_after_window"],
    "metrics_daily": ["appid", "patch_id", "utc_date", "day_offset", "language_group", "reviews",
                      "recommended", "recommendation_rate", "edited_after_window"],
    "verified": ["appid", "review_id", "language", "language_std", "created_ts", "updated_ts",
                 "voted_up", "patch_id", "item_id", "item_title", "source_url", "release_date",
                 "scope", "phase", "day_offset", "edited_after_window",
                 "before_review_edited_after_release", "score", "threshold", "model_id",
                 "from_model", "original_model_excerpt_approved", "evidence", "span_start",
                 "span_end", "text_field", "verification", "origins", "source_cases"],
    "corpus": ["appid", "patch_id", "phase", "review_id", "language_std", "voted_up", "created_ts",
               "created_at", "votes_up", "playtime_hours", "text", "url", "matched_items",
               "alias_hit", "doc_id"],
    "lexicon_items": ["item_id", "patch_id", "synonyms", "negative", "source"],
    "lexicon_global": ["canonical", "term"],
    "nlp_item_sentiment": ["review_id", "appid", "game_name", "created_date", "game_version",
                           "patch_id", "window_bucket", "item_id", "item_title", "aspect",
                           "sentiment", "confidence", "matched_term", "evidence"],
    "nlp_topic_detail": ["review_id", "appid", "game_name", "created_date", "game_version",
                         "aspect", "name_zh", "sentiment", "confidence", "sentiment_word",
                         "evidence"],
    "nlp_topic_detail_en": ["review_id", "appid", "game_name", "created_date", "game_version",
                            "aspect", "name_zh", "sentiment", "confidence", "sentiment_word",
                            "evidence"],
}

CORPUS_COLUMNS = [
    "appid", "patch_id", "phase", "review_id", "language_std", "voted_up",
    "created_ts", "created_at", "votes_up", "playtime_hours", "text", "url",
    "matched_items", "alias_hit", "doc_id",
]

VERIFIED_COLUMNS = [
    "review_id", "appid", "patch_id", "item_id", "item_title", "phase",
    "language_std", "voted_up", "created_ts", "updated_ts", "day_offset",
    "edited_after_window", "before_review_edited_after_release", "created_at",
    "evidence", "span_start", "span_end", "verification", "score",
    "source_url", "url", "matched_items",
]

PHASE_MAP = {"before": "before", "release": "release", "release_day": "release", "after": "after"}
LANG_GROUPS = ("all", "chinese", "en")
_NON_ASCII_WARNED = False

# 文档口径的行数，构建后逐项核对
EXPECTED_ROWS = {"patches": 26, "items": 75, "metrics_compare": 228,
                 "verified": 469, "corpus": 62007, "lexicon_items": 75,
                 "lexicon_global": 58}


# ---------------------------------------------------------------- 值安全
def identifier(name: str, what: str = "identifier") -> str:
    if not IDENT.match(name or ""):
        raise ValueError(f"非法的 {what}：{name!r}")
    return name


def literal(value: Any) -> str:
    """把受控值渲染成 Hive 字符串字面量；拒绝引号、分号等可注入字符。"""
    text = str(value)
    if not SAFE_LITERAL.match(text):
        raise ValueError(f"查询值包含不允许的字符：{value!r}")
    return "'" + text.replace("'", "''") + "'"


# ---------------------------------------------------------------- 类型归一
def as_str(value: Any) -> str:
    if value is None or value is pd.NA or value is pd.NaT:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    if isinstance(value, float) and value != value:   # NaN
        return ""
    return str(value)


def as_int(value: Any, default: int = 0) -> int:
    if value is None or value == "" or value != value:  # NaN
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def as_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "" or value != value:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def as_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number != number else number


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "t", "yes", "y")


def as_json_list(value: Any) -> list[str]:
    """`aliases_zh` / `synonyms` 在 Hive 里是 JSON 字符串，也可能是被 Hive 展开的数组。"""
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [as_str(x) for x in value if as_str(x)]
    text = as_str(value).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return [x.strip() for x in text.strip("[]").split(",") if x.strip()]
    if isinstance(parsed, list):
        return [as_str(x) for x in parsed if as_str(x)]
    return [as_str(parsed)] if parsed else []


def _utc_text(ts: Any) -> str:
    seconds = as_int(ts, 0)
    if not seconds:
        return ""
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _steam_url(appid: Any, url: Any) -> str:
    text = as_str(url).strip()
    if text:
        return text
    return f"https://store.steampowered.com/app/{as_str(appid)}/"


def _json_safe(value: Any) -> Any:
    """把 pandas / pyarrow 带出来的 NaN、NaT 统一成 None，其余保持原类型。"""
    if value is None:
        return None
    if isinstance(value, float) and value != value:
        return None
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            return _json_safe(value.item())
        except (TypeError, ValueError):
            return value
    return value


# ---------------------------------------------------------------- 表 -> 结构
def normalize_patches(rows: Iterable[dict]) -> list[dict]:
    out = []
    for row in rows:
        patch = {k: _json_safe(v) for k, v in dict(row).items() if k not in ("items", "item_count")}
        patch["appid"] = as_int(patch.get("appid"))
        patch["patch_id"] = as_str(patch.get("patch_id"))
        patch["patch_name"] = as_str(patch.get("patch_name"))
        patch["release_date"] = as_str(patch.get("release_date"))[:10]
        patch["game"] = as_str(patch.get("game"))
        out.append(patch)
    return out


def normalize_items(rows: Iterable[dict], lexicon: dict[str, dict] | None = None) -> list[dict]:
    """解析 JSON 数组字段，并把 gr_lexicon_items 的 synonyms / negative 合进条目。"""
    lexicon = lexicon or {}
    out = []
    for row in rows:
        item = {k: _json_safe(v) for k, v in dict(row).items()}
        item["appid"] = as_int(item.get("appid"))
        item["patch_id"] = as_str(item.get("patch_id"))
        item["item_id"] = as_str(item.get("item_id"))
        item["title"] = as_str(item.get("title"))
        item["title_en"] = as_str(item.get("title_en"))
        item["description"] = as_str(item.get("description"))
        item["section"] = as_str(item.get("section"))
        item["source_url"] = as_str(item.get("source_url"))
        item["annotation_note"] = as_str(item.get("annotation_note"))
        item["aliases_zh"] = as_json_list(item.get("aliases_zh"))
        item["aliases_en"] = as_json_list(item.get("aliases_en"))
        extra = lexicon.get(item["item_id"], {})
        item["synonyms"] = as_json_list(item.get("synonyms")) or list(extra.get("synonyms") or [])
        item["negative"] = as_json_list(item.get("negative")) or list(extra.get("negative") or [])
        out.append(item)
    return out


def normalize_lexicon_items(rows: Iterable[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in rows:
        item_id = as_str(row.get("item_id"))
        if not item_id:
            continue
        out[item_id] = {
            "synonyms": as_json_list(row.get("synonyms")),
            "negative": as_json_list(row.get("negative")),
            "patch_id": as_str(row.get("patch_id")),
            "source": as_str(row.get("source")),
        }
    return out


def global_synonym_groups(rows: Iterable[dict]) -> dict:
    """gr_lexicon_global（canonical, term）-> 与 data_sources 同格式的 groups。"""
    order: list[str] = []
    groups: dict[str, list[str]] = {}
    for row in rows:
        canonical = as_str(row.get("canonical")).strip()
        term = as_str(row.get("term")).strip()
        if not canonical or not term:
            continue
        if canonical not in groups:
            groups[canonical] = []
            order.append(canonical)
        if term not in groups[canonical]:
            groups[canonical].append(term)
    return {"groups": [{"canonical": c, "terms": groups[c]} for c in order]}


def normalize_metrics(rows: Iterable[dict]) -> list[dict]:
    out = []
    for row in rows:
        metric = dict(row)
        metric["appid"] = as_str(metric.get("appid"))
        metric["patch_id"] = as_str(metric.get("patch_id"))
        metric["language_group"] = as_str(metric.get("language_group")).lower()
        if metric["language_group"] not in LANG_GROUPS:
            continue
        for key in ("before_reviews", "before_recommended", "release_reviews",
                    "release_recommended", "after_reviews", "after_recommended"):
            metric[key] = as_int(metric.get(key))
        for key in ("before_rate", "release_rate", "after_rate", "change_percentage_points"):
            metric[key] = as_optional_float(metric.get(key))
        out.append(metric)
    return out


def normalize_corpus(rows: Iterable[dict]) -> pd.DataFrame:
    """语料：列序、类型、排序与 doc_id 都与本地 `data/corpus.parquet` 一致。"""
    records = [dict(r) for r in rows]
    if not records:
        frame = pd.DataFrame({c: pd.Series(dtype="object") for c in CORPUS_COLUMNS})
        return frame
    frame = pd.DataFrame(records)
    for column in CORPUS_COLUMNS:
        if column not in frame.columns:
            frame[column] = None

    frame["appid"] = frame["appid"].map(as_str)
    for column in ("patch_id", "phase", "review_id", "language_std", "created_at",
                   "url", "matched_items"):
        frame[column] = frame[column].map(as_str)
    frame["text"] = frame["text"].map(as_str)
    frame["voted_up"] = frame["voted_up"].map(as_bool).astype(bool)
    frame["alias_hit"] = frame["alias_hit"].map(as_bool).astype(bool)
    frame["created_ts"] = frame["created_ts"].map(lambda v: as_int(v)).astype("int64")
    frame["votes_up"] = frame["votes_up"].map(lambda v: as_int(v)).astype("int64")
    frame["playtime_hours"] = frame["playtime_hours"].map(lambda v: as_float(v)).astype("float64")

    frame = frame.sort_values(["patch_id", "created_ts", "review_id"], kind="mergesort")
    frame = frame.reset_index(drop=True)
    frame["doc_id"] = pd.Series(range(len(frame)), dtype="int64")
    return frame[CORPUS_COLUMNS]


def normalize_verified(rows: Iterable[dict], url_by_review: dict[str, str] | None = None) -> list[dict]:
    """已复核引文：补齐 created_at / url / matched_items，统一阶段命名与排序。

    `url_by_review` 用窗口语料里的 Steam 永久链接补缺：Hive 的引文表带 url 时以它为准，
    交付包里的引文表只有 source_url，就得靠语料表补。
    """
    url_by_review = url_by_review or {}
    out = []
    for row in rows:
        record = {k: _json_safe(v) for k, v in dict(row).items()}
        appid = as_str(record.get("appid"))
        item_id = as_str(record.get("item_id"))
        phase = PHASE_MAP.get(as_str(record.get("phase")), as_str(record.get("phase")))
        created_ts = as_int(record.get("created_ts"))
        out.append({
            "review_id": as_str(record.get("review_id")),
            "appid": appid,
            "patch_id": as_str(record.get("patch_id")),
            "item_id": item_id,
            "item_title": as_str(record.get("item_title")),
            "phase": phase,
            "language_std": as_str(record.get("language_std")),
            "voted_up": as_bool(record.get("voted_up")),
            "created_ts": created_ts,
            "updated_ts": as_int(record["updated_ts"]) if record.get("updated_ts") not in (None, "") else None,
            "day_offset": None if record.get("day_offset") in (None, "") else as_int(record["day_offset"]),
            "edited_after_window": as_bool(record.get("edited_after_window")),
            "before_review_edited_after_release": as_bool(record.get("before_review_edited_after_release")),
            "created_at": as_str(record.get("created_at")) or _utc_text(created_ts),
            "evidence": as_str(record.get("evidence")),
            "span_start": None if record.get("span_start") in (None, "") else as_int(record["span_start"]),
            "span_end": None if record.get("span_end") in (None, "") else as_int(record["span_end"]),
            "verification": as_str(record.get("verification")),
            "score": as_optional_float(record.get("score")),
            "source_url": as_str(record.get("source_url")),
            "url": _steam_url(appid, record.get("url") or url_by_review.get(as_str(record.get("review_id")))),
            "matched_items": [item_id] if item_id else [],
        })
    out.sort(key=lambda x: (x["patch_id"], x["item_id"], x["created_ts"]))
    return out


# ---------------------------------------------------------------- 取数后端
class BaseRepo:
    """构建器只依赖这几个方法，Hive / 交付包两种后端可以互换。"""

    name = "base"

    def patches(self) -> list[dict]:
        raise NotImplementedError

    def items(self) -> list[dict]:
        raise NotImplementedError

    def lexicon_items(self) -> list[dict]:
        raise NotImplementedError

    def lexicon_global(self) -> list[dict]:
        raise NotImplementedError

    def metrics_compare(self) -> list[dict]:
        raise NotImplementedError

    def metrics_phase(self) -> list[dict]:
        raise NotImplementedError

    def metrics_daily(self) -> list[dict]:
        raise NotImplementedError

    def verified_quotes(self) -> list[dict]:
        raise NotImplementedError

    def corpus(self) -> list[dict]:
        raise NotImplementedError

    def window_coverage(self) -> list[dict]:
        raise NotImplementedError

    def game_counts(self) -> dict[str, int]:
        return {}

    def steam_urls(self, review_ids: Iterable[str]) -> dict[str, str]:
        """按 review_id 补 Steam 永久链接；子类能查就查，查不到返回空。"""
        return {}

    def nlp_item_sentiment(self) -> list[dict]:
        """条目情感明细（1,593 行），整张表一次读完。"""
        return []

    def nlp_topic_counts(self) -> list[dict]:
        """评论级主题按 appid/aspect/sentiment 预聚合后的计数。"""
        return []

    def describe(self) -> dict[str, str]:
        return {"source": self.name}


class HiveRepo(BaseRepo):
    """通过公共 `hive_service` 客户端读 HiveServer2（连接参数走环境变量）。"""

    name = "hive"

    def __init__(self, client: Any = None, database: str | None = None) -> None:
        self._client = client
        self.database = database or os.environ.get("GRA_HIVE_DATABASE", DEFAULT_HIVE_DATABASE)
        identifier(self.database, "Hive 库名")
        self.prefix = os.environ.get("GRA_HIVE_TABLE_PREFIX", "gr_")
        identifier(self.prefix + "x", "表名前缀")
        self._warn_non_ascii_user()

    @staticmethod
    def _warn_non_ascii_user() -> None:
        """Tez 作业会把用户名塞进 Yarn 标签，非 ASCII 会被拒绝（实测中文用户名直接失败）。"""
        global _NON_ASCII_WARNED
        if _NON_ASCII_WARNED or os.environ.get("HIVE_USERNAME"):
            return
        try:
            user = getpass.getuser()
        except Exception:  # noqa: BLE001 - 拿不到用户名不算错
            return
        if not user.isascii():
            _NON_ASCII_WARNED = True
            print(f"[hive] 警告：系统用户名 {user!r} 含非 ASCII 字符，聚合/排序（Tez 作业）会失败；"
                  f"请设置 HIVE_USERNAME=ascii_name，例如 HIVE_USERNAME=tyj")

    # ---- 连接 --------------------------------------------------------
    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = _load_hive_client()
        return self._client

    def table(self, logical: str) -> str:
        try:
            raw = TABLES[logical]
        except KeyError as exc:
            raise KeyError(f"未知的逻辑表：{logical}") from exc
        name = identifier(self.prefix + raw, "表名")
        return f"{self.database}.{name}"

    def query(self, sql: str, *, max_rows: int = 1000, cache_ttl: float = 0) -> list[dict]:
        return self.client.query(sql, max_rows=max_rows, cache_ttl=cache_ttl)

    def select_all(self, logical: str, *, max_rows: int = 1000, cache_ttl: float = 300,
                   order_by: str | None = None) -> list[dict]:
        columns = TABLE_COLUMNS.get(logical)
        if not columns:
            raise KeyError(f"未声明列清单的逻辑表：{logical}")
        projection = ", ".join(f"{identifier(c, '列名')} AS {identifier(c, '列名')}" for c in columns)
        sql = f"SELECT {projection} FROM {self.table(logical)}"
        if order_by:
            # 排序会起 Tez 作业，代价高；只有确实需要时才用（默认交给 Python 排）
            sql += f" ORDER BY {order_by}"
        return self.query(sql, max_rows=max_rows, cache_ttl=cache_ttl)

    # ---- 表 ----------------------------------------------------------
    def patches(self) -> list[dict]:
        return self.select_all("patches")

    def items(self) -> list[dict]:
        return self.select_all("items")

    def lexicon_items(self) -> list[dict]:
        return self.select_all("lexicon_items")

    def lexicon_global(self) -> list[dict]:
        return self.select_all("lexicon_global")

    def metrics_compare(self) -> list[dict]:
        return self.select_all("metrics_compare")

    def metrics_phase(self) -> list[dict]:
        return self.select_all("metrics_phase", max_rows=2000)

    def metrics_daily(self) -> list[dict]:
        return self.select_all("metrics_daily", max_rows=10000)

    def verified_quotes(self) -> list[dict]:
        return self.select_all("verified")

    def corpus(self, chunk_size: int = 8000) -> list[dict]:
        """分块拉 62,007 行语料，并按块落盘，断了可以续。

        一次拉全表在跨公网链路上很容易撞上传输超时，而且重跑要从头再来；
        按 `doc_id` 切块后每块 8,000 行，慢一点但可恢复。
        """
        cache_dir = Path(os.environ.get("GRA_HIVE_CACHE_DIR") or (ROOT / ".hive_cache"))
        cache_dir = cache_dir / "corpus"
        cache_dir.mkdir(parents=True, exist_ok=True)
        projection = ", ".join(f"{c} AS {c}" for c in TABLE_COLUMNS["corpus"])

        rows: list[dict] = []
        start = 0
        while True:
            path = cache_dir / f"chunk_{start:06d}_{chunk_size}.parquet"
            if path.exists():
                part = pd.read_parquet(path).to_dict("records")
            else:
                part = self._fetch_corpus_chunk(projection, start, start + chunk_size)
                if part:
                    pd.DataFrame(part).to_parquet(path, index=False)
            rows.extend(part)
            if len(part) < chunk_size:
                return rows
            start += chunk_size

    def _fetch_corpus_chunk(self, projection: str, start: int, end: int) -> list[dict]:
        sql = (f"SELECT {projection} FROM {self.table('corpus')} "
               f"WHERE doc_id >= {int(start)} AND doc_id < {int(end)}")
        last: Exception | None = None
        for attempt in range(3):
            try:
                part = self.query(sql, max_rows=int(end - start) + 1, cache_ttl=0)
                print(f"  corpus[{start:,}-{end:,}] {len(part):,} 行", flush=True)
                return part
            except Exception as exc:  # noqa: BLE001 - 重试一次比整段重来便宜
                last = exc
                print(f"  corpus[{start:,}-{end:,}] 第 {attempt + 1} 次失败：{type(exc).__name__}",
                      flush=True)
                time.sleep(3)
        raise RuntimeError(f"分块取语料失败（doc_id {start}-{end}）：{last}") from last

    def window_coverage(self) -> list[dict]:
        return self.select_all("window_coverage")

    def game_counts(self) -> dict[str, int]:
        database = identifier(os.environ.get("GRA_REVIEWS_DATABASE", DEFAULT_REVIEWS_DATABASE),
                              "评测库名")
        table = identifier(os.environ.get("GRA_REVIEWS_TABLE", DEFAULT_REVIEWS_TABLE), "评测表名")
        try:
            rows = self.query(
                f"SELECT appid AS appid, COUNT(*) AS review_count "
                f"FROM {database}.{table} GROUP BY appid",
                max_rows=200, cache_ttl=3600,
            )
        except Exception as exc:  # 聚合会起 Tez 作业，用户名非 ASCII 时 Yarn 会拒绝
            raise RuntimeError(
                "取游戏评测总数失败：这条聚合会起 Tez 作业，Hive 用户名必须是纯 ASCII。"
                " 请设置 HIVE_USERNAME（例如 HIVE_USERNAME=tyj）后重试；"
                " 或加 --game-counts 传入 {\"appid\": count} 的 JSON。"
            ) from exc
        return {as_str(r.get("appid")): as_int(r.get("review_count")) for r in rows}

    def steam_urls(self, review_ids: Iterable[str]) -> dict[str, str]:
        """引文表没有 url 列时，从 reviews_v1 的 steamid 拼出 Steam 永久链接。"""
        ids = sorted({as_str(r) for r in review_ids if as_str(r) and SAFE_LITERAL.match(as_str(r))})
        if not ids:
            return {}
        database = identifier(os.environ.get("GRA_REVIEWS_DATABASE", DEFAULT_REVIEWS_DATABASE),
                              "评测库名")
        table = identifier(os.environ.get("GRA_REVIEWS_TABLE", DEFAULT_REVIEWS_TABLE), "评测表名")
        urls: dict[str, str] = {}
        for start in range(0, len(ids), 200):
            batch = ids[start:start + 200]
            in_list = ", ".join(literal(x) for x in batch)
            sql = (f"SELECT review_id AS review_id, appid AS appid, steamid AS steamid "
                   f"FROM {database}.{table} WHERE review_id IN ({in_list})")
            for row in self.query(sql, max_rows=len(batch) + 10, cache_ttl=0):
                review_id = as_str(row.get("review_id"))
                steamid = as_str(row.get("steamid")).strip()
                if review_id and steamid:
                    urls[review_id] = (f"https://steamcommunity.com/profiles/{steamid}"
                                       f"/recommended/{as_str(row.get('appid'))}/")
        return urls

    def describe(self) -> dict[str, str]:
        return {
            "source": "hive",
            "patches": self.table("patches"),
            "items": self.table("items"),
            "metrics": self.table("metrics_compare"),
            "verified": self.table("verified"),
            "corpus": self.table("corpus"),
            "lexicon_items": self.table("lexicon_items"),
            "lexicon_global": self.table("lexicon_global"),
            "nlp_item_sentiment": self.table("nlp_item_sentiment"),
            "nlp_topics": self.table("nlp_topic_detail"),
            "nlp_topics_en": self.table("nlp_topic_detail_en"),
        }

    # ---- NLP ---------------------------------------------------------
    def nlp_item_sentiment(self) -> list[dict]:
        return self.select_all("nlp_item_sentiment", max_rows=5000, cache_ttl=300)

    def nlp_topic_counts(self, language: str = "chinese") -> list[dict]:
        """主题明细在 Hive 侧聚合，别把 53.5 万 / 112 万行拉回本地。

        中文走 `gr_nlp_topic_detail_zh`，英文走 `gr_nlp_topic_detail_en`；
        两套词表独立标注，行数不同，必须分行标 language 后分别落盘。
        """
        is_en = language == "en"
        logical = "nlp_topic_detail_en" if is_en else "nlp_topic_detail"
        sql = (f"SELECT appid AS appid, aspect AS aspect, MAX(name_zh) AS name_zh, "
               f"sentiment AS sentiment, COUNT(*) AS n "
               f"FROM {self.table(logical)} "
               f"GROUP BY appid, aspect, sentiment")
        rows = self.query(sql, max_rows=2000, cache_ttl=3600)
        label = "en" if is_en else "chinese"
        return [{**row, "language": label} for row in rows]

    def nlp_topic_window_daily(self, language: str = "chinese",
                               windows: list[dict] | None = None) -> list[dict]:
        """按 (appid, created_date, aspect, sentiment) 聚合，只保留落在版本窗口内的日期。

        主题明细表没有 patch_id / window_bucket；共享 Hive 的 Tez 会拒绝 JOIN 版本，
        因此改成在 WHERE 里列出 26 个版本窗口，日期 -> window_bucket 的映射交给
        `src.nlp.compile_topic_windows()` 在 Python 侧完成。
        """
        clauses: list[str] = []
        for w in windows or []:
            appid = as_str(w.get("appid")).strip()
            start = as_str(w.get("window_start"))[:10]
            end = as_str(w.get("window_end"))[:10]
            if not (appid and start and end):
                continue
            clauses.append(
                f"(appid = {literal(appid)} AND created_date >= {literal(start)} "
                f"AND created_date <= {literal(end)})")
        if not clauses:
            return []
        is_en = language == "en"
        logical = "nlp_topic_detail_en" if is_en else "nlp_topic_detail"
        sql = (f"SELECT appid AS appid, created_date AS created_date, aspect AS aspect, "
               f"MAX(name_zh) AS name_zh, sentiment AS sentiment, COUNT(*) AS n "
               f"FROM {self.table(logical)} WHERE {' OR '.join(clauses)} "
               f"GROUP BY appid, created_date, aspect, sentiment")
        rows = self.query(sql, max_rows=200000, cache_ttl=3600)
        label = "en" if is_en else "chinese"
        return [{**row, "language": label} for row in rows]


class DeliveryRepo(BaseRepo):
    """离线核对后端：直接读 `Parquet交付_数据入仓`，表名/列名与 Hive 一致。

    用途：没有连上 Tailscale 时先把产物和验收跑通；也在 CI 里替代真实 Hive。
    """

    name = "parquet"

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        if not self.root.exists():
            raise FileNotFoundError(f"找不到 Parquet 交付目录：{self.root}")

    def table_path(self, logical: str) -> Path:
        try:
            rel = DELIVERY_FILES[logical]
        except KeyError as exc:
            raise KeyError(f"未知的逻辑表：{logical}") from exc
        path = self.root / rel
        if not path.exists():
            raise FileNotFoundError(f"交付包缺少 {rel}")
        return path

    def read(self, logical: str) -> list[dict]:
        frame = pd.read_parquet(self.table_path(logical))
        return frame.to_dict("records")

    def patches(self) -> list[dict]:
        return self.read("patches")

    def items(self) -> list[dict]:
        return self.read("items")

    def lexicon_items(self) -> list[dict]:
        return self.read("lexicon_items")

    def lexicon_global(self) -> list[dict]:
        return self.read("lexicon_global")

    def metrics_compare(self) -> list[dict]:
        return self.read("metrics_compare")

    def metrics_phase(self) -> list[dict]:
        return self.read("metrics_phase")

    def metrics_daily(self) -> list[dict]:
        return self.read("metrics_daily")

    def verified_quotes(self) -> list[dict]:
        return self.read("verified")

    def corpus(self) -> list[dict]:
        return self.read("corpus")

    def window_coverage(self) -> list[dict]:
        return self.read("window_coverage")

    def game_counts(self) -> dict[str, int]:
        """评测总数：优先交付包的 game_counts.csv，其次仓库 docs/raw-collection。"""
        for path in (self.root / "game_counts.csv",
                     ROOT / "docs" / "raw-collection" / "game_counts.csv",
                     ROOT.parent / "docs" / "raw-collection" / "game_counts.csv"):
            if not path.exists():
                continue
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            counts = {}
            for row in rows:
                appid = as_str(row.get("appid")).strip()
                value = row.get("v1_cleaned_rows") or row.get("count") or ""
                if appid and value:
                    counts[appid] = as_int(value)
            if counts:
                return counts
        return {}

    def describe(self) -> dict[str, str]:
        return {"source": "parquet", "root": str(self.root),
                "patches": DELIVERY_FILES["patches"], "items": DELIVERY_FILES["items"],
                "metrics": DELIVERY_FILES["metrics_compare"],
                "verified": DELIVERY_FILES["verified"],
                "corpus": DELIVERY_FILES["corpus"],
                "nlp_item_sentiment": DELIVERY_FILES["nlp_item_sentiment"],
                "nlp_topics": DELIVERY_FILES["nlp_topic_detail"],
                "nlp_topics_en": DELIVERY_FILES["nlp_topic_detail_en"]}

    # ---- NLP ---------------------------------------------------------
    def nlp_item_sentiment(self) -> list[dict]:
        return self.read("nlp_item_sentiment")

    def nlp_topic_counts(self, language: str = "chinese") -> list[dict]:
        """交付包里是明细行，这里用 pandas 聚合出与 Hive 侧一致的计数。

        交付包没有英文表时返回空列表（由构建器如实标注该语言不可用），
        不能悄悄拿中文表冒充英文结果。
        """
        is_en = language == "en"
        logical = "nlp_topic_detail_en" if is_en else "nlp_topic_detail"
        try:
            path = self.table_path(logical)
        except FileNotFoundError:
            return []
        frame = pd.read_parquet(path, columns=["appid", "aspect", "name_zh", "sentiment"])
        grouped = (frame.groupby(["appid", "aspect", "name_zh", "sentiment"], dropna=False)
                   .size().reset_index(name="n"))
        label = "en" if is_en else "chinese"
        return [{**row, "language": label} for row in grouped.to_dict("records")]

    def nlp_topic_window_daily(self, language: str = "chinese",
                               windows: list[dict] | None = None) -> list[dict]:
        """交付包离线核对路径：同样按日聚合出版本窗口内的主题明细计数。"""
        specs = []
        for w in windows or []:
            appid = as_str(w.get("appid")).strip()
            start = as_str(w.get("window_start"))[:10]
            end = as_str(w.get("window_end"))[:10]
            if appid and start and end:
                specs.append((appid, start, end))
        if not specs:
            return []
        is_en = language == "en"
        logical = "nlp_topic_detail_en" if is_en else "nlp_topic_detail"
        try:
            path = self.table_path(logical)
        except FileNotFoundError:
            return []
        frame = pd.read_parquet(
            path, columns=["appid", "created_date", "aspect", "name_zh", "sentiment"])
        appid_s = frame["appid"].astype(str)
        date_s = frame["created_date"].astype(str).str[:10]
        mask = pd.Series(False, index=frame.index)
        for appid, start, end in specs:
            mask |= (appid_s == appid) & (date_s >= start) & (date_s <= end)
        frame = frame[mask]
        if frame.empty:
            return []
        grouped = (frame.groupby(["appid", "created_date", "aspect", "name_zh", "sentiment"],
                                 dropna=False).size().reset_index(name="n"))
        label = "en" if is_en else "chinese"
        return [{**row, "language": label} for row in grouped.to_dict("records")]


def _load_hive_client() -> Any:
    """懒加载公共客户端；仓库根目录有 hive_service 时也能找到。"""
    hint = "缺少 Hive 客户端依赖，先安装：pip install -r requirements-hive.txt"

    def _import():
        from hive_service import get_hive_client  # type: ignore
        return get_hive_client

    try:
        return _import()()
    except ModuleNotFoundError as exc:
        if exc.name in ("pyhive", "thrift", "thrift_sasl", "pure_sasl", "TCLIService"):
            raise ModuleNotFoundError(hint) from exc
        if exc.name not in (None, "hive_service"):
            raise
        root = str(ROOT.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        try:
            return _import()()
        except ModuleNotFoundError as inner:
            if inner.name in ("pyhive", "thrift", "thrift_sasl", "pure_sasl", "TCLIService"):
                raise ModuleNotFoundError(hint) from inner
            raise


def open_repo(source: str | None = None, *, delivery_dir: str | Path | None = None,
              client: Any = None) -> BaseRepo:
    """按 `GRA_DATA_SOURCE`（hive / parquet）打开取数后端。"""
    source = (source or os.environ.get("GRA_DATA_SOURCE") or "hive").lower()
    if source in ("hive", "hive_server2"):
        return HiveRepo(client=client)
    if source in ("parquet", "delivery", "local_delivery"):
        root = delivery_dir or os.environ.get("GRA_PARQUET_DELIVERY_DIR") or (ROOT / "data_delivery")
        return DeliveryRepo(root)
    raise ValueError(f"未知的数据源：{source}（可选 hive / parquet）")
