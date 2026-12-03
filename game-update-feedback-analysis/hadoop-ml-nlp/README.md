# Hadoop 集群上的关联模型与双语 NLP

本目录是游戏更新反馈分析系统的集群作业入口。HiveServer2 提交 Hive SQL，Tez 在 YARN 容器内启动项目原有的 Python 模型和双语规则。输入和结果均保存在 HDFS。管理员导入界面位于 [AdminView.vue](../../steam-review-web/frontend/src/views/AdminView.vue)。

| 阶段 | 读取的数据 | 处理和产物 |
| --- | --- | --- |
| 对齐评测与标注 | `game_reviews.reviews_v1` 的清洗正文，以及 HDFS 上按训练、封存测试分别存放的标注 JSONL | [join.hql](sql/join.hql) 按游戏和评测 ID 连接，保留双方输入文件名，写入 `joined/`。 |
| 关联模型训练与测试 | `joined/`、候选改动与别名词典 | [training.hql](sql/training.hql) 在 Tez 容器运行 [ml_worker.py](workers/ml_worker.py)。训练集拟合 TF-IDF 与候选评分模型，按整款游戏留出测试，保存模型、逐条预测、指标及日志。 |
| NLP 留出集与窗口分析 | Hive 读取 48 条留出评测，以及星露谷 1.5 发布前后 29 天的中文、英文评测 | [nlp.hql](sql/nlp.hql) 和 [window.hql](sql/window.hql) 运行 [nlp_worker.py](workers/nlp_worker.py)，按 11 类主题标注情感，写入 `nlp-holdout/`、`nlp-stardew-15/`。独立 Hive 聚合用于核对语种及行数。 |

双语 NLP 作业使用 [规则标注器](../../nlp-topic-sentiment/code/rule_labeler.py)。项目另有 [中文 RBT3 微调脚本](../../nlp-topic-sentiment/code/train_rbt3_v2.py)，本次 YARN 训练的模型是评测与官方改动的关联模型。

## 核对答辩运行

[recorded-run.json](recorded-run.json) 记录四个 YARN 应用 ID。2026 年 12 月 2 日的运行从 `/datasets/game_reviews/v1/cleaned_reviews.parquet` 对齐 619 条标注。经模型准备步骤后，418 条用于训练，192 条用于独立测试。留出 F1 为 0.8205。星露谷版本窗口产出 6,076 条双语 NLP 记录，其中英语 5,160 条、简中 872 条、繁中 44 条。

核对源码包可以离线运行。在仓库根目录执行以下命令（Python 3.10 或以上）：

```shell
python game-update-feedback-analysis/hadoop-ml-nlp/replay.py --check-package
```

`payload/` 中两个 Python zipapp 是答辩时分发给 YARN 的作业包，内含模型实现、项目词典和运行所需的少量版本资料。`workers/` 提供可读入口。[metadata.json](metadata.json) 记录作业包、Python 解释器和科学计算库归档的 SHA-256。原始评测、训练／测试标注、Linux 解释器和运行库保存在共享 HDFS。

## 连接共享集群

在能访问组内 Hive 和 HDFS 的设备上，从仓库根目录运行。下面的 PowerShell 设置只作用于当前终端，地址使用实际部署值。

```powershell
python -m pip install -r game-update-feedback-analysis/hadoop-ml-nlp/requirements.txt
$env:HIVE_HOST = "hive.hujiayuan.com"
$env:HIVE_PORT = "10000"
$env:HIVE_USERNAME = "hive"
$env:HDFS_WEB_URL = "http://100.125.28.104:14000"
$env:HDFS_NAMENODE_URL = "http://100.125.28.104:9870"
$env:HDFS_DATANODE_URL = "http://100.125.28.104:9864"
$env:HDFS_USER = "hadoop"
python game-update-feedback-analysis/hadoop-ml-nlp/replay.py --verify-only
```

`--verify-only` 从 HDFS 回读已有模型、评估指标和窗口结果，核对模型 SHA-256、训练与测试条数和分语种行数。返回结果包含输入 Parquet 路径和 YARN 容器 ID。

## 提交新作业

```shell
python game-update-feedback-analysis/hadoop-ml-nlp/replay.py
```

默认从共享外表读取正式 v1 批次。管理员另行发布了**同一完整批次**时，可添加 `--parquet-dir /datasets/agent/datasets/steam_review_imports/<批次号>/reviews`。小规模导入演示批次不包含完整的训练与测试样本。

每次运行使用独立输出目录 `/datasets/agent/query-results/ml-nlp/<运行号>/`。其中 `model/` 包含 `model.joblib`、`metrics.json`、`predictions.jsonl` 和 `train-eval.log`，`evidence/` 包含分阶段 Hive 日志及本次交叉核验结果。运行前须具备已登记的 Hive 外表、[metadata.json](metadata.json) 列出的集群运行库，以及 `/datasets/agent/datasets/ml-training-sets/20261202-v1/` 下的课程标注。
