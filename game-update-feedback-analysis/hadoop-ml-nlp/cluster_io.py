"""Read and publish job artifacts using the web application's shared HDFS client."""
import io
import json
import os
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / "steam-review-web"))
from backend.webhdfs import HdfsError, WebHdfs


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


class JobFiles:
    def __init__(self):
        host = os.getenv("HIVE_HOST") or "localhost"
        gateway = os.getenv("HDFS_WEB_URL") or f"http://{host}:14000"
        namenode = os.getenv("HDFS_NAMENODE_URL") or f"http://{host}:9870"
        user = os.getenv("HDFS_USER") or "hadoop"
        data = os.getenv("HDFS_DATANODE_URL") or None
        self.files = WebHdfs(gateway, user, data, namenode)
        self.metadata = WebHdfs(namenode, user, data)

    def status(self, path):
        return self.metadata.metadata("GET", path, "GETFILESTATUS")["FileStatus"]

    def exists(self, path):
        try:
            self.status(path)
        except HdfsError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    def read(self, path):
        with self.files.open(path) as stream:
            return stream.read()

    def json_rows(self, directory):
        for item in self.metadata.list(directory):
            name = item["pathSuffix"]
            if item["type"] != "FILE" or not item["length"] or name.startswith(("_", ".")):
                continue
            with self.files.open(directory + "/" + name) as stream:
                for line in stream:
                    yield json.loads(line)

    def write_once(self, path, data):
        if not self.exists(path):
            self.files.mkdir(path.rsplit("/", 1)[0])
            self.files.create(path, io.BytesIO(data), len(data))
        if self.status(path)["length"] != len(data) or self.read(path) != data:
            raise ValueError("HDFS read-back failed: " + path)
