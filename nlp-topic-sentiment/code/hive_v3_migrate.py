"""v3 结果表 Hive 迁移：为 topic_sentiment_detail(_en) 补 patch_id / window_bucket。

背景：v3 重跑在本地 CSV 中新增了两列（窗口归因），但团队 HDFS 无 WebHDFS
通道，只有 HiveServer2 (10000) 可用。v2 明细已在 Hive（Parquet 外部表），
版本窗口目录在 hadoop_delivery.patches（26 行，窗口零重叠）。

方案（纯 SQL，等价于 build_topic_results.py 的 window_match 规则）：
  ws <= d < rd -> pre_14d；d == rd -> release_day；rd < d <= we -> post_14d；
  窗口外 patch_id='' + out_of_window。窗口经核验零重叠，JOIN 与
  Python 逐行首个匹配严格等价。

回滚：旧表 RENAME 保留为 *_v2bak_20261129（外部表，位置不动）；
新表为托管 Parquet 表。验证失败时 DROP 新表并把备份改名回去即可。

用法（仓库根目录，需 Tailscale 在网）：
  set HIVE_HOST=hive.hujiayuan.com & set HIVE_PORT=10000
  python nlp-topic-sentiment/code/hive_v3_migrate.py [--table zh|en|both]
"""
from __future__ import annotations

import argparse
import sys
from time import monotonic, sleep

from pyhive import hive
from TCLIService.ttypes import TOperationState
from thrift.transport import TSocket, TTransport
from thrift_sasl import TSaslClientTransport

HOST = "hive.hujiayuan.com"
PORT = 10000
USER = "hgj"
DB = "nlp_topic"
QUERY_TIMEOUT = 3600  # 秒，大表 INSERT 需要放宽

SCHEMA = """(
  review_id BIGINT, appid BIGINT, game_name STRING, created_date DATE,
  game_version STRING, patch_id STRING, window_bucket STRING,
  aspect STRING, name_zh STRING, sentiment STRING,
  confidence DOUBLE, sentiment_word STRING, evidence STRING
)"""

INSERT_SQL = """
INSERT INTO {db}.{table}
SELECT d.review_id, d.appid, d.game_name, d.created_date, d.game_version,
       COALESCE(p.patch_id, ''),
       CASE WHEN p.patch_id IS NULL THEN 'out_of_window'
            WHEN d.created_date = p.release_date THEN 'release_day'
            WHEN d.created_date < p.release_date THEN 'pre_14d'
            ELSE 'post_14d' END,
       d.aspect, d.name_zh, d.sentiment, d.confidence, d.sentiment_word, d.evidence
FROM {db}.{src} d
LEFT JOIN hadoop_delivery.patches p
  ON p.appid = d.appid
 AND d.created_date BETWEEN p.window_start AND p.window_end
"""


def connect():
    sock = TSocket.TSocket(HOST, PORT)
    sock.setTimeout(QUERY_TIMEOUT * 1000)
    transport = TSaslClientTransport(
        lambda: hive.get_pure_sasl_client(HOST, "PLAIN", username=USER, password="x"),
        "PLAIN", sock,
    )
    conn = hive.connect(thrift_transport=transport, username=USER, database=DB,
                        configuration={"hive.query.timeout.seconds": str(QUERY_TIMEOUT)})
    return conn, sock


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
    print(f"  [OK] {label}  ({monotonic() - t0:.1f}s)")


def migrate(cursor, table: str):
    src = f"{table}_v2bak_20261129"
    print(f"== {table} ==")
    run(cursor, f"ALTER TABLE {DB}.{table} RENAME TO {src}", f"备份旧表 -> {src}")
    run(cursor, f"CREATE TABLE {DB}.{table} {SCHEMA} STORED AS PARQUET", "建 v3 托管表")
    run(cursor, INSERT_SQL.format(db=DB, table=table, src=src),
        "INSERT..SELECT 窗口归因迁移")
    run(cursor, f"SELECT COUNT(*) AS n FROM {DB}.{table}", "行数核对")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--table", choices=["zh", "en", "both"], default="both")
    args = ap.parse_args()
    tables = ["topic_sentiment_detail"] if args.table == "zh" else \
             ["topic_sentiment_detail_en"] if args.table == "en" else \
             ["topic_sentiment_detail", "topic_sentiment_detail_en"]
    conn, sock = connect()
    cursor = conn.cursor()
    try:
        for t in tables:
            migrate(cursor, t)
        print("迁移完成")
    except Exception:
        print("迁移失败——旧数据在 *_v2bak_20261129 中完好，可改名回滚", file=sys.stderr)
        raise
    finally:
        cursor.close()
        conn.close()
        sock.close()


if __name__ == "__main__":
    main()
