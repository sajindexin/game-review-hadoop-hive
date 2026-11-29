"""版本目录、更新统计、评测列表和复核引文的 Hive 查询。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import json
import re
from threading import Lock
from urllib.parse import parse_qs

from .common import ApiError


ROUTE = re.compile(
    r"/api/versions(?:/([A-Za-z0-9][A-Za-z0-9_-]{0,95})(?:/(changes|stats|evidence|reviews|page))?)?/?"
)
ITEM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
LANGUAGE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")
PHASES = ("before", "release", "after")
BASE_FILTER = "appid = %s AND patch_id = %s"
DATABASE = "hadoop_delivery"
CACHE_TTL = 60
PAGE_CACHE_TTL = 300
PAGE_LANGUAGES = ("all", "chinese", "en")
_PAGE_READ_LOCK = Lock()
QUERY_KEYS = {
    "catalog": {"appid"},
    "changes": {"appid", "item_id"},
    "stats": {"appid", "language_group"},
    "page": {"appid"},
    "reviews": {"appid", "language_group", "phase", "verdict", "limit", "offset"},
    "evidence": {"appid", "item_id", "language_group", "phase", "limit", "offset"},
}
VERSION_COLUMNS = (
    "appid, patch_id, game, patch_name, title_zh, platform, release_date, "
    "date_precision, window_start, window_end, source_url, changelog_url, "
    "steam_news_gid, steam_announcement_url, steam_announcement_utc, selection_note"
)
COMPARISON_COLUMNS = (
    "appid, patch_id, language_group, before_reviews, before_recommended, before_rate, "
    "release_reviews, release_recommended, release_rate, after_reviews, after_recommended, "
    "after_rate, change_percentage_points"
)
ITEM_COLUMNS = (
    "appid, patch_id, item_id, title, title_en, section, description, "
    "source_url, aliases_zh, aliases_en, annotation_note"
)
DAILY_COLUMNS = "utc_date, day_offset, reviews, recommended, recommendation_rate, edited_after_window"
EVIDENCE_COLUMNS = (
    "appid, patch_id, item_id, item_title, review_id, language_std, phase, "
    "created_ts, updated_ts, voted_up, day_offset, edited_after_window, "
    "before_review_edited_after_release, evidence, verification, source_url, steam_review_url"
)


def _query_parameters(query: str, endpoint: str) -> dict[str, str]:
    try:
        parsed = parse_qs(query, keep_blank_values=True, max_num_fields=10)
    except ValueError as exc:
        raise ApiError(400, "invalid_request", "请求参数不支持、重复或缺值") from exc
    for name, values in parsed.items():
        if name not in QUERY_KEYS[endpoint] or len(values) != 1 or not values[0]:
            raise ApiError(400, "invalid_request", "请求参数不支持、重复或缺值")
    return {name: values[0] for name, values in parsed.items()}


def _number(params: dict[str, str], name: str, minimum: int, maximum: int, default=None):
    if name not in params:
        return default
    value = params[name]
    if not re.fullmatch(r"[0-9]{1,10}", value) or not minimum <= int(value) <= maximum:
        raise ApiError(400, "invalid_request", f"{name} 必须是 {minimum} 到 {maximum} 之间的整数")
    return int(value)


def _json_value(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _string_array(value) -> list[str]:
    if value is None:
        return []
    # HiveServer2 serializes ARRAY columns as JSON-encoded strings over Thrift.
    return json.loads(value) if isinstance(value, str) else value


def _valid_at_phase_end(row: dict, phase: str) -> bool:
    if phase == "before":
        return not row["before_review_edited_after_release"]
    if phase == "after":
        return not row["edited_after_window"]
    if phase == "release" and row["updated_ts"]:
        return row["updated_ts"] // 86400 <= row["created_ts"] // 86400
    return True


def _ordered_quotes(rows: list[dict]) -> list[dict]:
    for row in rows:
        if row["phase"] == "release_day":
            row["phase"] = "release"
    return sorted(rows, key=lambda row: (row["day_offset"], row["review_id"], row["item_id"]))


def _page_statistics(daily: list[dict], language: str) -> dict:
    daily = sorted(daily, key=lambda row: row["day_offset"])
    if [row["day_offset"] for row in daily] != list(range(-14, 15)):
        raise ApiError(503, "version_data_incomplete", f"Hive 的 {language} 逐日统计缺少日期")

    phases = {phase: {"reviews": 0, "recommended": 0} for phase in PHASES}
    for row in daily:
        offset = row["day_offset"]
        if offset < 0:
            phase = "before"
        elif offset > 0:
            phase = "after"
        else:
            phase = "release"
        phases[phase]["reviews"] += row["reviews"]
        phases[phase]["recommended"] += row["recommended"]
    for phase in phases.values():
        phase["rate"] = phase["recommended"] / phase["reviews"] if phase["reviews"] else None
    before, after = phases["before"]["rate"], phases["after"]["rate"]
    return {
        "daily": daily,
        "phases": phases,
        "change_percentage_points": (after - before) * 100 if before is not None and after is not None else None,
    }


class VersionAPI:
    """通过项目公共客户端读取已验收的版本分析表。"""

    def __init__(self, get_client):
        self.get_client = get_client

    def get(self, path: str, query: str) -> dict:
        route = ROUTE.fullmatch(path)
        if route is None:
            raise ApiError(404, "not_found", "版本接口不存在")
        patch_id, action = route.groups()
        params = _query_parameters(query, action or "catalog")
        appid = _number(params, "appid", 1, 2147483647)
        if action == "page":
            return self._page(patch_id, appid)
        item_id = params.get("item_id")
        language = params.get("language_group", "all")
        phase = params.get("phase", "all")
        limit = _number(params, "limit", 1, 500, 100)
        offset = _number(params, "offset", 0, 2147483647, 0)
        if item_id is not None and not ITEM_ID.fullmatch(item_id):
            raise ApiError(400, "invalid_request", "item_id 格式不正确")
        if not LANGUAGE.fullmatch(language):
            raise ApiError(400, "invalid_request", "language_group 格式不正确")
        if phase not in ("all", *PHASES):
            raise ApiError(400, "invalid_request", "phase 应为 all、before、release 或 after")

        if action == "reviews":
            verdict = params.get("verdict", "all")
            if verdict not in ("all", "up", "down"):
                raise ApiError(400, "invalid_request", "verdict 应为 all、up 或 down")
            return self._reviews(appid, patch_id, phase, language, verdict, limit, offset)

        versions = self._versions(appid, patch_id)
        if patch_id is None:
            return {"source": "hive", "versions": versions}
        if not versions:
            raise ApiError(404, "version_not_found", "版本不存在")
        version = versions[0]
        key = (version["appid"], patch_id)
        if action is None:
            return {"source": "hive", "version": version}
        if action == "changes" or item_id is not None:
            changes = self._changes(key, item_id)
            if item_id is not None and not changes:
                raise ApiError(404, "item_not_found", "改动条目不属于所选版本")
            if action == "changes":
                return {"source": "hive", "version": version, "changes": changes}
        if action == "stats":
            return self._stats(version, key, language)
        return self._evidence(version, key, item_id, phase, language, limit, offset)

    def _rows(
        self, table: str, columns: str, where: str = "", params=(), *,
        database: str = DATABASE, cache_ttl: int = CACHE_TTL,
    ) -> list[dict]:
        fields = [name.strip() for name in columns.split(",")]
        projection = ", ".join(f"{name} AS {name}" for name in fields)
        sql = f"SELECT {projection} FROM {database}.{table}"
        if where:
            sql += " WHERE " + where
        rows = self.get_client().query(sql, params or None, cache_ttl=cache_ttl)
        return [{name: _json_value(value) for name, value in row.items()} for row in rows]

    def _page(self, patch_id: str, appid: int | None) -> dict:
        # The version catalog is small. Reuse the same cached Hive queries across all detail
        # pages, with at most two simultaneous reads on a cold cache.
        with _PAGE_READ_LOCK:
            catalog = self._rows("patches", VERSION_COLUMNS, cache_ttl=PAGE_CACHE_TTL)
            candidates = [
                row for row in catalog
                if (appid is None or appid == row["appid"])
                and (patch_id == "latest" or row["patch_id"] == patch_id)
            ]
            if not candidates:
                raise ApiError(404, "version_not_found", "版本不存在")
            version = max(candidates, key=lambda row: (row.get("release_date") or "", row["patch_id"]))
            patch_id = version["patch_id"]
            with ThreadPoolExecutor(max_workers=2) as pool:
                # Each language result fits the public client's 1,000-row cache limit.
                daily_tasks = {
                    language: pool.submit(
                        self._rows, "patch_daily", f"appid, patch_id, {DAILY_COLUMNS}",
                        "language_group = %s", (language,), cache_ttl=PAGE_CACHE_TTL,
                    )
                    for language in PAGE_LANGUAGES
                }
                items_task = pool.submit(self._rows, "patch_items", ITEM_COLUMNS, cache_ttl=PAGE_CACHE_TTL)
                mentions_task = pool.submit(
                    self._rows, "item_patch_summary", "patch_id, item_id, pre_14d, release_day, post_14d",
                    database="nlp_topic", cache_ttl=PAGE_CACHE_TTL,
                )
                quotes_task = pool.submit(self._rows, "verified_quotes", EVIDENCE_COLUMNS, cache_ttl=PAGE_CACHE_TTL)
                daily = {language: task.result() for language, task in daily_tasks.items()}
                items, mentions, quotes = items_task.result(), mentions_task.result(), quotes_task.result()

        def in_version(row):
            return (row["appid"], row["patch_id"]) == (version["appid"], patch_id)

        statistics = {
            language: _page_statistics([row for row in rows if in_version(row)], language)
            for language, rows in daily.items()
        }
        window_mentions = {
            row["item_id"]: sum(row[phase] or 0 for phase in ("pre_14d", "release_day", "post_14d"))
            for row in mentions if row["patch_id"] == patch_id
        }
        changes = self._prepare_changes([row for row in items if in_version(row)])
        for item in changes:
            item["mentions"] = window_mentions.get(item["item_id"], 0)
        return {
            "source": "hive",
            "version": version,
            "game_version_count": sum(row["appid"] == version["appid"] for row in catalog),
            "statistics": statistics,
            "changes": changes,
            "quotes": _ordered_quotes([row for row in quotes if in_version(row)]),
        }

    def _versions(self, appid: int | None, patch_id: str | None) -> list[dict]:
        filters = []
        params = []
        if appid is not None:
            filters.append("appid = %s")
            params.append(appid)
        if patch_id is not None:
            filters.append("patch_id = %s")
            params.append(patch_id)
        versions = self._rows("patches", VERSION_COLUMNS, " AND ".join(filters), tuple(params))
        if not versions:
            return []
        rows = self._rows(
            "patch_comparison", COMPARISON_COLUMNS,
            " AND ".join([*filters, "language_group = %s"]), (*params, "all"),
        )
        summaries = {(row["appid"], row["patch_id"]): row for row in rows}
        for version in versions:
            version["summary"] = summaries.get((version["appid"], version["patch_id"]))
        return sorted(versions, key=lambda row: (row["release_date"] or "", row["patch_id"]), reverse=True)

    def _changes(self, key: tuple, item_id: str | None) -> list[dict]:
        where, params = (BASE_FILTER, key) if item_id is None else (
            BASE_FILTER + " AND item_id = %s", (*key, item_id),
        )
        return self._prepare_changes(self._rows("patch_items", ITEM_COLUMNS, where, params))

    @staticmethod
    def _prepare_changes(changes: list[dict]) -> list[dict]:
        for item in changes:
            item["aliases_zh"] = _string_array(item["aliases_zh"])
            item["aliases_en"] = _string_array(item["aliases_en"])
        return sorted(changes, key=lambda item: item["item_id"])

    def _stats(self, version: dict, key: tuple, language: str) -> dict:
        comparisons = self._rows("patch_comparison", COMPARISON_COLUMNS, BASE_FILTER, key)
        by_language = {row["language_group"]: row for row in comparisons}
        if language not in by_language:
            raise ApiError(404, "language_group_not_found", "该版本没有此语种组的统计")
        where = BASE_FILTER + " AND language_group = %s"
        params = (*key, language)
        daily = self._rows(
            "patch_daily",
            DAILY_COLUMNS,
            where, params,
        )
        phases = self._rows(
            "patch_phase",
            "phase, window_days, covered_days, reviews, recommended, recommendation_rate, edited_after_window",
            where, params,
        )
        return {
            "source": "hive",
            "version": version,
            "language_group": language,
            "available_language_groups": sorted(by_language),
            "daily": sorted(daily, key=lambda row: row["day_offset"]),
            "phases": sorted(phases, key=lambda row: PHASES.index(row["phase"])),
            "comparison": by_language[language],
        }

    def _evidence(self, version, key, item_id, phase, language, limit, offset) -> dict:
        filters = [BASE_FILTER]
        params = list(key)
        if item_id is not None:
            filters.append("item_id = %s")
            params.append(item_id)
        if phase != "all":
            filters.append("phase = %s")
            params.append("release_day" if phase == "release" else phase)
        if language == "chinese":
            filters.append("language_std IN (%s, %s)")
            params.extend(("zh-Hans", "zh-Hant"))
        elif language != "all":
            filters.append("language_std = %s")
            params.append(language)

        rows = self._rows("verified_quotes", EVIDENCE_COLUMNS, " AND ".join(filters), tuple(params))
        quotes = _ordered_quotes([row for row in rows if _valid_at_phase_end(row, phase)])
        return {
            "source": "hive", "version": version, "phase": phase, "language_group": language,
            "available": len(quotes), "offset": offset, "limit": limit, "quotes": quotes[offset:offset + limit],
        }

    def _reviews(self, appid, patch_id, phase, language, verdict, limit, offset) -> dict:
        filters = ["patch_id = %s"]
        params = [patch_id]
        if appid is not None:
            filters.append("appid = %s")
            params.append(appid)
        versions = self._rows(
            "patches", VERSION_COLUMNS, " AND ".join(filters), tuple(params),
        )
        if not versions:
            raise ApiError(404, "version_not_found", "版本不存在")
        version = versions[0]

        # 版本目录以 UTC 自然日为单位，window_end 包含整天。
        epoch = date(1970, 1, 1)
        start = (date.fromisoformat(version["window_start"]) - epoch).days * 86400
        release = (date.fromisoformat(version["release_date"]) - epoch).days * 86400
        end = (date.fromisoformat(version["window_end"]) - epoch).days * 86400 + 86400
        phase_bounds = {
            "all": (start, end),
            "before": (start, release),
            "release": (release, release + 86400),
            "after": (release + 86400, end),
        }
        lower, upper = phase_bounds[phase]
        filters = ["appid = %s", "created_ts >= %s", "created_ts < %s"]
        params = [str(version["appid"]), lower, upper]
        if language == "chinese":
            filters.append("language_std IN (%s, %s)")
            params.extend(("zh-Hans", "zh-Hant"))
        elif language != "all":
            filters.append("language_std = %s")
            params.append(language)
        if verdict != "all":
            filters.append("voted_up = %s")
            params.append(verdict == "up")
        sql = (
            "SELECT review_id AS review_id, steamid AS steamid, language_std AS language, "
            "review_text AS text, created_ts AS created_ts, created_at AS created_at, "
            "voted_up AS voted_up, votes_up AS votes_up, votes_funny AS votes_funny, "
            "playtime_hours AS playtime_hours FROM game_reviews.reviews_v1 WHERE "
            + " AND ".join(filters)
            + " ORDER BY created_ts DESC, review_id DESC LIMIT %s OFFSET %s"
        )
        # 多取一行判断是否还有下一页，避免每次翻页再执行一次全窗口 COUNT。
        rows = self.get_client().query(sql, (*params, limit + 1, offset), max_rows=limit + 1)
        reviews = []
        for row in rows[:limit]:
            timestamp = row["created_ts"]
            review = {name: _json_value(value) for name, value in row.items() if name != "steamid"}
            review["phase"] = (
                "before" if timestamp < release else "release" if timestamp < release + 86400 else "after"
            )
            steamid = row["steamid"]
            review["url"] = (
                f"https://steamcommunity.com/profiles/{steamid}/recommended/{version['appid']}/"
                if steamid and re.fullmatch(r"[0-9]{17}", steamid) else ""
            )
            reviews.append(review)
        languages = self._rows("app_languages", "lang_group", "appid = %s", (version["appid"],))
        return {
            "source": "hive", "version": version, "phase": phase,
            "language_group": language, "verdict": verdict,
            "limit": limit, "offset": offset, "has_more": len(rows) > limit,
            "available_language_groups": sorted({row["lang_group"] for row in languages}),
            "reviews": reviews,
        }
