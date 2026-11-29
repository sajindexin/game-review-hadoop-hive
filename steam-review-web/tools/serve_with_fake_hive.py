"""用假 Hive 客户端启动服务，验证 Hive 直连态的页面渲染。

本机没有 Tailscale，连不上 hive.hujiayuan.com，所以用一个返回真实形状数据的
假客户端跑服务，检查"Hive 模式"下首页的数据、来源条、交互是否都正常。
数据用 hive_warehouse 的 parquet 读出来，和真实 Hive 表内容一致。

用法：python tools/serve_with_fake_hive.py --port 8078
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WORKSPACE = ROOT.parents[1]
WAREHOUSE = WORKSPACE / "hive_warehouse"


class ParquetHive:
    """把 hive_warehouse 的 parquet 当成 HiveServer2 用。"""

    def __init__(self):
        import duckdb

        self.con = duckdb.connect()
        self.con.sql("CREATE SCHEMA steam_dw")
        self.con.sql("CREATE SCHEMA game_reviews")
        self.con.sql(
            "CREATE VIEW steam_dw.dim_patch AS SELECT * FROM read_parquet("
            f"'{WAREHOUSE}/dim/dim_patch/dim_patch.parquet')"
        )
        self.con.sql(
            "CREATE VIEW steam_dw.ads_patch_compare AS SELECT * FROM read_parquet("
            f"'{WAREHOUSE}/ads/ads_patch_compare/ads_patch_compare.parquet')"
        )
        self.con.sql(
            "CREATE VIEW steam_dw.dim_item AS SELECT * FROM read_parquet("
            f"'{WAREHOUSE}/dim/dim_item/dim_item.parquet')"
        )
        reviews = (
            WORKSPACE / "team_package_v1" / "游戏评论交付" / "releases" / "v1"
            / "data" / "cleaned_reviews.parquet"
        )
        if reviews.is_file():
            self.con.sql(
                "CREATE VIEW game_reviews.reviews_v1 AS SELECT appid FROM read_parquet("
                f"'{reviews}')"
            )
        else:
            self.con.sql("CREATE VIEW game_reviews.reviews_v1 AS SELECT appid FROM steam_dw.dim_patch")

    def query(self, sql, params=None, *, max_rows=None, cache_ttl=0):
        cur = self.con.sql(sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        return [dict(zip(cols, row)) for row in rows]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8078)
    args = ap.parse_args()

    import server
    from backend import dataset, routes

    fake = ParquetHive()
    routes.get_hive = lambda: fake          # 替换掉真实客户端
    routes.configure_home_source("hive")    # 纯 Hive 模式，回退会直接报错
    dataset.configure(ROOT / "data")

    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), server.Handler)
    print(f"服务（Hive 模式，数据来自 hive_warehouse）: http://127.0.0.1:{args.port}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
