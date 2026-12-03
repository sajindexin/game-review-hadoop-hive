"""Import locally prepared review and NLP files as one immutable HDFS batch."""
import csv
import gzip
import hashlib
import io
import json
import logging
import re
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from .hive_check import count_sql, query_count
from .webhdfs import HdfsError

CHUNK = 1024 * 1024
MAX_BATCH = 8 * 1024**3
BATCH_ID = re.compile(r"[0-9]{8}-[0-9a-f]{16}")
REVIEW_FILE = "cleaned_reviews.parquet"
REVIEW_KEYS = {"appid", "review_id", "review_text", "created_date", "language_std", "voted_up", "updated_ts"}
NLP_KEYS = {
    "item_distribution": {"item_id", "aspect", "sentiment", "count"},
    "item_patch_summary": {"item_id", "patch_id", "pre_14d", "release_day", "post_14d", "out_of_window"},
    "item_sentiment_detail": {"review_id", "item_id", "sentiment", "evidence"},
    "topic_distribution": {"aspect", "sentiment", "count"},
    "topic_sentiment_detail": {"review_id", "aspect", "sentiment", "evidence"},
    "topic_sentiment_review_summary": {"review_id", "n_aspects", "primary_sentiment"},
}
NLP_FILE = re.compile(r"([a-z0-9_]+?)\.(csv(?:\.gz)?|parquet)")
LOG = logging.getLogger(__name__)


class ImportProblem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def describe(name):
    if name == REVIEW_FILE:
        return "reviews", REVIEW_KEYS
    match = NLP_FILE.fullmatch(name)
    if match:
        table = re.sub(r"_(?:en|rbt3)$", "", match[1])
        if table in NLP_KEYS:
            return "nlp/" + match[1], NLP_KEYS[table]
    raise ImportProblem(400, f"文件 {name[:100]} 不属于项目的清洗明细或 NLP 结果")


def file_plan(specs, length):
    if not isinstance(specs, list) or not 2 <= len(specs) <= 40:
        raise ImportProblem(400, "请选择一份清洗明细和至少一份 NLP 结果")
    targets, plan = set(), []
    for item in specs:
        if not isinstance(item, dict):
            raise ImportProblem(400, "文件清单格式有误")
        name, size = item.get("name"), item.get("size")
        if not isinstance(name, str) or len(name) > 100 or type(size) is not int or size <= 0:
            raise ImportProblem(400, "文件名或文件大小有误")
        folder, required = describe(name)
        if folder in targets:
            raise ImportProblem(400, "同一个数据集只需选择一种格式")
        targets.add(folder)
        plan.append((name, size, folder, required))
    if "reviews" not in targets:
        raise ImportProblem(400, "请选择项目的 cleaned_reviews.parquet")
    if length > MAX_BATCH:
        raise ImportProblem(413, "单次导入上限为 8 GiB")
    if sum(row[1] for row in plan) != length:
        raise ImportProblem(400, "请求长度与所选文件大小不一致")
    return plan


def inspect_file(path, required):
    try:
        if path.suffix == ".parquet":
            try:
                import pyarrow.parquet as parquet
            except ImportError as exc:
                raise ImportProblem(503, "管理员服务需要安装 pyarrow 才能校验 Parquet 文件") from exc
            with parquet.ParquetFile(path) as data:
                columns, rows = data.schema_arrow.names, data.metadata.num_rows
        else:
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt", encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle, strict=True)
                columns = next(reader, [])
                if not required.issubset(columns):
                    raise ImportProblem(422, f"{path.name} 缺少项目字段 {', '.join(sorted(required.difference(columns)))}")
                rows = 0
                for row in reader:
                    if not row:
                        continue
                    if len(row) != len(columns):
                        raise ImportProblem(422, f"{path.name} 的第 {reader.line_num} 行列数不符")
                    rows += 1
    except (ValueError, OSError, EOFError, csv.Error) as exc:
        raise ImportProblem(422, f"{path.name} 文件不完整或无法按所选格式读取") from exc
    if not required.issubset(columns):
        raise ImportProblem(422, f"{path.name} 缺少项目字段 {', '.join(sorted(required.difference(columns)))}")
    if rows == 0:
        raise ImportProblem(422, f"{path.name} 没有数据行")
    return rows


class ImportStore:
    def __init__(self, fs, root, explorer, temporary=None, results_root=None):
        for folder in filter(None, (root, results_root)):
            if not re.fullmatch(r"(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)+", folder):
                raise ValueError("HDFS 发布目录和查询结果目录需要填写专用绝对路径")
        self.fs = fs
        self.root = root
        self.results_root = results_root
        self.explorer = explorer.rstrip("/")
        self.temporary = temporary
        self.writer = threading.Lock()

    def batch_path(self, batch, trash=False):
        if not BATCH_ID.fullmatch(batch):
            raise ImportProblem(400, "批次号无效")
        return self.root + ("/.trash/" if trash else "/") + batch

    def count_path(self, batch, trash=False):
        batch_dir = self.batch_path(batch, trash)
        if self.results_root:
            return self.results_root + ("/.trash/" if trash else "/") + batch + "_hive-count.json"
        return batch_dir + "/checks/hive-count.json"

    def read_check(self, batch, path):
        with self.fs.open(path) as handle:
            check = json.loads(handle.read(64 * 1024))
        if check.get("batch_id") != batch:
            raise ImportProblem(409, "HDFS 查询结果的批次号与导入清单不一致")
        return check

    def history(self, trash=False):
        try:
            entries = self.fs.list(self.root + "/.trash" if trash else self.root)
        except HdfsError as exc:
            if exc.status == 404:
                return []
            raise
        batches = sorted(
            (entry for entry in entries if entry["type"] == "DIRECTORY" and BATCH_ID.fullmatch(entry["pathSuffix"])),
            key=lambda e: e["modificationTime"], reverse=True,
        )
        return [{"id": e["pathSuffix"], "time": e["modificationTime"]} for e in batches]

    def receipt(self, batch, trash=False):
        path = self.batch_path(batch, trash)
        with self.fs.open(path + "/manifest.json") as handle:
            manifest = json.loads(handle.read(128 * 1024))
        if manifest.get("id") != batch:
            raise ImportProblem(409, "HDFS 清单中的批次号不匹配")
        # Read actual NameNode directory entries on each visit, including after a service restart.
        for file in manifest["files"]:
            folder, _ = describe(file["name"])
            actual = next((s for s in self.fs.list(path + "/" + folder)
                           if s["type"] == "FILE" and s["pathSuffix"] == file["name"]), None)
            if not actual or actual["length"] != file["size"]:
                raise ImportProblem(409, f"HDFS 目录与导入清单不符，请核对 {file['name']}")
            file.update(size=actual["length"], modified=actual["modificationTime"], replication=actual["replication"],
                        path=f"{path}/{folder}/{file['name']}")
        manifest.update(path=path, inTrash=trash, explorer=self.explorer + "/explorer.html#" + quote(path, safe="/"))
        manifest["countSql"] = count_sql(self.batch_path(batch) + "/reviews")
        for result in dict.fromkeys((self.count_path(batch, trash), path + "/checks/hive-count.json")):
            try:
                manifest["hiveCheck"] = self.read_check(batch, result)
                manifest["checkPath"] = result
                manifest["checkExplorer"] = self.explorer + "/explorer.html#" + quote(result.rsplit("/", 1)[0], safe="/")
                break
            except HdfsError as exc:
                if exc.status != 404:
                    raise
        return manifest

    def export_count(self, batch):
        if not self.writer.acquire(blocking=False):
            raise ImportProblem(409, "有批次正在写入，请稍后再试")
        try:
            receipt = self.receipt(batch)
            review = next(f for f in receipt["files"] if f["name"] == REVIEW_FILE)
            try:
                rows = query_count(receipt["countSql"])
            except Exception as exc:
                LOG.warning("Hive count failed for batch %s", batch, exc_info=True)
                raise ImportProblem(503, "Hive 查数失败，请核对 HiveServer2 的连接和临时外表权限") from exc
            source = urlsplit(str(rows[0][0])) if len(rows) == 1 else None
            if source is None or source.scheme != "hdfs" or source.path != review["path"]:
                raise ImportProblem(409, "Hive 返回的输入路径与本批次的评测文件不一致")
            count = int(rows[0][1])
            if count != review["rows"]:
                raise ImportProblem(409, f"Hive 查得 {count:,} 行，导入清单记录 {review['rows']:,} 行，请核对文件")
            result = {"batch_id": batch, "checked_at": datetime.now(timezone.utc).isoformat(),
                      "source": "HiveServer2", "hdfs_input_file": rows[0][0], "review_count": count,
                      "manifest_review_count": review["rows"], "review_sha256": review["sha256"],
                      "sql": receipt["countSql"]}
            raw = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            final = self.count_path(batch)
            folder = final.rsplit("/", 1)[0]
            self.fs.mkdir(folder)
            temp = folder + "/.hive-count-" + uuid.uuid4().hex
            try:
                self.fs.create(temp, io.BytesIO(raw), len(raw))
                with self.fs.open(temp) as handle:
                    if handle.read(len(raw) + 1) != raw:
                        raise ImportProblem(502, "Hive 查询结果写入后未通过 HDFS 回读校验")
                self.fs.publish(temp, final, overwrite=True)
            except Exception:
                if self.exists(temp):
                    self.fs.remove_tree(temp)
                raise
            return self.receipt(batch)
        finally:
            self.writer.release()

    def exists(self, path):
        try:
            self.fs.metadata("GET", path, "GETFILESTATUS")
        except HdfsError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    def change_batch(self, batch, operation):
        if not self.writer.acquire(blocking=False):
            raise ImportProblem(409, "有批次正在写入，请稍后再试")
        try:
            from_trash = operation in {"restore", "purge"}
            source = self.batch_path(batch, from_trash)
            self.receipt(batch, from_trash)
            if operation in {"trash", "purge"} and self.exists(source + "/checks/publication.json"):
                raise ImportProblem(409, "已验收的发布批次需要保留供历史查询和回滚使用")
            if operation == "purge":
                if self.results_root:
                    result = self.count_path(batch, True)
                    if self.exists(result):
                        self.read_check(batch, result)
                        self.fs.remove_file(result)
                self.fs.remove_tree(source)
            else:
                to_trash = operation == "trash"
                destination = self.batch_path(batch, to_trash)
                if self.exists(destination):
                    raise ImportProblem(409, "目标批次已存在，请刷新目录核对")
                if to_trash:
                    self.fs.mkdir(self.root + "/.trash")
                moved_check = False
                if self.results_root:
                    old_check, new_check = self.count_path(batch, from_trash), self.count_path(batch, to_trash)
                    if self.exists(new_check):
                        self.read_check(batch, new_check)
                        if self.exists(old_check):
                            raise ImportProblem(409, "目标目录已有一份同批次查询结果，请核对后重试")
                    elif self.exists(old_check):
                        self.read_check(batch, old_check)
                        self.fs.mkdir(new_check.rsplit("/", 1)[0])
                        self.fs.publish(old_check, new_check)
                        moved_check = True
                try:
                    self.fs.publish(source, destination)
                except Exception:
                    if moved_check and self.exists(source) and not self.exists(destination):
                        self.fs.publish(new_check, old_check)
                    raise
            if self.exists(source):
                raise ImportProblem(502, "HDFS 原位置仍有该批次，请刷新后核对")
            if operation == "purge":
                return {"id": batch, "removed": source}
            return self.receipt(batch, to_trash)
        finally:
            self.writer.release()

    def publication(self, batch, operation):
        from . import publication

        if operation == "status":
            return publication.status(self, self.receipt(batch))
        if not self.writer.acquire(blocking=False):
            raise ImportProblem(409, "有批次正在写入，请稍后再试")
        try:
            if operation == "prepare":
                return publication.prepare(self, batch)
            return publication.activate(self, batch)
        finally:
            self.writer.release()

    def import_batch(self, batch, specs, length, stream):
        plan = file_plan(specs, length)
        if not self.writer.acquire(blocking=False):
            raise ImportProblem(409, "另一个批次正在写入，请稍后再试")
        final = self.batch_path(batch)
        staging = self.root + "/.upload-" + uuid.uuid4().hex
        created = False
        try:
            if self.exists(final) or self.exists(self.batch_path(batch, True)):
                raise ImportProblem(409, "该批次已经存在，可以从导入记录查看")
            self.fs.mkdir(staging)
            created = True
            files = []
            with tempfile.TemporaryDirectory(prefix="steam-import-", dir=self.temporary) as temp:
                for name, size, folder, keys in plan:
                    local = Path(temp) / name
                    digest = hashlib.sha256()
                    remaining = size
                    with local.open("wb") as target:
                        while remaining:
                            chunk = stream.read(min(CHUNK, remaining))
                            if not chunk:
                                raise ImportProblem(400, "文件传输中断，请重新导入")
                            target.write(chunk)
                            digest.update(chunk)
                            remaining -= len(chunk)
                    rows = inspect_file(local, keys)
                    remote = f"{staging}/{folder}/{name}"
                    self.fs.mkdir(f"{staging}/{folder}")
                    with local.open("rb") as source:
                        self.fs.create(remote, source, size)
                    local.unlink()
                    with self.fs.open(remote) as source:
                        readback = hashlib.sha256()
                        for chunk in iter(lambda: source.read(CHUNK), b""):
                            readback.update(chunk)
                    if readback.digest() != digest.digest():
                        raise ImportProblem(502, f"{name} 的 HDFS 回读校验未通过")
                    files.append({"name": name, "size": size, "rows": rows, "sha256": digest.hexdigest()})
            receipt = {"id": batch, "created": datetime.now(timezone.utc).isoformat(), "files": files}
            raw = json.dumps(receipt, ensure_ascii=False).encode("utf-8")
            self.fs.create(staging + "/manifest.json", io.BytesIO(raw), len(raw))
            self.fs.publish(staging, final)
            created = False
            return self.receipt(batch)
        finally:
            try:
                if created:
                    try:
                        self.fs.remove_tree(staging)
                    except HdfsError:
                        LOG.exception("Could not remove incomplete HDFS batch %s", staging)
            finally:
                self.writer.release()
