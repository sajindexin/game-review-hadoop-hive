"""首页数据：/api/index 与 /api/meta 的 Hive 数据源。

三条查询对应三项需求：

1. `steam_dw.dim_patch`            → 26 个版本的版本名、中文名、发布时间
2. `steam_dw.ads_patch_compare`    → 各版本更新前/后推荐率与变化幅度（language_group='all'）
3. `game_reviews.reviews_v1`       → 12 款游戏的评测总数

三张表分开查、在 Python 里按 appid / patch_id 对齐，不做跨库 JOIN：
评测表在 `game_reviews` 库，维表在 `steam_dw` 库，跨库 JOIN 在 Hive 上会多一次 shuffle，
而单表聚合结果只有十几行，先取回来再对齐更快也更稳（还能避免两边 appid 类型不一致的问题）。

量纲约定（与 tools/export_web_data.py 保持一致，前端直接消费）：
- `before_rate` / `after_rate`：Hive 存的是 0~1 小数，接口输出 0~100 的百分数
- `delta_pp`：按 `after_rate - before_rate` 重算并保留两位，**不用** change_percentage_points。
  两者都四舍五入过，直接相减会出现 2.90 与 2.89 这种 0.01 的差，导致报告和页面数字打架。
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime
from decimal import Decimal

from .common import ApiError

logger = logging.getLogger(__name__)

# 版本 + 前后对比。LEFT JOIN 保证就算某个版本缺对比行，版本本身也不会丢
_VERSION_SQL = """
SELECT p.patch_id AS patch_id,
       p.appid AS appid,
       p.game AS game,
       p.patch_name AS patch_name,
       p.title_zh AS title_zh,
       p.release_date AS release_date,
       c.before_rate AS before_rate,
       c.after_rate AS after_rate,
       c.before_reviews AS before_reviews,
       c.release_reviews AS release_reviews,
       c.after_reviews AS after_reviews
FROM steam_dw.dim_patch p
LEFT JOIN steam_dw.ads_patch_compare c
       ON c.appid = p.appid
      AND c.patch_id = p.patch_id
      AND c.language_group = 'all'
ORDER BY p.release_date, p.patch_id
"""

# 每款游戏的评测总数（4,884,580 行聚合，单次约数秒，缓存时间长一些）
_REVIEW_TOTAL_SQL = """
SELECT appid AS appid, COUNT(*) AS reviews_total
FROM game_reviews.reviews_v1
GROUP BY appid
"""

# 每个版本的改动条目数，用于 index 里的 item_count 字段
_ITEM_COUNT_SQL = """
SELECT patch_id AS patch_id, COUNT(*) AS item_count
FROM steam_dw.dim_item
GROUP BY patch_id
"""

_TABLES = ("steam_dw.dim_patch", "steam_dw.ads_patch_compare",
           "game_reviews.reviews_v1", "steam_dw.dim_item")

# 版本与维表是按天变动的构建产物，缓存 60 秒足够
CACHE_TTL_VERSION = 60
# 评测总数基本不变，缓存 10 分钟，避免每次首页都扫 488 万行
CACHE_TTL_TOTAL = 600


def _json_value(value):
    """Hive 会返回 date / datetime / Decimal，转成 JSON 可序列化的值。"""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _pct(raw):
    """0~1 小数 → 0~100 百分数，保留两位。

    用 `is not None` 而不是 `if raw`：后者会把 rate=0 当成缺失值。
    """
    if raw is None:
        return None
    return round(float(raw) * 100, 2)


def _int_or_zero(value) -> int:
    if value is None:
        return 0
    return int(value)


def _bucket_timestamp(ttl: int) -> str:
    """按缓存窗口取整的时间戳。

    用 `datetime.now()` 会让每次响应体都不相同，ETag 恒变，协商缓存彻底失效
    （每次都传 9 KB 全量）。取整到 TTL 的整数倍后，同一个窗口内响应体完全一致，
    前端第二次起能拿到 304；数据本来也是 TTL 内不更新的。
    """
    ts = int(time.time())
    return datetime.fromtimestamp(ts - ts % ttl).isoformat(timespec="seconds")


class HomeAPI:
    """把 Hive 查询结果组装成前端首页需要的形状。"""

    def __init__(self, get_client):
        self.get_client = get_client

    def _rows(self, sql: str, cache_ttl: int) -> list[dict]:
        rows = self.get_client().query(sql, None, cache_ttl=cache_ttl, max_rows=2000)
        return [{name: _json_value(value) for name, value in row.items()} for row in rows]

    def index(self) -> dict:
        """完整总览：游戏列表 + 每个游戏的版本列表。"""
        version_rows = self._rows(_VERSION_SQL, CACHE_TTL_VERSION)
        total_rows = self._rows(_REVIEW_TOTAL_SQL, CACHE_TTL_TOTAL)
        item_rows = self._rows(_ITEM_COUNT_SQL, CACHE_TTL_VERSION)

        if not version_rows:
            raise ApiError(503, "hive_empty", "Hive 中查不到版本数据（steam_dw.dim_patch 为空）")

        total_by_app = {str(r["appid"]): _int_or_zero(r["reviews_total"]) for r in total_rows}
        count_by_patch = {r["patch_id"]: _int_or_zero(r["item_count"]) for r in item_rows}

        games: dict[str, dict] = {}
        for row in version_rows:
            appid = str(row["appid"])
            patch_id = row["patch_id"]
            before = row["before_rate"]
            after = row["after_rate"]
            before_pct = _pct(before)
            after_pct = _pct(after)
            # delta 用已百分化的两个值相减，与导出脚本、页面统计卡的口径一致
            delta = (
                round(after_pct - before_pct, 2)
                if before_pct is not None and after_pct is not None
                else None
            )
            window_reviews = sum(
                _int_or_zero(row[k]) for k in ("before_reviews", "release_reviews", "after_reviews")
            )

            game = games.setdefault(
                appid,
                {
                    "appid": appid,
                    "name": row["game"],
                    "reviews_total": total_by_app.get(appid, 0),
                    "patches": [],
                },
            )
            game["patches"].append(
                {
                    "patch_id": patch_id,
                    "patch_name": row["patch_name"],
                    "title_zh": row["title_zh"],
                    "release_date": row["release_date"],
                    "before_rate": before_pct,
                    "after_rate": after_pct,
                    "delta_pp": delta,
                    "window_reviews": window_reviews,
                    "item_count": count_by_patch.get(patch_id, 0),
                    # 首页不展示"提及最多的改动"，留空避免多查一次 ads_item_dist；
                    # 需要时走 /api/patch/<id> 的 items[0]
                    "top_item": None,
                }
            )

        for game in games.values():
            # 版本按发布时间升序，latest/first 依赖这个顺序
            game["patches"].sort(key=lambda x: (x["release_date"] or "", x["patch_id"]))
            deltas = [x["delta_pp"] for x in game["patches"] if x["delta_pp"] is not None]
            game["avg_delta"] = round(sum(deltas) / len(deltas), 2) if deltas else None
            game["latest"] = game["patches"][-1]["patch_id"] if game["patches"] else None
            game["first"] = game["patches"][0]["patch_id"] if game["patches"] else None

        ordered = sorted(games.values(), key=lambda g: (-g["reviews_total"], g["name"]))
        return {
            "generated_at": _bucket_timestamp(CACHE_TTL_VERSION),
            "source": {
                "games": len(ordered),
                "patches": len(version_rows),
                "engine": "hive",
                "tables": list(_TABLES),
            },
            "games": ordered,
        }

    def meta(self) -> dict:
        """轻量元信息：只给游戏与版本 ID，首页之外的页面用它填下拉框。

        直接复用 index()，避免再写一套查询；Hive 客户端有进程内缓存，
        同一个请求周期内不会重复打库。
        """
        idx = self.index()
        return {
            "generated_at": idx["generated_at"],
            "source": idx["source"],
            "games": [
                {
                    "appid": g["appid"],
                    "name": g["name"],
                    "reviews_total": g["reviews_total"],
                    "patches": [p["patch_id"] for p in g["patches"]],
                }
                for g in idx["games"]
            ],
        }
