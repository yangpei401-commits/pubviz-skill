# pubviz —— 科研数据可视化 Skill（v1.3.0）

GitHub 仓库：https://github.com/yangpei401-commits/pubviz-skill

## 好任务

科研数据可视化不是"画张图"，而是从原始数据表到可投稿图件的完整链条：先确认数据口径（缺失、异常、重复），再判断统计假设，然后选择图型与编码方式，补上标注与图注，最后按期刊要求导出。链条上任一环出错，图看起来仍然"漂亮"，但结论可能已被改变。

通用 Agent 与绘图工具的典型失败是：把无序分类比较画成饼图、把时间序列画成并列柱、截断基线、对数轴当线性轴、误差线不写清是标准差还是标准误、配色在灰度/色觉障碍下不可分、导出分辨率不足或字体未嵌入、清洗口径不记录导致换台机器重跑得到另一张图。

本 Skill 把这条高频、可检查的链条固化为确定性、可复跑的管线，直接解决"画得准、画得规范、能复核"这三个真实痛点。

## 好作品

`pubviz` 是一个可被 Agent 调用的科研可视化 Skill。核心是 `scripts/vizkit.py` 的确定性管线，Agent 调用脚本即可，不必临时手写 matplotlib。

关键流程：

1. **冻结输入与契约**：保存原始快照、数据字典匹配（`dictionary_match.json`）、运行计划、清洗与改动记录（`change_records.json`）；`output_contract` 按声明类型绑定真实内容并输出 `contract_report`。
2. **只整备数据**：缺失标记/哨兵/非有限数按行排除并留血缘，重复记录默认保留并报告；数据字典支持列表/嵌套格式与归一化匹配；SQLite 多表按字典匹配/行数/任务提及评分选表并记录候选。
3. **确定性选图与渲染**：按数据形状与目的路由（比较/相关/趋势/分布/构成/计数/热图/双轴）；拒绝饼图、裸均值柱、无序连线；Okabe-Ito 色盲安全配色 + `rules/theme.json` 出版主题；柱从 0 起；误差线写清 SD/SE/95%CI；样本量、单位、图注齐全。支持真实时间轴、合规对数轴、显著性透传及任务明确要求时的 Welch/ANOVA+Holm 计算、双轴组合图、多子句自然语言任务拆解、分组散点/分组拟合/连续色阶（如 Age）、低基数有序列分组比较、类别过多自适应布局、大样本散点自动缩小点径；所有调整写入 `layout_adjustment`、`change_records` 与图注。缺 CJK 字体时自动英文回退标签/标题并记录，不用方框乱码。
4. **三格式导出**：PDF（字体嵌入）+ 600 dpi PNG + 可编辑 SVG，以及绘图 TSV/CSV 与 `figure_N_caption.txt`；归一化 PDF 日期与 SVG 随机 id，重复运行得到字节一致的交付件（`result.json` 仅 `generated_at` 不同）。
5. **独立复核、审计与自检**：独立重算分组均值/SD/中位数/n、直方图统计、分类计数、折线/双轴点数、OLS/Pearson/相关矩阵、自行计算检验的 p 值；`export_audit.json` 解析 PNG DPI/PDF 字体嵌入/SVG 文本；`palette_audit.json` 记录色差/灰度差/白底对比；`artifact_audit.json` 核对哈希、图注、绘图 CSV 与映射；`validate.py` 契约自检；脚本与规则复制到输出 `code/`、`rules/` 并给出精确复跑命令。

输入输出：读 `/input/case.json`（内联行或 CSV/TSV/JSON/SQLite）+ `/input/task.md`；写 `/app/output/result.json`（含 `case_id`、`figures`、`data_to_visual_map`、`change_records`、`dictionary_match`、`descriptive_statistics`、`contract_report`、`audits`、`figure_manifest`、`evidence_map`、`status`、`uncertainty` 及英文别名字段）、`report.md` 与全部图件；`skill.version=1.3.0`。

适用条件：数值/分类/时间序列的静态科研图件；不用于实验设计、统计方法创新、图像后期美化、交互式仪表盘。当前限制：不支持读 Excel/Parquet 或图像；分面 `facet` 未实现并显式记录 `format_gaps`；显著性检验仅 Welch t / 单因素 ANOVA + Holm；跨机器字节一致需相同 matplotlib/字体版本。

## 好效果

相对基础 Agent（临时手写 matplotlib）的确定性改进：

| 维度 | 基础 Agent 典型失败 | pubviz 处理 | 证据 |
|---|---|---|---|
| 图表选择 | 无序分类画饼图/连线 | 路由规则 + 拒绝理由 + 多子句任务拆解 | `rules/chart_choice.json`、`figures[*].selection_rationale` |
| 坐标轴与统计 | 截断基线、对数轴误用、误差线语义不明 | 柱/条从 0 起、刻度覆盖误差线、对数轴合规检查、可选显著性检验与独立重算 | `figures[*].analysis`、`qa.numerical_recheck` |
| 编码可读性 | 彩虹配色、类别硬塞 | Okabe-Ito、主题文件、类别过多转布局、大样本点径自适应 | `rules/palette.json`、`rules/theme.json`、`layout_adjustment` |
| 标注图注 | 缺单位/误差线语义/缺中文字体乱码 | 单位、SD/SE/CI、样本量、独立图注、缺字体英文回退记录 | `figures[*].caption`、`label_fallback` |
| 导出规格 | 分辨率不足、字体未嵌入 | PDF 字体嵌入、PNG≥300dpi、SVG 可编辑，并有文件头审计 | `export_audit.json`、`figures[*].file_meta` |
| 复现证据 | 口径不记录、重跑结果漂移 | 快照、血缘、脚本/规则哈希与副本、三条复跑命令；PDF/SVG/PNG 字节级可复现；元素一致性审计 | `evidence_map`、`artifact_audit.json`、`scripts_manifest.json` |
| 异常降级 | 静默删数据/伪造 | 缺失/异常/n=1/对数轴不满足/缺字体/分面请求显式说明，审计失败降 partial | `uncertainty`、`warnings`、`format_gaps`、`status` |

公平对照由平台固定案例（基础 Agent vs 加载本 Skill 的 Agent）统一运行，本表不虚构基线数字。本地合成回归共 20 个案例：17 个 v1.2 既有案例（含多子句/双轴/字典模糊匹配/SQLite 多表/显式双轴请求）与 3 个 v1.3 英文任务案例（Concrete 风格 Age 低基数有序列、Wine 风格整型 class 与分组回归、Iris 风格 species 分组散点/分组直方图），全部 `validate PASS` 且三审计通过；重复运行 PDF/PNG/SVG 与结果文件哈希一致（除 `generated_at`）。源码与完整文档托管于 GitHub：https://github.com/yangpei401-commits/pubviz-skill 。

## 运行方式

```bash
python3 -B /skills/weekly-skill/scripts/pipeline.py \
  --case /input/case.json --task /input/task.md --out /app/output --work /app/work
python3 -B /skills/weekly-skill/scripts/validate.py \
  --case /input/case.json --result /app/output/result.json
python3 -B /skills/weekly-skill/scripts/audit.py --out /app/output
```

最小示例见 `examples/min_example/`（合成数据，示例输出见 `EXAMPLE_OUTPUT.md`）。安装与版本见 `INSTALL.md`、`CHANGELOG.md`、`requirements.txt`。依赖：Python 3 + numpy + pandas + matplotlib（scipy 可选；缺失时 95%CI、t 检验与 OLS p 值由内置不完全 beta 函数给出精确 t 分布结果，已在 `evidence_map.statistics_method` 记录口径）。
