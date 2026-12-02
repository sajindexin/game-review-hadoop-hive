"""Store query results and generate downloadable reports and charts."""
import base64
import csv
from datetime import datetime, timezone
import html
import json
from pathlib import Path
from threading import Lock
from uuid import uuid4, UUID

from fastapi.encoders import jsonable_encoder


class Artifacts:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.chart_lock = Lock()

    def _directory(self, artifact_id: str):
        if str(UUID(artifact_id)) != artifact_id:
            raise ValueError("Invalid artifact ID")
        return self.root / artifact_id

    def metadata(self, artifact_id: str):
        path = self._directory(artifact_id) / "metadata.json"
        if not path.is_file():
            raise FileNotFoundError("Artifact not found")
        return json.loads(path.read_text(encoding="utf-8"))

    def file(self, artifact_id: str):
        meta = self.metadata(artifact_id)
        return self._directory(artifact_id) / meta["filename"]

    def new(self, filename, kind):
        artifact_id = str(uuid4())
        directory = self._directory(artifact_id)
        directory.mkdir()
        return directory, {"artifact_id": artifact_id, "filename": filename, "kind": kind}

    def finish(self, directory, meta):
        path = directory / meta["filename"]
        meta = {
            **meta,
            "bytes": path.stat().st_size,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "local_path": str(path),
        }
        (directory / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return meta

    def query(self, sql, rows):
        directory, meta = self.new("query.csv", "dataset")
        rows = jsonable_encoder(rows)
        columns = list(rows[0]) if rows else []
        with (directory / meta["filename"]).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
        (directory / "rows.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        meta = self.finish(directory, {**meta, "sql": sql, "row_count": len(rows), "columns": columns})
        preview = [
            {key: value[:1200] if isinstance(value, str) else value for key, value in row.items()}
            for row in rows[:30]
        ]
        return {**meta, "preview": preview, "preview_rows": len(preview)}

    def rows(self, artifact_id):
        meta = self.metadata(artifact_id)
        if meta["kind"] != "dataset":
            raise ValueError("Expected a query dataset")
        return json.loads((self._directory(artifact_id) / "rows.json").read_text(encoding="utf-8"))

    def parquet(self, artifact_id):
        import pyarrow as pa
        import pyarrow.parquet as pq

        directory, meta = self.new("query.parquet", "file")
        table = pa.Table.from_pylist(self.rows(artifact_id))
        pq.write_table(table, directory / meta["filename"])
        return self.finish(directory, {**meta, "dataset_id": artifact_id, "row_count": table.num_rows})

    def chart(self, spec):
        rows = self.rows(spec["dataset_id"])
        if not rows:
            raise ValueError("Dataset is empty")
        x, y = spec["x"], spec["y"]
        if x not in rows[0] or y not in rows[0]:
            raise ValueError("Chart columns are missing")
        if len(rows) > 300:
            raise ValueError("Aggregate chart data to at most 300 rows")
        labels = [str(row[x]) for row in rows]
        values = [float(row[y]) if row[y] is not None else float("nan") for row in rows]
        directory, meta = self.new("chart.png", "chart")
        with self.chart_lock:
            from matplotlib import font_manager
            from matplotlib.figure import Figure
            from matplotlib.backends.backend_agg import FigureCanvasAgg
            import matplotlib

            available = {font.name for font in font_manager.fontManager.ttflist}
            fonts = [name for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "Arial Unicode MS") if name in available]
            with matplotlib.rc_context({"font.family": fonts + ["DejaVu Sans"], "axes.unicode_minus": False}):
                figure = Figure(figsize=(10, 5), layout="constrained")
                FigureCanvasAgg(figure)
                axes = figure.subplots()
                if spec["kind"] == "line":
                    axes.plot(range(len(values)), values, color="#1f6b96", marker="o" if len(values) <= 40 else None)
                else:
                    axes.bar(range(len(values)), values, color="#1f6b96")
                ticks = list(range(0, len(labels), max(1, len(labels) // 12)))
                axes.set_xticks(ticks, [labels[i] for i in ticks], rotation=35, ha="right")
                axes.set_xlabel(x)
                axes.set_ylabel(y)
                axes.set_title(spec["title"])
                axes.grid(axis="y", alpha=0.2)
                figure.savefig(directory / meta["filename"], dpi=150)
                figure.clear()
        return self.finish(directory, {**meta, "title": spec["title"], "dataset_id": spec["dataset_id"]})

    def report(self, spec):
        datasets = [self.metadata(item) for item in spec["dataset_ids"]]
        charts = [self.metadata(item) for item in spec["chart_ids"]]
        if any(item["kind"] != "dataset" for item in datasets) or any(item["kind"] != "chart" for item in charts):
            raise ValueError("Incorrect report artifact type")
        report_format = spec["format"]
        directory, meta = self.new(f"report.{report_format}", "report")
        title, sections = spec["title"], spec["sections"]
        path = directory / meta["filename"]
        if report_format == "docx":
            from docx import Document
            from docx.shared import Inches

            document = Document()
            document.add_heading(title, 0)
            for section in sections:
                document.add_heading(section["title"], 1)
                document.add_paragraph(section["text"])
            for chart in charts:
                document.add_heading(chart["title"], 2)
                document.add_picture(str(self.file(chart["artifact_id"])), width=Inches(6))
            document.add_heading("数据来源", 1)
            for dataset in datasets:
                document.add_paragraph(f'{dataset["created_at"]} | {dataset["row_count"]} rows')
                document.add_paragraph(dataset["sql"])
            document.save(path)
        elif report_format == "html":
            escape = html.escape
            body = [f"<h1>{escape(title)}</h1>"]
            for section in sections:
                body.append(f'<h2>{escape(section["title"])}</h2><p>{escape(section["text"])}</p>')
            for chart in charts:
                encoded = base64.b64encode(self.file(chart["artifact_id"]).read_bytes()).decode("ascii")
                body.append(f'<figure><figcaption>{escape(chart["title"])}</figcaption><img src="data:image/png;base64,{encoded}" alt="{escape(chart["title"])}"></figure>')
            body.append("<h2>数据来源</h2>")
            for dataset in datasets:
                body.append(f'<p>{escape(dataset["created_at"])} · {dataset["row_count"]} 条</p><pre>{escape(dataset["sql"])}</pre>')
            path.write_text(
                '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                f'<title>{escape(title)}</title><style>body{{font:16px/1.8 system-ui,sans-serif;max-width:900px;margin:40px auto;padding:0 24px;color:#17283b}}'
                'p{white-space:pre-wrap}img{max-width:100%}pre{white-space:pre-wrap;background:#f2f5f8;padding:12px}</style>'
                + "".join(body) + "</html>", encoding="utf-8"
            )
        else:
            body = [f"# {title}"]
            for section in sections:
                body.extend([f'## {section["title"]}', section["text"]])
            for chart in charts:
                body.append(f'- {chart["title"]}（图表文件 ID：{chart["artifact_id"]}）')
            body.append("## 数据来源")
            for dataset in datasets:
                body.extend([f'{dataset["created_at"]} · {dataset["row_count"]} 条', f'```sql\n{dataset["sql"]}\n```'])
            path.write_text("\n\n".join(body), encoding="utf-8")
        return self.finish(directory, {**meta, "title": title, "format": report_format,
                                       "dataset_ids": spec["dataset_ids"], "chart_ids": spec["chart_ids"]})
