"""Private HTTP endpoints for the WebHDFS importer."""
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from .data_import import BATCH_ID, ImportProblem, ImportStore
from .webhdfs import HdfsError, WebHdfs


class Admin:
    def __init__(self, password="", store=None):
        self.password = password.encode()
        self.store = store
        self.sessions = {}
        self.failures = deque()
        self.lock = threading.Lock()

    @classmethod
    def from_env(cls):
        password = os.getenv("STEAM_ADMIN_PASSWORD")
        endpoint = os.getenv("HDFS_WEB_URL")
        if not password or not endpoint:
            return cls()
        explorer = os.getenv("HDFS_EXPLORER_URL") or endpoint
        nav = urlsplit(explorer)
        if nav.scheme not in {"http", "https"} or not nav.hostname or nav.username or nav.query or nav.fragment:
            raise ValueError("HDFS_EXPLORER_URL 需要填写浏览器能访问的 NameNode 地址")
        fs = WebHdfs(endpoint, os.getenv("HDFS_USER") or "hive", os.getenv("HDFS_DATANODE_URL"),
                     os.getenv("HDFS_NAMENODE_URL"))
        root = os.getenv("HDFS_IMPORT_ROOT", "/datasets/steam_review_imports").rstrip("/")
        return cls(password, ImportStore(fs, root, explorer, os.getenv("HDFS_IMPORT_TMP"),
                                         os.getenv("HDFS_QUERY_RESULTS_ROOT") or None))

    def login(self, handler):
        try:
            length = int(handler.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= 4096 or handler.headers.get_content_type() != "application/json":
            raise ImportProblem(400, "请输入管理员密码")
        try:
            payload = json.loads(handler.rfile.read(length))
            password = payload.get("password") if isinstance(payload, dict) else None
        except (UnicodeError, ValueError):
            password = None
        now = time.monotonic()
        with self.lock:
            while self.failures and self.failures[0] <= now - 60:
                self.failures.popleft()
            if len(self.failures) >= 8:
                raise ImportProblem(429, "密码尝试过于频繁，请稍后再试")
            if not isinstance(password, str) or not hmac.compare_digest(password.encode(), self.password):
                self.failures.append(now)
                raise ImportProblem(401, "管理员密码有误")
            self.failures.clear()
            token = secrets.token_urlsafe(32)
            self.sessions[token] = now + 4 * 3600
        return {"token": token}

    def dispatch(self, h):
        path = urlsplit(h.path).path
        method = h.command
        origin = h.headers.get("Origin")
        if origin and urlsplit(origin).netloc != h.headers.get("Host"):
            raise ImportProblem(403, "请从本站的管理员页面操作")
        token = h.headers.get("Authorization", "").removeprefix("Bearer ")
        now = time.monotonic()
        with self.lock:
            self.sessions = {t: until for t, until in self.sessions.items() if until > now}
            signed_in = token in self.sessions
        if method == "GET" and path == "/api/admin/session":
            return {"enabled": bool(self.store), "authenticated": signed_in,
                    "root": self.store.root if signed_in else None,
                    "cluster": urlsplit(self.store.fs.namenode).netloc if signed_in else None,
                    "fileEndpoint": urlsplit(self.store.fs.endpoint).netloc if signed_in else None}
        if not self.store:
            raise ImportProblem(503, "服务器尚未配置管理员密码与 HDFS 地址")
        if method == "POST" and path == "/api/admin/session":
            return self.login(h)
        if not signed_in:
            raise ImportProblem(401, "请先输入管理员密码")
        if method == "DELETE" and path == "/api/admin/session":
            with self.lock:
                self.sessions.pop(token, None)
            return {"authenticated": False}
        if method == "GET" and path == "/api/admin/cluster":
            return self.store.fs.node_counts()
        if method == "POST" and path == "/api/admin/publication/restore-v1":
            return self.store.publication("v1", "activate")
        if method == "GET" and path in {"/api/admin/imports", "/api/admin/trash"}:
            return {"batches": self.store.history(path.endswith("/trash"))}
        parts = path.removeprefix("/api/admin/").split("/")
        if len(parts) in (2, 3) and parts[0] in {"imports", "trash"} and BATCH_ID.fullmatch(parts[1]):
            batch = parts[1]
            in_trash = parts[0] == "trash"
            if len(parts) == 3:
                if not in_trash and parts[2] == "publication" and method == "GET":
                    return self.store.publication(batch, "status")
                if not in_trash and parts[2] in {"prepare", "activate"} and method == "POST":
                    return self.store.publication(batch, parts[2])
                if not in_trash and parts[2] == "count" and method == "POST":
                    return self.store.export_count(batch)
                if in_trash and parts[2] == "restore" and method == "POST":
                    return self.store.change_batch(batch, "restore")
                raise ImportProblem(404, "找不到该管理员接口")
            if method == "GET":
                return self.store.receipt(batch, in_trash)
            if method == "DELETE":
                if h.headers.get("X-Confirm-Batch") != batch:
                    raise ImportProblem(400, "请先确认要删除的批次")
                return self.store.change_batch(batch, "purge" if in_trash else "trash")
            if method == "PUT" and not in_trash:
                try:
                    length = int(h.headers["Content-Length"])
                    specs = json.loads(h.headers["X-Import-Files"])
                except (ValueError, TypeError):
                    raise ImportProblem(400, "请求缺少文件长度或清单") from None
                if h.headers.get("Transfer-Encoding") or h.headers.get_content_type() != "application/octet-stream":
                    raise ImportProblem(400, "请选择文件后通过导入按钮提交")
                return self.store.import_batch(batch, specs, length, h.rfile)
        raise ImportProblem(404, "找不到该管理员接口")

    def serve(self, h):
        try:
            result = self.dispatch(h)
            status = 201 if h.command == "PUT" else 200
        except ImportProblem as exc:
            status, result = exc.status, {"error": {"message": str(exc)}}
        except HdfsError as exc:
            status = 404 if exc.status == 404 else 502
            result = {"error": {"message": str(exc)}}
        except Exception:
            logging.exception("Admin import failed")
            status, result = 500, {"error": {"message": "导入服务异常，请查看服务端日志和批次目录"}}
        h._send_json(status, result)
