"""Validate an uploaded batch, materialize its Hive tables and activate it."""
import hashlib
import io
import json
import logging
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from hive_service.publication import POINTER, TABLES, OPTIONAL_TABLES, current, database_for, enabled, pointer_exists

from .common import get_hive
from .data_import import CHUNK, ImportProblem, describe
from .publication_sql import statements, topic_distribution
from .topics import ASPECTS

LOG = logging.getLogger(__name__)
DETAIL = dict.fromkeys(("review_id", "appid", "game_name", "created_date", "game_version",
                        "aspect", "name_zh", "sentiment", "sentiment_word", "evidence"), "string")
DETAIL["confidence"] = "double"
SUMMARY = dict.fromkeys(("review_id", "appid", "game_name", "created_date", "game_version",
                         "primary_sentiment", "aspects_json"), "string")
SUMMARY.update(voted_up="boolean", n_aspects="bigint", pos_aspects="bigint", neg_aspects="bigint")
ITEM = dict.fromkeys(("review_id", "appid", "game_name", "created_date", "game_version",
                      "patch_id", "window_bucket", "item_id", "item_title", "aspect",
                      "sentiment", "matched_term", "evidence"), "string")
ITEM["confidence"] = "double"
REVIEW = dict.fromkeys(("appid", "review_id", "steamid", "review_text", "created_date",
                        "created_at", "language_std"), "string")
REVIEW.update(created_ts="bigint", updated_ts="bigint", voted_up="boolean",
              votes_up="bigint", votes_funny="bigint", playtime_hours="double")
REQUIRED = {
    "topic_sentiment_detail": DETAIL,
    "topic_sentiment_detail_en": DETAIL,
    "topic_sentiment_review_summary": SUMMARY,
    "topic_sentiment_review_summary_en": SUMMARY,
    "item_sentiment_detail": ITEM,
}
OPTIONAL = {"topic_sentiment_detail_rbt3": DETAIL, "topic_sentiment_review_summary_rbt3": SUMMARY}


def datasets(receipt):
    return {describe(file["name"])[0].split("/")[-1]: file for file in receipt["files"]}


def missing_datasets(receipt):
    available = datasets(receipt)
    missing = set(REQUIRED) - available.keys()
    if OPTIONAL.keys() & available.keys():
        missing |= set(OPTIONAL) - available.keys()
    return sorted(missing)


def read_json(store, filename):
    if not store.exists(filename):
        return None
    with store.fs.open(filename) as source:
        return json.loads(source.read(128 * 1024))


def write_json(store, filename, payload):
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    folder = filename.rsplit("/", 1)[0]
    store.fs.mkdir(folder)
    temp = folder + "/.publication-" + uuid.uuid4().hex
    try:
        store.fs.create(temp, io.BytesIO(raw), len(raw))
        with store.fs.open(temp) as source:
            if source.read(len(raw) + 1) != raw:
                raise ImportProblem(502, "发布回执回读失败")
        store.fs.publish(temp, filename, overwrite=True)
    finally:
        if store.exists(temp):
            store.fs.remove_file(temp)


def download(store, file, local):
    digest = hashlib.sha256()
    with store.fs.open(file["path"]) as source, local.open("wb") as dest:
        for chunk in iter(lambda: source.read(CHUNK), b""):
            digest.update(chunk)
            dest.write(chunk)
    if digest.hexdigest() != file["sha256"]:
        raise ImportProblem(409, f"{file['name']} 与上传时的 SHA-256 不一致")


def review_columns(path):
    import pyarrow.parquet as pq

    types = {"string": "string", "int64": "bigint", "int32": "int", "double": "double",
             "float": "float", "bool": "boolean"}
    with pq.ParquetFile(path) as source:
        columns = {}
        for field in source.schema_arrow:
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", field.name) or str(field.type) not in types:
                raise ImportProblem(422, f"不支持的评测字段或类型：{field.name}")
            columns[field.name] = types[str(field.type)]
    if any(columns.get(name) != kind for name, kind in REVIEW.items()):
        raise ImportProblem(422, "清洗评测缺少版本分析字段，或字段类型与项目 Parquet 规范不一致")
    return columns


def normalize_nlp(source, dest, columns):
    """Stream CSV, CSV.GZ or Parquet into the same typed Parquet schema."""
    import pyarrow as pa
    import pyarrow.csv as csv
    import pyarrow.parquet as pq

    types = {"string": pa.string(), "bigint": pa.int64(), "double": pa.float64(),
             "boolean": pa.bool_()}
    schema = pa.schema([(name, types[kind]) for name, kind in columns.items()])
    rows = 0
    try:
        reader = (pq.ParquetFile(source) if source.suffix == ".parquet" else csv.open_csv(
            source, parse_options=csv.ParseOptions(newlines_in_values=True),
            convert_options=csv.ConvertOptions(column_types=schema, include_columns=list(columns))))
        try:
            batches = reader.iter_batches(columns=list(columns)) if source.suffix == ".parquet" else reader
            with pq.ParquetWriter(dest, schema, compression="snappy") as writer:
                for batch in batches:
                    table = pa.Table.from_batches([batch]).select(list(columns)).cast(schema)
                    writer.write_table(table)
                    rows += table.num_rows
        finally:
            reader.close()
    except (pa.ArrowException, OSError, ValueError, TypeError) as exc:
        raise ImportProblem(422, f"{source.name} 的字段或数据类型不符合 NLP 规范") from exc
    return rows


def register(client, db, name, columns, location):
    fields = ", ".join(f"`{name}` {kind}" for name, kind in columns.items())
    client.execute_dataset_ddl(
        f"CREATE EXTERNAL TABLE {db}.{name} ({fields}) STORED AS PARQUET LOCATION '{location}' "
        "TBLPROPERTIES ('external.table.purge'='false')"
    )


def check_directory(store, location, expected):
    entries = store.fs.list(location)
    if any(e["type"] != "FILE" or e["pathSuffix"] != expected
           for e in entries if not e["pathSuffix"].startswith((".", "_"))):
        raise ImportProblem(409, f"Hive 输入目录包含清单之外的文件：{location}")


def scalar(client, sql):
    rows = client.query(sql, max_rows=1)
    if len(rows) != 1 or rows[0].get("n") is None:
        raise ImportProblem(502, "Hive 验收未返回预期统计")
    return int(rows[0]["n"])


def check_zero(client, sql, message):
    count = scalar(client, sql)
    if count:
        raise ImportProblem(422, f"{message}（{count:,} 行）")


def validate(client, db, names):
    reviews = f"{db}.reviews_v1"
    check_zero(client, """SELECT COUNT(*) AS n FROM hadoop_delivery.patches
        WHERE window_start IS NULL OR release_date IS NULL OR window_end IS NULL
        OR datediff(release_date, window_start) <> 14 OR datediff(window_end, release_date) <> 14""",
        "版本目录没有完整的更新前后 14 天窗口")
    check_zero(client, f"""SELECT COUNT(*) AS n FROM {reviews} r
        LEFT JOIN (SELECT DISTINCT appid FROM hadoop_delivery.patches) p
        ON r.appid = CAST(p.appid AS STRING)
        WHERE p.appid IS NULL OR r.review_id IS NULL OR r.review_id = ''
        OR r.review_text IS NULL OR trim(r.review_text) = ''
        OR r.language_std IS NULL OR r.language_std IN ('', 'all', 'chinese')
        OR r.created_ts IS NULL OR r.updated_ts IS NULL OR r.voted_up IS NULL
        OR datediff(r.created_date, '1970-01-01') IS NULL
        OR datediff(r.created_date, '1970-01-01') <> floor(r.created_ts / 86400)""",
        "评测存在未知游戏、空关键字段或不一致的 UTC 日期")
    check_zero(client, f"""SELECT COUNT(*) AS n FROM (
        SELECT appid, review_id FROM {reviews} GROUP BY appid, review_id HAVING COUNT(*) > 1
        ) duplicates""", "清洗评测存在重复 ID")
    aspects = ", ".join(f"'{a}'" for a in ASPECTS)
    for name in names:
        detail = "sentiment_detail" in name
        item = name == "item_sentiment_detail"
        table = f"{db}.{name}"
        conditions = ["r.review_id IS NULL", "d.created_date IS NULL", "d.created_date <> r.created_date"]
        if not item:
            language = "r.language_std = 'en'" if name.endswith("_en") else "r.language_std IN ('zh-Hans','zh-Hant')"
            conditions.append(f"NOT ({language})")
        if detail:
            conditions.extend(("d.sentiment IS NULL", "d.sentiment NOT IN ('positive','negative','neutral')",
                               "d.confidence IS NULL", "d.confidence < 0", "d.confidence > 1"))
            if not item:
                conditions.extend(("d.aspect IS NULL", f"d.aspect NOT IN ({aspects})"))
        else:
            conditions.extend(("d.voted_up IS NULL", "d.voted_up <> r.voted_up",
                               "d.n_aspects IS NULL", "d.pos_aspects IS NULL", "d.neg_aspects IS NULL",
                               "d.n_aspects < 0", "d.pos_aspects < 0", "d.neg_aspects < 0",
                               "d.pos_aspects + d.neg_aspects > d.n_aspects",
                               "d.primary_sentiment IS NULL",
                               "d.primary_sentiment NOT IN ('positive','negative','neutral','none')"))
        check_zero(client, f"""SELECT COUNT(*) AS n FROM {table} d LEFT JOIN {reviews} r
            ON d.appid = r.appid AND d.review_id = r.review_id
            WHERE {" OR ".join(conditions)}""", f"{name} 与评测明细或标签规范不一致")
        key = ", item_id" if item else ", aspect" if detail else ""
        check_zero(client, f"""SELECT COUNT(*) AS n FROM (
            SELECT appid, review_id{key} FROM {table} GROUP BY appid, review_id{key} HAVING COUNT(*) > 1
            ) duplicates""", f"{name} 存在重复记录")
        if not detail:
            # Summary output must cover every review in its language group.
            expected = scalar(client, f"SELECT COUNT(*) AS n FROM {reviews} r WHERE {language}")
            actual = scalar(client, f"SELECT COUNT(*) AS n FROM {table}")
            if actual != expected:
                raise ImportProblem(422, f"{name} 覆盖 {actual:,}/{expected:,} 条评测")
    check_zero(client, f"""SELECT COUNT(*) AS n FROM {db}.item_sentiment_detail d
        LEFT JOIN hadoop_delivery.patch_items i
          ON d.item_id = i.item_id AND d.patch_id = i.patch_id AND d.appid = CAST(i.appid AS STRING)
        LEFT JOIN hadoop_delivery.patches p ON d.patch_id = p.patch_id AND d.appid = CAST(p.appid AS STRING)
        WHERE i.item_id IS NULL OR p.patch_id IS NULL OR d.window_bucket IS NULL
          OR d.window_bucket <> CASE WHEN d.created_date < CAST(p.window_start AS STRING)
             OR d.created_date > CAST(p.window_end AS STRING) THEN 'out_of_window'
             WHEN d.created_date < CAST(p.release_date AS STRING) THEN 'pre_14d'
             WHEN d.created_date = CAST(p.release_date AS STRING) THEN 'release_day'
             ELSE 'post_14d' END""", "改动条目或版本阶段与目录不一致")
    for suffix in ("", "_en", "_rbt3"):
        if "topic_sentiment_detail" + suffix not in names:
            continue
        check_zero(client, f"""SELECT COUNT(*) AS n FROM {db}.topic_sentiment_review_summary{suffix} s
            LEFT JOIN (
                SELECT appid, review_id, COUNT(*) AS n_aspects,
                       SUM(IF(sentiment='positive',1,0)) AS pos_aspects,
                       SUM(IF(sentiment='negative',1,0)) AS neg_aspects
                FROM {db}.topic_sentiment_detail{suffix} GROUP BY appid, review_id
            ) d ON s.appid=d.appid AND s.review_id=d.review_id
            WHERE s.n_aspects <> COALESCE(d.n_aspects,0) OR s.pos_aspects <> COALESCE(d.pos_aspects,0)
               OR s.neg_aspects <> COALESCE(d.neg_aspects,0)""", f"{suffix or 'zh'} NLP 明细与评论级汇总不一致")


def receipt_path(store, batch, trash=False):
    return store.batch_path(batch, trash) + "/checks/publication.json"


def status(store, receipt):
    prepared = read_json(store, receipt["path"] + "/checks/publication.json")
    active = current(get_hive()) if enabled() else None
    return {"enabled": enabled(), "missing": missing_datasets(receipt), "prepared": prepared,
            "active_batch": active.batch if active else "v1"}


def prepare(store, batch):
    if not enabled():
        raise ImportProblem(503, "请在 Web 和 Agent 数据服务中启用 HIVE_DATASET_PUBLICATION")
    receipt = store.receipt(batch)
    missing = missing_datasets(receipt)
    if missing:
        raise ImportProblem(422, "缺少发布所需 NLP 数据集：" + "、".join(missing))
    existing = read_json(store, receipt_path(store, batch))
    if existing:
        return existing
    client = get_hive()
    active = current(client)
    if active and active.batch == batch:
        raise ImportProblem(409, "当前批次已生效，请检查其验收回执")
    db = database_for(batch)
    files = datasets(receipt)
    rbt3 = OPTIONAL.keys() <= files.keys()
    names = {**REQUIRED, **(OPTIONAL if rbt3 else {})}
    # Retry can replace only this unpublished batch's generated database.
    client.execute_dataset_ddl(f"DROP DATABASE IF EXISTS {db} CASCADE")
    client.execute_dataset_ddl(f"CREATE DATABASE {db}")
    counts = {}
    with tempfile.TemporaryDirectory(prefix="steam-publish-", dir=store.temporary) as tmp:
        for name, columns in {"reviews": None, **names}.items():
            file = files[name]
            local = Path(tmp) / file["name"]
            download(store, file, local)
            table = "reviews_v1" if name == "reviews" else name
            if columns is None:
                columns = review_columns(local)
                location = file["path"].rsplit("/", 1)[0]
                check_directory(store, location, file["name"])
            else:
                normalized = Path(tmp) / "normalized.parquet"
                if normalize_nlp(local, normalized, columns) != file["rows"]:
                    raise ImportProblem(422, f"{file['name']} 转换行数与清单不一致")
                location = receipt["path"] + "/publication/" + name
                store.fs.mkdir(location)
                final = location + "/data.parquet"
                temp = receipt["path"] + "/publication/.normalized-" + uuid.uuid4().hex
                try:
                    with normalized.open("rb") as source:
                        store.fs.create(temp, source, normalized.stat().st_size)
                    with store.fs.open(temp) as source:
                        digest = hashlib.sha256()
                        for chunk in iter(lambda: source.read(CHUNK), b""):
                            digest.update(chunk)
                    with normalized.open("rb") as source:
                        local_digest = hashlib.sha256()
                        for chunk in iter(lambda: source.read(CHUNK), b""):
                            local_digest.update(chunk)
                    if digest.digest() != local_digest.digest():
                        raise ImportProblem(502, "NLP Parquet 回读校验失败")
                    store.fs.publish(temp, final, overwrite=True)
                finally:
                    if store.exists(temp):
                        store.fs.remove_file(temp)
                normalized.unlink()
                check_directory(store, location, "data.parquet")
            local.unlink()
            register(client, db, table, columns, location)
            counts[table] = scalar(client, f"SELECT COUNT(*) AS n FROM {db}.{table}")
            if counts[table] != file["rows"]:
                raise ImportProblem(422, f"{table} 的 Hive 行数与上传清单不一致")
            LOG.info("Batch %s registered %s (%s rows)", batch, table, counts[table])
    validate(client, db, names)
    for sql in statements(db):
        LOG.info("Batch %s: %s", batch, sql.split(" STORED ")[0].split(" AS ")[0])
        client.execute_dataset_ddl(sql)
    for suffix in ("", "_en", *(("_rbt3",) if rbt3 else ())):
        client.execute_dataset_ddl(topic_distribution(db, suffix))
    # Verify the same required cardinalities that the version page expects.
    patches = scalar(client, f"SELECT COUNT(*) AS n FROM {db}.patches")
    days = scalar(client, f"""SELECT COUNT(*) AS n FROM {db}.patch_daily
        WHERE language_group IN ('all','chinese','en')""")
    if not patches or days != patches * 29 * 3:
        raise ImportProblem(422, "版本逐日统计未覆盖全部 29 日窗口和三种语种分组")
    result = {"batch": batch, "database": db, "prepared_at": datetime.now(timezone.utc).isoformat(),
              "rbt3": rbt3, "rows": counts, "patches": patches, "daily_rows": days,
              "files": {f["name"]: f["sha256"] for f in receipt["files"]}}
    write_json(store, receipt_path(store, batch), result)
    return result


def activate(store, batch):
    if not enabled():
        raise ImportProblem(503, "未启用 Hive 批次发布")
    client = get_hive()
    rbt3 = False
    if batch != "v1":
        receipt = store.receipt(batch)
        ready = read_json(store, receipt_path(store, batch))
        if not ready or ready.get("batch") != batch or ready.get("database") != database_for(batch):
            raise ImportProblem(409, "请先完成 Hive 建表与验收")
        if ready["files"] != {f["name"]: f["sha256"] for f in receipt["files"]}:
            raise ImportProblem(409, "发布回执与上传文件清单不一致")
        db = database_for(batch)
        rbt3 = ready["rbt3"]
        required_tables = {table for tables in TABLES.values() for table in tables}
        if rbt3:
            required_tables.update(OPTIONAL_TABLES)
        actual_tables = {str(value).lower() for row in client.query(f"SHOW TABLES IN {db}") for value in row.values()}
        if required_tables - actual_tables:
            raise ImportProblem(409, "批次 Hive 表不完整，请核对验收数据库")
        if scalar(client, f"SELECT COUNT(*) AS n FROM {db}.patches") != ready["patches"]:
            raise ImportProblem(409, "批次 Hive 版本目录已发生变化")
    client.execute_dataset_ddl("CREATE DATABASE IF NOT EXISTS game_review_upload")
    verb = "ALTER VIEW" if pointer_exists(client) else "CREATE VIEW"
    client.execute_dataset_ddl(f"{verb} {POINTER} AS SELECT '{batch}' AS batch_id, "
                               f"{str(rbt3).lower()} AS rbt3")
    return {"active_batch": batch}
