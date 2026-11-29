"""NLP 洞察：主题分布与条目情感，供 Agent 回答「玩家在讨论什么 / 反馈偏正面还是负面」。

共享 Hive（`game_review_upload`）里三张相关表：

- `gr_nlp_item_sentiment_detail`（1,593 行）：带 `window_bucket`
  （`pre_14d` / `release_day` / `post_14d` / `out_of_window`），是**条目情感**，
  天然可以按版本窗口与阶段筛选；
- `gr_nlp_topic_detail_zh`（535,623 行）与 `gr_nlp_topic_detail_en`（1,120,567 行）：
  两套独立词表标注的**主题明细**，行数不同，必须按语言分开统计；
- 主题明细本身没有 `patch_id` / `window_bucket`，构建时按 `created_date` 落到
  26 个版本窗口，编译成 `topic_windows`，让主题统计也能按阶段取数。

产物是 `data_hive/nlp.json`。所有统计都带 `scope`（阶段 / 语言 / 是否含窗口外），
避免把「窗口外 759 条」当成「更新后」的反馈，也避免拿中文表冒充英文结果。
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

SENTIMENTS = ("positive", "neutral", "negative")
SENTIMENT_LABEL = {"positive": "正面", "neutral": "中性", "negative": "负面"}

WINDOW_BUCKETS = ("pre_14d", "release_day", "post_14d", "out_of_window")
IN_WINDOW_BUCKETS = ("pre_14d", "release_day", "post_14d")
PHASE_TO_BUCKET = {"before": "pre_14d", "release": "release_day", "after": "post_14d"}
WINDOW_LABEL = {
    "pre_14d": "更新前 14 天",
    "release_day": "发布当天",
    "post_14d": "更新后 14 天",
    "out_of_window": "窗口外",
}
LANGUAGES = ("chinese", "en")
LANG_LABEL = {"chinese": "中文（简中 + 繁中）", "en": "英文", "all": "中文 + 英文"}

# 11 类通用主题；主题表自带 name_zh 时优先用自带值
ASPECT_LABEL = {
    "content": "内容 / 玩法",
    "controls": "操作 / 手感 / 难度",
    "level_design": "关卡 / 地图设计",
    "monetization": "商业化 / 收费",
    "multiplayer": "联机 / 服务器",
    "story": "剧情 / 叙事",
    "performance": "性能 / 优化 / BUG",
    "graphics": "画质 / 美术",
    "cheating": "外挂 / 反作弊 / 公平",
    "audio": "音效 / 音乐",
    "community": "运营 / 社区 / 官方",
}

WINDOW_ALIASES = {
    "pre_14d": "pre_14d", "before": "pre_14d", "pre": "pre_14d", "更新前": "pre_14d",
    "release_day": "release_day", "release": "release_day", "发布当天": "release_day",
    "post_14d": "post_14d", "after": "post_14d", "post": "post_14d", "更新后": "post_14d",
    "out_of_window": "out_of_window", "outside": "out_of_window", "窗口外": "out_of_window",
}


def aspect_label(aspect: str, name_zh: str | None = None) -> str:
    return (name_zh or "").strip() or ASPECT_LABEL.get(aspect, aspect or "其他")


def normalize_window(value: Any) -> str:
    text = str(value or "").strip()
    return WINDOW_ALIASES.get(text, "out_of_window" if not text else text)


def normalize_language(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in ("en", "english", "英文", "英语"):
        return "en"
    if text in ("chinese", "zh", "中文", "汉语", "简中", "繁中"):
        return "chinese"
    return "all"


def phase_buckets(phases: Iterable[str] | None = None,
                  include_out_of_window: bool = False) -> list[str]:
    """把路由阶段映射成 window_bucket；未指定阶段时默认只看窗口内三段。"""
    picked: set[str] = set()
    for phase in phases or []:
        bucket = PHASE_TO_BUCKET.get(str(phase))
        if bucket:
            picked.add(bucket)
    if not picked:
        picked.update(IN_WINDOW_BUCKETS)
    if include_out_of_window:
        picked.add("out_of_window")
    return [b for b in WINDOW_BUCKETS if b in picked]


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
    if bucket.get("_conf"):
        out["avg_confidence"] = round(bucket["_conf"] / bucket["total"], 3)
    return out


def _sum_buckets(aspects: dict[str, dict]) -> dict[str, Any]:
    total = _bucket()
    for b in aspects.values():
        for key in ("positive", "neutral", "negative", "total", "_conf"):
            total[key] += b.get(key, 0)
    return total


def _merge_finished(target: dict[str, Any], source: dict[str, Any]) -> None:
    """把已 _finish 的聚合结果并进一个 _bucket 形态的累加器。"""
    for key in ("positive", "neutral", "negative", "total"):
        target[key] += int(source.get(key) or 0)


def compile_topic_windows(daily_rows: Iterable[dict],
                          patch_windows: Iterable[dict]) -> dict[str, dict]:
    """把「按日聚合的主题明细」按版本窗口归类成 {语言: {patch_id: {window: {aspect: 统计}}}}。

    Hive 侧只做 `GROUP BY appid, created_date, aspect, sentiment`（不带 JOIN，
    共享 Hive 拒绝了 JOIN 版本），日期 -> 窗口的映射在 Python 侧完成。
    一条日聚合行若同时落在同一 appid 的多个版本窗口里会被分别计入，口径在 meta 里注明。
    """
    by_app: dict[str, list[tuple[str, str, str, str]]] = {}
    for w in patch_windows or []:
        appid = str(w.get("appid") or "").strip()
        start = str(w.get("window_start") or "")[:10]
        end = str(w.get("window_end") or "")[:10]
        release = str(w.get("release_date") or "")[:10]
        patch_id = str(w.get("patch_id") or "").strip()
        if appid and start and end and release and patch_id:
            by_app.setdefault(appid, []).append((patch_id, start, end, release))

    raw: dict[str, dict[str, dict[str, dict[str, dict]]]] = {}
    for row in daily_rows or []:
        lang = normalize_language(row.get("language") or "chinese")
        if lang not in LANGUAGES:
            lang = "chinese"
        appid = str(row.get("appid") or "").strip()
        date = str(row.get("created_date") or "")[:10]
        aspect = str(row.get("aspect") or "other").strip() or "other"
        sentiment = str(row.get("sentiment") or "neutral").strip().lower()
        try:
            count = int(row.get("n") or row.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if not appid or not date or count <= 0:
            continue
        name_zh = row.get("name_zh")
        for patch_id, start, end, release in by_app.get(appid, []):
            if not (start <= date <= end):
                continue
            bucket = ("pre_14d" if date < release else
                      "release_day" if date == release else "post_14d")
            entry = (raw.setdefault(lang, {}).setdefault(patch_id, {})
                     .setdefault(bucket, {}).setdefault(aspect,
                                                       {"name_zh": aspect_label(aspect, name_zh),
                                                        **_bucket()}))
            entry["name_zh"] = aspect_label(aspect, name_zh or entry.get("name_zh"))
            _merge(entry, sentiment, count)

    compiled: dict[str, dict] = {}
    for lang, per_patch in raw.items():
        compiled[lang] = {}
        for patch_id, per_bucket in per_patch.items():
            compiled[lang][patch_id] = {
                bucket: {aspect: {"name_zh": v.get("name_zh") or ASPECT_LABEL.get(aspect, aspect),
                                  **_finish(v)}
                         for aspect, v in aspects.items()}
                for bucket, aspects in per_bucket.items()
            }
    return compiled


def build_payload(item_rows: Iterable[dict], topic_rows: Iterable[dict],
                  source: dict[str, str] | None = None,
                  topic_windows: dict | None = None) -> dict:
    """把三张表的行聚合成 nlp.json。

    item_rows：patch_id / item_id / aspect / sentiment / confidence / window_bucket
    topic_rows：appid / aspect / name_zh / sentiment / n / language（chinese | en）
    topic_windows：compile_topic_windows() 的产物，可缺省（旧构建产物兼容）
    """
    item_rows = list(item_rows or [])
    topic_rows = list(topic_rows or [])

    # ---- 条目情感：全量 + 按 window_bucket 分桶，二者都保留 ----
    items: dict[str, dict[str, dict]] = {}
    item_window_counts: Counter = Counter()
    for row in item_rows:
        patch_id = str(row.get("patch_id") or "").strip()
        item_id = str(row.get("item_id") or "").strip()
        if not patch_id or not item_id:
            continue
        aspect = str(row.get("aspect") or "other").strip() or "other"
        sentiment = str(row.get("sentiment") or "neutral").strip().lower()
        window = normalize_window(row.get("window_bucket"))
        if window not in WINDOW_BUCKETS:
            window = "out_of_window"
        try:
            conf = float(row.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        node = items.setdefault(patch_id, {}).setdefault(item_id, {"aspects": {}, "by_window": {}})
        _merge(node["aspects"].setdefault(aspect, _bucket()), sentiment, 1, conf)
        win_node = node["by_window"].setdefault(window, {"aspects": {}})
        _merge(win_node["aspects"].setdefault(aspect, _bucket()), sentiment, 1, conf)
        item_window_counts[window] += 1

    compiled_items: dict[str, dict[str, dict]] = {}
    for patch_id, per_item in items.items():
        compiled_items[patch_id] = {}
        for item_id, node in per_item.items():
            by_window = {}
            for window, win_node in node["by_window"].items():
                win_aspects = win_node["aspects"]
                by_window[window] = {
                    "aspects": {a: _finish(b) for a, b in win_aspects.items()},
                    "overall": _finish(_sum_buckets(win_aspects)),
                }
            compiled_items[patch_id][item_id] = {
                "aspects": {a: _finish(b) for a, b in node["aspects"].items()},
                "overall": _finish(_sum_buckets(node["aspects"])),
                "by_window": by_window,
            }

    # ---- 主题分布：按语言分开，禁止中文表冒充英文结果 ----
    topics: dict[str, dict[str, dict[str, dict]]] = {lang: {} for lang in LANGUAGES}
    topic_lang_rows: Counter = Counter()
    for row in topic_rows:
        lang = normalize_language(row.get("language") or "chinese")
        if lang not in LANGUAGES:
            lang = "chinese"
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
        name_zh = row.get("name_zh")
        entry = topics[lang].setdefault(appid, {}).setdefault(aspect, {
            "name_zh": aspect_label(aspect, name_zh), **_bucket()})
        entry["name_zh"] = aspect_label(aspect, name_zh or entry.get("name_zh"))
        _merge(entry, sentiment, count)
        topic_lang_rows[lang] += count

    compiled_topics = {
        lang: {
            appid: {a: {"name_zh": v.get("name_zh") or ASPECT_LABEL.get(a, a), **_finish(v)}
                    for a, v in aspects.items()}
            for appid, aspects in per_game.items()
        }
        for lang, per_game in topics.items()
    }

    games = {appid for per_game in compiled_topics.values() for appid in per_game}
    topic_windows = topic_windows or {}
    return {
        "meta": {
            "item_rows": len(item_rows),
            "patches": len(compiled_items),
            "games": len(games),
            "source": source or {},
            "window_buckets": list(WINDOW_BUCKETS),
            "item_rows_by_window": {b: int(item_window_counts.get(b, 0)) for b in WINDOW_BUCKETS},
            # 上游是否真的给了 window_bucket：False 时按旧产物处理，不能假装分了阶段
            "has_window_buckets": any(item_window_counts.get(b, 0) for b in IN_WINDOW_BUCKETS),
            "topic_rows_by_language": {lang: int(topic_lang_rows.get(lang, 0)) for lang in LANGUAGES},
            "topic_window_patches": {lang: len(per_patch)
                                     for lang, per_patch in topic_windows.items()},
            "scope_notes": [
                "条目情感按 window_bucket 分阶段统计，默认排除 out_of_window",
                "中文/英文主题明细是两套独立词表，按语言分别统计，不可混用",
                "主题窗口统计按 created_date 归入版本窗口，一条日聚合行可归入多个版本窗口",
            ],
        },
        "items": compiled_items,
        "topics": compiled_topics,
        "topic_windows": topic_windows,
    }


class NlpInsights:
    """读 nlp.json，给 Agent 提供按阶段 / 语言筛选的条目情感与主题分布。"""

    def __init__(self, data: dict | None = None) -> None:
        data = data or {}
        self.items: dict[str, dict[str, dict]] = data.get("items") or {}
        self.topic_windows: dict = data.get("topic_windows") or {}
        topics = data.get("topics") or {}
        # 兼容旧产物：旧版 topics 直接是 {appid: {aspect: ...}}（只有中文）
        if any(key in topics for key in LANGUAGES):
            self.topics_by_lang = {lang: dict(topics.get(lang) or {}) for lang in LANGUAGES}
        else:
            self.topics_by_lang = {"chinese": dict(topics), "en": {}}
        self.topics = self.topics_by_lang["chinese"]  # 兼容旧属性
        self.meta: dict = data.get("meta") or {}
        # 旧产物没有 has_window_buckets 标记，按「无法按阶段筛选」处理
        self.has_window_buckets = bool(self.meta.get("has_window_buckets"))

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
        return bool(self.items or any(self.topics_by_lang.values()) or self.topic_windows)

    # ---- 条目情感 -----------------------------------------------------
    def item(self, patch_id: str, item_id: str) -> dict | None:
        return (self.items.get(patch_id) or {}).get(item_id)

    def patch_items(self, patch_id: str) -> dict[str, dict]:
        return dict(self.items.get(patch_id) or {})

    def patch_out_of_window_rows(self, patch_id: str) -> int:
        """该版本全部改动的窗口外明细合计（不受 patch_summary 的 limit 影响）。"""
        return sum(
            int((((data.get("by_window") or {}).get("out_of_window") or {})
                 .get("overall") or {}).get("total") or 0)
            for data in self.patch_items(patch_id).values()
        )

    def patch_summary(self, patch_id: str, limit: int = 4,
                      phases: Iterable[str] | None = None,
                      include_out_of_window: bool = False) -> list[dict]:
        """把这次更新涉及的条目按「所选阶段内有情感标注的条数」排序，返回前 N 项。

        没指定阶段时只看窗口内三段（pre_14d / release_day / post_14d），
        窗口外明细不再被当成「更新后」的反馈混进来。
        """
        buckets = phase_buckets(phases, include_out_of_window)
        rows = []
        for item_id, data in self.patch_items(patch_id).items():
            by_window = data.get("by_window") or {}
            legacy = False
            excluded = int((((by_window.get("out_of_window") or {}).get("overall") or {})
                            .get("total") or 0)) if by_window else 0
            if by_window and self.has_window_buckets:
                # 严格按 window_bucket 筛选：该阶段没有明细的条目就是 0 条，
                # 绝不能拿窗口外明细补进来（星露谷 1.5 窗口外有 759 条）。
                merged: dict[str, dict] = {}
                for bucket in buckets:
                    for aspect, value in ((by_window.get(bucket) or {}).get("aspects") or {}).items():
                        _merge_finished(merged.setdefault(aspect, _bucket()), value)
                overall = _finish(_sum_buckets(merged)) if merged else _finish(_bucket())
                worst = max(merged.items(),
                            key=lambda kv: (kv[1].get("negative", 0), kv[1].get("total", 0)),
                            default=(None, {}))
            else:
                # 旧产物 / 上游完全没给 window_bucket：无法按阶段筛，退回全量并标注 legacy
                legacy = True
                aspects = data.get("aspects") or {}
                overall = data.get("overall") or {}
                worst = max(aspects.items(),
                            key=lambda kv: (kv[1].get("negative", 0), kv[1].get("total", 0)),
                            default=(None, {}))
            if not overall.get("total"):
                continue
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
                "windows": list(buckets),
                "excluded_out_of_window": excluded,
                "legacy": legacy,
            })
        rows.sort(key=lambda r: (r["total"], r["negative"]), reverse=True)
        return rows[:limit]

    # ---- 游戏/版本主题分布 -------------------------------------------
    def game_topics(self, appid: str, limit: int = 5, sentiment: str | None = None,
                    language: str | None = None, patch_id: str | None = None,
                    phases: Iterable[str] | None = None) -> list[dict]:
        """主题分布：按语言筛选；给了 patch_id + 阶段时优先用版本窗口数据。"""
        lang = normalize_language(language)
        buckets = phase_buckets(phases, False)
        if patch_id and buckets and self.topic_windows:
            rows = self._window_topic_rows(patch_id, lang, buckets, sentiment)
            window_scope = "patch_window"
        else:
            rows = self._full_topic_rows(str(appid), lang, sentiment)
            window_scope = "game_full_timeline"
        rows.sort(key=lambda r: r["count"], reverse=True)
        out = rows[:limit]
        for row in out:
            row["language"] = lang
            row["language_label"] = LANG_LABEL[lang]
            row["window_scope"] = window_scope
            row["window_buckets"] = list(buckets)
        return out

    def _full_topic_rows(self, appid: str, lang: str, sentiment: str | None) -> list[dict]:
        langs = LANGUAGES if lang == "all" else (lang,)
        merged: dict[str, dict] = {}
        for one in langs:
            for aspect, data in (self.topics_by_lang.get(one, {}).get(appid) or {}).items():
                entry = merged.setdefault(aspect, {
                    "name_zh": data.get("name_zh"), "positive": 0, "neutral": 0,
                    "negative": 0, "total": 0})
                _merge_finished(entry, data)
        return self._topic_rows_from(merged, sentiment)

    def _window_topic_rows(self, patch_id: str, lang: str, buckets: list[str],
                           sentiment: str | None) -> list[dict]:
        langs = LANGUAGES if lang == "all" else (lang,)
        merged: dict[str, dict] = {}
        for one in langs:
            per_bucket = (self.topic_windows.get(one) or {}).get(patch_id) or {}
            for bucket in buckets:
                for aspect, data in (per_bucket.get(bucket) or {}).items():
                    entry = merged.setdefault(aspect, {
                        "name_zh": data.get("name_zh"), "positive": 0, "neutral": 0,
                        "negative": 0, "total": 0})
                    _merge_finished(entry, data)
        return self._topic_rows_from(merged, sentiment)

    @staticmethod
    def _topic_rows_from(merged: dict[str, dict], sentiment: str | None) -> list[dict]:
        rows = []
        for aspect, data in merged.items():
            total = int(data.get("total") or 0)
            count = int(data.get(sentiment) or 0) if sentiment in SENTIMENTS else total
            if count <= 0:
                continue
            rows.append({
                "aspect": aspect,
                "label": data.get("name_zh") or ASPECT_LABEL.get(aspect, aspect),
                "count": count,
                "total": total,
                "negative": int(data.get("negative") or 0),
                "positive": int(data.get("positive") or 0),
                "negative_share": round(int(data.get("negative") or 0) / (total or 1), 4),
            })
        return rows

    def aspect_change(self, patch_id: str, limit: int = 6,
                      language: str | None = None,
                      direction: str = "increase") -> list[dict]:
        """主题变化问答：按选定语种，用 ``topic_windows`` 对比更新前 / 更新后的负面标签数。

        审查第二轮意见 #1：之前用条目情感明细（``items``）统计变化，而那张表没有语种列，
        导致中文 / 英文提问都拿到同一份「内容/玩法 0→1」。主题明细才是按中英分表的，
        所以这里必须走 ``topic_windows`` 且按 ``language`` 取数。
        ``direction`` 支持「减少 / 下降」类提问（按 delta 升序而不是降序）。
        """
        lang = normalize_language(language)
        langs = LANGUAGES if lang == "all" else (lang,)
        legacy = not self.topic_windows
        if legacy:
            # 旧产物 / 本地 data/ 没有版本窗口主题：退回条目情感，但如实标注统计范围
            before = self._aspect_counts_from_items(patch_id, ["pre_14d"])
            after = self._aspect_counts_from_items(patch_id, ["post_14d"])
        else:
            before = self._window_aspect_counts(patch_id, ("pre_14d",), langs)
            after = self._window_aspect_counts(patch_id, ("post_14d",), langs)
        rows = []
        for aspect in set(before) | set(after):
            b, a = before.get(aspect, {}), after.get(aspect, {})
            b_neg, a_neg = int(b.get("negative") or 0), int(a.get("negative") or 0)
            b_total, a_total = int(b.get("total") or 0), int(a.get("total") or 0)
            rows.append({
                "aspect": aspect,
                "label": b.get("label") or a.get("label") or ASPECT_LABEL.get(aspect, aspect),
                "before_total": b_total, "before_negative": b_neg,
                "after_total": a_total, "after_negative": a_neg,
                "delta_negative": a_neg - b_neg,
                "before_negative_share": round(b_neg / (b_total or 1), 4),
                "after_negative_share": round(a_neg / (a_total or 1), 4),
                "language": "unspecified" if legacy else lang,
                "source": "item_sentiment_legacy" if legacy else "topic_windows",
            })
        if direction == "decrease":
            rows.sort(key=lambda r: (r["delta_negative"], -r["after_negative"]))
        else:
            rows.sort(key=lambda r: (r["delta_negative"], r["after_negative"]), reverse=True)
        return rows[:limit]

    def _window_aspect_counts(self, patch_id: str, buckets: tuple[str, ...],
                              langs: tuple[str, ...]) -> dict[str, dict]:
        """按语种累加版本窗口主题明细（topic_windows[lang][patch][bucket][aspect]）。"""
        out: dict[str, dict] = {}
        for one in langs:
            per_bucket = (self.topic_windows.get(one) or {}).get(patch_id) or {}
            for bucket in buckets:
                for aspect, value in (per_bucket.get(bucket) or {}).items():
                    entry = out.setdefault(aspect, {
                        "label": value.get("name_zh") or ASPECT_LABEL.get(aspect, aspect),
                        "positive": 0, "neutral": 0, "negative": 0, "total": 0})
                    _merge_finished(entry, value)
        return out

    def _aspect_counts_from_items(self, patch_id: str, buckets: list[str]) -> dict[str, dict]:
        """旧产物回退：条目情感明细没有语种列，仅用于兼容，不作为按语种统计口径。"""
        out: dict[str, dict] = {}
        for data in self.patch_items(patch_id).values():
            by_window = data.get("by_window") or {}
            for bucket in buckets:
                for aspect, value in ((by_window.get(bucket) or {}).get("aspects") or {}).items():
                    entry = out.setdefault(aspect, {
                        "label": ASPECT_LABEL.get(aspect, aspect),
                        "positive": 0, "neutral": 0, "negative": 0, "total": 0})
                    _merge_finished(entry, value)
        return out

    def scope(self, language: str, phases: Iterable[str] | None,
              include_out_of_window: bool = False) -> dict:
        """给回答与 topic_stats 用的统计范围说明。"""
        buckets = phase_buckets(phases, include_out_of_window)
        lang = normalize_language(language)
        return {
            "language": lang,
            "language_label": LANG_LABEL[lang],
            "phases": [p for p, b in PHASE_TO_BUCKET.items() if b in buckets],
            "window_buckets": buckets,
            "window_labels": [WINDOW_LABEL[b] for b in buckets],
            "include_out_of_window": "out_of_window" in buckets,
        }


# main 的 topic_stats.json 契约（src/retrieval.py::KnowledgeBase.topic_stats /
# src/agent.py::_answer_topics）：rows 是「patch_id + language + phase +
# aspect + name + sentiment + count」的扁平明细，language 为 chinese / en，
# phase 为 before / release / after。Hive 构建流程把这个格式一并产出，
# 这样 main 的问答入口拿到 data_hive/ 也能直接工作，不会报 unsupported。
MAIN_PHASES = ("before", "release", "after")
MAIN_PHASE_TO_BUCKET = {"before": "pre_14d", "release": "release_day", "after": "post_14d"}
BUCKET_TO_MAIN_PHASE = {v: k for k, v in MAIN_PHASE_TO_BUCKET.items()}


def build_topic_stats(topic_windows: dict, source: dict | None = None) -> dict:
    """把 ``topic_windows`` 转成 main 兼容的 ``topic_stats.json``。

    审查第二轮意见 #3：main 的主题问答入口读 ``topic_stats.json``，而 Hive
    构建只产 ``nlp.json``，合并后主题问答会返回 unsupported。这里把同一份
    按语种 / 版本窗口聚合的结果同时发布成 main 的行式格式。
    """
    rows: list[dict] = []
    langs_seen: set[str] = set()
    for lang in LANGUAGES:
        per_patch = topic_windows.get(lang) or {}
        if not per_patch:
            continue
        langs_seen.add(lang)
        for patch_id, per_bucket in per_patch.items():
            for bucket, aspects in per_bucket.items():
                phase = BUCKET_TO_MAIN_PHASE.get(bucket)
                if phase is None:  # 窗口外明细不进 main 的前后对比口径
                    continue
                for aspect, value in aspects.items():
                    name = value.get("name_zh") or ASPECT_LABEL.get(aspect, aspect)
                    for sentiment in SENTIMENTS:
                        count = int(value.get(sentiment) or 0)
                        if count <= 0:
                            continue
                        rows.append({
                            "patch_id": patch_id, "language": lang, "phase": phase,
                            "aspect": aspect, "name": name,
                            "sentiment": sentiment, "count": count,
                        })
    rows.sort(key=lambda r: (r["patch_id"], r["language"],
                             MAIN_PHASES.index(r["phase"]), r["aspect"], r["sentiment"]))
    sources = {lang: (f"Hive NLP 主题明细（{lang}）："
                      + ("gr_nlp_topic_detail_zh" if lang == "chinese"
                         else "gr_nlp_topic_detail_en"))
               for lang in langs_seen}
    return {
        "method": "hive_window",
        "sources": sources,
        "rows": rows,
        "meta": {
            "source": source or {},
            "languages": sorted(langs_seen),
            "phases": list(MAIN_PHASES),
            "row_count": len(rows),
            "scope_notes": [
                "按 created_date 归入版本窗口，中文 / 英文为两套独立词表",
                "phase=before/release/after 对应更新前 14 天 / 发布当天 / 更新后 14 天",
                "窗口外明细不纳入前后对比",
            ],
        },
    }


def topic_windows_from_topic_stats(payload: dict) -> dict:
    """把 main 的 ``topic_stats.json`` 反解成本模块的 ``topic_windows``。

    用于 ``data/`` 这类只有 main 产物、没有 ``nlp.json`` 的目录，
    让本地索引也能走同一套主题问答。
    """
    raw: dict[str, dict[str, dict[str, dict[str, dict]]]] = {}
    for row in payload.get("rows") or []:
        lang = normalize_language(row.get("language"))
        if lang not in LANGUAGES:
            continue
        bucket = MAIN_PHASE_TO_BUCKET.get(str(row.get("phase") or ""))
        if bucket is None:
            continue
        patch_id = str(row.get("patch_id") or "").strip()
        aspect = str(row.get("aspect") or "other").strip() or "other"
        sentiment = str(row.get("sentiment") or "neutral").lower()
        try:
            count = int(row.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if not patch_id or count <= 0:
            continue
        entry = (raw.setdefault(lang, {}).setdefault(patch_id, {})
                 .setdefault(bucket, {}).setdefault(aspect,
                                                    {"name_zh": row.get("name")
                                                     or ASPECT_LABEL.get(aspect, aspect),
                                                     **_bucket()}))
        entry["name_zh"] = aspect_label(aspect, row.get("name") or entry.get("name_zh"))
        _merge(entry, sentiment, count)
    return {
        lang: {
            patch_id: {
                bucket: {aspect: {"name_zh": v.get("name_zh") or ASPECT_LABEL.get(aspect, aspect),
                                  **_finish(v)}
                         for aspect, v in aspects.items()}
                for bucket, aspects in per_bucket.items()
            }
            for patch_id, per_bucket in per_patch.items()
        }
        for lang, per_patch in raw.items()
    }
