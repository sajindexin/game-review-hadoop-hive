# Pi Agent 数据分析工作台

问答页面使用 Pi Coding Agent SDK 执行多轮模型对话，并通过 FastAPI 调用共享 Hive 和 HttpFS。模型可根据问题发现数据表、编写查询、生成图表和报告，并准备数据修改操作。

总体架构、工具接口和业务流程见 [Agent 设计文档](agent-design.md)。

```mermaid
flowchart LR
    UI[Vue 问答页面] --> Web[Web API 代理]
    Web -->|SSE| Pi[Pi Agent · TypeScript]
    Pi --> LLM[大语言模型]
    Pi --> API[FastAPI · Python]
    API --> Hive[HiveServer2]
    API --> HDFS[HttpFS / HDFS]
    API --> Files[查询结果、图表、报告]
```

## 启动

需要 Python 3.12+、uv，以及 Node.js 22.19+。在仓库根目录执行：

```powershell
uv sync --extra agent --locked
npm --prefix agent-service ci
```

以下三个终端均从仓库根目录启动。`<自定义令牌>` 在两个服务中使用同一个值。`.env.example` 提供配置项示例。模型可以在问答网页中配置，也可以使用启动环境变量。

### 终端一：数据工具服务（8100）

```powershell
$env:DATA_SERVICE_TOKEN = '<自定义令牌>'
$env:HIVE_HOST = 'hive.hujiayuan.com'
$env:HIVE_PORT = '10000'
$env:HIVE_USERNAME = 'hive'
$env:HIVE_CONNECT_TIMEOUT = '45'
$env:HIVE_QUERY_TIMEOUT = '140'
$env:HIVE_DATASET_PUBLICATION = '1'
uv run --extra agent --locked uvicorn data_service.api:create_app --factory --host 127.0.0.1 --port 8100
```

### 终端二：Pi Agent（8101）

```powershell
$env:DATA_SERVICE_TOKEN = '<自定义令牌>'
$env:GRA_LLM_BASE_URL = 'https://api.deepseek.com/v1'
$env:GRA_LLM_API_KEY = '<模型 API Key>'
$env:GRA_LLM_MODEL = 'deepseek-chat'
npm --prefix agent-service start
```

模型接口需要支持 OpenAI Chat Completions 的流式响应及工具调用。也可设置 `PI_MODELS_PATH` 使用 Pi 模型配置文件，并通过 `PI_MODEL_PROVIDER` 和 `PI_MODEL` 选择模型。默认自定义 provider 为 `project`。

### 终端三：网页（8077）

```powershell
$env:HIVE_HOST = 'hive.hujiayuan.com'
$env:HIVE_PORT = '10000'
$env:HIVE_USERNAME = 'hive'
$env:HIVE_DATASET_PUBLICATION = '1'
uv run --extra agent --locked python steam-review-web/server.py --port 8077 --data-source hive
```

打开 [Agent 问答工作台](http://127.0.0.1:8077/ask)。集群维护期间可使用 `--data-source static` 演示网页，Agent 的 Hive 工具仍连接所配置的真实 Hive。开发模式可另开 Vite 服务，转发到 8077。

Web 和数据工具服务读取同一个 Hive 生效批次视图 `game_review_upload.active_dataset`。管理员发布后，Agent 无需重建本地索引即可通过逻辑表名访问当前批次的评测、版本统计以及 NLP 数据。每次 Hive 查询返回 `batch` 字段，并写入查询工件元数据。生效批次未生成的历史模型候选表不会出现在可查询的业务表列表中。

### 网页模型配置

进入问答页面，点击“模型配置”，填写模型名称、API 端点和 API Key。API 端点支持基础地址以及以 `/chat/completions` 结尾的完整地址。尚未配置模型时会自动展开表单。

保存后的配置应用于下一次 Agent 任务，无需重启。修改模型名称时可留空 Key 以保留已有密钥，更换端点需要填写对应的 Key。网页只显示密钥配置状态，保存的密钥位于本地运行目录 `AGENT_RUNTIME_DIR/model-settings.json`（默认 `agent-service/runtime/model-settings.json`，明文文件，已被 Git 忽略）。网页配置优先于启动环境变量和 Pi 模型配置文件。

## 功能

| 功能 | 实现 |
| --- | --- |
| Hive 查询 | 发现数据库、表和字段，执行单条 SELECT，返回结果预览与可下载 CSV |
| HDFS 文件管理 | 列目录、文件元数据、文本预览、创建目录及文件、替换、重命名、删除 |
| Hive 行级修改 | 通过结构化字段与条件准备 INSERT、UPDATE、DELETE，由网页确认后执行 |
| 分析图表 | 根据查询结果生成 PNG 折线图、柱状图 |
| 分析报告 | HTML、Markdown、Word，记录查询 SQL、时间和行数。HTML 和 Word 内嵌图表，Markdown 记录图表文件 ID |
| 导出 | 浏览器下载原文件，查询结果可转换为 Parquet，也可保存至指定本地目录或 HDFS |
| 对话 | Pi 文件会话、多轮上下文、流式回复、工具状态、操作确认 |

Pi 使用 `agent-service/skills/` 中的三个业务技能，分别提供反馈分析、报告生成和数据管理方法，通过 `load_skill` 工具加载。

网页 `/ask` 使用 `/api/agent/stream` 和 `/api/agent/confirm` 接口。以前的 `/api/ask` 在关闭批次发布的模式中保留，`agent-retrieval/` 为历史模块。新工作台无需启动检索服务或构建向量索引。

问答过程中按顺序显示工具调用。展开单条记录可查看工具名称、调用参数（Hive 查询显示 SQL）、返回结果或错误，以及实际执行耗时。参数和结果采用有限长度的文本预览，超长内容会标记截断，查询结果仍可通过生成的文件完整下载。

## 报告管理

在顶部导航点击“报告”，或打开 [报告管理页面](http://127.0.0.1:8077/reports)。Agent 生成报告后，也可以从对话中的报告卡片直接进入对应报告。

- 按名称搜索历史报告、按 HTML、Markdown 或 Word 筛选。
- 在线阅读正文、Markdown 表格、关联图表和查询 SQL。
- 编辑报告名称、增删章节及修改正文。保存后以原格式重新生成文件，保留报告 ID、创建时间、图表和数据集关联。
- 下载报告，文件名使用当前报告名称。
- 导出到 `AGENT_LOCAL_EXPORT_DIR` 下的指定路径，或 `AGENT_HDFS_ROOT` 下的目标路径。浏览器下载可直接保存到浏览器所在电脑。
- 确认删除后移除报告文件及元数据，原关联查询结果和图表仍可下载。

管理页面读取 `DATA_SERVICE_RUNTIME/artifacts` 下的历史报告。之前生成的报告也可以编辑。导出文件是独立副本，后续编辑或删除报告库中的记录不会同步修改已导出的文件。

## 集群联调

集群侧需要提供两类入口：HiveServer2 用于表查询与事务操作，HttpFS 用于 HDFS 文件访问。现有共享数据库和外部 Parquet 表可直接供 Agent 查询。行级修改需要独立的 Hive ACID 表及相应权限，原有评测与统计表暂按已验收的数据版本使用。

确认队友提供的网关地址、HDFS 用户、工作目录及可写事务表后，在数据工具服务的终端设置：

```powershell
$env:AGENT_HDFS_URL = 'http://hive.hujiayuan.com:14000'
$env:AGENT_HDFS_USER = 'agent'
$env:AGENT_HDFS_ROOT = '/datasets/agent'
$env:AGENT_HDFS_READ_ROOTS = '/datasets'
$env:AGENT_HIVE_WRITABLE_TABLES = 'agent.notes'
```

以上地址端口、用户和表名是配置示例，HttpFS 与事务表需以队友实际部署为准。数据服务使用 HttpFS 的 `/webhdfs/v1` 接口，上传重定向应留在同一个网关。HDFS 工作目录应提前创建并赋予服务用户读写权限。建议先使用单独的测试目录、事务表验证各项操作，再确定正式可写范围。

## 配置项

| 环境变量 | 默认值或用途 |
| --- | --- |
| `DATA_SERVICE_TOKEN` | 必填，Pi 与数据服务之间的访问令牌 |
| `DATA_SERVICE_URL` | `http://127.0.0.1:8100` |
| `PI_AGENT_BASE` | Web 代理目标，默认 `http://127.0.0.1:8101` |
| `AGENT_PORT` | `8101` |
| `AGENT_HIVE_DATABASES` | `game_reviews,game_review_raw,hadoop_delivery,game_review_upload,nlp_topic,steam_dw,agent` |
| `AGENT_HIVE_WRITABLE_TABLES` | 逗号分隔的完整表名，默认空 |
| `AGENT_MAX_QUERY_ROWS` | 单次查询结果行数上限，默认 10000，同时受公共 Hive 客户端配置约束 |
| `AGENT_HDFS_URL` | HttpFS 网关，默认空 |
| `AGENT_HDFS_USER` | HttpFS 用户，默认空 |
| `AGENT_HDFS_ROOT` | 可创建和修改文件的工作目录，默认 `/datasets/agent` |
| `AGENT_HDFS_READ_ROOTS` | 逗号分隔的可读目录，默认 `/datasets` |
| `AGENT_LOCAL_EXPORT_DIR` | 自定义本地导出根目录，默认仅保存运行目录中的产物 |
| `DATA_SERVICE_RUNTIME` | 查询结果、报告、操作记录目录，默认 `data_service/runtime` |
| `AGENT_RUNTIME_DIR` | Pi 会话及模型配置目录，默认 `agent-service/runtime` |
| `PI_CONTEXT_WINDOW` / `PI_MAX_TOKENS` | 自定义模型上下文及输出上限，默认 64000 / 8192 |

服务默认绑定本地回环地址，适合组内开发与单机演示。多人共享部署需要增加访问认证。数据修改使用网页确认，报告导出创建新文件。

## 验证

```powershell
uv run --extra agent --locked python -m unittest discover -s tests
uv run --extra agent --locked python -m unittest discover -s data_service/tests
npm --prefix agent-service run check
npm --prefix agent-service test
npm --prefix steam-review-web/frontend run build
```

数据工具测试使用模拟 Hive 与 HttpFS。Pi 测试运行真实 SDK，并通过本地模拟模型验证流式工具调用、会话和操作确认。真实集群的 HttpFS 文件操作、Hive ACID 增删改及实际模型回答需要在配置完成后进行联调。

2026-12-02 已通过新数据工具服务连接共享 Hive，完成数据库发现、`game_review_raw.game_counts` 表结构查询及 12 款游戏的原始评测数量查询，合计 4,900,000 条。
