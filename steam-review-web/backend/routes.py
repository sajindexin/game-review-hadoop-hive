from __future__ import annotations

import logging
import re
import time
from urllib.parse import parse_qs

from . import dataset
from .common import ApiError, get_hive
from .home import HomeAPI
from .nlp_overview import NlpOverview
from .topics import TopicAPI
from .versions import VersionAPI
from hive_service.publication import enabled as publication_enabled, PublishedClient

logger = logging.getLogger(__name__)

# 首页数据源：hive（只查 Hive）/ static（只读静态包）/ auto（先 Hive，失败回退并标注）
HOME_SOURCE = "auto"
HOME_SOURCE_MODES = ("hive", "static", "auto")

# Hive 连不上时每次请求都要等到 8 秒超时才回退，首页会卡死。
# 失败后在这个窗口内直接走静态包，避免连续请求反复等超时。
FALLBACK_COOLDOWN = 30
_last_failure: tuple[float, str] | None = None

# /api/patch/<patch_id>
_PATCH_ROUTE = re.compile(r"^/api/patch/([A-Za-z0-9_]+)$")

# 这些接口返回构建产物，内容随部署变化，用 ETag 协商缓存
_STATIC_DATA_ROUTES = {
    "/api/nlp/topics": dataset.nlp_topics,
    "/api/nlp/items": dataset.nlp_items,
}

# 允许的查询参数：空 = 不接受任何参数
_ALLOWED_QUERY = {
    "/api/verified": {"patch_id"},
}


def configure_home_source(mode: str) -> None:
    """由 server.py 在启动时调用。"""
    global HOME_SOURCE, _last_failure
    if mode not in HOME_SOURCE_MODES:
        raise ValueError(f"未知数据源：{mode}")
    HOME_SOURCE = mode
    _last_failure = None


def _static_home(which: str, reason: str = "") -> dict:
    """回退到打包在 data/ 里的静态数据，并在响应里标明来源。"""
    payload = dataset.index() if which == "index" else dataset.meta()
    source = payload.setdefault("source", {})
    source["engine"] = "static"
    if reason:
        source["fallback"] = True
        source["fallback_reason"] = reason
    return payload


def home_etag(path: str) -> str | None:
    """首页接口的弱 ETag，**不需要查库**。

    数据的 `generated_at` 是按缓存窗口取整的，所以同一个窗口内响应体一定相同，
    ETag 也可以直接由窗口推出。这样带 `If-None-Match` 的请求能在查询之前就返回 304，
    而不是先跑一遍 Hive 再告诉客户端"没变化"——首页首次查询要几秒，这个短路很值。
    """
    if publication_enabled() or path not in ("/api/index", "/api/meta"):
        return None
    if HOME_SOURCE == "static":
        # 静态包内容随文件变化，没有时间戳可用，交给内容哈希
        return None
    bucket = int(time.time()) // _home_ttl()
    return f'W/"home-{path.rsplit("/", 1)[-1]}-{HOME_SOURCE}-{bucket}"'


def _home_ttl() -> int:
    from .home import CACHE_TTL_VERSION

    return CACHE_TTL_VERSION


def _home(which: str) -> dict:
    global _last_failure

    if publication_enabled():
        client = PublishedClient(get_hive())
        api = HomeAPI(lambda: client)
        payload = api.index() if which == "index" else api.meta()
        payload["source"]["batch"] = client.publication.batch if client.publication else "v1"
        return payload

    if HOME_SOURCE == "static":
        return _static_home(which)

    # 熔断窗口内不再尝试 Hive，直接用上次的失败原因回退
    if HOME_SOURCE == "auto" and _last_failure is not None:
        failed_at, reason = _last_failure
        if time.monotonic() - failed_at < FALLBACK_COOLDOWN:
            return _static_home(which, reason)

    try:
        api = HomeAPI(get_hive)
        payload = api.index() if which == "index" else api.meta()
        _last_failure = None
        return payload
    except Exception as exc:
        # hive 模式不兜底：让用户看到真实错误，而不是拿着静态数据以为是 Hive 来的
        if HOME_SOURCE == "hive":
            raise
        reason = f"{type(exc).__name__}: {exc}"[:160]
        _last_failure = (time.monotonic(), reason)
        logger.warning("Hive 首页数据不可用，回退静态包（%s）", reason)
        return _static_home(which, reason)


def hive_health() -> dict:
    if get_hive().query("SELECT 1 AS ok", max_rows=1) != [{"ok": 1}]:
        raise ApiError(503, "hive_unavailable", "Hive 健康检查返回异常")
    return {"status": "ok", "source": "hive"}


def _check_query(path: str, query: str) -> dict:
    """校验查询参数，返回解析后的字典。"""
    allowed = _ALLOWED_QUERY.get(path, set())
    if not query:
        return {}
    params = parse_qs(query, keep_blank_values=True)
    extra = set(params) - allowed
    if extra:
        raise ApiError(400, "invalid_request", f"不支持的查询参数：{', '.join(sorted(extra))}")
    return {k: v[0] for k, v in params.items()}


def dispatch_get(path: str, query: str = ""):
    """GET 路由分发。

    返回 (payload, cacheable) 二元组：cacheable 为 True 时允许前端做协商缓存。
    - 首页 index/meta、静态数据集：内容在缓存窗口内稳定，可缓存
    - Hive 健康检查、版本分析接口：实时查库，不缓存
    """
    if path == "/api/health/hive":
        if query:
            raise ApiError(400, "invalid_request", "此接口不接受查询参数")
        return hive_health(), False

    if path == "/api/versions" or path.startswith("/api/versions/"):
        if publication_enabled():
            client = PublishedClient(get_hive())
            payload = VersionAPI(lambda: client).get(path, query)
            payload["batch"] = client.publication.batch if client.publication else "v1"
            return payload, False
        return VersionAPI(get_hive).get(path, query), False

    if path == "/api/index" or path == "/api/meta":
        if query:
            raise ApiError(400, "invalid_request", "此接口不接受查询参数")
        which = "index" if path == "/api/index" else "meta"
        return _home(which), True

    # 主题分析的明细查询实时读取 Hive。概览和旧数据包接口在下方处理。
    if (path.startswith("/api/nlp/stats/")
            or path == "/api/nlp/topics/trend" or path.startswith("/api/nlp/topics/trend/")
            or path.startswith("/api/nlp/items/feedback")
            or path == "/api/nlp/reviews" or path.startswith("/api/nlp/reviews/")):
        if publication_enabled():
            client = PublishedClient(get_hive())
            payload = TopicAPI(lambda: client).get(path, query)
            payload["batch"] = client.publication.batch if client.publication else "v1"
            return payload, False
        return TopicAPI(get_hive).get(path, query), False

    if path in ("/api/nlp/overview", "/api/nlp/topics", "/api/nlp/items") and publication_enabled():
        _check_query(path, query)
        client = PublishedClient(get_hive())
        overview = NlpOverview(client)
        patches = overview.patches()
        batch = client.publication.batch if client.publication else "v1"
        if path == "/api/nlp/topics":
            return {**overview.topics(patches), "batch": batch}, True
        if path == "/api/nlp/items":
            return {**overview.items(patches), "batch": batch}, True
        index = HomeAPI(lambda: client).index()
        index["source"]["batch"] = batch
        return {"topics": overview.topics(patches), "items": overview.items(patches),
                "index": index, "batch": batch}, True

    if path == "/api/nlp/overview":
        _check_query(path, query)
        return {"topics": dataset.nlp_topics(), "items": dataset.nlp_items(),
                "index": _home("index"), "batch": "v1"}, True

    handler = _STATIC_DATA_ROUTES.get(path)
    if handler is not None:
        _check_query(path, query)
        return handler(), True

    if path == "/api/verified":
        params = _check_query(path, query)
        if publication_enabled():
            from .versions import EVIDENCE_COLUMNS
            client = PublishedClient(get_hive())
            filters = "patch_id = %s" if params.get("patch_id") else ""
            return VersionAPI(lambda: client)._rows("verified_quotes", EVIDENCE_COLUMNS, filters,
                                                   (params["patch_id"],) if filters else ()), False
        return dataset.verified(params.get("patch_id")), True

    m = _PATCH_ROUTE.match(path)
    if m:
        if query:
            raise ApiError(400, "invalid_request", "此接口不接受查询参数")
        if publication_enabled():
            raise ApiError(410, "legacy_route", "请使用 /api/versions/<patch_id>/page 查询当前批次")
        return dataset.patch(m.group(1)), True

    raise ApiError(404, "not_found", "接口不存在")


def api_error(exc: Exception) -> ApiError:
    if isinstance(exc, ApiError):
        return exc
    try:
        from hive_service import HiveConfigurationError, HiveQueryError, HiveTimeout, HiveUnavailable
    except ImportError:
        pass
    else:
        if isinstance(exc, (HiveConfigurationError, HiveUnavailable)):
            logger.warning("Hive unavailable: %s", type(exc).__name__)
            return ApiError(503, "hive_unavailable", "Hive 服务不可用或未配置")
        if isinstance(exc, HiveTimeout):
            return ApiError(504, "hive_timeout", "Hive 查询超时")
        if isinstance(exc, HiveQueryError):
            logger.warning("Hive query failed: %s", type(exc).__name__)
            return ApiError(500, "hive_query_failed", "Hive 查询失败")
    logger.error("API request failed", exc_info=exc)
    return ApiError(500, "internal_error", "服务内部错误")
