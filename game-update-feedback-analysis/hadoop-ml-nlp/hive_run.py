"""Keep Hive temporary tables, ADD FILE and Tez execution in the same session."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from hive_service.config import HiveConfig


@contextmanager
def session():
    from pyhive import hive
    from thrift.transport import TSocket, TTransport
    from thrift_sasl import TSaslClientTransport

    config = HiveConfig.from_env()
    sock = TSocket.TSocket(config.host, config.port)
    sock.setTimeout(config.connect_timeout * 1000)
    if config.auth == "NOSASL":
        transport = TTransport.TBufferedTransport(sock)
    else:
        def sasl_client():
            return hive.get_pure_sasl_client(
                config.host, "PLAIN", username=config.username, password="x"
            )
        transport = TSaslClientTransport(sasl_client, "PLAIN", sock)
    with closing(hive.connect(thrift_transport=transport, username=config.username,
                              database=config.database)) as connection:
        sock.setTimeout(int(os.getenv("HIVE_JOB_RPC_TIMEOUT", "180")) * 1000)
        with closing(connection.cursor()) as cursor:
            yield cursor


def execute(cursor, sql, log):
    from TCLIService.ttypes import TOperationState as State

    cursor.execute(sql, async_=True)
    try:
        while True:
            status = cursor.poll(get_progress_update=False)
            if status.operationState == State.FINISHED_STATE:
                break
            if status.operationState not in (State.INITIALIZED_STATE, State.PENDING_STATE,
                                             State.RUNNING_STATE):
                raise RuntimeError(status.errorMessage or str(status.operationState))
            time.sleep(0.6)
    finally:
        try:
            log.write("\n".join(cursor.fetch_logs()) + "\n")
            log.flush()
        except Exception as exc:
            print(f"Hive log unavailable: {exc}", file=sys.stderr)
    if sql.lstrip().upper().startswith("SELECT ") and cursor.description:
        return cursor.fetchall()
    return None
