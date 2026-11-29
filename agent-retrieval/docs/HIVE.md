# 从 Hive 构建 `data_hive/`（第 5 部分）

这份文档对应分工第 5 部分：**用 Hive 里的 `game_review_upload.gr_*` 生成和 `data/` 完全同格式的
`data_hive/`，现有 `KnowledgeBase` / `Agent` / `Router` / `FastAPI` 一行不改，直接用 `--data data_hive` 跑通。**

- 产物规格、验收口径见第 11 节「与交接文档的对应关系」；
- Hive 连接本身由第 1 部分的公共客户端 `hive_service` 提供，用法见 [`docs/hive-service.md`](hive-service.md)。

## 1. 产物

```
agent-retrieval/
├── data/                   本地基线（tools/build_knowledge.py 生成，不入库）
└── data_hive/              本模块产物（不入库，可随时重建）
    ├── catalog.json        26 个版本 + 75 项改动 + 78 行指标（all/chinese/en）+ 12 款游戏
    ├── corpus.parquet      62,007 条窗口语料（按 patch_id, created_ts, review_id 排序，doc_id 重排）
    ├── bm25.pkl            k1=1.2 / b=0.75，174,859 个词项
    ├── dense.npz           hash-512（配 GRA_BGE_MODEL 时用 BGE）
    ├── verified.json       469 条已复核引文（含 Steam 永久链接、阶段修正）
    ├── verified_bm25.pkl   引文索引（evidence + item_title）
    ├── lexicon_global.json 10 组全局同义词（gr_lexicon_global 还原成 groups）
    ├── nlp.json            条目情感（16 个版本 / 30 项）+ 主题分布（12 款游戏 / 132 个方面）
    └── meta.json           /api/meta 与 /health 用的概况
```

`meta.json` 的自检口径：`docs=62007`、`patches=26`、`items=75`、`verified.count=469`。

## 2. 前置条件

| 项目 | 要求 |
|---|---|
| Python | 3.12 推荐（公共包要求 3.10+；**3.14 上 PyHive 0.7.0 没有 wheel，需要本地编译**） |
| Hive 客户端 | `PyHive[hive_pure_sasl]==0.7.0`、`thrift>=0.16,<1`（装在 `requirements-hive.txt`） |
| 网络 | 加入项目 Tailscale 网络，能连通 `hive.hujiayuan.com:10000`（或 `100.125.28.104:10000`） |
| 代码 | 仓库根目录的 `hive_service/`（第 1 部分的公共客户端） |

环境变量（**不写进代码、不提交**）：

```powershell
$env:HIVE_HOST='hive.hujiayuan.com'
$env:HIVE_PORT='10000'
$env:HIVE_AUTH='NONE'
$env:HIVE_DATABASE='default'
$env:GRA_DATA_SOURCE='hive'          # 构建器默认数据源；不设也是 hive
```

可选：

| 变量 | 默认 | 用途 |
|---|---|---|
| `HIVE_USERNAME` | 当前系统用户 | Hive 会话用户名 |
| `HIVE_QUERY_TIMEOUT` | `60` | 查询时间预算（秒）；语料 62,007 行建议 ≥120 |
| `HIVE_MAX_ROWS` | `10000` | 客户端默认行数上限（构建器对语料显式传 70,000） |
| `GRA_HIVE_DATABASE` | `game_review_upload` | 表所在库 |
| `GRA_REVIEWS_DATABASE` / `GRA_REVIEWS_TABLE` | `game_reviews` / `reviews_v1` | 取游戏评测总数 |
| `GRA_PARQUET_DELIVERY_DIR` | `agent-retrieval/data_delivery` | 离线核对用的 Parquet 交付包目录 |
| `GRA_DATA_DIR` | `data` | 服务和评测脚本默认读哪个产物目录 |
| `GRA_BGE_MODEL` | 空 | 指向本地 BGE 模型目录时改用 BGE 向量 |

先确认连通：

```powershell
python -c "from hive_service import get_hive_client; print(get_hive_client().query('SELECT 1 AS ok'))"
```

## 3. 表与产物字段的对应

| 逻辑表（`src/hive_repo.py`） | Hive 表（`game_review_upload.`） | 行数 | 落到产物 |
|---|---|---:|---|
| `patches` | `gr_patches` | 26 | `catalog.json.patches` |
| `items` | `gr_items` | 75 | `catalog.json.items` |
| `metrics_compare` | `gr_metrics_patch_compare` | 228 → 78 | `catalog.json.metrics` |
| `verified` | `gr_verified_quotes` | 469 | `verified.json` |
| `corpus` | `gr_agent_corpus_62007` | 62,007 | `corpus.parquet` + `bm25.pkl` + `dense.npz` |
| `lexicon_items` | `gr_lexicon_items` | 75 | items 的 `synonyms` / `negative` |
| `lexicon_global` | `gr_lexicon_global` | 58 | `lexicon_global.json` |
| `window_coverage` | `gr_window_coverage` | 26 | 仅核对，不参与产物 |
| `metrics_phase` / `metrics_daily` | `gr_metrics_phase` / `gr_metrics_daily` | 684 / 6,612 | 页面数据，第 4 部分用 |
| `nlp_item_sentiment` | `gr_nlp_item_sentiment_detail` | 1,593 | `nlp.json` 的条目情感，按 `window_bucket` 分阶段（见下） |
| `nlp_topic_detail` | `gr_nlp_topic_detail_zh` | 535,623 | `nlp.json` 中文主题分布（Hive 侧 `GROUP BY appid, aspect, sentiment`） |
| `nlp_topic_detail_en` | `gr_nlp_topic_detail_en` | 1,120,567 | `nlp.json` 英文主题分布，与中文同构但词表独立，行数不同 |

指标只保留 `language_group in (all, chinese, en)`，所以 228 行落成 78 行（26 版本 × 3 语种）。

**NLP 两个易错口径（PR #17 审查修复）**：

- `gr_nlp_item_sentiment_detail` 带 `window_bucket`，取值为
  `pre_14d`（更新前 14 天）/ `release_day`（发布当天）/ `post_14d`（更新后 14 天）/
  `out_of_window`（窗口外）。构建时逐桶落盘到 `nlp.json` 的 `items[patch][item].by_window`，
  问答默认**排除窗口外**。星露谷 1.5 的真实分布是 1 / 0 / 4 / 759，
  构建日志里的 `条目窗口分布` 可直接核对。
- 主题明细（中 / 英）只有 `created_date`，没有 `patch_id` / `window_bucket`。
  构建器按 26 个版本的 `window_start` / `window_end` 在 Hive 侧做
  `GROUP BY appid, created_date, aspect, sentiment`（共享 Hive 拒绝 JOIN 版本），
  再由 `src/nlp.py::compile_topic_windows()` 在 Python 侧按 `release_date` 归入
  `pre_14d` / `release_day` / `post_14d`，落成 `nlp.json.topic_windows`。
  中文 / 英文分别取数，`meta.topic_rows_by_language` 记录两套行数；
  英文表不可用时如实标注，不拿中文表冒充。

## 4. 构建

```powershell
cd agent-retrieval

# 真实 Hive（默认）
python -m tools.build_from_hive --out data_hive

# 或显式指定
$env:GRA_DATA_SOURCE='hive'
python -m tools.build_from_hive --source hive --out data_hive
```

输出示例：

```
数据源：hive
读取版本 / 条目 / 词表 / 指标 ...
读取窗口语料 ...
  corpus rows=62,007
读取已复核引文 ...
建 BM25 ...
建向量 ...
建引文索引 ...

行数核对：
  patches                26  ok
  items                  75  ok
  metrics(3 组)           78  ok
  verified              469  ok
  corpus             62,007  ok
  chinese 主题聚合 396 组 / 535,623 条
  en 主题聚合 396 组 / 1,120,567 条
  nlp.json: 16 个版本 / 30 项条目情感，12 款游戏 / 264 个主题（中英分表）
  条目窗口分布：{'pre_14d': …, 'release_day': …, 'post_14d': …, 'out_of_window': …}
  主题行数：{'chinese': 535623, 'en': 1120567}
```

行数和文档口径不一致时构建器会**直接退出**并列出差异（防止把半份数据写进产物）；
确认是无害差异时加 `--allow-partial`。

### 没有 Tailscale 时：用交付包核对

`Parquet交付_数据入仓` 就是这批表的 Parquet 导出，列名、行数一致。用它可以把整条链路跑通：

```powershell
python -m tools.build_from_hive --source parquet `
  --delivery-dir "C:\path\to\Parquet交付_数据入仓" --out data_hive
```

`--source parquet` 只用于离线核对，不改变 `--source hive` 的行为。

## 5. 启动与验收

```powershell
python -m src.cli --data data_hive meta          # docs/patches/items/verified 自检
python -m src.cli --data data_hive serve --port 8000
curl http://127.0.0.1:8000/health
# {"ok":true,"data_version":"v1","docs":62007,"encoder":"hash-512"}
```

`start.bat` 与 CLI / API 读同一个 `GRA_DATA_DIR`；未设置时自动探测
`data/meta.json`，没有则用 `data_hive/meta.json`，因此**只构建 Hive 索引也能直接启动**：

```powershell
$env:GRA_DATA_DIR='data_hive'
start.bat                                       # 等价于 python -m src.cli --data data_hive serve
```

```powershell
$env:GRA_DATA_DIR='data_hive'
python -m unittest discover -s tests -v           # 77 条（30 smoke + 20 Hive + 8 NLP + 19 审查修复）
python eval/run_acceptance.py                     # 48/48
python eval/run_lexicon_eval.py                   # 39/39 Hit@1
```

也可以不改环境变量，直接 `--data`：

```powershell
python eval/run_acceptance.py --data data_hive
python eval/run_lexicon_eval.py --data data_hive
```

> 验收/回归请保证没有配置 `GRA_LLM_API_KEY` / `DEEPSEEK_API_KEY`：配了会走 LLM 路由，
> 同一个中文问题有时被判定 `language=chinese`，把期望里的英文引文过滤掉（本地基线同样如此）。
> 规则路由下的结果是确定性的。

## 6. 归一化规则（这些决定了能不能和 `data/` 对上）

| 位置 | 规则 | 原因 |
|---|---|---|
| 所有 `appid` | `str()`（语料/指标/引文）；`catalog.patches/items` 保持整数 | 避免 `413150` 与 `"413150"` 比较失败；catalog 的 key 本来就按 `str()` 索引 |
| `aliases_zh` / `aliases_en` / `synonyms` / `negative` | `json.loads`，失败时按逗号兜底 | Hive 里是 JSON 字符串 |
| `items.synonyms` | 只在 `gr_items` 没给时用 `gr_lexicon_items` 补 | 词表是独立表 |
| 语料排序 | `patch_id, created_ts, review_id` 后**重排** `doc_id = 0..n-1` | BM25/向量按行号对齐；和本地构建一致 |
| 语料文本 | 保留原样（构建时已截断到 1000 字符），建索引时再取前 800 | 与 `tools/build_knowledge.py` 保持一致 |
| `verified.phase` | `release_day → release` | 上游两套命名 |
| `verified.created_at` | 由 `created_ts` 按 UTC 反推 | 引文表没有该列 |
| `verified.url` | 优先用表里的 `url`；空则用语料里同 `review_id` 的 Steam 永久链接；再退商店页 | 交付包的引文表只有 `source_url` |
| NaN / NaT | 统一成 `null`（JSON）/ 空串（文本） | 避免出现 `"nan"` 字符串 |
| 指标数值 | 保留 Hive 的 DOUBLE 原值 | 见第 8 节浮点差异 |

## 7. 缓存与性能

- 版本/条目/指标/引文/词表在构建时一次读完，落盘后服务启动**不再连 Hive**；
- 语料 62,007 行走 `max_rows=70000` 且关闭客户端缓存（`hive_service` 只缓存 ≤1,000 行）；
- 实测（`--source parquet`，同规模数据）：构建 **10–12 秒**，其中 BM25 与 512 维哈希向量占大头；
- 服务启动加载 `data_hive/` 约 1–2 秒，`/api/agent/ask` 单题 3–10 ms；
- 表更新后重跑 `tools/build_from_hive.py` 即可；`meta.json.built_at` 与 `catalog.generated_at` 可用来判断新鲜度。

## 8. 已知差异与限制

1. **浮点末位**：本地 `data/` 的指标来自 CSV 十进制文本，Hive 是 DOUBLE，`numbers[].value` 可能差 1 ulp
   （例：`0.9745347698334965` vs `0.9745347698334964`）。`display`、回答文本、验收判定完全一致；
   48 道验收题里 39 题逐字节相同，其余 9 题只有这一处差异。
2. **引文链接**：`gr_verified_quotes` 没有 `url` 列。构建时会先用窗口语料的同一条评测补（396 条），
   剩下的用 `reviews_v1.steamid` 拼（73 条），最终 469 条全部是 Steam 永久链接。
   只在完全没有对应评测时才退回 `store.steampowered.com/app/<appid>/`。
3. **公告全文**：Hive 里只有 `gr_items.description`（官方改动摘要），没有原始公告正文；
   回答继续用 `items`，链接用 `items.source_url`。等采集层补 `announcements` 表再接。
4. **Python 3.14**：PyHive 0.7.0 在 3.14 上要源码编译（本轮已验证会卡在构建依赖下载）；
   真连 Hive 建议 3.12，或用第 1 部分的 uv 环境。
5. **NLP 表不接进 Agent**：`gr_nlp_*` / `nlp_topic.*` 是第 4 部分的页面数据，不参与引文。

## 9. 排错

| 现象 | 原因 / 处理 |
|---|---|
| `HiveResultTooLarge` | 语料没设 `max_rows=70000`；构建器已内置，自己写查询时要注意 |
| `HiveUnavailable` / 连接超时 | 先看 Tailscale 是否在线；域名不行换 `100.125.28.104`；`HIVE_CONNECT_TIMEOUT` 默认 10s |
| `HiveConfigurationError` | `HIVE_HOST` 没设，或 `HIVE_PORT`/`HIVE_DATABASE` 非法 |
| `ModuleNotFoundError: hive_service` | 仓库根目录缺公共包；`src/hive_repo.py` 会把上一级目录加进 `sys.path`，确认 `../hive_service/` 存在 |
| `ModuleNotFoundError: pyhive` | 装 `requirements-hive.txt` |
| `appid` 对不上 | Hive 返回 int，构建器已 `str()`；自己写逻辑时别再比较 int 与 str |
| `aliases_zh` 报 `JSONDecodeError` | 别直接当 list 用，走 `as_json_list()` |
| 验收数字不对 | 确认语料是 62,007 行窗口样本，不是 `reviews_v1` 全量 |
| 排行错版本 | 看 `language_group` 是否为 `all/chinese/en`，以及 `release_rate`/`before_rate` 取值 |
| 行数核对报错退出 | 表没建全或权限不足；确认 10 张 `gr_*` 都能 `SELECT *` |

## 10. 真机实测记录（2026-11-29 凌晨）

环境：本机 `100.71.105.67`（Windows，Python 3.14），对端 `100.125.28.104`（`node.taile33391.ts.net`，relay hkg），
往返 ~110–160 ms。已用 `tailscale up --authkey=...` 入网，`Test-NetConnection 100.125.28.104 -Port 10000` 通过（0.24s）。

实测到的四个坑，都已经在代码里处理：

| 现象 | 原因 | 处理 |
|---|---|---|
| `SELECT *` 返回的列名是 `gr_patches.appid` 这种带前缀的形式，`normalize_*` 拿不到 `appid` | Hive 对 `SELECT *` 会带表名前缀 | `TABLE_COLUMNS` 逐列显式声明并起别名：`SELECT appid AS appid, ...` |
| `ORDER BY` / `GROUP BY` 报 `A tag can only have ASCII characters! Invalid tag - userid=...` | Tez 把用户名塞进 Yarn 标签，Windows 中文用户名直接非法 | 1) 表读取不再 `ORDER BY`，排序放 Python；2) 聚合（取评测总数）前会提示设置 `HIVE_USERNAME=ascii_name`，失败时给出明确报错 |
| 一次拉 62,007 行语料超时/被掐断 | 跨 relay 拉全表，单次结果集太大 | 按 `doc_id` 每 8,000 行分块，块级重试 3 次，落盘到 `.hive_cache/corpus/`，重跑自动续传 |
| `SELECT COUNT(*)` 15.5s、取 1,000 行 28s | Tez 作业启动开销 + 香港中继 | 构建时只做一次；语料块命中缓存后不再访问 Hive |

已知环境依赖：

- `PyHive 0.7.0` 没有 3.14 wheel，需要 `pip install --no-build-isolation --no-deps PyHive==0.7.0`（提前装好 `setuptools`、`wheel`、`future`）；
- 对端 `node` 是台 Windows 机器，**关机/睡眠后就整段不可用**（`ping` 100% 丢包、端口超时），
  群里遇到“刚才还能连、现在连不上”基本都是它睡了。构建前先 `ping 100.125.28.104` 确认。

### 真机构建结果（2026-11-29 16:00）

对端恢复后跑通，`node` 走 direct 直连（不是 relay），**首次 52.7s、命中语料缓存后 45.5s**：

```
数据源：hive
  corpus[0-8,000] ... corpus[56,000-64,000] 6,007 行     ← 8 块
  从 reviews_v1 补到 73/73 条 Steam 链接
行数核对：26 / 75 / 78 / 469 / 62,007  全部 ok
```

| 核对项 | 结果 |
|---|---|
| `meta` | docs 62007 · patches 26 · items 75 · metrics 78 · verified 469 |
| 语料 | 与本地 `data/corpus.parquet` **逐字节相同** |
| 已复核引文 | 与本地 `verified.json` **完全相同**（469 条，`with_steam_url=469`） |
| 冒烟测试 | 50/50 |
| 验收题 | 48/48 |
| 同义词评测 | 39/39 Hit@1 |
| 接口 | `--data data_hive serve` 后 `/health` 返回 `docs:62007`，`/api/agent/ask` 正常作答 |

> 引文链接：`gr_verified_quotes` 没有 `url` 列，其中 396 条能从窗口语料补齐，
> 剩下 73 条由 `reviews_v1.steamid` 拼成 `steamcommunity.com/profiles/<steamid>/recommended/<appid>/`，
> 现在 469 条全部是永久链接，不再退回商店页。

恢复后续跑：

```powershell
$env:HIVE_HOST='hive.hujiayuan.com'; $env:HIVE_USERNAME='tyj'    # 必须是 ASCII
python -m tools.build_from_hive --source hive --out data_hive     # 已拉的语料块会直接复用
```

## 11. 与交接文档的对应关系

| 交接文档要求 | 落点 |
|---|---|
| `tools/build_from_hive.py` | ✅ 新增，支持 `--out/--source/--delivery-dir/--allow-partial` |
| 可选 `src/hive_repo.py` 薄封装 | ✅ 新增，含 `HiveRepo` 与离线 `DeliveryRepo`，SQL 不散落在构建器里 |
| 产物 7 件套 + `meta.json` | ✅ 实跑一致（另加 `lexicon_global.json`） |
| `meta` 显示 26/75/62007/469 | ✅ |
| 48/48、39/39、30/30 | ✅ 48/48、39/39、49/49（原 30 条 + 新增 19 条） |
| `--data data_hive` 启动、API 与本地一致 | ✅ `/health`、`/api/agent/ask`、`/api/qa/examples` 实测；48 题中 39 题逐字节一致 |
| 不改 Agent/Router/API 契约 | ✅ 只加了 `GRA_DATA_DIR` 兜底，接口路径与字段未动 |
| 不把账号密码写进代码 | ✅ 连接参数全在环境变量，代码里只有库名/表名常量 |
| 补 `docs/HIVE.md` | ✅ 本文 |

## 12. 合并进共享 Hive（成果回灌）

`build_from_hive.py` 是「从 Hive 读、在本地建索引」。但分工验收要求第 5 部分的成果
**在共享 Hive 里也能查到**，不能只交一份本地压缩包。因此另有 `tools/merge_into_hive.py`，
把本模块的构建产物回灌成共享 Hive 表。连接参数与 `hive_service` 完全一致，全部走环境变量。

写入的三张表都在 `game_review_upload` 库，前缀 `gr_agent_qa_*`，**不改动任何既有表**：

| 表 | 内容 |
|---|---|
| `gr_agent_qa_delivery` | 交付清单：产物文件、行数、字节数、SHA-256、来源、备注（与 `gr_manifest` 同风格，便于对账） |
| `gr_agent_qa_meta` | 构建指标：语料/版本/条目/引文数量、编码器、数据源、git 提交号、合并时间 |
| `gr_agent_qa_topic_stats` | 主题窗口统计明细：`patch_id × language × phase × aspect × sentiment`，供 main 的主题问答入口使用 |

运行（写入前会自行清理同名的旧表，可重复执行）：

```powershell
$env:HIVE_HOST='hive.hujiayuan.com'; $env:HIVE_PORT='10000'
$env:HIVE_AUTH='NONE'; $env:HIVE_DATABASE='default'; $env:HIVE_USERNAME='hive'
python -m tools.merge_into_hive --data data_hive --commit <提交号>
```

脚本会把行数核对结果写到 `data_hive/hive_merge_receipt.json`。队友复核可直接执行：

```sql
SHOW TABLES IN game_review_upload LIKE 'gr_agent_qa*';
SELECT * FROM game_review_upload.gr_agent_qa_delivery;
SELECT * FROM game_review_upload.gr_agent_qa_meta;
SELECT COUNT(*) FROM game_review_upload.gr_agent_qa_topic_stats;
-- 中文 / 英文更新后负面反馈增加最多的方面
SELECT name, SUM(cnt) AS n FROM game_review_upload.gr_agent_qa_topic_stats
WHERE language='chinese' AND phase='after' AND sentiment='negative'
GROUP BY name ORDER BY n DESC LIMIT 5;
```

> 共享 Hive 上每个写任务（INSERT）需要启动一次 MR，约 4 分钟。**拆批只会
> 成倍增加总耗时**，因此 3,380 行主题统计按整表一次写入，三张表共 3 个写任务。
> 每张表先 `DROP` 再 `CREATE` 再写入，中断后重跑是幂等的，不会重复插数据。
> 写语句不做重试（避免「服务端已写入、客户端以为超时」造成重复），失败即停，
> 下次重跑整表重建。
>
> **排障要点：`TSocket read 0 bytes` / `read timeout` 不等于 Hive 宕机。**
> 共享 HiveServer2 的 SASL 握手会偶发抖动（同一时刻换个连接就能 `SELECT 1`
> 成功），端口始终可达。此前把 15 秒 socket 超时的探测失败误判成「Hive 挂了」，
> 空等了很久。正确做法是：socket 超时给到 5~10 分钟，连接层异常做有限次
> 短退避重连（`merge_into_hive.py` 已内置），不要据此停止交付或反复重启服务。
>
> 不要开 `hive.exec.mode.local.auto=true`，该集群没有配置
> `mapreduce.cluster.local.dir`，本地模式会直接报错。
>
> 若确实需要等队友重建服务，可用 `tools/merge_when_hive_up.py` 低频守候：
> 每 60 秒做一次 `SELECT 1`（探测 socket 超时 90 秒），连续两次成功后自动执行
> 合并脚本，日志写到 `data_hive/hive_merge_watch.log`。

```powershell
python -m tools.merge_when_hive_up --data data_hive --commit <提交号>
```
