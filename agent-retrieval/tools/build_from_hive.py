"""从 Hive 构建 `data_hive/`：产物与本地 `data/` 完全同格式。

    python -m tools.build_from_hive --out data_hive
    python -m tools.build_from_hive --source parquet --delivery-dir <Parquet交付_数据入仓> --out data_hive

数据源：
  hive     —— 走公共 `hive_service` 客户端读 `game_review_upload.gr_*`（默认，需 Tailscale）；
  parquet  —— 读同一批表导出的 Parquet 交付包，用于没有 Hive 连接时核对产物。

产物：catalog.json / corpus.parquet / bm25.pkl / dense.npz /
      verified.json / verified_bm25.pkl / lexicon_global.json / meta.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.bm25 import BM25Index  # noqa: E402
from src.dense import load_encoder, save_vectors  # noqa: E402
from src.hive_repo import (  # noqa: E402
    EXPECTED_ROWS, as_str, global_synonym_groups, normalize_corpus, normalize_items,
    normalize_lexicon_items, normalize_metrics, normalize_patches, normalize_verified, open_repo,
)
from src.nlp import (  # noqa: E402
    build_payload as build_nlp_payload, build_topic_stats, compile_topic_windows,
)
from src.tokenize import tokenize  # noqa: E402
from tools.build_knowledge import build_catalog  # noqa: E402

MAX_TEXT = 1000       # 与 tools.build_knowledge 一致：入库文本截断长度
INDEX_TEXT = 800      # 与 tools.build_knowledge 一致：建索引时再截一刀


def _manifest(game_counts: dict[str, int], data_version: str) -> dict:
    return {
        "data_version": data_version,
        "games": [{"appid": as_str(appid), "count": int(count)}
                  for appid, count in sorted(game_counts.items())],
    }


def _check(name: str, actual: int, expected: int | None, problems: list[str]) -> str:
    if expected is None:
        return f"  {name:<16} {actual:>8,}"
    mark = "ok" if actual == expected else "≠"
    if actual != expected:
        problems.append(f"{name}={actual}，期望 {expected}")
    return f"  {name:<16} {actual:>8,}  {mark}{'' if actual == expected else f' 期望 {expected:,}'}"


def build(out: Path, source: str | None, delivery_dir: str | None, data_version: str,
          allow_partial: bool, game_counts_path: str | None) -> dict:
    started = time.perf_counter()
    repo = open_repo(source, delivery_dir=delivery_dir)
    print(f"数据源：{repo.name}", flush=True)

    print("读取版本 / 条目 / 词表 / 指标 ...", flush=True)
    patches = normalize_patches(repo.patches())
    lexicon = normalize_lexicon_items(repo.lexicon_items())
    items = normalize_items(repo.items(), lexicon)
    metrics = normalize_metrics(repo.metrics_compare())
    globals_ = global_synonym_groups(repo.lexicon_global())

    game_counts = repo.game_counts()
    if game_counts_path:
        from collections import defaultdict
        rows = json.loads(Path(game_counts_path).read_text("utf-8"))
        game_counts = {as_str(k): int(v) for k, v in (rows.items() if isinstance(rows, dict) else [])}
    if not game_counts:
        print("WARN 没拿到游戏评测总数，catalog 里 review_count 会是 0", flush=True)

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    catalog = build_catalog(patches, items, metrics, _manifest(game_counts, data_version),
                            generated_at, repo.describe())
    catalog["data_version"] = data_version

    print("读取窗口语料 ...", flush=True)
    corpus = normalize_corpus(repo.corpus())
    print(f"  corpus rows={len(corpus):,}", flush=True)

    print("读取已复核引文 ...", flush=True)
    # 引文表没带 Steam 永久链接时，先用窗口语料里的同一条评测补
    url_by_review = {str(rid): str(url) for rid, url in
                     zip(corpus["review_id"], corpus["url"]) if "/profiles/" in str(url)}
    raw_verified = repo.verified_quotes()
    missing = [as_str(v.get("review_id")) for v in raw_verified
               if not as_str(v.get("url")).strip()
               and as_str(v.get("review_id")) not in url_by_review]
    if missing:
        try:
            extra = repo.steam_urls(missing)
            url_by_review.update(extra)
            print(f"  从 reviews_v1 补到 {len(extra)}/{len(set(missing))} 条 Steam 链接", flush=True)
        except Exception as exc:  # noqa: BLE001 - 链接补不全不该挡住构建
            print(f"  WARN 补 Steam 链接失败（{type(exc).__name__}），回退商店页", flush=True)
    verified = normalize_verified(raw_verified, url_by_review)

    out.mkdir(parents=True, exist_ok=True)

    (out / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
    corpus.to_parquet(out / "corpus.parquet", index=False)
    (out / "verified.json").write_text(
        json.dumps(verified, ensure_ascii=False), encoding="utf-8")
    (out / "lexicon_global.json").write_text(
        json.dumps(globals_, ensure_ascii=False, indent=1), encoding="utf-8")

    print("建 BM25 ...", flush=True)
    texts = corpus["text"].tolist()
    bm25 = BM25Index().build([tokenize(t[:INDEX_TEXT]) for t in texts])
    bm25.save(out / "bm25.pkl")

    print("建向量 ...", flush=True)
    encoder = load_encoder()
    vectors = encoder.encode([t[:INDEX_TEXT] for t in texts], batch_size=128)
    save_vectors(out / "dense.npz", vectors, encoder.meta())

    print("建引文索引 ...", flush=True)
    verified_bm25 = BM25Index().build(
        [tokenize(f"{v['evidence']} {v['item_title']}") for v in verified])
    verified_bm25.save(out / "verified_bm25.pkl")

    print("汇总 NLP 主题与条目情感 ...", flush=True)
    # 主题明细表没有 patch_id / window_bucket，用版本窗口把按日聚合结果归类到阶段
    patch_windows = [
        {"appid": p.get("appid"), "patch_id": p.get("patch_id"),
         "release_date": p.get("release_date"), "window_start": p.get("window_start"),
         "window_end": p.get("window_end")}
        for p in patches
    ]
    nlp_source = dict(repo.describe() or {})
    nlp_warnings: list[str] = []
    item_rows: list[dict] = []
    topic_rows: list[dict] = []
    daily_rows: list[dict] = []
    try:
        item_rows = repo.nlp_item_sentiment()
    except Exception as exc:  # noqa: BLE001 - 单张 NLP 表失败不挡住主产物
        nlp_warnings.append(f"item_sentiment: {type(exc).__name__}")
    for lang in ("chinese", "en"):
        try:
            rows = repo.nlp_topic_counts(lang)
            topic_rows.extend(rows)
            print(f"  {lang} 主题聚合 {len(rows):,} 组 / "
                  f"{sum(int(r.get('n') or 0) for r in rows):,} 条", flush=True)
        except Exception as exc:  # noqa: BLE001
            nlp_warnings.append(f"topic_counts[{lang}]: {type(exc).__name__}")
            nlp_source[f"topic_{lang}_available"] = "false"
        try:
            daily = repo.nlp_topic_window_daily(lang, patch_windows)
            daily_rows.extend(daily)
            print(f"  {lang} 窗口日聚合 {len(daily):,} 行", flush=True)
        except Exception as exc:  # noqa: BLE001
            nlp_warnings.append(f"topic_window_daily[{lang}]: {type(exc).__name__}")
    if nlp_warnings:
        print(f"  WARN NLP 部分数据不可用：{'; '.join(nlp_warnings)}", flush=True)
    topic_windows = compile_topic_windows(daily_rows, patch_windows)
    nlp_payload = build_nlp_payload(item_rows, topic_rows, nlp_source, topic_windows)
    if nlp_warnings:
        nlp_payload["meta"]["warnings"] = nlp_warnings
    (out / "nlp.json").write_text(json.dumps(nlp_payload, ensure_ascii=False), encoding="utf-8")
    # main 的问答入口读 topic_stats.json；同一份 topic_windows 同时发布成该格式，
    # 保证合并 main 后，用 Hive 索引查询主题问答不会返回 unsupported。
    topic_stats = build_topic_stats(nlp_payload["topic_windows"], nlp_source)
    (out / "topic_stats.json").write_text(
        json.dumps(topic_stats, ensure_ascii=False), encoding="utf-8")
    nlp_items = sum(len(v) for v in nlp_payload["items"].values())
    nlp_topics = sum(len(aspects) for per_game in nlp_payload["topics"].values()
                     for aspects in per_game.values())
    nlp_meta = nlp_payload["meta"]
    print(f"  nlp.json: {len(nlp_payload['items'])} 个版本 / {nlp_items} 个条目情感，"
          f"{nlp_meta['games']} 款游戏 / {nlp_topics} 个主题（中英分表）", flush=True)
    print(f"  条目窗口分布：{nlp_meta['item_rows_by_window']}", flush=True)
    print(f"  主题行数：{nlp_meta['topic_rows_by_language']}", flush=True)
    print(f"  topic_stats.json: {topic_stats['meta']['row_count']:,} 行 / "
          f"语种 {topic_stats['meta']['languages']}", flush=True)

    by_phase = Counter(corpus["phase"].tolist())
    by_language = Counter(corpus["language_std"].tolist()).most_common(8)
    meta = {
        "data_version": data_version,
        "built_at": generated_at,
        "source": repo.describe(),
        "docs": len(corpus),
        "corpus": {
            "docs": len(corpus),
            "by_phase": dict(by_phase),
            "by_language": dict(by_language),
        },
        "encoder": encoder.meta(),
        "bm25": {"k1": bm25.k1, "b": bm25.b, "terms": len(bm25.postings),
                 "avgdl": round(bm25.avgdl, 2)},
        "patches": len(catalog["patches"]),
        "items": len(catalog["items"]),
        "metrics_rows": len(catalog["metrics"]),
        "nlp": {
            "patches": len(nlp_payload["items"]),
            "items": nlp_items,
            "games": nlp_meta["games"],
            "topics": nlp_topics,
            "topic_rows_by_language": nlp_meta["topic_rows_by_language"],
            "item_rows_by_window": nlp_meta["item_rows_by_window"],
            "topic_window_patches": nlp_meta["topic_window_patches"],
            "warnings": nlp_meta.get("warnings", []),
        },
        "verified": {
            "count": len(verified),
            "patches": len({v["patch_id"] for v in verified}),
            "items": len({(v["patch_id"], v["item_id"]) for v in verified}),
            "with_steam_url": sum(1 for v in verified if "/profiles/" in v["url"]),
            "source": repo.describe().get("verified", repo.name),
        },
    }
    (out / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    problems: list[str] = []
    print("\n行数核对：")
    print(_check("patches", len(catalog["patches"]), EXPECTED_ROWS["patches"], problems))
    print(_check("items", len(catalog["items"]), EXPECTED_ROWS["items"], problems))
    print(_check("metrics(3 组)", len(catalog["metrics"]), EXPECTED_ROWS["patches"] * 3, problems))
    print(_check("verified", len(verified), EXPECTED_ROWS["verified"], problems))
    print(_check("corpus", len(corpus), EXPECTED_ROWS["corpus"], problems))
    print(f"\n产物：{out.resolve()}")
    print(f"用时 {time.perf_counter() - started:.1f}s · encoder={encoder.meta()['name']} "
          f"· bm25 terms={len(bm25.postings):,}")

    if problems:
        message = "；".join(problems)
        if not allow_partial:
            raise SystemExit(f"行数与文档口径不一致：{message}（确认无误可加 --allow-partial）")
        print(f"WARN --allow-partial：{message}")
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build_from_hive", description="Hive -> data_hive/")
    parser.add_argument("--out", default="data_hive")
    parser.add_argument("--source", choices=["hive", "parquet"], default=None,
                        help="默认取 GRA_DATA_SOURCE，未设置时用 hive")
    parser.add_argument("--delivery-dir", default=None,
                        help="--source parquet 时的 Parquet 交付目录")
    parser.add_argument("--data-version", default="v1")
    parser.add_argument("--game-counts", default=None,
                        help="可选：{\"appid\": count} 的 JSON，替代 Hive 里的评测总数查询")
    parser.add_argument("--allow-partial", action="store_true",
                        help="行数与文档口径不一致时仍然写出产物")
    args = parser.parse_args(argv)

    build(Path(args.out), args.source, args.delivery_dir, args.data_version,
          args.allow_partial, args.game_counts)
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
