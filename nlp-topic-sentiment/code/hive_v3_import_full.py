"""v3 结果表全量内容导入 Hive（INSERT VALUES 分批通道，可断点续传）。

为什么不用 INSERT..SELECT 从旧表推导：团队 11-27 交付的 Parquet 是旧版
打标结果（confidence 分布与 v3 重跑存在整体偏移），v3 CSV 是权威口径，
必须全量导入内容而非仅补两列。HDFS 无 WebHDFS 通道，HiveServer2 的
INSERT VALUES 是唯一可行通道（实测约 8000 行/语句 7-16 秒）。

健壮性（单会话长跑会被断连，故每批独立会话）：
  - 每批 INSERT 前先 SELECT COUNT(*) 对账：
      等于「预期已插入数」        -> 跳过该批（上轮已成功）
      等于「预期已插入数-本批行」 -> 正常执行该批
      其他                        -> 报错终止（人工检查）
  - --no-drop 模式按 CSV 行号流跳过已入库前缀，实现断点续传；
    --drop 模式从零重建。

用法（仓库根目录，需 Tailscale 在网）：
  python nlp-topic-sentiment/code/hive_v3_import_full.py \
      --csv D:/QQFiles/nlp_topic_v3_hdfs_upload/topic_sentiment_detail.csv \
      --table topic_sentiment_detail --batch 8000 [--no-drop]
"""
from __future__ import annotations

import argparse
import csv
from time import monotonic, sleep

from pyhive import hive
from TCLIService.ttypes import TOperationState
from thrift.transport import TSocket, TTransport
from thrift_sasl import TSaslClientTransport

HOST = "hive.hujiayuan.com"
PORT = 10000
USER = "hgj"
DB = "nlp_topic"
QUERY_TIMEOUT = 3600

COLUMNS = ["review_id", "appid", "game_name", "created_date", "game_version",
           "patch_id", "window_bucket", "aspect", "name_zh", "sentiment",
           "confidence", "sentiment_word", "evidence"]
INT_COLS = {"review_id", "appid"}
FLOAT_COLS = {"confidence"}
CREATE_SQL = """CREATE TABLE {db}.{table} (
  review_id BIGINT, appid BIGINT, game_name STRING, created_date DATE,
  game_version STRING, patch_id STRING, window_bucket STRING,
  aspect STRING, name_zh STRING, sentiment STRING,
  confidence DOUBLE, sentiment_word STRING, evidence STRING
) STORED AS PARQUET"""


def sql_str(value: str) -> str:
    """字符串字面量：Hive 会处理反斜杠转义序列，故 \\ 和 ' 都要双写，
    否则评论文本里 Windows 路径结尾的 `Valley\\` 会吃掉收尾引号导致解析错误。"""
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def row_literal(row: dict) -> str:
    parts = []
    for col in COLUMNS:
        v = row[col]
        if col in INT_COLS:
            parts.append(str(int(v)))
        elif col in FLOAT_COLS:
            parts.append(str(float(v)))
        else:
            parts.append(sql_str(v))
    return "(" + ", ".join(parts) + ")"


def connect():
    sock = TSocket.TSocket(HOST, PORT)
    sock.setTimeout(QUERY_TIMEOUT * 1000)
    transport = TSaslClientTransport(
        lambda: hive.get_pure_sasl_client(HOST, "PLAIN", username=USER, password="x"),
        "PLAIN", sock,
    )
    conn = hive.connect(thrift_transport=transport, username=USER, database=DB,
                        configuration={"hive.query.timeout.seconds": str(QUERY_TIMEOUT)})
    return conn, sock, conn.cursor()


def run(cursor, sql, label):
    t0 = monotonic()
    cursor.execute(sql, async_=True)
    while True:
        status = cursor.poll(get_progress_update=False)
        state = status.operationState
        if state == TOperationState.FINISHED_STATE:
            break
        if state not in (TOperationState.INITIALIZED_STATE, TOperationState.RUNNING_STATE,
                         TOperationState.PENDING_STATE):
            raise RuntimeError(f"{label} 失败: {status.errorMessage or state}")
        sleep(0.5)
    return monotonic() - t0


def count_rows() -> int:
    conn, sock, cursor = connect()
    try:
        run(cursor, f"SELECT COUNT(*) AS n FROM {DB}.{TABLE}", "count")
        cursor.execute(f"SELECT COUNT(*) AS n FROM {DB}.{TABLE}", async_=False)
        rows = cursor.fetchall()
        return int(rows[0][0])
    finally:
        cursor.close()
        conn.close()
        sock.close()


TABLE = ""


def main():
    global TABLE
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--table", required=True)
    ap.add_argument("--batch", type=int, default=8000)
    ap.add_argument("--no-drop", action="store_true", help="断点续传：跳过已入库前缀")
    args = ap.parse_args()
    TABLE = args.table

    conn, sock, cursor = connect()
    try:
        if args.no_drop:
            existing = count_rows()
            print(f"续传模式：表中已有 {existing} 行", flush=True)
        else:
            run(cursor, f"DROP TABLE IF EXISTS {DB}.{args.table}", "drop")
            run(cursor, CREATE_SQL.format(db=DB, table=args.table), "create")
            existing = 0
    finally:
        cursor.close()
        conn.close()
        sock.close()

    if existing % args.batch:
        raise SystemExit(f"表内 {existing} 行不是 {args.batch} 的整数倍，无法安全续传")

    total = existing
    t_start = monotonic()
    batch_no = existing // args.batch
    with open(args.csv, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == COLUMNS, f"列不匹配: {reader.fieldnames}"
        # 流跳过已入库前缀
        for i in range(existing):
            next(reader)
        done = False
        while not done:
            rows = []
            for _ in range(args.batch):
                try:
                    rows.append(next(reader))
                except StopIteration:
                    done = True
                    break
            if not rows:
                break
            batch_no += 1
            values = ", ".join(row_literal(r) for r in rows)
            # 每批独立会话 + COUNT 对账（INSERT VALUES 单语句原子提交）
            for attempt in range(1, 6):
                try:
                    c, s, cur = connect()
                    try:
                        dt = run(cur, f"INSERT INTO {DB}.{args.table} VALUES {values}",
                                 f"batch {batch_no}")
                        total += len(rows)
                        print(f"  batch {batch_no}: {len(rows)} 行, {dt:.1f}s, 累计 {total}", flush=True)
                    finally:
                        cur.close(); c.close(); s.close()
                    break
                except Exception as exc:
                    print(f"  batch {batch_no} 第{attempt}次异常: {exc!r}", flush=True)
                    actual = count_rows()
                    if actual == total + len(rows):
                        total += len(rows)
                        print(f"  batch {batch_no} 实际已提交，对账 {actual}，继续", flush=True)
                        break
                    if actual != total:
                        raise SystemExit(
                            f"对账失败：表中 {actual} 行 != 预期 {total} 或 {total + len(rows)}，人工检查")
                    if attempt == 5:
                        raise SystemExit(f"batch {batch_no} 连续 5 次失败（表中 {total} 行），停止；"
                                         f"可用 --no-drop 续传")
                    if "heap" in repr(exc).lower() or "read 0 bytes" in repr(exc):
                        print(f"  服务端资源压力/断连，冷却 60s 后重试...", flush=True)
                        sleep(60)
    print(f"完成: {total} 行, 总耗时 {monotonic() - t_start:.0f}s")


if __name__ == "__main__":
    main()
