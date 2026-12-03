# Steam 评测分析台 · 前端

从游戏目录选取版本，可查看更新前后的评测量和推荐率，按改动查阅已复核的玩家原文。Web 服务同时托管 Vue 页面与 API，版本详情和评测列表通过 HiveServer2 读取共享数据。

## 管理员导入本地交付数据

管理员直接打开 `/admin`。公开页面沿用原来的导航。管理员服务复用本项目的 `server.py`、Vue 路由和构建产物。

在能访问组内 NameNode 和 DataNode 的 Web 后端主机安装 `pyarrow`。下面的 PowerShell 从当前终端读入密码。NameNode 地址采用组内 Hive 配置中的服务名，录制电脑另有可打开的 NameNode 网页地址时用 `HDFS_EXPLORER_URL` 指定。

```powershell
python -m pip install pyarrow
$credential = Read-Host '管理员密码' -AsSecureString
$env:STEAM_ADMIN_PASSWORD = [Net.NetworkCredential]::new('', $credential).Password
$env:HDFS_WEB_URL = 'http://namenode:9870'
$env:HDFS_NAMENODE_URL = 'http://namenode:9870'
$env:HDFS_USER = 'hadoop'
$env:HDFS_IMPORT_ROOT = '/datasets/agent/datasets/steam_review_imports'
$env:HDFS_QUERY_RESULTS_ROOT = '/datasets/agent/query-results/steam_review_imports'
$env:HIVE_HOST = 'hive.hujiayuan.com'
$env:HIVE_PORT = '10000'
$env:HIVE_USERNAME = 'hive'
$env:HIVE_AUTH = 'NONE'
$env:HIVE_DATASET_PUBLICATION = '1'
$env:HIVE_QUERY_TIMEOUT = '600'
python server.py --port 8077 --data-source hive
```

使用现有问答服务的部署，保留当前启动命令中的 `--agent-base`。可用 `HDFS_IMPORT_TMP` 指定服务端的临时磁盘，预留至少一份最大输入文件的空间。独立的管理员入口通过后端密码鉴权，凭据由运行环境提供。

在组员主机的 Docker 网络内，WebHDFS 可以直接访问 Hadoop 返回的 DataNode 服务名。通过 Tailscale 运行后端时，组内发布的 HttpFS 网关是 `http://100.125.28.104:14000`，可设为 `HDFS_WEB_URL`。将 `HDFS_NAMENODE_URL` 和 `HDFS_EXPLORER_URL` 均设为 `http://100.125.28.104:9870`，用于查询节点、发布批次和打开原生目录。也可把 `HDFS_WEB_URL` 设为同一 NameNode，再将 `HDFS_DATANODE_URL` 设为已发布的 `http://100.125.28.104:9864` 进行原生文件传输。两种入口访问同一共享集群。录制电脑通过 Tailscale 直连这些组内地址。

1. 选择完整的 `cleaned_reviews.parquet` 和本地 NLP 程序的结果文件。主题分布、主题情感明细、评论级汇总、改动条目明细及分布/窗口统计均沿用项目输出文件名。页面支持 CSV、CSV.GZ 和对应的 Parquet。
2. 点击「导入到 HDFS」。服务端逐文件检查字段与记录数，写入独立批次，回读 DataNode 的文件并对比 SHA-256，再发布目录。HDFS 批次下包含 `reviews/`、各数据集独立的 `nlp/` 子目录及 `manifest.json`。
3. 打开导入记录，点击「在 HDFS 中查看」核对 NameNode 原生目录。点击「查 Hive 并导出 JSON」，服务通过 HiveServer2 建立会话临时外表，按 `INPUT__FILE__NAME` 汇总行数。输入路径和记录数均核对通过后，结果保存到 `HDFS_QUERY_RESULTS_ROOT/<批次号>_hive-count.json`，包含实际输入文件、Hive 行数、SHA-256 和 SQL。点击回执中的链接可打开对应的 HDFS 目录。已有批次保存在 `checks/hive-count.json` 的结果也可以打开。
4. 「删除批次」将数据目录与相应的查询结果分别移入各自的 `.trash/`。「恢复批次」将两者移回原路径。「永久删除」对已在回收站且经确认的演示批次执行。Hive 外部表按其 LOCATION 读取文件。

### 将导入批次发布给业务页面

连接 Hive 时默认启用批次发布。Web 后端和 [Pi Agent 数据工具服务](../docs/pi-agent.md) 都应连接同一个 HiveServer2，并使用 `HIVE_DATASET_PUBLICATION=1`。管理员运行账号需要在 Hive 中创建独立批次数据库、外部表、ORC 表和视图的权限，以及修改 `game_review_upload.active_dataset` 视图的权限。

发布需要以下六份输入。NLP 文件可以使用 `.csv`、`.csv.gz` 或 `.parquet`。

| 数据集 | 用途 |
| --- | --- |
| `cleaned_reviews.parquet` | 清洗评测、原文及版本窗口统计 |
| `topic_sentiment_detail` | 中文主题情感明细 |
| `topic_sentiment_detail_en` | 英文主题情感明细 |
| `topic_sentiment_review_summary` | 中文评测级情感汇总 |
| `topic_sentiment_review_summary_en` | 英文评测级情感汇总 |
| `item_sentiment_detail` | 官方改动关联及情感明细 |

可选上传中文 RBT3 的 `topic_sentiment_detail_rbt3` 与 `topic_sentiment_review_summary_rbt3`，两份需同时提供。主题分布、改动分布和窗口汇总由明细重新计算。原始上传文件继续保存在 HDFS。当前版本与改动目录来自已有的 Hive 维表（26 个版本、75 项改动），新增版本需要先更新目录。

1. 完成 HDFS 上传，在批次回执中点击「建表并验收」。服务回读文件校验 SHA-256，将 NLP 数据流式转换为 Parquet，并在 `steam_batch_<批次号>` 数据库注册外部表。
2. Hive 核对行数、评测 ID 唯一性、NLP 与清洗评测的语种和日期、主题明细与汇总以及改动条目归属。通过后计算逐日、分阶段、更新前后对比和条目窗口统计。已有复核引文只保留与该批次评测时间、语言、推荐状态、证据文本一致的记录。完整数据的 Hive 作业需要较长时间，终端日志会显示正在处理的表。
3. 验收回执写入批次 HDFS 目录的 `checks/publication.json`，此时还没有切换页面数据。点击「发布此批次」后，单次更新 Hive 的 `game_review_upload.active_dataset` 视图。
4. 刷新首页、版本详情和 NLP 页面可看到生效批次 ID。评测列表按同一批次查询。Pi Agent 的表发现、结构查询和 SQL 查询也解析当前发布批次，查询工件记录批次 ID。原有 v1 数据可通过「切换回 v1」恢复，也可重新发布已验收的历史批次。

发布过程使用单一管理员 Web 服务串行执行。验收失败时可以重试该批次，已验收的批次保留以支持回滚及进行中的查询。已发布数据在 Hive 查询失败时显示错误，避免静态旧数据混入。Hive 不可用时可通过 `--data-source static` 进入离线首页演示模式。

| 验收接口 | 预期结果 |
| --- | --- |
| `GET /api/index` | `source.batch` 为当前批次，逐游戏评测数重新统计 |
| `GET /api/versions/<patch_id>/page` | `batch` 一致，每个语种组有 29 日统计 |
| `GET /api/versions/<patch_id>/reviews` | `batch` 一致，筛选及分页使用该批评测 |
| `GET /api/nlp/overview` | `batch` 一致，返回主题、改动及版本目录 |
| 数据工具服务 `POST /hive/query` | SQL 使用当前批次对应的 Hive 表，结果包含 `batch` |

## 目录

```
steam-review-web/
├─ frontend/             Vue 3 源码（Vite 工程）
│  ├─ index.html         开发入口
│  ├─ vite.config.js     dev 代理 /api → 8077，build 输出到 ../site
│  ├─ package.json       vue 3.5 / vue-router 4.5 / vite 7
│  └─ src/
│     ├─ main.js         应用入口，挂载路由与全局样式
│     ├─ App.vue         顶栏 + router-view + 页脚
│     ├─ router/         路由表，含旧 .html 链接的重定向
│     ├─ api/            /api/* 请求封装（错误归一、404 区分）
│     ├─ lib/            格式化、配色封面、SVG 图表、问答 HTML 与本地规则引擎
│     ├─ components/     GlobalHeader / SubNav / SiteFooter / LineChart / BarChart
│     │                  / EvidenceCard / ReviewCard
│     ├─ views/          HomeView / PatchView / NlpView / AskView
│     └─ styles/         steam.css（从原 assets/ 原样迁入）
├─ site/                 npm run build 产物，server.py 托管这个目录
├─ server.py             本地服务：托管 site + 数据接口 + POST /api/ask
├─ backend/
│  ├─ common.py          统一错误类型 ApiError
│  ├─ dataset.py         静态数据集 → JSON 接口（读 data/*.js 并原样返回）
│  ├─ home.py            首页 /api/index 与 /api/meta 的 Hive 数据源
│  ├─ versions.py        Hive 版本分析接口
│  └─ routes.py          GET 路由分发 + 错误映射
├─ data/
│  ├─ index.js           12 款游戏 / 26 个版本的清单
│  ├─ verified.js        与 Agent 同源的已复核关联和 Steam 原文链接
│  ├─ patches/*.js       每个版本一个数据包（趋势、阶段统计、改动条目、评论样本）
│  └─ nlp/
│     ├─ topics.js       11 类主题情感：语种 × 阶段 × 版本/游戏 四维切片
│     └─ items.js        75 项官方改动的正/负/中性统计与窗口分布
├─ screenshots/          页面截图（本地规则引擎模式）
├─ screenshots-joint/    与检索 Agent 联调的五个步骤截图
├─ screenshots-nlp/      NLP 洞察页截图（旧静态版）
├─ screenshots-vue/      Vue 3 版的四个页面截图
├─ docs/
│  ├─ 首页接入Hive说明.md  index/meta 的 Hive 查询、指标口径与 ETag
│  ├─ Vue3迁移说明.md     前端改造的目录对照、关键决策与验证记录
│  ├─ NLP前端展示说明.md  11 类主题 + 75 项改动的前端落点、口径与验证记录
│  ├─ 联调记录-唐宇杰.md  与 agent-retrieval 的真实联调记录（第 7 章用这份）
│  ├─ joint/*.json       联调时四类问题的完整响应
│  ├─ 联调记录.md        本地自测记录
│  └─ resp-*.json        本地规则引擎的五类响应
├─ test_server.py        问答引擎单元测试
├─ test_dataset_api.py   数据接口与源文件一致性测试
├─ test_home_api.py      首页数据源与查询统计测试（DuckDB）
├─ test_home_hive_e2e.py 首页 HTTP 接口测试（模拟 Hive 客户端）
└─ tools/
   ├─ export_web_data.py 从 parquet + 组内 CSV/JSONL 生成 data/ 的导出脚本
   ├─ export_nlp_data.py 从 NLP 模块结果生成 data/nlp/ 的导出脚本
   ├─ test_nlp_page.js   用 CDP 驱动真实点击，验证 NLP 页的筛选与排序
   ├─ test_home_page.js  验证首页搜索、筛选与排序
   └─ serve_with_fake_hive.py 用 Parquet 数据进行离线联调
```

## 前端技术栈

Vue 3 + Vue Router + Vite，单文件组件写法，源码在 `frontend/src`，构建产物在 `site/`。

| 位置 | 说明 |
| --- | --- |
| `frontend/src/views/` | 四个页面组件：Home / Patch / Nlp / Ask |
| `frontend/src/components/` | 公共组件：顶栏、二级导航、页脚、两张 SVG 图表、引文卡片、评测卡片 |
| `frontend/public/game-art/` | 按 Steam AppID 保存的 12 款游戏官方横幅、封面及宽幅背景图 |
| `frontend/public/patch-art/` | 按版本 ID 保存的官方更新公告配图 |
| `frontend/src/lib/` | 纯函数：格式化、配色与封面、图表绘制、问答 HTML 拼装与本地规则引擎 |
| `frontend/src/api/` | 接口封装，统一处理错误与 404 |
| `frontend/src/styles/steam.css` | 全局样式（原样迁移，类名未改） |
| `site/` | `npm run build` 的产物，由 `server.py` 托管，已入库 |

游戏图片来自 Steam 官方 CDN（`https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/`），文件名为 `header.jpg`、`capsule_616x353.jpg` 和 `library_hero.jpg`。Vite 构建时将 `public/game-art/` 复制到 `site/game-art/`，页面通过本地路径加载。

26 个版本中的 25 个使用各自的官方更新公告配图，来源见 [patch-artwork.json](frontend/src/lib/patch-artwork.json)。L4D2 的 2021 年 7 月 8 日更新为文字公告，使用游戏封面。Vite 构建时将公告图片复制到 `site/patch-art/`。

路由（history 模式）：

| 路径 | 页面 |
| --- | --- |
| `/` | 商店总览：焦点更新、游戏胶囊墙、26 个版本表 |
| `/patch/:patchId` | 版本详情：概览 / 改动条目 / 评测列表 / 问答入口 |
| `/nlp` | NLP 洞察：11 类主题情感 + 官方改动统计 |
| `/ask` | Agent 问答 |

旧的 `index.html` / `patch.html?id=xxx` / `nlp.html` / `ask.html` 仍可访问，
`server.py` 会把它们交给前端路由重定向，历史链接和截图里的地址不会失效。

## 启动步骤

### 完整演示（共享 Hive 与已构建的页面）

在项目的 Tailscale 网络中打开 PowerShell，进入含 `uv.lock` 的仓库根目录，使用 Python 3.12 或更高版本及 uv。以下命令安装公共 Hive 客户端、配置 HiveServer2 并启动 Web 服务。仓库已包含前端构建产物。

```powershell
uv sync --all-packages --locked
$env:HIVE_HOST = 'hive.hujiayuan.com'
$env:HIVE_PORT = '10000'
$env:HIVE_USERNAME = 'hive'
$env:HIVE_DATABASE = 'default'
$env:HIVE_AUTH = 'NONE'
$env:HIVE_CONNECT_TIMEOUT = '45'
$env:HIVE_QUERY_TIMEOUT = '140'
$env:HIVE_DATASET_PUBLICATION = '1'
uv run --locked python steam-review-web/server.py --port 8021 --data-source hive
```

在第二个 PowerShell 窗口验证连接和真实版本页面。

```powershell
(Invoke-RestMethod 'http://127.0.0.1:8021/api/health/hive').status
$page = Invoke-RestMethod 'http://127.0.0.1:8021/api/versions/sdv_20201221_15/page'
$page.source
$page.changes | Select-Object item_id, zh_rule_hits, verified_quote_count
```

健康检查返回 `ok`，版本数据来源返回 `hive`。打开 [星露谷物语 1.5 版本详情](http://127.0.0.1:8021/patch/sdv_20201221_15)，可以切换语种、展开改动引文及翻阅评测。若接口返回 503，先在运行服务的终端检查上述环境变量及 `Test-NetConnection hive.hujiayuan.com -Port 10000`。新部署的集群还需安装下文的改动统计视图。

完整演示使用 `--data-source hive`，首页、版本详情与 NLP 页面直接读共享 Hive。批次发布启用时，查询失败会显示错误。关闭批次发布（`HIVE_DATASET_PUBLICATION=0`）后，旧的 `--data-source auto` 支持首页静态回退。单独演示离线首页可指定 `--data-source static`。[首页接入 Hive 说明](docs/首页接入Hive说明.md)

### 修改前端源码

开发时，在已配置 Hive 的仓库根目录运行 `uv run --locked python steam-review-web/server.py --port 8077`。另开终端，从仓库根目录启动 Vite，开发服务器会把 `/api` 请求转到 8077 端口。

```bash
cd steam-review-web/frontend
npm ci
npm run dev          # http://127.0.0.1:5180
```

改完源码发布：

```bash
cd steam-review-web/frontend
npm run build        # 输出到 steam-review-web/site/
```

**方式三：启动 Pi Agent 问答工作台**

按 [Pi Agent 启动与联调](../docs/pi-agent.md) 分别启动 FastAPI 数据工具服务、Pi Agent 和 Web 服务。打开 `/ask`，即可使用多轮问答、流式工具状态、Hive 查询、报告下载和数据操作确认。

## Hive 版本 API

版本查询复用[公共 Hive 客户端](../docs/hive-service.md)，直接读取[版本统计与复核证据](../docs/hive-data-acceptance.md#3-版本目录hive-统计与模型证据)。在新集群上导入源表后，从仓库根目录执行一次以下 Hive DDL。组内共享集群已安装此视图，日常使用按上文的完整演示步骤启动。

```bash
beeline -u 'jdbc:hive2://hive.hujiayuan.com:10000/default' -n hive -f steam-review-web/sql/version_item_window_counts.hql
```

| 入口 | 可选参数 | Hive 来源及返回内容 |
| --- | --- | --- |
| `GET /api/versions` | `appid` | `patches` 目录及 `patch_comparison` 的全语种 `summary` |
| `GET /api/versions/{patch_id}` | `appid` | 版号、上线日、窗口、公告和全语种摘要 |
| `GET /api/versions/{patch_id}/changes` | `appid`、`item_id` | 官方改动的中英文名称、别名、公告链接、中文规则命中次数及各语种已复核引文数 |
| `GET /api/versions/{patch_id}/stats` | `appid`、`language_group` | `patch_daily`、`patch_phase`、`patch_comparison` 的逐日、阶段和前后统计 |
| `GET /api/versions/{patch_id}/evidence` | `appid`、`item_id`、`phase`、`language_group`、`offset`、`limit` | `verified_quotes` 的原句、复核标记、公告、Steam 原页和分页 |
| `GET /api/versions/{patch_id}/page` | `appid` | 版本与公告、三种语种视图的 29 天及三阶段统计、各改动的中文规则命中次数和已复核引文 |
| `GET /api/versions/{patch_id}/reviews` | `appid`、`phase`、`verdict`、`language_group`、`offset`、`limit` | `game_reviews.reviews_v1` 的窗口评测正文、时间、语种、推荐状态、有用票数、Steam 原页和分页 |

`/patch/{patch_id}` 通过详情页接口读取 Hive。切换全部语种、简繁中文或英语时，阶段统计、推荐率折线和评测量柱图同步更新。阶段推荐率按各阶段的推荐数除以评测数，净变化由未舍入的比例计算。

`hadoop_delivery.v_patch_item_window_counts` 按游戏、版本和官方改动列出两个指标。`zh_rule_hits` 合计 `nlp_topic.item_patch_summary` 中更新前 14 天、发布日和更新后 14 天的中文 NLP 规则命中次数。旧字段 `mentions` 是它的兼容别名。`verified_quote_count` 来自 `hadoop_delivery.verified_quotes`，计入同一条目在 29 天内各语种已核对的引文。一条评测可能采用规则词表之外的措辞，因此规则命中为零的改动也可有复核引文。详情页缓存 5 分钟，原文链接读取 `steam_review_url`。

评测列表在版本详情页的「评测列表」标签按需加载 Hive 数据。查询窗口采用版本目录的 UTC 日期（首尾均包含），按发表时间降序、评测 ID 降序排列。

- `phase`：`all`（默认）、`before`（更新前）、`release`（更新当日）、`after`（更新后）。
- `verdict`：`all`（默认）、`up`（推荐）、`down`（不推荐）。
- `language_group`：`all`（默认）、`chinese`（简体和繁体中文合计），或标准语种代码（如 `zh-Hans`、`zh-Hant`、`en`）。
- `offset`：跳过的评测条数，默认 0。`limit`：每页条数，1–500，默认 100，网页每页 10 条。
- 响应的 `reviews` 为当前页，`has_more` 表示有下一页，`available_language_groups` 来自游戏语种目录。

例如 `GET /api/versions/sdv_20201221_15/reviews?phase=after&verdict=down&language_group=chinese&limit=10&offset=0`。

**主题分析与情感统计（第四部分，`nlp_topic` 库，实时查 Hive，`source: "hive"`，60 秒缓存）**

| 入口 | 可选参数 | Hive 来源及返回内容 |
| --- | --- | --- |
| `GET /api/nlp/stats/distribution` | `lang`（zh/en，默认 zh） | `topic_distribution` / `topic_distribution_en`：11 类主题 × 正/负/中 计数 |
| `GET /api/nlp/stats/summary` | `appid`、`lang` | `topic_sentiment_review_summary`：评论总数、命中主题数、主情感分布、正/负主题对合计 |
| `GET /api/nlp/topics/trend` | `appid`、`aspect`、`lang`、`days`（7–3650，默认 365） | `topic_sentiment_detail`：主题情感按日计数。`days` 口径为「最近 days 个有评论数据的天」（非自然日窗口），SQL 先按日聚合为每日一行再 LIMIT，不截断单日情感 |
| `GET /api/nlp/items/feedback` | `appid`、`item_id` | `item_dict` + `patch_items` + `item_sentiment_detail` + `item_patch_summary`：改动反馈。不给 `item_id` 时以条目字典为基础返回全部官方条目（未被评论命中的补零）；给 `item_id` 时先校验条目归属（appid 与 item_id 不匹配 404），版本窗口以 `patch_items` 目录为基础关联命中统计（零命中条目补齐 `patch_id` 归属与四项窗口零值，如星露谷 1.6 的 `sdv_20240319_16`），返回单条目情感分布 + 版本窗口计数（pre_14d / release_day / post_14d / out_of_window，与第三部分版本目录对齐），三项统计同一范围 |
| `GET /api/nlp/reviews` | `appid`、`aspect`、`sentiment`、`lang`、`offset`、`limit`（默认 50、最大 500） | `topic_sentiment_detail`：按主题+情感筛评论，带 `evidence` 引文，按置信度降序（并列时 aspect、review_id 次级排序保证稳定）分页 |

- `appid` 为可选过滤条件：省略时聚合全部游戏（与第一部分 `/api/versions` 目录口径一致），返回中的 `appid` 为 `null`。
- `aspect` 为 11 类主题 ID：content / level_design / multiplayer / graphics / performance / story / controls / monetization / cheating / audio / community；`sentiment` 为 positive / negative / neutral。输入错误 400，条目不存在或不属于该游戏 404。
- `lang=en` 时自动切换英文结果表（`topic_sentiment_detail_en` 等）。中文与英文结果表均为**规则弱标注口径**；中文 RBT3 模型口径的结果表不通过本接口提供，避免与弱标注统计混淆。
- `GET /api/nlp/overview` 一次返回同批次主题、改动和游戏目录。原有 `GET /api/nlp/topics`、`GET /api/nlp/items` 在发布模式中也查询 Hive，关闭发布模式时使用离线包。

- `language_group` 默认 `all`。推荐率取 0–1 的比例，分母为零时返回 `null`。`change_percentage_points` 采用 Hive 表原精度，星露谷物语 1.5 的全语种前后差显示为 `+0.96` 个百分点。
- 引文 `phase=all` 查询完整复核库。指定 `before`、`release` 或 `after` 时，按所选阶段的编辑时间截止规则筛选。`chinese` 汇总简中和繁中。`available` 为筛选后的总数，`offset` 默认 0，`limit` 默认 100、最大 500。
- 成功响应标有 `source: "hive"`。无引文时返回空数组。输入错误为 400，找不到版本、改动或统计语种为 404。连接异常及超时沿用公共错误结构。小查询使用公共客户端的 60 秒缓存。

```text
GET /api/health/hive
GET /api/versions?appid=413150
GET /api/versions/sdv_20201221_15/changes?item_id=S15_01
GET /api/versions/sdv_20201221_15/stats?language_group=all
GET /api/versions/sdv_20201221_15/evidence?item_id=S15_01&phase=after
GET /api/versions/sdv_20201221_15/page
```

## 页面入口

| 入口 | 地址 | 内容 |
| --- | --- | --- |
| 商店总览 | `/index.html` | 焦点更新、游戏胶囊墙、筛选工具条、26 个版本一览表 |
| 按口碑筛选 | `/index.html?q=星露谷` | 关键词过滤游戏与版本表 |
| 版本详情 | `/patch.html?id=sdv_20201221_15` | 统计卡、推荐率趋势、每日评论量、三阶段、分语种 |
| 改动与引文 | `/patch.html?id=sdv_20201221_15&item=S15_01` | 展开指定改动条目的引文面板 |
| 评测列表 | `/patch/sdv_20201221_15?tab=reviews` | 按阶段 / 推荐状态 / 语种筛选，后端分页，每条带 Steam 原文链接 |
| NLP 洞察（全局） | `/nlp.html` | 11 类主题情感分布 + 75 项官方改动统计 |
| NLP 洞察（按版本） | `/nlp.html?patch=sdv_20201221_15&lang=zh&phase=after` | 单版本 + 语种 + 更新阶段的切片 |
| Agent 问答 | `/ask.html?patch=sdv_20201221_15` | 选版本、提问、看引文、点原文 |

## 数据来源与口径

| 内容 | 来源 |
| --- | --- |
| 评测明细（4,884,580 条） | `team_package_v1/游戏评论交付/releases/v1/data/cleaned_reviews.parquet` |
| 阶段 / 逐日 / 前后对比统计 | `game-update-feedback-analysis/黄静雯_全组Hive统计/*.csv` |
| 版本与改动条目 | `game-update-feedback-analysis/黄静雯_全组版本与改动/{patches,items}/*.jsonl` |
| 游戏评论总数 | `team_package_v1/游戏评论交付/releases/v1/reports/game_counts.csv` |

- **窗口**：更新日前 14 天、更新当日、更新后 14 天（UTC 日期切分），与组内 Hive 统计完全一致。
- **推荐率**：`voted_up = true` 的评论数 ÷ 窗口内有效评论数，缺失 `voted_up` 不计入。
- **两种评论口径**（页面上均有标注，报告里请用 Hive 口径）：
  - `window_reviews_total`：Hive 口径，三阶段有效评论合计，对应 `分阶段统计.csv`；
  - `pool_reviews`：其中正文长度 40–1400 的可分析样本数，用于抽取引文与评测样本。
- **版本页改动统计**采用共享 Hive 的中文 NLP 规则命中次数。历史导出包里的 `mentions` 来自导出脚本的别名子串匹配。核对当前版本页时请使用上文的 Hive 视图。
- **评论样本**：每版本从窗口内取 200 条高赞 + 700 条随机，过滤 ASCII 艺术刷屏后，
  优先保留 7 条中文样本，再按阶段与极性补齐，约 27 条/版本。
- **原文链接**：`https://steamcommunity.com/profiles/<steamid>/recommended/<appid>/`。
  Steam 同一用户对同一游戏只有一条评测，用 `steamid + appid` 即可定位，实测返回 200。

## 重新生成数据

```bash
# 依赖：duckdb（pip install duckdb）
python steam-review-web/tools/export_web_data.py \
  --parquet team_package_v1/游戏评论交付/releases/v1/data/cleaned_reviews.parquet \
  --analysis game-update-feedback-analysis \
  --out steam-review-web/data
```

更新已复核引文库时，在 `agent-retrieval` 目录运行：

```powershell
python -m tools.build_knowledge `
  --parquet "<v1 发布包>/releases/v1/data/cleaned_reviews.parquet" `
  --out data `
  --web-verified-out ../steam-review-web/data/verified.js
```

当前版本详情页从 Hive 的 `verified_quotes` 读取原句与 Steam 链接。`data/verified.js` 供导出接口使用，也可与同批 Agent 复核索引核对。

## 接口契约

公共 Hive 服务连接配置见 [Hive 服务使用文档](../docs/hive-service.md)。

配置 Hive 后，可在仓库根目录通过 `uv run --locked python steam-review-web/server.py --port 8021` 启动联调服务。

### 数据读取接口（GET）

页面数据统一走接口，不再用 `<script src="data/*.js">` 注入全局变量。
版本概览、改动条目、复核引文和评测列表通过 Hive 接口加载。

| 接口 | 说明 | 大小 | 缓存 |
| --- | --- | --- | --- |
| `GET /api/meta` | 轻量元信息：12 款游戏 + 26 个版本 ID 清单（数据源可选 Hive） | 1.7 KB | ETag |
| `GET /api/index` | 完整总览：游戏、版本、推荐率区间（数据源可选 Hive） | 9 KB | ETag |
| `GET /api/versions/<patch_id>/page` | 版本详情、三种语种的统计、改动和复核引文 | 随版本而异 | 服务端 5 分钟 |
| `GET /api/patch/<patch_id>` | 单个版本包：趋势、阶段统计、改动条目、评论样本 | 平均 23 KB | ETag |
| `GET /api/nlp/topics` | 11 类主题情感的四维切片 | 145 KB | ETag |
| `GET /api/nlp/items` | 75 项官方改动的正/负/中性统计 | 34 KB | ETag |
| `GET /api/verified` | 已复核引文索引（可用 `?patch_id=` 过滤到单版本） | 403 KB / 31 KB | ETag |
| `GET /api/health/hive` | Hive 探活 | 极小 | 不缓存 |

缓存策略：响应带弱 ETag（内容 SHA-256 前 32 位）+ `Cache-Control: no-cache`，
浏览器下次请求带 `If-None-Match`，命中返回 `304` 空体。数据更新后摘要变化，自动失效。

错误统一返回 JSON，HTTP 状态码与 `code` 对应：

```json
{ "error": { "code": "patch_not_found", "message": "找不到版本：nope" } }
```

| 场景 | 状态码 | code |
| --- | --- | --- |
| 未知路径 | 404 | `not_found` |
| 版本不存在 | 404 | `patch_not_found` |
| `patch_id` 含非法字符 | 400 | `invalid_patch_id` |
| 该接口不接受查询参数 | 400 | `invalid_request` |

`patch_id` 只允许 `[A-Za-z0-9_]`，`/api/patch/../server` 这类路径穿越会被拒绝（有单测覆盖）。

`/api/verified` 支持按版本过滤，这是接口相对静态脚本最实际的收益：

```
GET /api/verified?patch_id=sdv_20201221_15   →  31 KB（39 条）
GET /api/verified                            → 403 KB（469 条）
```

上述两个示例为历史数据包接口。当前版本页的引文来自 Hive 详情接口。

### 取数方式

Vue 版只走 `/api/*` 接口，`frontend/src/api/index.js` 统一封装：

- 网络异常 → 抛「网络请求失败，请确认后端已启动」
- 404 → 抛出后端返回的 `error.message`（业务错误，不做兜底）
- 其它非 2xx → 用状态码兜底

`file://` 直接双击 `site/index.html` 不再可用（ES Module 与 history 路由都需要 http）。
要看页面请起 `server.py`，或 `cd site && python -m http.server`（此时只有静态页，接口会失败）。

在版本详情页展开改动条目即可查看复核引文及 Steam 原页链接。评测列表在打开标签页时分页查询 Hive。

### Pi Agent 接口

| 接口 | 用途 |
| --- | --- |
| `GET /api/agent/health` | 检查 Pi 服务 |
| `POST /api/agent/stream` | 传入 `session_id`、`question`、可选 `appid` 与 `patch_id`，返回 SSE 文本及工具事件 |
| `POST /api/agent/confirm` | 传入 `session_id`、`operation_id` 与 `approved`，处理待确认修改 |
| `GET /api/agent/artifacts/{id}` | 下载查询结果、图表或报告 |

Web 服务通过 `--pi-agent-base` 转发上述接口。前端默认使用同源 API。

### 历史问答接口（POST）

以下接口用于此前检索模块的联调记录。

```
POST /api/ask
Content-Type: application/json

{ "patch_id": "sdv_20201221_15", "question": "中文玩家怎么看这次更新？" }

→ 200
{
  "intent": "language",
  "answer": "<p>可直接渲染的 HTML</p>",
  "stats": { "before_rate": 97.45, "release_rate": 100.0, "after_rate": 98.42,
             "delta_pp": 0.97, "window_reviews": 6076, "pool_reviews": 4597 },
  "citations": [
    { "review_id": "81959365", "steamid": "76561198318525543", "language": "zh-Hans",
      "voted_up": true, "created_at": "2020-12-10 10:10:00", "votes_up": 6314,
      "text": "…", "url": "https://steamcommunity.com/profiles/…/recommended/413150/" }
  ]
}
```

识别意图：`overall` / `language` / `items` / `trend` / `negative` / `evidence` / `topic` / `topic_change`。

连接检索 Agent 后即可查询主题分布及更新前后负面反馈变化。主题问答的响应含 `topic_stats`（结构化主题统计）和 `topic_citations`（NLP 数据出处）。

接外部服务时改接口前缀即可，前端不写死地址：

```bash
# 构建时指定，或写进 frontend/.env.local
VITE_API_BASE=http://localhost:8080/review-api npm run build
```

对应 `frontend/src/api/index.js` 里的 `API_BASE`。默认留空表示同源，
由 `server.py` 转发到 `--agent-base`。

## 联调记录

- [`docs/联调记录-唐宇杰.md`](docs/联调记录-唐宇杰.md) —— **与检索 Agent（`feat/agent-retrieval`）的真实联调**，
  五个步骤的截图、接口实际响应、量纲与时序问题的修复记录、降级验证。第 7 章直接用这份。
- [`docs/联调记录.md`](docs/联调记录.md) —— 仅本地规则引擎的自测记录，保留备查。

## 已知限制

- 页面样式模仿 Steam 仅为课程演示，与 Valve 无关。
- 分语种统计中小语种样本可能只有几十条，页面已提示不宜直接下结论。
- 中文规则依赖词表，玩家可用其他措辞谈及同一项改动。各条目旁单独列出已核对原文的引文数，可展开查阅。
