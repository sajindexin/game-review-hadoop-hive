---
name: report-generation
description: Produce evidence-based analysis reports and export artifacts.
---

# 分析报告

查询真实数据，记录每份数据集的 artifact_id。需要图表时先生成合适的聚合结果，再调用 generate_chart。报告包括分析范围、样本量、主要指标、趋势、反馈主题、引文及结论。将所有实际使用的数据集和图表 ID 传给 generate_report，服务生成来源 SQL 和时间。HTML 或 Word 可嵌入图表。按用户要求调用 export_artifact，得到成功结果后报告实际路径。
