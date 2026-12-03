"""FastAPI tool API consumed by the Pi service."""
import hmac
import json
import logging
import re
from pathlib import Path
from typing import Literal
from uuid import uuid4, UUID
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from sqlglot.errors import SqlglotError

from hive_service.errors import HiveConfigurationError, HiveResultTooLarge, HiveTimeout, HiveUnavailable, HiveQueryError
from .artifacts import Artifacts
from .config import Settings
from .hdfs import HdfsClient, HdfsUnavailable
from .hive_tools import HiveTools

logger = logging.getLogger(__name__)


class Query(BaseModel):
    sql: str = Field(min_length=1, max_length=30000)


class Chart(BaseModel):
    dataset_id: str
    title: str = Field(min_length=1, max_length=200)
    kind: Literal["bar", "line"]
    x: str
    y: str


class Section(BaseModel):
    title: str
    text: str


class Report(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    format: Literal["html", "md", "docx"] = "html"
    sections: list[Section] = Field(min_length=1, max_length=30)
    dataset_ids: list[str] = Field(default_factory=list, max_length=20)
    chart_ids: list[str] = Field(default_factory=list, max_length=10)


class ReportUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    sections: list[Section] = Field(min_length=1, max_length=30)
    revision: str


class ReportExport(BaseModel):
    destination: Literal["local", "hdfs"]
    path: str = Field(min_length=1)


class HiveMutation(BaseModel):
    service: Literal["hive"]
    action: Literal["insert", "update", "delete"]
    table: str
    values: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    where: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class HdfsMutation(BaseModel):
    service: Literal["hdfs"]
    action: Literal["mkdir", "create", "replace", "rename", "delete"]
    path: str
    destination: str = ""
    text: str = Field(default="", max_length=1000000)


class Export(BaseModel):
    artifact_id: str
    destination: Literal["local", "hdfs"]
    path: str = ""
    format: Literal["original", "parquet"] = "original"


def create_app(settings=None, *, hive=None, hdfs=None):
    settings = settings or Settings.from_env()
    if not settings.token:
        raise RuntimeError("Set DATA_SERVICE_TOKEN before starting the service")
    hive = hive or HiveTools(settings)
    hdfs = hdfs or HdfsClient(settings)
    artifacts = Artifacts(settings.runtime_dir / "artifacts")
    plans = settings.runtime_dir / "mutations"
    plans.mkdir(parents=True, exist_ok=True)

    def authorize(authorization: str = Header(default="")):
        if not hmac.compare_digest(authorization, f"Bearer {settings.token}"):
            raise HTTPException(401, "Invalid data service token")

    app = FastAPI(title="Game Review Data Tools", dependencies=[Depends(authorize)])

    @app.exception_handler(ValueError)
    @app.exception_handler(SqlglotError)
    async def invalid(request, exc):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(FileNotFoundError)
    async def missing(request, exc):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(FileExistsError)
    async def conflict(request, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(HiveConfigurationError)
    @app.exception_handler(HiveUnavailable)
    @app.exception_handler(HdfsUnavailable)
    async def unavailable(request, exc):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(HiveTimeout)
    async def timeout(request, exc):
        return JSONResponse(status_code=504, content={"detail": str(exc)})

    @app.exception_handler(HiveQueryError)
    async def query_error(request, exc):
        logger.info("Hive operation failed", exc_info=exc)
        message = str(exc)
        if exc.__cause__ is not None and not isinstance(exc, HiveResultTooLarge):
            message += ": " + str(exc.__cause__)[:1000]
        return JSONResponse(status_code=400, content={"detail": message})

    @app.get("/health")
    def health():
        return {"status": "ok", "hdfs_configured": bool(settings.hdfs_url),
                "writable_tables": sorted(settings.writable_tables)}

    @app.get("/hive/databases")
    def databases():
        return {"databases": hive.databases()}

    @app.get("/hive/tables")
    def tables(database: str):
        return {"tables": hive.tables(database)}

    @app.get("/hive/schema")
    def schema(table: str):
        return {"table": table, "columns": hive.schema(table)}

    @app.post("/hive/query")
    def query(body: Query):
        rows, batch = hive.query_with_batch(body.sql)
        return artifacts.query(body.sql, rows, batch=batch)

    @app.get("/hdfs/list")
    def list_directory(path: str):
        return hdfs.list(path)

    @app.get("/hdfs/stat")
    def stat(path: str):
        return hdfs.stat(path)

    @app.get("/hdfs/read")
    def read(path: str, limit: int = 65536):
        return hdfs.read(path, max(1, min(limit, 65536)))

    @app.post("/charts")
    def chart(body: Chart):
        return artifacts.chart(body.model_dump())

    @app.post("/reports")
    def report(body: Report):
        return artifacts.report(body.model_dump())

    @app.get("/reports")
    def list_reports():
        return {"reports": artifacts.list_reports(),
                "local_export_dir": str(settings.local_export_dir) if settings.local_export_dir else None,
                "hdfs_root": settings.hdfs_root if settings.hdfs_url else None}

    @app.get("/reports/{artifact_id}")
    def report_detail(artifact_id: str):
        return artifacts.report_detail(artifact_id)

    @app.post("/reports/{artifact_id}/update")
    def update_report(artifact_id: str, body: ReportUpdate):
        return artifacts.update_report(artifact_id, body.model_dump())

    @app.post("/reports/{artifact_id}/delete")
    def delete_report(artifact_id: str):
        artifacts.delete_report(artifact_id)
        return {"status": "completed", "artifact_id": artifact_id}

    @app.post("/reports/{artifact_id}/export")
    def export_report(artifact_id: str, body: ReportExport):
        with artifacts.report_lock:
            meta = artifacts.report_metadata(artifact_id)
            if Path(body.path).suffix.lower() != "." + meta["format"]:
                raise ValueError("Export path must use the report's file extension")
            return export(Export(artifact_id=artifact_id, **body.model_dump()))

    @app.get("/artifacts/{artifact_id}")
    def download(artifact_id: str):
        with artifacts.report_lock:
            meta = artifacts.metadata(artifact_id)
            if meta["kind"] != "report":
                return FileResponse(artifacts.file(artifact_id), filename=meta["filename"])
            title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", meta["title"]).strip(" .") or "report"
            filename = f'{title}.{meta["format"]}'
            media_type = {"html": "text/html", "md": "text/markdown",
                          "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}[meta["format"]]
            return Response(artifacts.file(artifact_id).read_bytes(), media_type=media_type,
                            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"})

    @app.post("/export")
    def export(body: Export):
        with artifacts.report_lock:
            meta = artifacts.parquet(body.artifact_id) if body.format == "parquet" else artifacts.metadata(body.artifact_id)
            artifact_id = meta["artifact_id"]
            meta = {key: value for key, value in meta.items() if key != "sections"}
            content = artifacts.file(artifact_id).read_bytes() if body.path else None
        if body.destination == "local":
            if body.path:
                if settings.local_export_dir is None:
                    raise ValueError("Set AGENT_LOCAL_EXPORT_DIR to export to a custom local path")
                path = (settings.local_export_dir / body.path).resolve()
                if not path.is_relative_to(settings.local_export_dir) or path == settings.local_export_dir:
                    raise ValueError("Local path is outside the configured export directory")
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(content)
                meta = {**meta, "local_path": str(path)}
            return {"status": "completed", **meta}
        if not body.path:
            raise ValueError("Specify an HDFS destination path")
        path = hdfs.path(body.path, write=True)
        hdfs.upload(path, content)
        return {**meta, "status": "completed", "path": path}

    @app.post("/mutations/prepare")
    def prepare(body: HiveMutation | HdfsMutation):
        operation = body.model_dump()
        service = hive if body.service == "hive" else hdfs
        summary = service.prepare(operation)
        operation_id = str(uuid4())
        (plans / f"{operation_id}.json").write_text(
            json.dumps(operation, ensure_ascii=False), encoding="utf-8"
        )
        return {"status": "confirmation_required", "operation_id": operation_id,
                "operation": operation, "preview": summary}

    @app.post("/mutations/{operation_id}/commit")
    def commit(operation_id: str):
        if str(UUID(operation_id)) != operation_id:
            raise ValueError("Invalid operation ID")
        plan = plans / f"{operation_id}.json"
        if not plan.is_file():
            raise FileNotFoundError("Operation not found")
        receipt = plans / f"{operation_id}.receipt.json"
        try:
            with receipt.open("x", encoding="utf-8") as stream:
                json.dump({"status": "running"}, stream)
        except FileExistsError:
            raise HTTPException(409, "Operation has already been submitted")
        operation = json.loads(plan.read_text(encoding="utf-8"))
        service = hive if operation["service"] == "hive" else hdfs
        try:
            result = service.mutate(operation)
        except Exception:
            receipt.write_text('{"status":"failed_or_unknown"}', encoding="utf-8")
            raise
        receipt.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return result

    return app
