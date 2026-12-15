# CHANGELOG

## 1.2.0

- 新增导出审计 `export_audit.json`（PNG DPI 元数据、PDF 字体嵌入、SVG 可编辑文本、文件存在性）与 `scripts/audit.py`；
- 新增配色审计 `palette_audit.json`（Okabe-Ito ΔE、灰度差、白底对比度）与元素一致性审计 `artifact_audit.json`（哈希、图注、绘图 CSV 重算、映射引用）；
- 新增 `rules/theme.json` 可复用出版主题，记录 `theme_hash`；`PUBVIZ_FONT` / `PUBVIZ_DISABLE_CJK` 字体覆盖；
- 无 CJK 字体时自动英文回退标签/标题并记录 `label_fallback`，避免方框乱码；
- 数据字典支持列表/嵌套格式与归一化匹配（大小写、分隔符、括号单位、label、aliases），输出 `dictionary_match.json` 并把模糊匹配写入 `change_records`/`uncertainty`；
- SQLite 多表自动选择（字典匹配列数 + 行数 + 任务提及列），记录候选与理由；
- 自然语言多子句拆解：逐句识别列/图型/误差线，显式图型去重，修复"直方图"被编号正则误切与否定对数请求；列名剥离括号单位匹配；
- 新增双轴组合图 `dual_axis`（`y2`/`secondary_y`/`y_right`），左右轴标签着色与合并图例；
- 新增可选显著性计算：Welch t / 单因素 ANOVA + Holm 校正两两 Welch t（仅任务明确要求时），独立重算校验与图注 p 值；
- 大样本散点自适应点径/透明度（n>500）并记录 `point_style`；
- `output_contract` 按声明类型绑定真实内容并输出 `contract_report`；
- 分面 `facet` 请求记录为 `format_gaps`（明确未实现，不静默忽略）；
- 新增 `INSTALL.md`、`requirements.txt`、`examples/min_example/EXAMPLE_OUTPUT.md`；更新 `SKILL.md` / `SUBMISSION.md`。

## 1.1.0

- 精确 t 分布内置实现（无 scipy 依赖）；
- 真实时间轴、合规对数轴、案例显著性结果透传、类别过多自适应布局；
- PDF/PNG/SVG 字节级确定性导出；`change_records`、`code/`、`rules/`、`scripts_manifest.json`、`run_plan.json`、`workorder.json`、独立数值复核、`validate.py`。

## 1.0.0

- 初始确定性出图管线：数据清洗、图型路由、三格式导出、结果契约与证据快照。
