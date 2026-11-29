"""NLP 洞察：主题分布与条目情感，供 Agent 回答「玩家在讨论什么 / 反馈偏正面还是负面」。

数据来源是 Hive 的两张 NLP 表：

- `gr_nlp_item_sentiment_detail`（1,593 行）：`patch_id + item_id + aspect + sentiment + confidence`，
  一张跑完就够，直接全量落盘；
- `gr_nlp_topic_detail_zh`（53.5 万行）：评论级主题明细，按 `appid + aspect + sentiment` 预聚合成计数，
  构建时算一次，服务启动不碰 Hive。

产物是 `data_hive/nlp.json`，结构见 `build_payload()`。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

SENTIMENTS = ("positive", "neutral", "negative")
SENTIMENT_LABEL = {"positive": "正面", "neutral": "中性", "negative": "负面"}

# 条目情感表的 aspect 取值很少，直接给中文名；主题表的 name_zh 由数据自带
ASPECT_LABEL = {
    "content": "内容 / 玩法",
    "controls": "操作 / 手感",
    "level_design": "关卡 / 地图设计",
    "monetization": "商业化 / 收费",
    "multiplayer": "联机 / 服务器",
    "story": "剧情 / 叙事",
    "performance": "性能 / 优化 / BUG",
    "graphics": "画质 / 美术",
}


def aspect_label(aspect: str, name_zh: str | None = None) -> str:
    return (name_zh or "").strip() or ASPECT_LABEL.get(aspect, aspect or "其他")


def _bucket() -> dict[str, Any]:
    return {"positive": 0, "neutral": 0, "negative": 0, "total": 0, "_conf": 0.0}


def _merge(bucket: dict[str, Any], sentiment: str, count: int, conf: float = 0.0) -> None:
    if sentiment not in SENTIMENTS:
        sentiment = "neutral"
    bucket[sentiment] += count
    bucket["total"] += count
    bucket["_conf"] += conf * count


def _finish(bucket: dict[str, Any]) -> dict[str, Any]:
    total = bucket["total"] or 1
    out = {
        "positive": bucket["positive"], "neutral": bucket["neutral"],
        "negative": bucket["negative"], "total": bucket["total"],
        "negative_share": round(bucket["negative"] / total, 4),
        "positive_share": round(bucket["positive"] / total, 4),
    }
    if bucket["_conf"]:
        out["avg_confidence"] = round(bucket["_conf"] / bucket["total"], 3)
    return out


def build_payload(item_rows: Iterable[dict], topic_rows: Iterable[dict],
                  source: dict[str, str] | None = None) -> dict:
    """把两张表的行聚合成 nlp.json。

    item_rows：patch_id / item_id / aspect / sentiment / confidence
    topic_rows：appid / aspect / name_zh / sentiment / n（已按维度聚合过）
    """
    item_rows = list(item_rows)
    topic_rows = list(topic_rows)
    items: dict[str, dict[str, dict[str, dict]]] = {}
    for row in item_rows:
        patch_id = str(row.get("patch_id") or "").strip()
        item_id = str(row.get("item_id") or "").strip()
        if not patch_id or not item_id:
            continue
        aspect = str(row.get("aspect") or "other").strip() or "other"
        sentiment = str(row.get("sentiment") or "neutral").strip().lower()
        try:
            conf = float(row.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        bucket = items.setdefault(patch_id, {}).setdefault(item_id, {}).setdefault(aspect, _bucket())
        _merge(bucket, sentiment, 1, conf)

    compiled_items: dict[str, dict[str, dict]] = {}
    for patch_id, per_item in items.items():
        compiled_items[patch_id] = {}
        for item_id, aspects in per_item.items():
            compiled = {a: _finish(b) for a, b in aspects.items()}
            overall = _finish(_sum_buckets(aspects))
            compiled_items[patch_id][item_id] = {"aspects": compiled, "overall": overall}

    topics: dict[str, dict[str, dict]] = {}
    for row in topic_rows:
        appid = str(row.get("appid") or "").strip()
        aspect = str(row.get("aspect") or "other").strip() or "other"
        if not appid:
            continue
        sentiment = str(row.get("sentiment") or "neutral").strip().lower()
        try:
            count = int(row.get("n") or row.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        entry = topics.setdefault(appid, {}).setdefault(aspect, {
            "name_zh": aspect_label(aspect, row.get("name_zh")), **_bucket()})
        entry["name_zh"] = aspect_label(aspect, row.get("name_zh") or entry.get("name_zh"))
        _merge(entry, sentiment, count)

    compiled_topics = {
        appid: {a: {"name_zh": v.get("name_zh") or ASPECT_LABEL.get(a, a), **_finish(v)}
                for a, v in aspects.items()}
        for appid, aspects in topics.items()
    }
    return {
        "meta": {
            "item_rows": len(item_rows),
            "patches": len(compiled_items),
            "games": len(compiled_topics),
            "source": source or {},
        },
        "items": compiled_items,
        "topics": compiled_topics,
    }


def _sum_buckets(aspects: dict[str, dict]) -> dict[str, Any]:
    total = _bucket()
    for b in aspects.values():
        for key in ("positive", "neutral", "negative", "total", "_conf"):
            total[key] += b[key]
    return total


class NlpInsights:
    """读 nlp.json，给 Agent 提供两件事：这次更新的条目情感、这款游戏的主题分布。"""

    def __init__(self, data: dict | None = None) -> None:
        data = data or {}
        self.items: dict[str, dict[str, dict]] = data.get("items") or {}
        self.topics: dict[str, dict[str, dict]] = data.get("topics") or {}
        self.meta: dict = data.get("meta") or {}

    @classmethod
    def load(cls, path: str | Path) -> "NlpInsights":
        path = Path(path)
        if not path.exists():
            return cls({})
        try:
            return cls(json.loads(path.read_text("utf-8")))
        except json.JSONDecodeError:
            return cls({})

    @property
    def available(self) -> bool:
        return bool(self.items or self.topics)

    # ---- 条目情感 -----------------------------------------------------
    def item(self, patch_id: str, item_id: str) -> dict | None:
        return (self.items.get(patch_id) or {}).get(item_id)

    def patch_items(self, patch_id: str) -> dict[str, dict]:
        return dict(self.items.get(patch_id) or {})

    def patch_summary(self, patch_id: str, limit: int = 4) -> list[dict]:
        """把这次更新涉及的条目按「有情感标注的条数」排序，返回前 N 项。"""
        rows = []
        for item_id, data in self.patch_items(patch_id).items():
            overall = data.get("overall") or {}
            if not overall.get("total"):
                continue
            worst = max((data.get("aspects") or {}).items(),
                        key=lambda kv: (kv[1].get("negative") or 0, kv[1].get("total") or 0),
                        default=(None, {}))
            rows.append({
                "item_id": item_id,
                "total": overall["total"],
                "negative": overall["negative"],
                "positive": overall["positive"],
                "neutral": overall["neutral"],
                "negative_share": overall.get("negative_share", 0.0),
                "top_aspect": worst[0],
                "top_aspect_label": ASPECT_LABEL.get(worst[0], worst[0] or ""),
                "top_aspect_negative": (worst[1] or {}).get("negative", 0),
            })
        rows.sort(key=lambda r: (r["total"], r["negative"]), reverse=True)
        return rows[:limit]

    # ---- 游戏主题分布 -------------------------------------------------
    def game_topics(self, appid: str, limit: int = 5, sentiment: str | None = None) -> list[dict]:
        aspects = self.topics.get(str(appid)) or {}
        rows = []
        for aspect, data in aspects.items():
            if sentiment and sentiment in SENTIMENTS:
                count = data.get(sentiment) or 0
            else:
                count = data.get("total") or 0
            if count <= 0:
                continue
            rows.append({
                "aspect": aspect,
                "label": data.get("name_zh") or ASPECT_LABEL.get(aspect, aspect),
                "count": count,
                "total": data.get("total") or 0,
                "negative": data.get("negative") or 0,
                "positive": data.get("positive") or 0,
                "negative_share": data.get("negative_share") or 0.0,
            })
        rows.sort(key=lambda r: r["count"], reverse=True)
        return rows[:limit]
