# 首页接入 Hive 说明

`/api/index` 与 `/api/meta` 的数据来源从静态包切到 Hive，前端首页的搜索、筛选、排序逻辑不变。

## 三条查询

| 需求 | 表 | 字段 |
| --- | --- | --- |
| 12 款游戏名称、AppID、评测总数 | `game_reviews.reviews_v1` | `appid`、`COUNT(*)` |
| 26 个版本及发布时间 | `steam_dw.dim_patch` | `patch_id`、`patch_name`、`title_zh`、`release_date` |
| 各版本更新前后推荐率与变化 | `steam_dw.ads_patch_compare` | `before_rate`、`after_rate`、三段评论数 |

另外查一次 `steam_dw.dim_item` 拿每个版本的改动条目数，用于首页版本表的 `item_count`。

**三张表分开查，不在 Hive 里 JOIN。** 评测表在 `game_reviews` 库、维表在 `steam_dw` 库，
跨库 JOIN 会多一次 shuffle，而单表聚合结果只有十几行。取回来在 Python 里按 `appid` / `patch_id`
对齐更快，也能顺手把两边 `appid` 类型不一致的问题挡掉。

## 量纲与 delta

Hive 里 `before_rate` / `after_rate` 存的是 **0~1 小数**（0.9745），接口输出 **0~100 百分数**（97.45）。

`delta_pp` 由 `after_rate - before_rate` 在百分数上重算，**不用** `change_percentage_points`。
两者都四舍五入过，直接相减会出现 2.90 和 2.89 这种 0.01 的差，报告和页面数字对不上。

用 `if raw is not None` 判断缺失，不用 `if raw`——后者会把 `rate = 0` 当成没有数据。

## 数据源模式

```bash
python server.py --port 8021                      # auto（默认）
python server.py --port 8021 --data-source hive    # 只查 Hive
python server.py --port 8021 --data-source static  # 只读 data/ 打包数据
```

| 模式 | Hive 可用时 | Hive 不可用时 |
| --- | --- | --- |
| `auto`（默认） | 用 Hive，`source.engine = "hive"` | 回退静态包，`engine = "static"` + `fallback: true` + 原因 |
| `hive` | 用 Hive | **直接报错**，不拿静态数据冒充 |
| `static` | 读 `data/index.js` | 读 `data/index.js` |

`hive` 模式故意不兜底：如果答辩时要证明数据来自 Hive，静默回退会让截图上的数字失去意义。

## 两个性能处理

**熔断窗口（30 秒）。** Hive 连不上时，每次请求都要等 `HIVE_CONNECT_TIMEOUT`（默认 10 秒）才回退，
首页会卡死。现在第一次失败后记下时间，30 秒内直接走静态包、用上次的失败原因，不再重试。

实测：首次 6.36 秒（等超时）→ 之后 0.005 秒。

**ETag 提前短路。** 首页响应里 `generated_at` 是按缓存窗口（60 秒）取整的，所以同一个窗口内
响应体完全相同。`home_etag()` 直接用窗口算出 ETag，让 `do_GET` 在**查询之前**就能返回 304：

```
GET /api/index                          → 200, ETag: W/"home-index-hive-29932400", ~9 KB
GET /api/index (If-None-Match: 上面那个) → 304, 空体
```

实测 304 耗时 2 ms，且不产生任何 Hive 查询。

如果只用内容哈希做 ETag，就得先查一遍库才能算出哈希，等于白查。

## 前端改动

首页顶部加了一条数据来源栏：

```
[HIVE]  steam_dw.dim_patch · steam_dw.ads_patch_compare · game_reviews.reviews_v1 · steam_dw.dim_item
        12 款游戏 / 26 个版本  · 数据时间 2026-11-29T17:21
```

回退时变成红框：

```
[静态包（Hive 不可用）]  回退原因：HiveTimeout: Hive connection or transport timed out
```

这样截图上的数字能追溯到来源，不会把静态包的数字当成 Hive 口径。

顺带改了两处：

- 「全部 12 款」改成 `{{ data.games.length }}`，Hive 里游戏数变了文案不会错
- 空状态按原因区分：关键词搜不到 → 「没有匹配「xxx」的游戏」；
  筛选无命中（比如「口碑回升」一款都没有）→ 「当前没有符合「口碑回升」条件的游戏，换成「全部」看看」

## 验证

用 `hive_warehouse` 的 parquet 建同名 schema，让 SQL 原样跑（`test_home_api.py`，12 项）：

| 检查 | 结果 |
| --- | --- |
| 12 款游戏 / 26 版本 | 全部返回 |
| 星露谷 1.5 | 97.45 → 98.42，delta 0.97，窗口 6,076 |
| rate 量纲 | 全部在 0~100，不是 0~1 |
| delta 口径 | 逐条等于 after−before |
| 游戏排序 | 按评测总数降序 |
| latest / first | 等于发布时间首尾 |

完整 HTTP 链路用假 Hive 客户端测（`test_home_hive_e2e.py`，9 项）：date / Decimal 序列化、
缺对比行的版本容错、ETag 304 不重查、参数校验、熔断窗口。

前端交互用 CDP 真实点击（`tools/test_home_page.js`）：

| 操作 | Hive 模式结果 |
| --- | --- |
| 初始 | 12 胶囊 / 26 行 |
| 搜「星露谷」 | 1 胶囊 / 3 行，名称正确 |
| 清除搜索 | 恢复 12 |
| 筛「口碑下滑」 | 7 款，全部是下滑类标签 |
| 排序「口碑变化」 | 首位 Tom Clancy's Rainbow Six Siege，平均 -8.73 pp |
| 排序「名称」 | 首位 星露谷物语 |
| 表按口碑变化 | 首行 ELDEN RING -13.46 pp |
| 表按评论量 | 首行 129,574 |

Hive 模式与静态包模式下这 8 项结果**完全相同**，说明接口切换没有改变业务口径。

单测合计 48 项通过（dataset 13 + server 8 + hive_routes 6 + home_api 12 + e2e 9）。

## 怎么在有 Tailscale 的机器上跑

```bash
# 1. 加入项目 Tailscale 网络，确认能连通
ping hive.hujiayuan.com

# 2. 装依赖（根目录的 uv workspace）
cd <仓库根>
uv sync --locked --all-packages

# 3. 设置环境变量（PowerShell）
$env:HIVE_HOST = 'hive.hujiayuan.com'
$env:HIVE_PORT = '10000'
$env:HIVE_AUTH = 'NONE'
$env:HIVE_DATABASE = 'default'

# 4. 先验证连通性
uv run --locked python -c "from hive_service import get_hive_client; print(get_hive_client().query('SELECT 1 AS ok'))"

# 5. 启动（hive 模式，失败会直接报错，适合验收）
uv run --locked python steam-review-web/server.py --port 8021 --data-source hive
```

打开 <http://127.0.0.1:8021/>，来源条应显示 `HIVE` 和四张表名。

## 本机当前状态

开发机**没有安装 Tailscale**，`hive.hujiayuan.com` 解析到 `100.125.28.104`（Tailscale 网段）但不可达，
`HiveTimeout` 超时。所以：

- 默认 `auto` 模式能跑，但会回退到静态包，来源条显示红框
- 要验证真 Hive，需要先装 Tailscale 并加入项目网络

为了仍然能证明代码正确，加了 `tools/serve_with_fake_hive.py`：用 `hive_warehouse` 的 parquet
冒充 HiveServer2，`--data-source hive` 跑完整链路。上面那些 Hive 模式的验证结果就是用它得到的。
