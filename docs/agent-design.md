# 游戏更新反馈分析 Agent 设计文档

## 1. 设计目标

Agent 是《基于 Hadoop 与 Hive 的游戏更新反馈分析智能系统》的自然语言交互模块，面向游戏评测查询、版本反馈分析、报告生成和数据管理等任务。系统使用大语言模型理解用户需求，通过业务工具获取数据、执行统计并生成分析结果。

现有 Hive 数据仓库包含 12 款游戏、490 万条原始评测、4,884,580 条清洗评测、4,934 条官方公告，以及 26 个版本和 75 项官方改动的分析数据。Agent 复用这些数据与已有的 NLP 分析结果，支持跨游戏、跨版本和跨语种查询。

| 功能需求 | 设计内容 |
| --- | --- |
| 自然语言问答 | 根据问题选择数据表、筛选条件和统计方法，支持连续追问 |
| 数据分析 | 查询评测、版本指标、主题情感结果和原文引文，比较更新前后的反馈变化 |
| 数据管理 | 浏览和管理 HDFS 文件，查询及修改指定 Hive 事务表 |
| 报告生成 | 生成带有统计指标、分析文字、图表和查询来源的报告 |
| 结果导出 | 下载查询结果、图表及报告，或保存至本地指定目录、HDFS 工作目录 |
| 过程展示 | 实时显示回答、工具执行状态、产物和待确认的数据操作 |

## 2. 总体架构

采用 Pi Coding Agent SDK 与 FastAPI 数据工具服务组成的分层架构。Pi 负责模型交互、工具调用和会话管理，Python 服务负责连接 Hadoop/Hive、执行数据操作及生成文件。现有 Web 服务承担前端资源托管和 API 转发。

```mermaid
flowchart TB
    User[用户] --> UI[Vue 问答工作台]
    UI <-->|HTTP / SSE| Web[Web API 代理]
    Web <-->|HTTP / SSE| Agent[Pi Agent 服务]
    Agent <-->|模型请求与工具调用| LLM[大语言模型]
    Agent --> Session[会话记录与待确认操作]
    Agent --> Skills[项目业务技能]
    Agent <-->|HTTP JSON| Tools[FastAPI 数据工具服务]
    Tools --> Hive[公共 Hive 客户端]
    Tools --> HttpFS[HttpFS 客户端]
    Tools --> Artifacts[图表与报告生成模块]
    Hive --> HS2[HiveServer2]
    HS2 --> HDFS[HDFS 数据文件]
    HttpFS --> HDFS
    Artifacts --> Local[本地产物目录]
    Artifacts --> HttpFS
```

### 2.1 技术选型

| 技术 | 在系统中的作用 |
| --- | --- |
| TypeScript、Pi Coding Agent SDK | 运行 Agent 循环、维护模型上下文、注册业务工具、订阅执行事件 |
| OpenAI Chat Completions 兼容模型接口 | 提供自然语言理解、工具选择、分析与报告文字生成能力 |
| FastAPI、Pydantic | 定义数据工具 HTTP 接口，校验查询和数据操作参数 |
| PyHive、Thrift | 通过公共 Hive 客户端连接 HiveServer2，执行 SQL 并获取结果 |
| SQLGlot | 解析 Hive 查询语句，检查查询类型和数据表范围 |
| HTTPX | 访问 HttpFS，完成 HDFS 文件操作 |
| PyArrow、Matplotlib、python-docx | 生成 Parquet 查询结果、统计图表及 Word 报告 |
| Vue、SSE | 提供对话、实时工具进度、文件下载及操作确认界面 |

Pi SDK 采用仓库 `agent-service/package.json` 中锁定的 `@earendil-works/pi-coding-agent` 1.7.0。模型地址、模型名称及认证信息由服务环境配置决定。

### 2.2 部署结构

| 服务 | 默认端口 | 职责 |
| --- | ---: | --- |
| Web 服务 | 8077（推荐启动端口） | 托管前端、提供页面数据接口和 Agent API 代理 |
| Pi Agent | 8101 | 接收问题，组织模型调用、工具执行和会话 |
| FastAPI 数据工具服务 | 8100 | 数据访问、修改操作、文件生成和导出 |
| HiveServer2 | 10000 | 共享数据仓库的 SQL 服务 |
| HttpFS | 以集群实际配置为准 | 提供 HDFS 文件访问网关 |

前三个服务可在开发者电脑上运行，通过 Tailscale 网络连接共享集群。启动及环境变量见 [Pi Agent 启动与联调](pi-agent.md)。

## 3. 数据访问设计

### 3.1 数据仓库与查询用途

| Hive 数据源 | Agent 用途 |
| --- | --- |
| `game_review_raw.raw_reviews`、`raw_announcements` | 查询原始采集内容、官方公告和采集相关信息 |
| `game_review_raw.collection_batches`、`game_counts` | 查询采集批次及逐游戏样本数量 |
| `game_reviews.reviews_v1` | 查询清洗评测、推荐状态、语种、时间和评测正文 |
| `hadoop_delivery.patches`、`patch_items`、`patch_calendar` | 获取版本、官方改动及分析窗口 |
| `hadoop_delivery.patch_daily`、`patch_phase`、`patch_comparison` | 分析逐日趋势、阶段差异及更新前后变化 |
| `hadoop_delivery.verified_quotes` | 获取评测与官方改动的已复核关联及原文链接 |
| `nlp_topic.*`、`game_review_upload.*` | 查询规则主题、中文 RBT3 模型和改动情感分析结果 |
| `steam_dw.*` | 使用统一数据仓库的维度、明细和汇总指标进行分析 |

以上数据源及验收规模以 [Hadoop / Hive 数据验收记录](hive-data-acceptance.md) 为依据。执行查询时，Agent 先获取实际表结构，再根据 `appid`、`patch_id`、评测 ID、时间窗口及语种等可用字段构造筛选和关联条件。

版本分析沿用已有统计口径。更新前、发布当日及更新后分别计算样本量，推荐率以对应阶段的推荐评测数除以有效评测数计算，推荐率变化以百分点表示。主题分析需要注明语种、分析方法和统计分母，避免重复计算同一评测的多个主题标签或将规则与 RBT3 的结果叠加。

### 3.2 Hive 与 HDFS 的数据操作

| 操作层 | 创建 | 查询 | 修改 | 删除 |
| --- | --- | --- | --- | --- |
| Hive 业务表 | INSERT | SELECT | UPDATE | DELETE |
| HDFS 文件 | 创建文件或目录 | 浏览目录、查看属性和文本预览 | 替换文件、重命名 | 删除文件或空目录 |

Hive 查询使用现有外部 Parquet 表及视图。行级增删改采用单独配置的可写 ACID 表，在 Hive 中管理事务。现有业务表的写入范围须由集群侧配置确认，当前数据工具服务的可写表名单默认为空。

HDFS 文件操作经由 HttpFS 的 WebHDFS REST 接口完成。读取目录默认位于 `/datasets`，写入工作目录默认位于 `/datasets/agent`。结构化大规模数据通过 Hive 查询，HDFS 文本读取工具主要用于查看文件内容和辅助数据管理，每次最多预览 64 KiB。

## 4. Agent 运行时设计

### 4.1 模型与工具调用循环

每次提问携带会话 ID、问题文本及可选的游戏和版本上下文。Pi 根据会话历史、系统提示和已注册工具生成模型请求。模型可以连续调用多个工具，根据返回的数据调整查询范围或统计方法，最终给出自然语言结论。

```mermaid
sequenceDiagram
    participant U as 用户与网页
    participant P as Pi Agent
    participant M as 大语言模型
    participant F as 数据工具服务
    participant H as Hive
    U->>P: 问题、会话 ID、版本上下文
    P->>M: 会话历史及工具定义
    loop 模型选择并执行所需工具
        M-->>P: 结构化工具调用
        P->>F: 数据请求
        F->>H: 查询表结构或执行统计 SQL
        H-->>F: 查询结果
        F-->>P: 数据预览与产物 ID
        P-->>U: SSE 工具状态和产物事件
        P->>M: 工具执行结果
    end
    M-->>P: 生成分析回答
    P-->>U: SSE 文本增量与完成事件
```

例如，用户询问某次更新后负面反馈增加最多的方面，Agent 可以先确定对应版本及窗口，再查询主题分布、阶段统计和评测原文，最后结合实际样本量解释反馈变化。网页当前版本作为默认上下文，用户可在问题中指定其他游戏或版本。

### 4.2 业务技能

技能存放在 `agent-service/skills/`。Agent 通过 `load_skill` 按任务加载相应分析方法。

| 技能 | 内容 |
| --- | --- |
| `game-feedback-analysis` | 数据发现、版本窗口、推荐率计算、语种筛选、复核引文及统计口径 |
| `report-generation` | 查询证据、报告章节、图表关联、查询来源及文件导出 |
| `data-management` | 文件及表结构检查、修改条件构造、操作确认与结果说明 |

### 4.3 会话管理

网页生成 UUID 作为 `session_id`，在 `sessionStorage` 中保存当前会话标识和展示消息。Pi 按会话建立本地目录，使用 `SessionManager` 创建和恢复 JSONL 对话记录，其中包含用户问题、模型回答及工具调用结果。

同一会话在一次任务执行期间使用进程内锁，避免同时修改对话历史。用户可以继续提问、新建会话或停止当前流式请求。操作确认结果也写回会话记录，使模型能够在后续追问中获知执行结果。

## 5. 业务工具及接口设计

Pi 当前注册 13 个工具，使用 TypeBox 定义参数结构，通过统一的 `DataClient` 调用 FastAPI。数据服务使用 Pydantic 校验请求并将结果转换为 JSON。

| 工具 | 数据服务接口 | 主要输入与输出 |
| --- | --- | --- |
| `list_databases` | `GET /hive/databases` | 可访问数据库名称 |
| `list_tables` | `GET /hive/tables` | 数据库名称及其表清单 |
| `describe_table` | `GET /hive/schema` | 完整表名及字段结构 |
| `query_hive` | `POST /hive/query` | SQL、结果预览、行数及 CSV 产物 ID |
| `list_hdfs` | `GET /hdfs/list` | HDFS 路径及目录内容 |
| `stat_hdfs` | `GET /hdfs/stat` | HDFS 路径及文件属性 |
| `read_hdfs` | `GET /hdfs/read` | HDFS 路径及 UTF-8 文本预览 |
| `prepare_hive_mutation` | `POST /mutations/prepare` | 操作类型、表名、字段值和筛选条件，返回待确认操作 |
| `prepare_hdfs_mutation` | `POST /mutations/prepare` | 操作类型、路径和必要内容，返回待确认操作 |
| `generate_chart` | `POST /charts` | 数据集 ID、横纵轴字段、图表类型和标题，返回 PNG 产物 |
| `generate_report` | `POST /reports` | 标题、章节、格式、数据集与图表 ID，返回报告产物 |
| `export_artifact` | `POST /export` | 产物 ID、目标位置及格式，返回保存结果 |
| `load_skill` | Pi 本地技能文件 | 技能名称及对应指导内容 |

Pi 服务通过内部接口 `POST /mutations/{operation_id}/commit` 执行已确认的修改，并通过 `GET /artifacts/{artifact_id}` 获取文件。网页使用第 7 节定义的 Web API 发起确认或下载。

### 5.1 查询与结果规模控制

查询工具支持单条 SELECT、CTE 和集合查询，由 SQLGlot 检查语句结构与表引用。Hive 客户端在集群内执行聚合、筛选及关联，并分批读取结果。查询默认最多返回 10,000 行，超出上限时报错，提示进一步缩小明细范围或使用聚合查询。

查询成功后，Python 服务将完整结果保存为 CSV 和内部 JSON，返回产物 ID、结果列名、行数和最多 30 行预览。预览中的单个文本字段最多保留 1,200 个字符。模型可依据预览进行推理，后续图表和报告生成直接复用已经保存的数据集。

### 5.2 数据修改与用户确认

Hive 修改使用结构化字段和值生成参数化 DML，UPDATE 和 DELETE 要求提供非空等值条件。HDFS 文件操作使用工作目录内的绝对路径。数据服务为每次准备操作生成 `operation_id`，保存具体参数并返回预览。

```mermaid
sequenceDiagram
    participant U as 用户与网页
    participant P as Pi Agent
    participant F as 数据工具服务
    participant D as Hive / HDFS
    U->>P: 提出数据修改需求
    P->>F: 准备修改操作
    F-->>P: 操作 ID、具体参数与预览
    P-->>U: 展示确认卡片
    alt 用户确认执行
        U->>P: 确认操作 ID
        P->>F: 提交已准备操作
        F->>D: 执行数据修改
        D-->>F: 返回执行状态
        F-->>P: 操作回执
        P-->>U: 显示结果并记录至会话
    else 用户取消
        U->>P: 取消操作 ID
        P-->>U: 显示取消结果并记录至会话
    end
```

Pi 在发出确认事件前保存待确认操作，并在处理确认时将其标记为已处理。数据服务用独占创建的回执文件控制重复提交。若执行失败或网络中断导致结果不确定，记录为 `failed_or_unknown`，需要依据实际数据检查操作结果。此流程适用于 Hive 行级修改及 HDFS 文件管理。报告和查询结果导出使用创建新文件的方式。

## 6. 分析报告及产物管理

报告由模型组织分析内容，Python 服务根据数据集和图表 ID 渲染实际文件。主要流程如下。

1. 查询版本、评测或 NLP 指标，取得可追溯的数据集 ID。
2. 根据统计任务生成适合的趋势折线图或对比柱状图。
3. 组织分析范围、样本情况、主要发现、反馈主题、原文证据和结论。
4. 将报告章节、所使用的数据集和图表 ID 传给报告生成工具。
5. 返回报告文件 ID，按用户需求下载、保存至本地指定目录或上传 HDFS。

| 产物 | 文件格式 | 用途 |
| --- | --- | --- |
| 查询结果 | CSV、Parquet | 统计分析、复核与下游处理 |
| 图表 | PNG | 展示数量、趋势、推荐率等指标 |
| 分析报告 | HTML、Markdown、DOCX | 阅读、编辑和项目成果交付 |

图表直接使用已保存的查询结果，单张图表最多使用 300 行数据，适合先在 Hive 中聚合再绘图。HTML 和 DOCX 报告内嵌 PNG 图表，Markdown 报告记录图表文件 ID。报告的数据来源包含查询 SQL、查询时间和返回行数。每个产物使用独立 UUID，元数据记录文件名称、类型、大小、生成时间和本地保存位置。报告元数据另记录数据集与图表 ID，方便回查来源。

运行数据目录结构如下，目录根路径可通过环境变量调整。

```text
agent-service/runtime/
  pi/                         Pi 模型配置与认证状态
  sessions/<session_id>/
    *.jsonl                   对话记录
    pending-<operation_id>.json
    resolved-<operation_id>.json

data_service/runtime/
  artifacts/<artifact_id>/
    metadata.json             产物元数据
    query.csv                 查询结果（数据集产物）
    rows.json                 内部查询数据（数据集产物）
    chart.png                 图表（图表产物）
    report.<format>           报告（报告产物）
    query.parquet             Parquet 导出产物
  mutations/
    <operation_id>.json        操作计划
    <operation_id>.receipt.json
```

不同类型的产物分别存放在自己的 ID 目录。查询结果及报告默认保存于运行数据目录，浏览器通过产物 ID 下载。本地自定义导出以 `AGENT_LOCAL_EXPORT_DIR` 为根，HDFS 导出以 `AGENT_HDFS_ROOT` 为写入范围。

### 报告管理页面

`/reports` 提供报告列表、名称搜索、格式筛选、正文及图表预览、在线编辑、重命名、下载、导出和删除。报告元数据保存可编辑的结构化章节，历史报告可从既有生成文件恢复章节。保存时重新渲染原格式文件，记录更新时间并检查编辑前的版本时间，防止并发编辑覆盖。报告 ID、原始创建时间、数据集与图表关联保持一致。导出沿用现有路径配置，删除只作用于报告库中的指定报告。

| Web 接口 | Python 数据服务 | 用途 |
| --- | --- | --- |
| `GET /api/agent/reports` | `GET /reports` | 列出历史报告及导出配置 |
| `GET /api/agent/reports/{id}` | `GET /reports/{id}` | 查看正文、图表和数据来源 |
| `POST /api/agent/reports/{id}/update` | `POST /reports/{id}/update` | 保存名称与章节 |
| `POST /api/agent/reports/{id}/export` | `POST /reports/{id}/export` | 导出报告文件 |
| `POST /api/agent/reports/{id}/delete` | `POST /reports/{id}/delete` | 删除历史报告 |

## 7. Web 交互与通信

问答工作台位于 `/ask`，提供自然语言输入、游戏版本上下文选择、对话记录、工具执行进度、报告下载、数据操作确认及新建对话。前端调用同源 Web API，由 Web 服务将请求转发至 Pi Agent。

| Web API | 用途 |
| --- | --- |
| `GET /api/agent/health` | 检查 Pi 服务状态 |
| `GET /api/agent/model-config` | 查看模型名称、端点与密钥配置状态 |
| `POST /api/agent/model-config` | 保存模型配置，下一次任务使用新配置 |
| `POST /api/agent/stream` | 接收 `session_id`、`question`、可选 `appid` 和 `patch_id`，流式返回事件 |
| `POST /api/agent/confirm` | 接收 `session_id`、`operation_id`、`approved`，返回确认处理结果 |
| `GET /api/agent/artifacts/{id}` | 下载查询结果、图表和报告 |

SSE 事件以 `event` 表示类型，以 `data` 携带 JSON 对象。前端根据事件更新对应的对话消息。Agent 的文本增量累积为 Markdown，由独立消息组件实时渲染标题、列表、表格、代码块和链接。Markdown 解析时关闭原始 HTML，用户输入及操作确认信息继续使用文本展示。

| 事件 | 含义 |
| --- | --- |
| `status` | 当前任务状态 |
| `text` | 模型回答的文本增量 |
| `tool` | 工具名称、调用 ID、执行状态、参数及结果预览、执行耗时 |
| `artifact` | 生成的文件及元数据 |
| `confirmation` | 待用户确认的修改操作 |
| `heartbeat` | 维持流式连接，每 10 秒发送一次 |
| `done` | 本轮任务结束 |
| `error` | 模型或运行时异常 |

## 8. 权限、错误处理与部署范围

- 数据工具服务使用 Bearer token 认证，Pi 服务通过环境变量读取访问令牌和模型密钥。
- Pi 注册项目业务工具，SQL 查询和数据修改分别通过专用接口处理。可访问数据库、可写表和 HDFS 目录由配置控制，集群侧账号权限负责实际数据访问授权。
- 公共 Hive 客户端处理查询超时、连接失败、结果上限和资源释放，执行 DML 后清理查询缓存。FastAPI 将错误转换为 HTTP 响应，Pi 将工具失败或模型异常传递到会话和页面。
- 网页和两个 Agent 服务目前采用本地回环地址运行。共享部署需要进一步实现用户认证、会话与产物访问隔离，以及运行文件的保留与清理策略。

## 9. 代码结构

| 路径 | 模块职责 |
| --- | --- |
| `agent-service/src/runtime.ts` | 模型配置、Pi 会话初始化、系统提示和操作记录 |
| `agent-service/src/tools.ts` | 业务工具定义与 HTTP 数据客户端 |
| `agent-service/src/server.ts` | Agent HTTP API、SSE 和确认处理 |
| `agent-service/skills/` | 游戏反馈分析、报告生成与数据管理技能 |
| `data_service/api.py` | FastAPI 路由、参数模型、认证和操作提交 |
| `data_service/config.py` | 数据工具服务环境配置 |
| `data_service/hive_tools.py` | 表发现、SQL 校验及 Hive DML 构造 |
| `data_service/hdfs.py` | HttpFS 文件客户端 |
| `data_service/artifacts.py` | 查询结果、图表、报告及元数据管理 |
| `hive_service/client.py` | 公共 HiveServer2 客户端 |
| `steam-review-web/server.py` | Web 服务与 Agent API 转发 |
| `steam-review-web/frontend/src/views/AskView.vue` | Agent 问答工作台 |
| `steam-review-web/frontend/src/api/index.js` | 前端请求、SSE 解析及下载链接 |

新版问答工作台采用 Pi 的实时数据工具调用流程。原有 `agent-retrieval/` 和 `/api/ask` 作为历史模块保留。

## 10. 实现状态与验收

截至 2026-12-02，第一阶段已完成 Pi SDK、数据工具服务、报告模块和 Web 问答工作台的开发。

| 验收项 | 当前结果 |
| --- | --- |
| Pi SDK 调用工具、流式回答和多轮上下文 | 真实 SDK 配合本地模拟模型测试通过 |
| Hive 连接、数据库发现和表结构查询 | 真实共享集群验证通过 |
| Hive 样本数量查询 | 查询 `game_review_raw.game_counts` 得到 12 行，原始评测合计 4,900,000 条 |
| Hive 修改准备、确认与重复提交控制 | 模拟客户端测试通过，实际 ACID 表待联调 |
| HDFS 文件管理及上传 | 模拟 HttpFS 测试通过，实际网关待联调 |
| CSV、Parquet、PNG、HTML、Markdown、DOCX 产物 | 自动化测试通过 |
| 网页工具状态、报告获取及确认回执 | 浏览器端到端模拟联调通过 |

后续联调需要配置实际模型服务，检查跨游戏、跨版本提问能否得到正确的统计结论。在集群侧 HttpFS 和 Hive ACID 表准备好后，使用测试目录及事务表完成真实文件 CRUD、记录 CRUD、报告上传和回读验证。

启动命令、环境变量与测试方法见 [Pi Agent 启动与联调](pi-agent.md)。
