"""把第 5 部分（Agent 问答）的构建成果合并进共享 Hive。

用途：
    在共享 HiveServer2 上建立属于第 5 部分的成果表，并写入由
    ``tools/build_from_hive.py`` 从同一共享 Hive 真实重建出来的索引产物，
    使得「Agent 问答」这一项在 Hive 数据层可见、可查、可对账，而不只是
    代码仓库里的一份压缩包。

写入的表（均在 game_review_upload 库，前缀 gr_agent_qa_*，不改动任何既有表）：
    gr_agent_qa_delivery   交付清单：产物文件、行数、列数、SHA-256、来源、备注
    gr_agent_qa_meta       构建指标：语料/版本/条目/指标/引文/主题统计行数、编码器、来源、提交号
    gr_agent_qa_topic_stats 主题统计明细：patch × language × phase × aspect × sentiment

连接信息全部来自环境变量，与 hive_service 保持一致：
    HIVE_HOST / HIVE_PORT / HIVE_AUTH / HIVE_DATABASE / HIVE_USERNAME

示例：
    HIVE_HOST=hive.hujiayuan.com HIVE_PORT=10000 HIVE_AUTH=NONE \
    HIVE_DATABASE=default HIVE_USERNAME=hive \
    python -m tools.merge_into_hive --data data_hive
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from pyhive import hive
from thrift.transport import TSocket, TTransport
from thrift_sasl import TSaslClientTransport

SCHEMA = "game_review_upload"
TABLE_DELIVERY = f"{SCHEMA}.gr_agent_qa_delivery"
TABLE_META = f"{SCHEMA}.gr_agent_qa_meta"
TABLE_TOPIC = f"{SCHEMA}.gr_agent_qa_topic_stats"

# 单次 INSERT ... VALUES 的行数。每个写任务要启动一次 MR（约 4 分钟），
# 拆批只会成倍增加总耗时；3,380 行一次性塞入单条 SQL 完全在 HiveServer2
# 可接受范围内。因此按整表一次写入，把写任务数压到最少（3 张表 = 3 个）。
BATCH_ROWS = 4000
TABLE_PAUSE_SEC = 2


def _connect():
    host = os.environ.get("HIVE_HOST", "hive.hujiayuan.com")
    port = int(os.environ.get("HIVE_PORT", "10000"))
    user = os.environ.get("HIVE_USERNAME", "hive")
    database = os.environ.get("HIVE_DATABASE", "default")
    sock = TSocket.TSocket(host, port)
    sock.setTimeout(600_000)
    auth = os.environ.get("HIVE_AUTH", "NONE").upper()
    if auth == "NOSASL":
        transport = TTransport.TBufferedTransport(sock)
    else:
        transport = TSaslClientTransport(
            lambda: hive.get_pure_sasl_client(host, "PLAIN", username=user, password="x"),
            "PLAIN", sock,
        )
    conn = hive.connect(thrift_transport=transport, username=user, database=database)
    return conn, conn.cursor()


def _execute(sql: str, *, retries: int = 4):
    """每条语句独立连接，避免一次超时后 Thrift 流失步影响后续语句。

    共享 HiveServer2 偶发 SASL 握手抖动（TSocket read 0 bytes），并非服务宕机；
    对连接层异常做有限次短退避重连即可，不应据此判定「Hive 挂了」而停止交付。
    """
    last = None
    for attempt in range(1, retries + 1):
        conn = cur = None
        try:
            conn, cur = _connect()
            cur.execute(sql)
            try:
                return cur.fetchall()
            except Exception:
                return None
        except Exception as exc:
            last = exc
            name = type(exc).__name__
            # 只重连传输层抖动。OperationalError 多为 SQL 编译/语义错误，
            # 重试只会掩盖真正原因（例如保留字列名），必须立即抛出。
            transient = any(k in name for k in ("Transport", "EOF", "Timeout"))
            if not transient or attempt == retries:
                raise
            print(f"  [retry {attempt}/{retries}] {name}: {str(exc)[:200]}", flush=True)
            time.sleep(4)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    raise last  # pragma: no cover


def _lit(value) -> str:
    """Hive 字面量（数据里不含单引号/反斜杠/换行，已在上游校验）。"""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{text}'"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _insert_values(table: str, columns: list[str], rows: list[tuple], label: str):
    """把 rows 分批写入 table。

    INSERT 成功但响应超时会造成「服务端已写入、客户端以为失败」，任何形式的
    重试都可能重复插数据，并对共享 Hive 再压一批 MR 任务。因此这里失败即停，
    由调用方在下次重跑时 DROP + 重建整张表来保证幂等。
    """
    total = len(rows)
    done = 0
    while done < total:
        batch = rows[done:done + BATCH_ROWS]
        values = ",".join(
            "(" + ",".join(_lit(v) for v in row) + ")" for row in batch
        )
        col_list = ",".join(f"`{c}`" for c in columns)
        sql = f"INSERT INTO TABLE {table} ({col_list}) VALUES {values}"
        t0 = time.time()
        _execute(sql, retries=1)
        done += len(batch)
        print(f"  [{label}] {done}/{total} 行，耗时 {time.time() - t0:.0f}s", flush=True)
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data_hive", help="build_from_hive 的产物目录")
    ap.add_argument("--commit", default="", help="交付对应的 git 提交号")
    ap.add_argument("--probe-only", action="store_true", help="只验证连接与写权限")
    args = ap.parse_args()

    out = Path(args.data)
    if not out.is_dir():
        print(f"产物目录不存在: {out.resolve()}", file=sys.stderr)
        return 2

    print("连接共享 Hive ...", flush=True)
    _execute("SELECT 1")
    if args.probe_only:
        print("SELECT 1 通过", flush=True)
        return 0

    topic_doc = json.loads((out / "topic_stats.json").read_text(encoding="utf-8"))
    topic_rows = topic_doc["rows"]
    meta_doc = json.loads((out / "meta.json").read_text(encoding="utf-8"))

    # 交付清单：与 game_review_upload.gr_manifest 同风格，便于队友对账
    artifacts = [
        ("catalog.json", "catalog.json", "版本/条目/指标/词典"),
        ("corpus.parquet", "corpus.parquet", "62,007 条检索语料"),
        ("bm25.pkl", "bm25.pkl", "语料 BM25 索引"),
        ("dense.npz", "dense.npz", "hash-512 稠密向量"),
        ("verified.json", "verified.json", "469 条已复核引文"),
        ("verified_bm25.pkl", "verified_bm25.pkl", "引文 BM25 索引"),
        ("nlp.json", "nlp.json", "中英文主题/情感聚合"),
        ("topic_stats.json", "topic_stats.json", "主题窗口统计（main 问答入口）"),
        ("meta.json", "meta.json", "构建指标"),
        ("lexicon_global.json", "lexicon_global.json", "全局同义词"),
    ]
    delivery_rows = []
    for name, filename, note in artifacts:
        path = out / filename
        if not path.exists():
            continue
        n_rows = ""
        if filename == "topic_stats.json":
            n_rows = str(len(topic_rows))
        elif filename == "corpus.parquet":
            n_rows = str(meta_doc.get("docs", ""))
        elif filename == "verified.json":
            n_rows = str((meta_doc.get("verified") or {}).get("count", ""))
        elif filename == "catalog.json":
            n_rows = str(meta_doc.get("patches", ""))
        delivery_rows.append((
            f"07_agent_qa/{name}",
            n_rows,
            str(path.stat().st_size),
            _sha256(path),
            "第5部分 Agent 问答 / build_from_hive",
            note,
        ))

    meta_flat = []
    for key in ("docs", "patches", "items", "verified", "metrics", "encoder", "data_version"):
        if key in meta_doc:
            val = meta_doc[key]
            meta_flat.append((key, json.dumps(val, ensure_ascii=False), "meta.json"))
    meta_flat += [
        ("topic_stats_rows", str(len(topic_rows)), "topic_stats.json"),
        ("topic_stats_method", str(topic_doc.get("method", "")), "topic_stats.json"),
        ("source", "shared HiveServer2 " + os.environ.get("HIVE_HOST", ""), "build_from_hive"),
        ("git_commit", args.commit or "local", "git"),
        ("merged_at", time.strftime("%Y-%m-%d %H:%M:%S"), "merge_into_hive"),
    ]

    topic_cols = ["patch_id", "language", "phase", "aspect", "name", "sentiment", "cnt"]
    topic_values = [
        (
            r.get("patch_id"), r.get("language"), r.get("phase"),
            r.get("aspect"), r.get("name"), r.get("sentiment"), r.get("count"),
        )
        for r in topic_rows
    ]

    print("清理临时探测表 ...", flush=True)
    for t in ("gr_agent_qa_probe", "gr_agent_qa_speedtest"):
        try:
            _execute(f"DROP TABLE IF EXISTS {SCHEMA}.{t}")
        except Exception as exc:
            print(f"  drop {t}: {type(exc).__name__}", flush=True)

    # 列名一律用反引号：rows / columns / value 等都是 Hive 保留字，
    # 不加反引号会在 CREATE TABLE 阶段直接 ParseException（statusCode=3）。
    specs = [
        (TABLE_DELIVERY, """CREATE TABLE {t} (
            `file` STRING, `rows` STRING, `columns` STRING,
            `sha256` STRING, `source` STRING, `note` STRING
        ) STORED AS TEXTFILE""",
         ["file", "rows", "columns", "sha256", "source", "note"], delivery_rows, "delivery"),
        (TABLE_META, """CREATE TABLE {t} (
            `metric` STRING, `value` STRING, `source` STRING
        ) STORED AS TEXTFILE""",
         ["metric", "value", "source"], meta_flat, "meta"),
        (TABLE_TOPIC, """CREATE TABLE {t} (
            `patch_id` STRING, `language` STRING, `phase` STRING, `aspect` STRING,
            `name` STRING, `sentiment` STRING, `cnt` INT
        ) STORED AS TEXTFILE""",
         topic_cols, topic_values, "topic_stats"),
    ]

    for table, ddl_tpl, cols, rows, label in specs:
        expected = len(rows)
        # DROP + CREATE + INSERT 本身就是幂等的：中断后重跑会整表重建，
        # 不会重复插数据，也不需要额外跑 COUNT(*)（那同样会触发 MR 任务）。
        print(f"  [{label}] 建表并写入 {expected} 行 ...", flush=True)
        _execute(f"DROP TABLE IF EXISTS {table}")
        _execute(ddl_tpl.format(t=table))
        _insert_values(table, cols, rows, label)
        time.sleep(TABLE_PAUSE_SEC)

    print("验证 ...", flush=True)
    checks = {
        "delivery": f"SELECT COUNT(*) FROM {TABLE_DELIVERY}",
        "meta": f"SELECT COUNT(*) FROM {TABLE_META}",
        "topic_stats": f"SELECT COUNT(*) FROM {TABLE_TOPIC}",
        "topic_negative_after_zh": (
            f"SELECT COUNT(*) FROM {TABLE_TOPIC} "
            "WHERE language='chinese' AND phase='after' AND sentiment='negative'"
        ),
    }
    results = {}
    for name, sql in checks.items():
        rows = _execute(sql)
        results[name] = rows[0][0] if rows else None
        print(f"  {name}: {results[name]}", flush=True)

    expected = {
        "delivery": len(delivery_rows),
        "meta": len(meta_flat),
        "topic_stats": len(topic_rows),
    }
    ok = all(results.get(k) == v for k, v in expected.items())
    receipt = {
        "schema": SCHEMA,
        "tables": [TABLE_DELIVERY, TABLE_META, TABLE_TOPIC],
        "checks": results,
        "expected": expected,
        "ok": ok,
        "host": os.environ.get("HIVE_HOST", ""),
        "merged_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "commit": args.commit,
    }
    receipt_path = out / "hive_merge_receipt.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"回执: {receipt_path}", flush=True)
    print("MERGE_OK" if ok else "MERGE_MISMATCH", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
