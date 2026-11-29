"""NLP 汇总接口：/api/nlp/topics 与 /api/nlp/items 的 Hive 实时实现。

原为静态快照（dataset.py 读 data/nlp/topics.js|items.js）。接入 Hive 后
形状保持与快照一致，前端 nlp.js 无需改动；fetchJson 的静态文件回退链路
保留——Hive 不可用时接口报 503，前端自动回退到构建产物快照。

数据源（nlp-topic-sentiment v3 结果表 + 第三部分官方目录）：
  - nlp_topic.topic_sentiment_detail / _en：主题明细（含 patch_id/window_bucket）
  - nlp_topic.item_sentiment_detail：75 项改动条目明细
  - hadoop_delivery.patch_items / patches：条目与版本目录

topics 汇总用单条 GROUPING SETS 查询覆盖四个层级，避免多次全表扫描：
  ()                                -> sources（各语种标注行数）
  (aspect, sentiment)               -> global[lang]
  (appid, aspect, sentiment)        -> by_game[appid][lang]
  (patch_id, window_bucket, aspect, sentiment) -> by_patch[patch_id][lang][phase]
层级识别靠维度列 NULL 标记（数据本身不含 NULL：patch_id 窗口外为空串）。
by_patch 只收窗口内评论；phase 展示名沿用快照口径 before/release/after。
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta

DATABASE = "nlp_topic"
VERSION_DATABASE = "hadoop_delivery"

# 与静态快照一致的固定维度（11 类主题 × 3 种情感）
ASPECTS = [
    {"id": "audio", "name_zh": "音效/音乐"},
    {"id": "cheating", "name_zh": "外挂/反作弊/公平"},
    {"id": "community", "name_zh": "运营/社区/官方"},
    {"id": "content", "name_zh": "内容/玩法"},
    {"id": "controls", "name_zh": "操作/手感/难度"},
    {"id": "graphics", "name_zh": "画质/美术"},
    {"id": "level_design", "name_zh": "地图/关卡设计"},
    {"id": "monetization", "name_zh": "付费/氪金"},
    {"id": "multiplayer", "name_zh": "联机/服务器"},
    {"id": "performance", "name_zh": "性能/优化/BUG"},
    {"id": "story", "name_zh": "剧情/叙事"},
]
SENTIMENTS = ("positive", "negative", "neutral")
# 快照口径的 phase 展示名；Hive 侧为 pre_14d/release_day/post_14d/out_of_window
PHASES = ["before", "release", "after"]
PHASE_MAP = {"pre_14d": "before", "release_day": "release", "post_14d": "after"}
DETAIL_TABLES = {"zh": "topic_sentiment_detail", "en": "topic_sentiment_detail_en"}

# 汇总查询缓存 5 分钟：聚合代价高，页面重复加载直接命中
CACHE_TTL = 300

_GROUPING_SQL = """
SELECT aspect, sentiment, appid, patch_id, window_bucket, COUNT(*) AS n
FROM {db}.{table}
GROUP BY aspect, sentiment, appid, patch_id, window_bucket
GROUPING SETS (
  (),
  (aspect, sentiment),
  (appid, aspect, sentiment),
  (patch_id, window_bucket, aspect, sentiment)
)
"""

# 注：GROUPING SETS 展开中，不在集合里的列是 NULL。数据行不含 NULL 维度
# （aspect/sentiment/window_bucket 恒有值，patch_id 为空串而非 NULL），
# 因此用 IS NULL 即可区分层级，无需 GROUPING__ID。


def _sentiment_buckets() -> dict:
    return {s: 0 for s in SENTIMENTS}


def _topics_for_lang(hive, lang: str) -> dict:
    """返回 (total, global, by_game, by_patch) 中该语种的部分。"""
    table = DETAIL_TABLES[lang]
    rows = hive.query(
        _GROUPING_SQL.format(db=DATABASE, table=table),
        max_rows=10000,
        cache_ttl=CACHE_TTL,
    )
    total = 0
    glob: dict = {}
    by_game: dict = {}
    by_patch: dict = {}
    for r in rows:
        n = int(r["n"])
        aspect = r.get("aspect")
        sentiment = r.get("sentiment")
        if aspect is None:  # () 层级 -> sources
            total += n
            continue
        if r.get("patch_id") is not None:  # patch_id 非空 -> by_patch 层级
            if r["patch_id"] == "":  # 空串是窗口外，不属于任何版本
                continue
            phase = PHASE_MAP.get(r.get("window_bucket"))
            if phase is None:
                continue
            game_slice = by_patch.setdefault(r["patch_id"], {})
            lang_slice = game_slice.setdefault(lang, {})
            phase_slice = lang_slice.setdefault(phase, {})
            cell = phase_slice.setdefault(aspect, _sentiment_buckets())
            cell[sentiment] = cell.get(sentiment, 0) + n
            continue
        appid = r.get("appid")
        if appid is not None:  # by_game 层级
            game_slice = by_game.setdefault(str(appid), {})
            lang_slice = game_slice.setdefault(lang, {})
            cell = lang_slice.setdefault(aspect, _sentiment_buckets())
            cell[sentiment] = cell.get(sentiment, 0) + n
            continue
        # (aspect, sentiment) 层级 -> global
        cell = glob.setdefault(aspect, _sentiment_buckets())
        cell[sentiment] = cell.get(sentiment, 0) + n
    return total, glob, by_game, by_patch


def _patch_meta(hive) -> dict:
    rows = hive.query(
        f"SELECT CAST(appid AS STRING) AS appid, patch_id, game, patch_name, title_zh, "
        f"CAST(release_date AS STRING) AS release_date, "
        f"CAST(window_start AS STRING) AS window_start, "
        f"CAST(window_end AS STRING) AS window_end "
        f"FROM {VERSION_DATABASE}.patches ORDER BY release_date, patch_id",
        max_rows=100,
        cache_ttl=CACHE_TTL,
    )
    meta = {}
    for r in rows:
        meta[r["patch_id"]] = {
            "appid": r["appid"],
            "game": r["game"],
            "patch_name": r["patch_name"],
            "title_zh": r["title_zh"],
            "release_date": r["release_date"],
            "window_start": r["window_start"],
            "window_end": r["window_end"],
        }
    return meta


def nlp_topics(hive) -> dict:
    """/api/nlp/topics：主题情感四维切片（语种 × 阶段 × 版本/游戏）。"""
    sources: dict = {}
    glob: dict = {}
    by_game: dict = {}
    by_patch: dict = {}
    for lang in DETAIL_TABLES:
        total, lang_glob, lang_games, lang_patches = _topics_for_lang(hive, lang)
        sources[lang] = total
        glob[lang] = lang_glob
        by_game.update(lang_games)
        by_patch.update(lang_patches)
    return {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d"),
        "aspects": ASPECTS,
        "sentiments": list(SENTIMENTS),
        "phases": PHASES,
        "sources": sources,
        "global": glob,
        "by_game": by_game,
        "by_patch": by_patch,
        "patch_meta": _patch_meta(hive),
    }


def nlp_items(hive) -> dict:
    """/api/nlp/items：75 项官方改动的情感统计与阶段反馈数量。"""
    taxonomy = hive.query(
        f"SELECT pi.item_id AS item_id, pi.title AS title, pi.title_en AS title_en, "
        f"CAST(pi.appid AS STRING) AS appid, COALESCE(pi.section, '') AS section, "
        f"p.game AS game, p.patch_name AS patch_name, p.title_zh AS patch_title_zh, "
        f"CAST(p.release_date AS STRING) AS release_date, pi.patch_id AS patch_id "
        f"FROM {VERSION_DATABASE}.patch_items pi "
        f"JOIN {VERSION_DATABASE}.patches p ON p.patch_id = pi.patch_id "
        f"ORDER BY pi.appid, pi.patch_id, pi.item_id",
        max_rows=100,
        cache_ttl=CACHE_TTL,
    )

    sent: dict = {}
    for r in hive.query(
        f"SELECT item_id, sentiment, COUNT(*) AS n FROM {DATABASE}.item_sentiment_detail "
        f"GROUP BY item_id, sentiment",
        max_rows=1000,
        cache_ttl=CACHE_TTL,
    ):
        sent.setdefault(r["item_id"], {})[r["sentiment"]] = int(r["n"])

    bucket: dict = {}
    for r in hive.query(
        f"SELECT item_id, window_bucket, COUNT(*) AS n FROM {DATABASE}.item_sentiment_detail "
        f"GROUP BY item_id, window_bucket",
        max_rows=1000,
        cache_ttl=CACHE_TTL,
    ):
        bucket.setdefault(r["item_id"], {})[r["window_bucket"]] = int(r["n"])

    # 语种占比（快照 note 口径）：条目命中评论按 review_id 归属中/英主题明细
    lang_rows = hive.query(
        f"SELECT COUNT(*) AS total, "
        f"SUM(CASE WHEN i.review_id IN "
        f"  (SELECT review_id FROM {DATABASE}.topic_sentiment_detail) THEN 1 ELSE 0 END) AS zh, "
        f"SUM(CASE WHEN i.review_id IN "
        f"  (SELECT review_id FROM {DATABASE}.topic_sentiment_detail_en) THEN 1 ELSE 0 END) AS en "
        f"FROM {DATABASE}.item_sentiment_detail i",
        max_rows=10,
        cache_ttl=CACHE_TTL,
    )[0]
    total_rows = int(lang_rows["total"] or 0)
    zh_rows = int(lang_rows["zh"] or 0)
    en_rows = int(lang_rows["en"] or 0)

    items = []
    hit = 0
    for t in taxonomy:
        counts = sent.get(t["item_id"], {})
        buckets = bucket.get(t["item_id"], {})
        senti = {s: counts.get(s, 0) for s in SENTIMENTS}
        item_total = sum(senti.values())
        if item_total:
            hit += 1
        items.append({
            "item_id": t["item_id"],
            "title": t["title"],
            "title_en": t["title_en"] or "",
            "patch_id": t["patch_id"],
            "appid": t["appid"],
            "game": t["game"],
            "patch_name": t["patch_name"],
            "patch_title_zh": t["patch_title_zh"],
            "release_date": t["release_date"],
            "aspect": t["section"],
            "sentiment": senti,
            "total": item_total,
            "bucket": {
                "pre_14d": buckets.get("pre_14d", 0),
                "release_day": buckets.get("release_day", 0),
                "post_14d": buckets.get("post_14d", 0),
                "out_of_window": buckets.get("out_of_window", 0),
            },
        })

    note = f"条目情感统计以中文评论为主（{zh_rows:,} / {total_rows:,}），英文仅 {en_rows} 条，故不提供语种细分"
    return {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d"),
        "total_items": len(items),
        "hit_items": hit,
        "note": note,
        "items": items,
    }
