"""WebHDFS client used by the delivery importer (simple-auth Hadoop clusters)."""
import http.client
import json
from contextlib import contextmanager
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit


class HdfsError(Exception):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(detail)


class WebHdfs:
    def __init__(self, endpoint, user, data_endpoint=None, namenode_endpoint=None):
        self.endpoint = endpoint.rstrip("/")
        self.user = user
        url = urlsplit(self.endpoint)
        if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment or url.username:
            raise ValueError("HDFS_WEB_URL 需要填写 NameNode 的 HTTP(S) 地址")
        self.namenode = (namenode_endpoint or self.endpoint).rstrip("/")
        control = urlsplit(self.namenode)
        if control.scheme not in {"http", "https"} or not control.hostname or control.username is not None or control.query or control.fragment:
            raise ValueError("HDFS_NAMENODE_URL 需要填写 NameNode 的 HTTP(S) 地址")
        self.data_endpoint = urlsplit(data_endpoint) if data_endpoint else None
        if self.data_endpoint:
            target = self.data_endpoint
            if (target.scheme not in {"http", "https"} or not target.hostname or target.path not in ("", "/")
                    or target.username is not None or target.query or target.fragment):
                raise ValueError("HDFS_DATANODE_URL 需要填写已发布的 DataNode HTTP(S) 地址和端口")

    def data_location(self, location):
        # On the Docker network, follow the NameNode as usual. A remote client may have
        # one explicitly published DataNode HTTP service that also runs an HDFS client.
        link = urlsplit(urljoin(self.endpoint + "/", location))
        if (link.scheme not in {"http", "https"} or not link.hostname or link.username is not None
                or not link.path.startswith("/webhdfs/v1/") or link.fragment):
            raise HdfsError(502, "NameNode 没有返回有效的 WebHDFS 文件地址")
        if parse_qs(link.query).get("data") == ["true"]:
            # HttpFS requests the second PUT on the same gateway, sometimes advertising
            # its Docker hostname. Keep the configured public gateway and request path.
            gateway = urlsplit(self.endpoint)
            link = link._replace(scheme=gateway.scheme, netloc=gateway.netloc)
        elif self.data_endpoint:
            link = link._replace(scheme=self.data_endpoint.scheme, netloc=self.data_endpoint.netloc)
        return link.geturl()

    def url(self, path, op, **params):
        query = urlencode({"op": op, "user.name": self.user, **params})
        return f"{self.endpoint}/webhdfs/v1{quote(path, safe='/')}?{query}"

    @contextmanager
    def request(self, method, url, body=None, size=0, allow_redirect=False):
        dest = urlsplit(url)
        if dest.scheme not in {"http", "https"} or not dest.hostname or dest.username:
            raise HdfsError(502, "HDFS 返回了无效的 DataNode 地址")
        cls = http.client.HTTPSConnection if dest.scheme == "https" else http.client.HTTPConnection
        conn = cls(dest.hostname, dest.port, timeout=10, blocksize=1024 * 1024)
        try:
            conn.connect()
            conn.sock.settimeout(120)
            headers = {"Content-Length": str(size), "Content-Type": "application/octet-stream"} if method == "PUT" else {}
            conn.request(method, dest.path + "?" + dest.query, body, headers)
            response = conn.getresponse()
            if not (200 <= response.status < 300 or allow_redirect and response.status == 307):
                try:
                    kind = json.loads(response.read(8192)).get("RemoteException", {}).get("exception", "")
                except (ValueError, UnicodeError):
                    kind = ""
                raise HdfsError(response.status, f"HDFS 返回 HTTP {response.status} {kind}".strip())
            yield response
        except (OSError, http.client.HTTPException) as exc:
            raise HdfsError(502, "连接 HDFS 失败，请检查 NameNode 与 DataNode 地址") from exc
        finally:
            conn.close()

    def metadata(self, method, path, op, **params):
        with self.request(method, self.url(path, op, **params)) as response:
            payload = response.read()
        try:
            return json.loads(payload) if payload else {}
        except (ValueError, UnicodeError) as exc:
            raise HdfsError(502, "HDFS 元数据响应格式异常") from exc

    def mkdir(self, path):
        if not self.metadata("PUT", path, "MKDIRS")["boolean"]:
            raise HdfsError(502, "HDFS 未创建批次目录")

    def list(self, path):
        return self.metadata("GET", path, "LISTSTATUS")["FileStatuses"]["FileStatus"]

    def node_counts(self):
        url = self.namenode + "/jmx?" + urlencode({"qry": "Hadoop:service=NameNode,name=FSNamesystemState"})
        with self.request("GET", url) as response:
            try:
                beans = json.loads(response.read(256 * 1024))["beans"]
                state = next(b for b in beans if type(b.get("NumLiveDataNodes")) is int and type(b.get("NumDeadDataNodes")) is int)
            except (ValueError, KeyError, StopIteration) as exc:
                raise HdfsError(502, "NameNode 未返回 DataNode 实时计数") from exc
        return {"live": state["NumLiveDataNodes"], "dead": state["NumDeadDataNodes"]}

    def create(self, path, stream, size):
        with self.request("PUT", self.url(path, "CREATE", overwrite="false"), allow_redirect=True) as first:
            location = first.getheader("Location")
            if first.status != 307 or not location:
                raise HdfsError(502, "HDFS 未返回上传文件所需的第二步地址")
        with self.request("PUT", self.data_location(location), stream, size) as response:
            if response.status != 201:
                raise HdfsError(502, "DataNode 未确认写入")

    @contextmanager
    def open(self, path):
        with self.request("GET", self.url(path, "OPEN"), allow_redirect=True) as first:
            if first.status == 200:
                yield first
                return
            location = first.getheader("Location")
            if first.status != 307 or not location:
                raise HdfsError(502, "HDFS 未返回文件或读取地址")
        with self.request("GET", self.data_location(location)) as response:
            yield response

    def publish(self, source, destination, overwrite=False):
        # Batches never overwrite. A completed Hive check can atomically replace its earlier JSON.
        params = {"destination": destination, "renameoptions": "OVERWRITE" if overwrite else "NONE"}
        # The native NameNode endpoint implements rename2, including atomic replacement.
        url = self.url(source, "RENAME", **params)
        if self.namenode != self.endpoint:
            url = self.namenode + url[len(self.endpoint):]
        with self.request("PUT", url) as response:
            payload = response.read()
            reply = json.loads(payload) if payload else {}
        if reply.get("boolean", True) is not True:
            raise HdfsError(409, "该批次已存在，请打开导入记录")

    def remove_tree(self, path):
        if not self.metadata("DELETE", path, "DELETE", recursive="true")["boolean"]:
            raise HdfsError(409, "HDFS 未确认删除目录")

    def remove_file(self, path):
        if not self.metadata("DELETE", path, "DELETE", recursive="false")["boolean"]:
            raise HdfsError(409, "HDFS 未确认删除文件")
