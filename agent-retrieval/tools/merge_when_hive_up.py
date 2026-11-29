"""守候共享 HiveServer2 恢复后，自动把第 5 部分成果合并进 Hive。

背景：共享 Hive 由全组共用，HiveServer2 重建后较脆弱。批量写入会产生 MR
任务，服务被压住时反复重连只会雪上加霜。因此本脚本只做低频、短超时的
``SELECT 1`` 探测；连续两次成功后才触发一次完整的 merge_into_hive，
并把过程与结果写入日志。任何一步失败都退出、不再重试，交给下一次守望。

用法：
    python -m tools.merge_when_hive_up --data data_hive --commit 4012c65
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from pyhive import hive
from thrift.transport import TSocket
from thrift_sasl import TSaslClientTransport

PROBE_INTERVAL_SEC = 60       # 探测间隔，避免给 Hive 增加负担
PROBE_TIMEOUT_SEC = 90        # SASL 握手偶发抖动，15s 会把「慢」误判成「挂」
MAX_WAIT_SEC = 6 * 3600       # 最长守候 6 小时
NEED_CONSECUTIVE_OK = 2       # 连续两次成功才认为服务真的稳了


def _probe() -> bool:
    host = os.environ.get("HIVE_HOST", "hive.hujiayuan.com")
    port = int(os.environ.get("HIVE_PORT", "10000"))
    user = os.environ.get("HIVE_USERNAME", "hive")
    sock = TSocket.TSocket(host, port)
    sock.setTimeout(PROBE_TIMEOUT_SEC * 1000)
    try:
        transport = TSaslClientTransport(
            lambda: hive.get_pure_sasl_client(host, "PLAIN", username=user, password="x"),
            "PLAIN", sock,
        )
        conn = hive.connect(thrift_transport=transport, username=user, database="default")
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchall()
        conn.close()
        return True
    except Exception:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data_hive")
    ap.add_argument("--commit", default="")
    ap.add_argument("--log", default="")
    args = ap.parse_args()

    log_path = Path(args.log) if args.log else Path(args.data) / "hive_merge_watch.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def log(msg: str):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        print(line, flush=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    log(f"守望启动：每 {PROBE_INTERVAL_SEC}s 轻量探测一次，最多 {MAX_WAIT_SEC // 3600}h")
    started = time.time()
    ok_streak = 0
    while time.time() - started < MAX_WAIT_SEC:
        healthy = _probe()
        if healthy:
            ok_streak += 1
            log(f"SELECT 1 通过（连续 {ok_streak}/{NEED_CONSECUTIVE_OK}）")
            if ok_streak >= NEED_CONSECUTIVE_OK:
                break
        else:
            if ok_streak:
                log("服务再次不响应，连续计数清零")
            ok_streak = 0
            log("HiveServer2 未响应，继续等待（未执行任何写入）")
        time.sleep(PROBE_INTERVAL_SEC)
    else:
        log("守候超时，未执行写入。需队友确认/重启 HiveServer2 后重跑本脚本。")
        return 2

    log("Hive 已稳定，开始执行 merge_into_hive ...")
    env = dict(os.environ)
    cmd = [
        sys.executable, "-u", "-m", "tools.merge_into_hive",
        "--data", args.data, "--commit", args.commit,
    ]
    with log_path.open("a", encoding="utf-8") as fh:
        proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, env=env)
    log(f"merge_into_hive 退出码 {proc.returncode}")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
