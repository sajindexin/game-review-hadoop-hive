"""Count one published Parquet file in the configured HiveServer2 session."""
from contextlib import closing


def count_sql(reviews_path):
    # The validated server-side batch path is the sole input to these statements.
    table = "steam_admin_batch_reviews"
    return [
        f"CREATE TEMPORARY EXTERNAL TABLE {table} (review_id STRING) "
        f"STORED AS PARQUET LOCATION '{reviews_path}'",
        f"SELECT INPUT__FILE__NAME AS source_file, COUNT(*) AS review_count "
        f"FROM {table} GROUP BY INPUT__FILE__NAME",
    ]


def query_count(statements):
    # Session-scoped external tables require both statements on the same HS2 connection.
    from hive_service.config import HiveConfig
    from pyhive import hive
    from thrift.transport import TSocket, TTransport
    from thrift_sasl import TSaslClientTransport

    config = HiveConfig.from_env()
    sock = TSocket.TSocket(config.host, config.port)
    sock.setTimeout(config.connect_timeout * 1000)
    if config.auth == "NOSASL":
        transport = TTransport.TBufferedTransport(sock)
    else:
        transport = TSaslClientTransport(
            lambda: hive.get_pure_sasl_client(config.host, "PLAIN", username=config.username, password="x"),
            "PLAIN", sock,
        )
    try:
        with closing(hive.connect(thrift_transport=transport, database=config.database, username=config.username,
                                  configuration={"hive.query.timeout.seconds": str(config.query_timeout)})) as session:
            sock.setTimeout((config.query_timeout + 5) * 1000)
            with closing(session.cursor()) as cursor:
                for statement in statements:
                    cursor.execute(statement)
                return cursor.fetchmany(2)
    finally:
        sock.close()
