from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import json
from unittest.mock import Mock

from fastapi.testclient import TestClient
import httpx

from data_service.api import create_app
from data_service.config import Settings
from data_service.hdfs import HdfsClient, HdfsUnavailable
from data_service.hive_tools import HiveTools, read_sql, mutation_sql


class DataToolsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Settings(
            token="test", runtime_dir=Path(directory.name),
            databases=frozenset({"game_reviews", "agent"}),
            writable_tables=frozenset({"agent.notes"}),
            hdfs_url="http://gateway:14000", hdfs_user="agent",
            hdfs_root="/datasets/agent", hdfs_read_roots=("/datasets",),
            local_export_dir=Path(directory.name) / "exports",
        )
        self.hive = Mock()
        self.hive.query.return_value = [{"appid": 730, "count": 50}, {"appid": 4000, "count": 40}]
        self.hdfs = Mock(wraps=HdfsClient(self.settings))
        self.hdfs.upload.return_value = {"status": "completed"}
        app = create_app(self.settings, hive=HiveTools(self.settings, lambda: self.hive), hdfs=self.hdfs)
        self.client = TestClient(app, headers={"Authorization": "Bearer test"})

    def test_read_query_and_parameterized_mutation(self):
        sql = "WITH q AS (SELECT appid FROM game_reviews.reviews_v1) SELECT * FROM q"
        self.assertIn("WITH q", read_sql(sql, self.settings))
        for invalid in (
            "DROP TABLE agent.notes", "SELECT 1; DELETE FROM agent.notes",
            "SELECT * FROM other.secret", "SELECT * FROM notes",
            "SELECT reflect('x','y')",
        ):
            with self.subTest(sql=invalid), self.assertRaises(ValueError):
                read_sql(invalid, self.settings)
        sql, params = mutation_sql({
            "table": "agent.notes", "action": "update", "values": {"note": "hello'"},
            "where": {"id": 7},
        }, self.settings)
        self.assertEqual(sql, "UPDATE `agent`.`notes` SET `note` = %s WHERE `id` = %s")
        self.assertEqual(params, ["hello'", 7])

    def test_report_chart_download_and_export(self):
        data = self.client.post("/hive/query", json={"sql": "SELECT appid, COUNT(*) AS count FROM game_reviews.reviews_v1 GROUP BY appid"})
        self.assertEqual(data.status_code, 200, data.text)
        dataset = data.json()
        self.assertEqual(dataset["row_count"], 2)
        chart = self.client.post("/charts", json={
            "dataset_id": dataset["artifact_id"], "title": "Review counts", "kind": "bar",
            "x": "appid", "y": "count",
        }).json()
        self.assertTrue(Path(chart["local_path"]).is_file())
        for extension in ("html", "md", "docx"):
            report = self.client.post("/reports", json={
                "title": "评测数量分析", "format": extension,
                "sections": [{"title": "结果", "text": "CS2: 50, GMOD: 40"}],
                "dataset_ids": [dataset["artifact_id"]], "chart_ids": [chart["artifact_id"]],
            })
            self.assertEqual(report.status_code, 200, report.text)
            self.assertGreater(self.client.get("/artifacts/" + report.json()["artifact_id"]).headers["content-length"], "0")
        export = self.client.post("/export", json={
            "artifact_id": dataset["artifact_id"], "destination": "local", "format": "parquet",
            "path": "counts.parquet",
        })
        self.assertEqual(export.status_code, 200, export.text)
        import pyarrow.parquet as pq
        self.assertEqual(pq.read_table(export.json()["local_path"]).num_rows, 2)
        self.assertEqual(self.client.post("/export", json={
            "artifact_id": dataset["artifact_id"], "destination": "hdfs", "path": "/datasets/agent/reports/counts.csv",
        }).status_code, 200)
        self.hdfs.upload.assert_called_once()

    def test_report_management(self):
        sql = "SELECT appid, COUNT(*) AS count FROM game_reviews.reviews_v1 GROUP BY appid"
        dataset = self.client.post("/hive/query", json={"sql": sql}).json()
        dataset_id = dataset["artifact_id"]
        chart = self.client.post("/charts", json={
            "dataset_id": dataset_id, "title": "Counts", "kind": "bar", "x": "appid", "y": "count",
        }).json()
        chart_id = chart["artifact_id"]
        sections = [{"title": "结果", "text": "中文 **50** < 90\n第二行"}, {"title": "数据来源", "text": "补充说明"}]
        for extension in ("html", "md", "docx"):
            with self.subTest(extension=extension):
                created = self.client.post("/reports", json={
                    "title": "原报告", "format": extension, "sections": sections,
                    "dataset_ids": [dataset_id], "chart_ids": [chart_id],
                }).json()
                report_id = created["artifact_id"]
                route = "/reports/" + report_id
                self.assertEqual(self.client.get(route).json()["sections"], sections)
                # Simulate reports from before structured sections were stored.
                metadata_path = Path(created["local_path"]).parent / "metadata.json"
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                del metadata["sections"]
                metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
                detail = self.client.get(route).json()
                self.assertEqual(detail["sections"], sections)
                self.assertEqual(detail["datasets"][0]["sql"], sql)
                self.assertEqual(detail["charts"][0]["artifact_id"], chart_id)
                changes = {"title": "新报告", "sections": [{"title": "新章节", "text": "修改结果"}],
                           "revision": detail["created_at"]}
                updated = self.client.post(route + "/update", json=changes)
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(updated.json()["created_at"], created["created_at"])
                self.assertEqual(updated.json()["chart_ids"], [chart_id])
                self.assertEqual(updated.json()["dataset_ids"], [dataset_id])
                self.assertEqual(updated.json()["sections"], changes["sections"])
                self.assertEqual(self.client.post(route + "/update", json=changes).status_code, 409)
                download = self.client.get("/artifacts/" + report_id)
                self.assertEqual(download.status_code, 200)
                self.assertIn("%E6%96%B0%E6%8A%A5%E5%91%8A", download.headers["content-disposition"])
                if extension == "docx":
                    from docx import Document
                    from io import BytesIO
                    document = Document(BytesIO(download.content))
                    self.assertIn("修改结果", [paragraph.text for paragraph in document.paragraphs])
                    self.assertEqual(len(document.inline_shapes), 1)
                else:
                    self.assertIn("修改结果", download.text)
                    self.assertIn("数据来源", download.text)
                export = self.client.post(route + "/export", json={"destination": "local", "path": "reports/new." + extension})
                self.assertEqual(export.status_code, 200, export.text)
                self.assertEqual(Path(export.json()["local_path"]).read_bytes(), download.content)
                self.assertEqual(self.client.post(route + "/export", json={"destination": "local", "path": "reports/new." + extension}).status_code, 409)
                exported = self.client.post(route + "/export", json={"destination": "hdfs", "path": "/datasets/agent/reports/new." + extension})
                self.assertEqual(exported.status_code, 200, exported.text)
                self.hdfs.upload.assert_called_with(exported.json()["path"], download.content)
                listed = self.client.get("/reports").json()["reports"]
                self.assertEqual([item["title"] for item in listed], ["新报告"])
                self.assertEqual(self.client.post(route + "/delete", json={}).status_code, 200)
                self.assertEqual(self.client.get(route).status_code, 404)
                self.assertEqual(self.client.get("/reports").json()["reports"], [])
                self.assertTrue(Path(export.json()["local_path"]).is_file())
                for dependency in (dataset_id, chart_id):
                    self.assertEqual(self.client.get("/artifacts/" + dependency).status_code, 200)
                    self.assertEqual(self.client.post("/reports/" + dependency + "/delete", json={}).status_code, 404)

    def test_confirm_exactly_once(self):
        operation = self.client.post("/mutations/prepare", json={
            "service": "hive", "action": "delete", "table": "agent.notes", "where": {"id": 7},
        })
        self.assertEqual(operation.status_code, 200)
        self.hive.execute.assert_not_called()
        path = "/mutations/" + operation.json()["operation_id"] + "/commit"
        self.assertEqual(self.client.post(path).status_code, 200)
        self.assertEqual(self.client.post(path).status_code, 409)
        self.hive.execute.assert_called_once()
        for invalid in (
            {"service": "hive", "action": "delete", "table": "agent.notes"},
            {"service": "hive", "action": "delete", "table": "game_reviews.reviews_v1", "where": {"appid": 730}},
            {"service": "hdfs", "action": "delete", "path": "/datasets/game_reviews/v1"},
            {"service": "hdfs", "action": "delete", "path": "/datasets/agent/../game_reviews"},
        ):
            self.assertEqual(self.client.post("/mutations/prepare", json=invalid).status_code, 400)
        self.assertEqual(self.client.get("/health", headers={"Authorization": ""}).status_code, 401)

    def test_httpfs_protocol(self):
        calls = []

        def handler(request):
            calls.append(request)
            if request.url.params.get("op") == "CREATE" and not request.url.params.get("data"):
                return httpx.Response(307, headers={"Location": str(request.url) + "&data=true"})
            if request.url.params.get("op") == "CREATE":
                return httpx.Response(201, json={})
            if request.url.params.get("op") == "OPEN":
                return httpx.Response(200, content=b"abc")
            return httpx.Response(200, json={"boolean": True})

        client = HdfsClient(self.settings, transport=httpx.MockTransport(handler))
        client.upload("/datasets/agent/file.txt", b"content")
        self.assertEqual(calls[0].content, b"")
        self.assertEqual(calls[1].content, b"content")
        self.assertEqual(client.read("/datasets/agent/file.txt")["text"], "abc")
        self.assertEqual(client.mutate({"action": "rename", "path": "/datasets/agent/file.txt",
                                       "destination": "/datasets/agent/renamed.txt"})["status"], "completed")
        self.assertEqual(client.mutate({"action": "delete", "path": "/datasets/agent/renamed.txt"})["status"], "completed")
        self.assertEqual(calls[-1].url.params["recursive"], "false")
        with self.assertRaises(HdfsUnavailable):
            HdfsClient(self.settings, transport=httpx.MockTransport(
                lambda request: httpx.Response(307, headers={"Location": "http://other/webhdfs/v1/"})
            )).upload("/datasets/agent/file.txt", b"content")


if __name__ == "__main__":
    unittest.main()
