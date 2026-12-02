"""Exercise batch ownership, publication, recovery and deletion without a shared cluster."""
import csv
import gzip
import io
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from backend.data_import import ImportProblem, ImportStore, file_plan
from backend.webhdfs import HdfsError, WebHdfs


class DataNodeRoutingTests(unittest.TestCase):
    def test_keep_path_and_query_when_using_a_published_datanode(self):
        location = "http://datanode2:9864/webhdfs/v1/datasets/test/a%20b?op=OPEN&namenoderpcaddress=namenode%3A8020"
        native = WebHdfs("http://namenode:9870", "hive")
        self.assertEqual(native.data_location(location), location)
        published = WebHdfs("http://namenode:9870", "hive", "http://team-host:9864")
        self.assertEqual(published.data_location(location), location.replace("datanode2:9864", "team-host:9864"))
        with self.assertRaises(ValueError):
            WebHdfs("http://namenode:9870", "hive", "http://team-host/unrelated")
        with self.assertRaises(HdfsError):
            published.data_location("http://datanode2:9864/jmx")

    def test_httpfs_data_step_returns_to_its_own_gateway(self):
        client = WebHdfs("http://team:14000", "hadoop", "http://team:9864", "http://team:9870")
        target = "http://httpfs:14000/webhdfs/v1/datasets/a?op=CREATE&user.name=hadoop&data=true"
        self.assertEqual(client.data_location(target), target.replace("httpfs:14000", "team:14000"))


class MemoryHdfs:
    def __init__(self):
        self.dirs, self.files = {"/"}, {}
        self.corrupt_read = False

    def mkdir(self, path):
        self.dirs.add(path)
        if path.rpartition("/")[0]:
            self.mkdir(path.rpartition("/")[0])

    def metadata(self, method, path, op):
        if path not in self.dirs and path not in self.files:
            raise HdfsError(404, "missing")
        return {"FileStatus": {}}

    def list(self, path):
        self.metadata("GET", path, "GETFILESTATUS")
        children = []
        for item in self.dirs | self.files.keys():
            parent, _, name = item.rpartition("/")
            if parent == path:
                children.append({"pathSuffix": name, "type": "DIRECTORY" if item in self.dirs else "FILE",
                                 "length": len(self.files.get(item, b"")), "modificationTime": 1, "replication": 1})
        return children

    def create(self, path, stream, size):
        self.files[path] = stream.read(size)

    def open(self, path):
        self.metadata("GET", path, "GETFILESTATUS")
        data = self.files[path]
        return io.BytesIO(data + b"x" if self.corrupt_read else data)

    def publish(self, source, destination, overwrite=False):
        if destination in self.dirs or destination in self.files and not overwrite:
            raise HdfsError(409, "exists")
        if source in self.files:
            self.files[destination] = self.files.pop(source)
            return
        for path in self.dirs.copy():
            if path == source or path.startswith(source + "/"):
                self.dirs.remove(path)
                self.dirs.add(destination + path[len(source):])
        for path in self.files.copy():
            if path.startswith(source + "/"):
                self.files[destination + path[len(source):]] = self.files.pop(path)

    def remove_tree(self, path):
        self.dirs = {d for d in self.dirs if d != path and not d.startswith(path + "/")}
        self.files = {p: v for p, v in self.files.items() if p != path and not p.startswith(path + "/")}

    def remove_file(self, path):
        del self.files[path]


class ImportTests(unittest.TestCase):
    batch = "20261202-0123456789abcdef"
    root = "/datasets/test-imports"

    def setUp(self):
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError:
            self.skipTest("admin import requires pyarrow")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fs = MemoryHdfs()
        self.store = ImportStore(self.fs, self.root, "http://namenode:9870", self.tmp.name)
        fields = ("appid", "review_id", "review_text", "language_std", "created_date", "updated_ts", "voted_up")
        out = io.BytesIO()
        pq.write_table(pa.table({k: ["x"] for k in fields}), out)
        self.inputs = [("cleaned_reviews.parquet", out.getvalue()),
                       ("topic_distribution.csv.gz", gzip.compress(b"aspect,sentiment,count\nperformance,positive,1\n"))]

    def upload(self):
        specs = [{"name": name, "size": len(content)} for name, content in self.inputs]
        raw = b"".join(content for _, content in self.inputs)
        return self.store.import_batch(self.batch, specs, len(raw), io.BytesIO(raw))

    def test_publish_trash_restore_purge(self):
        live = self.upload()
        self.assertEqual([f["rows"] for f in live["files"]], [1, 1])
        self.assertEqual([x["id"] for x in self.store.history()], [self.batch])
        trash = self.store.change_batch(self.batch, "trash")
        self.assertTrue(trash["inTrash"])
        self.assertEqual(self.store.history(), [])
        self.assertEqual([x["id"] for x in self.store.history(True)], [self.batch])
        with self.assertRaises(ImportProblem):
            self.upload()
        restored = self.store.change_batch(self.batch, "restore")
        self.assertEqual(restored["files"], live["files"])
        self.store.change_batch(self.batch, "trash")
        self.store.change_batch(self.batch, "purge")
        self.assertFalse(self.store.exists(trash["path"]))
        self.assertEqual(self.store.history(True), [])

    def test_bad_format_and_bad_readback_never_publish(self):
        name, original = self.inputs[1]
        self.inputs[1] = (name, gzip.compress(b"wrong,columns\nx,y\n"))
        with self.assertRaises(ImportProblem):
            self.upload()
        self.assertFalse(self.fs.files)
        self.inputs[1] = (name, original)
        self.fs.corrupt_read = True
        with self.assertRaisesRegex(ImportProblem, "回读校验"):
            self.upload()
        self.assertFalse(self.fs.files)

    def test_export_hive_count_and_preserve_previous_result_on_failure(self):
        receipt = self.upload()
        source = "hdfs://namenode:8020" + receipt["path"] + "/reviews/cleaned_reviews.parquet"
        result_path = receipt["path"] + "/checks/hive-count.json"
        with patch("backend.data_import.query_count", return_value=[(source, 1)]) as sql:
            self.assertEqual(self.store.export_count(self.batch)["hiveCheck"]["review_count"], 1)
            self.store.export_count(self.batch)
            self.assertIn(receipt["path"] + "/reviews", sql.call_args.args[0][0])
            self.assertIn("GROUP BY INPUT__FILE__NAME", sql.call_args.args[0][1])
        old = self.fs.files[result_path]
        for rows in ([], [(source, 2)], [("hdfs://namenode:8020/another/file", 1)]):
            with patch("backend.data_import.query_count", return_value=rows), self.assertRaises(ImportProblem):
                self.store.export_count(self.batch)
            self.assertEqual(self.fs.files[result_path], old)
        trash = self.store.change_batch(self.batch, "trash")
        self.assertEqual(self.fs.files[trash["path"] + "/checks/hive-count.json"], old)
        self.assertEqual(self.store.change_batch(self.batch, "restore")["hiveCheck"]["hdfs_input_file"], source)

    def test_refuse_unowned_batch_and_invalid_names(self):
        self.fs.mkdir(self.root + "/" + self.batch)
        with self.assertRaises(HdfsError):
            self.store.change_batch(self.batch, "trash")
        self.assertTrue(self.store.exists(self.root + "/" + self.batch))
        with self.assertRaises(ImportProblem):
            self.store.change_batch("../other", "purge")
        with self.assertRaises(ImportProblem):
            file_plan([{"name": "cleaned_reviews.parquet", "size": 10}, {"name": "../sample.csv", "size": 10}], 20)

    def test_separate_result_follows_batch_and_survives_interrupted_rename(self):
        receipt = self.upload()
        source = "hdfs://namenode:8020" + receipt["path"] + "/reviews/cleaned_reviews.parquet"
        with patch("backend.data_import.query_count", return_value=[(source, 1)]):
            legacy = self.store.export_count(self.batch)
            self.store.results_root = "/datasets/agent/query-results/steam_review_imports"
            self.assertEqual(self.store.receipt(self.batch)["checkPath"], legacy["checkPath"])
            current = self.store.export_count(self.batch)
        live = self.store.count_path(self.batch)
        trash = self.store.count_path(self.batch, True)
        self.assertEqual(current["checkPath"], live)
        untouched = self.store.results_root + "/other_hive-count.json"
        self.fs.files[untouched] = b"unrelated"
        original_publish = self.fs.publish

        def fail_batch_rename(old, new, overwrite=False):
            if old == receipt["path"]:
                raise HdfsError(500, "rename failed")
            return original_publish(old, new, overwrite)

        with patch.object(self.fs, "publish", side_effect=fail_batch_rename), self.assertRaises(HdfsError):
            self.store.change_batch(self.batch, "trash")
        self.assertTrue(self.store.exists(live))
        self.assertFalse(self.store.exists(trash))
        self.assertEqual(self.store.change_batch(self.batch, "trash")["checkPath"], trash)
        self.assertFalse(self.store.exists(live))
        self.assertEqual(self.store.change_batch(self.batch, "restore")["checkPath"], live)
        self.store.change_batch(self.batch, "trash")
        self.store.change_batch(self.batch, "purge")
        self.assertFalse(self.store.exists(trash))
        self.assertTrue(self.store.exists(untouched))
