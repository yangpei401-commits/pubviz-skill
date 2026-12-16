# 示例输出摘要（合成数据，非正式测试结果）

以下为运行 `examples/min_example/input/case.json` 后的示意输出摘录，仅用于说明接口与交付形态，**不是正式测试案例答案**。

- 运行后状态：`status.overall = complete`，2 张图全部交付，`audits_all_passed = true`。
- 输出目录包含：`result.json`、`cleaned_data.tsv/csv`、`data_quality.json`、`descriptive_statistics.json`、`change_records.json`、`dictionary_match.json`、`workorder.json`、`run_plan.json`、`report.md`、`figure_manifest.json`、`figure_F1.{pdf,png,svg,tsv,csv}`、`figure_F1_caption.txt`、`figure_F2.*`、`export_audit.json`、`artifact_audit.json`、`palette_audit.json`、`code/`、`rules/`、`scripts_manifest.json`、`validate_report.json`。

图件摘要：

- **F1 `bar_with_error_points`**：`(A)；三个站点的产量比较；横轴：站点；纵轴：产量 (mg/L)；误差线：标准差(SD, n-1)；样本量：23；...`，独立数值复核 `all_passed=true`。
- **F2 `scatter_with_fit`**：`(B)；产量与平均温度的关系；横轴：平均温度 (°C)；纵轴：产量 (mg/L)；分组/颜色：站点（颜色+形状/线型区分，图例对应）；总体 OLS：y = 1.48x + 7.08，r = 0.778，n = 23；...`，独立数值复核 `all_passed=true`。

预期审计结果：`export_audit`（PNG DPI、PDF 字体嵌入、SVG 可编辑文本）、`artifact_audit`（哈希/图注/绘图 CSV/映射一致）、`palette_audit`（Okabe-Ito 色差与灰度差）均通过。
