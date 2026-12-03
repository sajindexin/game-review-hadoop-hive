# game-review-hadoop-hive

基于 Hadoop、Hive 与 Python 的游戏评论数据清洗和分析课程项目

[Steam 评测与公告采集工具](crawler/README.md)支持按天采样、断点续采和 JSONL 导出。

[中文 NLP 与专题统计模块](nlp-topic-sentiment/README.md)包含两层主题情感标注体系（11 类通用主题 + 75 项官方更新条目）、规则弱标注、RBT3 微调与推理脚本、Hive 指标 SQL，以及与基线模型的效果对比结果。

[Hadoop 集群训练与双语 NLP](game-update-feedback-analysis/hadoop-ml-nlp/README.md)包含答辩运行的 Hive SQL、YARN 容器 Python 源码、作业包和复跑入口。

[Hive 服务使用文档](docs/hive-service.md)包含 HiveServer2 连接信息、公共 Python 客户端使用方法和主要数据表。

[Agent 设计文档](docs/agent-design.md)说明模块架构、数据访问、工具调用、报告生成、会话与交互设计。

[Pi Agent 启动与联调](docs/pi-agent.md)说明问答工作台、Hive/HDFS 数据工具、图表和报告导出。

公共 Hive 包和 Steam 爬虫使用同一个 uv workspace。需要 Python 3.12+，在仓库根目录同步全部成员的依赖：

```powershell
uv sync --all-packages --locked
uv run --locked --package steam-feedback-crawler steam-crawler --help
```

各包的依赖仍定义在各自的 `pyproject.toml` 中，共用根目录的 `uv.lock` 和 `.venv`。
