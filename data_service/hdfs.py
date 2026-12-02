"""HttpFS client (WebHDFS REST contract)."""
from pathlib import PurePosixPath
from urllib.parse import quote, urljoin, urlsplit

import httpx

from .config import Settings


class HdfsUnavailable(RuntimeError):
    pass


class HdfsClient:
    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        self.transport = transport

    def path(self, value: str, *, write=False, allow_root=False) -> str:
        if not value.startswith("/") or "\\" in value or any(
            part in (".", "..") for part in value.split("/")
        ) or any(ord(char) < 32 for char in value):
            raise ValueError("Expected an absolute HDFS path")
        path = str(PurePosixPath(value))
        if path.startswith("//"):
            raise ValueError("Invalid HDFS path")
        roots = (self.settings.hdfs_root,) if write else self.settings.hdfs_read_roots
        if not any(
            path.startswith(root.rstrip("/") + "/")
            or (path == root.rstrip("/") and (allow_root or not write))
            for root in roots
        ):
            raise ValueError("Path is outside the configured HDFS directories")
        return path

    def request(self, method: str, path: str, op: str, *, content=None, limit=None, **params):
        base = self.settings.hdfs_url.rstrip("/")
        if not base:
            raise HdfsUnavailable("AGENT_HDFS_URL has not been configured")
        query = {"op": op, **params}
        if self.settings.hdfs_user:
            query["user.name"] = self.settings.hdfs_user
        url = f"{base}/webhdfs/v1{quote(path, safe='/')}"
        headers = {"Content-Type": "application/octet-stream"} if content is not None else {}
        try:
            with httpx.Client(timeout=60, transport=self.transport, follow_redirects=False) as client:
                with client.stream(method, url, params=query) as response:
                    if response.status_code in (307, 308):
                        target = urljoin(str(response.url), response.headers["Location"])
                        if urlsplit(target).netloc != urlsplit(base).netloc or urlsplit(target).scheme != urlsplit(base).scheme:
                            raise HdfsUnavailable("HttpFS returned a redirect outside the configured gateway")
                        response.close()
                        with client.stream(method, target, content=content, headers=headers) as redirected:
                            return self._result(redirected, limit)
                    if content is not None:
                        # WebHDFS CREATE uses a body-free first request and a redirected upload.
                        response.raise_for_status()
                        raise HdfsUnavailable("HttpFS did not provide an upload redirect")
                    return self._result(response, limit)
        except httpx.HTTPStatusError as exc:
            raise HdfsUnavailable(f"HttpFS returned HTTP {exc.response.status_code}") from exc
        except httpx.RequestError as exc:
            raise HdfsUnavailable("HttpFS connection failed") from exc

    @staticmethod
    def _result(response, limit):
        response.raise_for_status()
        if limit is None:
            data = response.read()
            return response.json() if data else {"status": "completed"}
        chunks = []
        size = 0
        for chunk in response.iter_bytes():
            remaining = limit - size
            chunks.append(chunk[:remaining])
            size += min(len(chunk), remaining)
            if size >= limit:
                break
        return b"".join(chunks)

    def list(self, path):
        return self.request("GET", self.path(path), "LISTSTATUS")

    def stat(self, path):
        return self.request("GET", self.path(path), "GETFILESTATUS")

    def read(self, path, limit=65536):
        path = self.path(path)
        data = self.request("GET", path, "OPEN", limit=limit, length=limit)
        return {"path": path, "bytes_read": len(data), "text": data.decode("utf-8", errors="replace")}

    def prepare(self, operation):
        if not self.settings.hdfs_url:
            raise HdfsUnavailable("AGENT_HDFS_URL has not been configured")
        action = operation["action"]
        path = self.path(operation["path"], write=True)
        result = {"action": action, "path": path}
        if action == "rename":
            result["destination"] = self.path(operation["destination"], write=True)
            if result["destination"] == path:
                raise ValueError("Destination must differ from source")
        if action in ("create", "replace"):
            result["bytes"] = len(operation["text"].encode("utf-8"))
        return result

    def upload(self, path: str, content: bytes, *, overwrite=False):
        return self.request("PUT", self.path(path, write=True), "CREATE",
                            content=content, overwrite=str(overwrite).lower())

    def mutate(self, operation):
        prepared = self.prepare(operation)
        action, path = prepared["action"], prepared["path"]
        if action in ("create", "replace"):
            result = self.upload(path, operation["text"].encode("utf-8"), overwrite=action == "replace")
        elif action == "mkdir":
            result = self.request("PUT", path, "MKDIRS")
        elif action == "rename":
            result = self.request("PUT", path, "RENAME", destination=prepared["destination"])
        elif action == "delete":
            result = self.request("DELETE", path, "DELETE", recursive="false")
        else:
            raise ValueError("Unsupported HDFS operation")
        if result.get("boolean") is False:
            raise HdfsUnavailable("HDFS operation was rejected")
        return {"status": "completed", **prepared}
