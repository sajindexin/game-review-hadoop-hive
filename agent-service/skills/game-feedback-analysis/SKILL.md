---
name: game-feedback-analysis
description: Analyze Steam game and patch feedback using the shared Hive warehouse.
---

# 游戏更新反馈分析

- 先发现表和字段。原始评测位于 game_review_raw.raw_reviews，清洗评测位于 game_reviews.reviews_v1。
- 版本目录及改动关联在 hadoop_delivery.patches、hadoop_delivery.patch_items，分阶段与逐日指标在 hadoop_delivery.patch_phase、patch_daily、patch_comparison。
- NLP 主题及情感结果位于 nlp_topic 和 game_review_upload 的相关表；引用已复核证据可查询 hadoop_delivery.verified_quotes。
- 使用版本日历或窗口范围，分别统计更新前、发布当日、更新后。好评率分子使用推荐评测数，分母使用对应评价样本数；百分点变化使用两个推荐率相减。
- 按用户指定语言、时间和游戏筛选。说明样本口径、来源、缺失值与分母；用聚合 SQL 控制结果规模。
- 需要评价原文时使用 Hive 查询相关条件或已复核引文，注明 review_id 与原文链接（若字段可用）。区分观察到的变化与因果判断。
