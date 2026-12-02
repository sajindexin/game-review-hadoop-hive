from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class Settings:
    token: str
    runtime_dir: Path
    databases: frozenset[str]
    writable_tables: frozenset[str]
    hdfs_url: str
    hdfs_user: str
    hdfs_root: str
    hdfs_read_roots: tuple[str, ...]
    max_rows: int = 10000
    local_export_dir: Path | None = None

    def __post_init__(self):
        root = PurePosixPath(self.hdfs_root)
        if not root.is_absolute() or root == PurePosixPath("/") or ".." in root.parts or str(root) != self.hdfs_root:
            raise ValueError("AGENT_HDFS_ROOT must be an absolute, non-root HDFS directory")
        if self.max_rows < 1:
            raise ValueError("AGENT_MAX_QUERY_ROWS must be positive")

    @classmethod
    def from_env(cls):
        root = os.getenv("AGENT_HDFS_ROOT", "/datasets/agent").rstrip("/")
        return cls(
            token=os.getenv("DATA_SERVICE_TOKEN", ""),
            runtime_dir=Path(os.getenv(
                "DATA_SERVICE_RUNTIME", str(Path(__file__).parent / "runtime")
            )).resolve(),
            databases=frozenset(name.strip() for name in os.getenv(
                "AGENT_HIVE_DATABASES",
                "game_reviews,game_review_raw,hadoop_delivery,game_review_upload,nlp_topic,steam_dw,agent",
            ).lower().split(",") if name.strip()),
            writable_tables=frozenset(
                name.strip().lower() for name in os.getenv("AGENT_HIVE_WRITABLE_TABLES", "").split(",") if name.strip()
            ),
            hdfs_url=os.getenv("AGENT_HDFS_URL", ""),
            hdfs_user=os.getenv("AGENT_HDFS_USER", ""),
            hdfs_root=root,
            hdfs_read_roots=tuple(root.strip() for root in os.getenv("AGENT_HDFS_READ_ROOTS", "/datasets").split(",") if root.strip()),
            max_rows=int(os.getenv("AGENT_MAX_QUERY_ROWS", "10000")),
            local_export_dir=Path(os.environ["AGENT_LOCAL_EXPORT_DIR"]).resolve()
            if os.getenv("AGENT_LOCAL_EXPORT_DIR") else None,
        )
