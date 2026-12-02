---
name: data-management
description: Manage HDFS files and Hive ACID table records.
---

# 数据管理

使用 list_hdfs 和 stat_hdfs 确认目标。Hive 操作先 describe_table，更新与删除先查询条件匹配数以及必要的样本。使用精确的键和值构造 prepare_hive_mutation 或 prepare_hdfs_mutation。向用户展示操作并等待网页确认，只有确认后得到的真实结果才表示操作完成。对报告及查询结果，可用 export_artifact 创建新 HDFS 文件。
