---
name: pubviz
description: 把科研数据表制成可投稿图件的确定性管线：声明式清洗与行级血缘、按数据形状与研究目的选图（拒绝饼图/裸均值柱/无序连线）、色盲安全配色与出版主题、坐标轴单位/误差线/样本量/图注齐全、真实时间轴与合规对数轴、案例显著性透传及可选 Welch/ANOVA/Holm 检验、双轴组合图、多句任务拆解、SQLite 多表选择、字典归一化匹配、类别过多自适应布局，PDF/300+dpi PNG/可编辑 SVG 三格式字节级可复跑，独立数值复核 + 导出/配色/一致性审计 + 契约自检。
---

# 科研数据可视化（pubviz）

当前版本：pubviz 1.5.0；GitHub 仓库：https://github.com/yangpei401-commits/pubviz-skill

目标不是"画出一张图"，而是让图上每个数据元素都能回到源数据，并让别人用随附快照与脚本重跑出同一交付件。本 Skill 的核心是 `scripts/vizkit.py` 的确定性管线；Agent 只需调用脚本，不必临时手写 matplotlib。

## 快速开始

```bash
# 1) 生产环境（Harbor 布局）
python3 -B /skills/weekly-skill/scripts/pipeline.py \
  --case /input/case.json --task /input/task.md --out /app/output --work /app/work
python3 -B /skills/weekly-skill/scripts/validate.py \
  --case /input/case.json --result /app/output/result.json
python3 -B /skills/weekly-skill/scripts/audit.py --out /app/output

# 2) 本地最小示例（合成数据，非正式测试案例）
cd /skills/weekly-skill
python3 -B scripts/pipeline.py --case examples/min_example/input/case.json --out /tmp/pubviz-demo
```

依赖：Python 3.10+ + numpy + pandas + matplotlib（`requirements.txt`）；scipy 可选。运行环境与版本写入 `run_plan.json` 与 `result.json` 的 `evidence_map.dependencies`。示例输出见 `examples/min_example/EXAMPLE_OUTPUT.md`（明确标注为合成示例）。

## 何时使用 / 不适用

- 适用：输入科研数据表与出图任务，需要真实图件、统计口径、图注和复现证据；比较、相关、趋势、分布、构成、分类计数、相关热图；指定期刊栏宽/画布/DPI/字体/导出格式；需要识别缺失、非有限数、重复、小样本和类别过多。
- 不适用：实验设计、统计方法创新、图像后期美化、交互式仪表盘；不读取 Excel/Parquet 或图像输入。显著性默认只透传案例提供的检验结果；仅当任务明确要求"标注显著性/检验"时才用内置 Welch t / 单因素 ANOVA + Holm 校正两两 Welch t，方法、p 值与校正口径全部写入图注和 analysis。分面小多图（facet）当前未实现，请求时按单面板渲染并在 `format_gaps` 中记录，不静默忽略。

## 输入

1. 读取实际 `/input/case.json` 与 `/input/task.md`，不根据数据集名称猜任务。
2. 数据支持内联 `dataset.rows`、CSV、TSV、JSON 与只读 SQLite；相对路径按 case 所在目录解析，并回退查找 `/input`、`/app/input`、`/app/work`；全部找不到时报出完整尝试路径。SQLite 未指定表时按"数据字典可匹配列数 + 行数 + 任务提及列"评分选表，候选与选择理由写入 `table_selection`（`evidence_map.source_table_selection` 与 `source_data_raw` 相关记录）。
3. `figure_requests[]` 支持：`figure_id`、`purpose`、`chart_hint`/`chart_type`、`x`、`y`、`y2`（或 `secondary_y`/`y_right`，双轴右轴）、`group`、`fill`、`variables`、`x_label`、`y_label`、`x_unit`、`unit`/`y_unit`、`title`、`panel`、`error_bar=sd|se|ci95|none`、`fit_group`、`log_y`（或 `yscale=log`）、`significance`（透传）、`test_significance`（显式请求计算检验）、`venue`、`width_mm`、`height_mm`、`dpi`。
4. `data_dictionary` 支持对象或列表（键名 `columns`/`fields`/`variables`/`features`/`schema` 均可），列名与字典键按归一化匹配（大小写、空格/下划线/连字符、括号单位、label、aliases）；匹配结果写入 `dictionary_match.json`，非逐字匹配进入 `change_records` 与 `uncertainty`。`label/type/unit/missing_values/sentinels` 进入标签、类型与清洗规则；数值型哨兵必须显式声明，不全局猜测。短 `label` 优先作为坐标轴显示名，原始列名保留在血缘与 analysis。
5. 只有自然语言任务而缺 `figure_requests` 时，建议器确定性生成工单：
   ```bash
   python3 -B /skills/weekly-skill/scripts/suggest_workorder.py --case /input/case.json --out /app/work/case.json
   ```
   支持按编号/分号/句号/问号等多子句拆解，逐句识别被点名列、图型与误差线（如"箱线图""柱状图""直方图""散点图""折线图""双轴图"），显式图型优先、避免同句重复出图；识别 `colored by`/`按…分色`/`grouped by` 等分组线索，将其写入 `group` 并在选择散点/折线 x、y 时排除分组列；`regression by group`/`per group` 自动启用分组拟合；低基数有序连续列（如 Concrete 的 `Age`）可作为比较/趋势的 x，或以连续色阶+colorbar 作为散点颜色。列匹配同时尝试字典 label、列名、aliases、剥离括号单位后的写法与字符串列表字典。所有假设写入 `_workorder_assumptions`。映射示例：
   - "比较三种基因型表达量差异，误差线用标准误" → `comparison, x=基因型, y=表达量, error_bar=se`；均值柱+原始点，拒绝饼图。
   - "花瓣长宽的关联按物种分色，给拟合与置信带" → `correlation, scatter, fit_group=true`。
   - "看全部变量相关结构" → `heatmap`（变量未点名则用全部连续列并记录）。
   - "用双轴图展示 Age 与 Strength、Water" → `dual_axis`：左轴 Strength、右轴 Water。

## 执行

```bash
python3 -B /skills/weekly-skill/scripts/pipeline.py \
  --case /input/case.json --task /input/task.md --out /app/output --work /app/work
python3 -B /skills/weekly-skill/scripts/validate.py \
  --case /input/case.json --result /app/output/result.json
python3 -B /skills/weekly-skill/scripts/audit.py --out /app/output
```

缺依赖时保存快照、运行计划与脚本，状态标为 `input_error`/`partial` 并列出缺失项，不伪造图件。

## 流程

### 1. 冻结输入与契约
保存 `source_data_raw.json`、`cleaned_data.tsv/csv`、`data_quality.json`、`dictionary_match.json`、`change_records.json`、`workorder.json`、`run_plan.json`、`scripts_manifest.json`；脚本与规则复制到 `code/` 与 `rules/`。`output_contract` 按字段声明类型（字符串/列表/对象）绑定真实内容并写 `contract_report`，未产出字段进入 `status.unmet`。

### 2. 只整备数据，不画图
- 默认缺失标记：空值、NA、N/A、NaN、null、None、`.`；非有限数和不可解析数值排除并记录原行号与原因；
- 完全重复行默认保留并报告，只有显式 `drop_duplicates=true` 才删除；
- 类别不取前 N 个；类别较多时保留全部并调整布局；
- 产出 `cleaned_data.tsv`、`figure_N.tsv/csv`、`data_quality.json`、`removed_rows.json`。

### 3. 确定性渲染（`scripts/vizkit.py`）
| 路由 | 实际表达 |
|---|---|
| `bar_with_error_points` | 原始 jitter 点 + 均值柱 + 显式 SD/SE/95%CI；柱从 0 起 |
| `comparison_points` | 分组 n<10：原始点 + 均值标记 + 误差线（保留每个观测） |
| `boxplot_points` | 分组 n≥10：箱线 + jitter 点；每组 n<3 降级为点并记录 |
| `scatter_with_fit` | 散点 + 总体 OLS 与 95% 置信带；`fit_group=true` 才分组拟合；颜色+形状双编码；n>500 自动缩小点径/透明度并记录 `point_style` |
| `line_series` | 按真实时间/有序数值排序，颜色+线型 |
| `histogram` | Sturges 分组，可按组分面（叠加半透明） |
| `stacked_bar` | 明确整体/组分字段，从 0 起堆叠长度编码 |
| `category_count` | 排序横条，拒绝饼图 |
| `dual_axis` | 左轴 y、右轴 y2（`dual_axis`/`secondary_y`/`y_right` 均可），分类 x 为柱+线、连续/时间 x 为双折线；双轴标签分别着色并合并图例 |
| `correlation_heatmap` | pairwise-complete Pearson；常量列/有效对不足为 null；发散色阶固定 [-1,1] 并带 colorbar |

`n=1` 的 SD/SE/CI、常量变量相关和零 X 方差拟合均为 `null`；柱/条从 0 起，最高刻度覆盖柱顶和误差线。可读性防御（不截断数据）：类别 >8 转横向布局并按类别数增高画布（行距不足时收缩刻度字号）；标签过长自动旋转；热图轴标签优先短名并剥离括号单位，按变量数增高画布，变量 >12 时省略格内数值；每次调整写入 `layout_adjustment`、`change_records.json` 与图注。

对数纵轴：仅当请求 `log_y`/`yscale=log`、数据全为正且最大值/最小值 ≥100（跨 ≥2 个数量级）时启用；柱图在对数轴上改为均值标记+误差线（记录 `log_y_converts_bar_to_points`）；不满足条件或任务明确说"保持线性"时保持线性并写入 `warnings`。显著性：优先绘制案例 `significance` 透传结果（图注注明方法与本管线未计算）；若请求 `test_significance` 且案例未提供，则两组用 Welch t、三组及以上用单因素 ANOVA + 两两 Welch t 的 Holm 校正，结果写入 `analysis.significance_computed` 并在图注注明方法与 p 值；任何一步失败都写入 `warnings`，不伪造星号。

主题与字体：`rules/theme.json` 定义字号、线宽、默认画布与 DPI（输出 `rules/` 与 `theme_hash`）；默认 Okabe-Ito 配色 + viridis/RdBu_r。默认 DejaVu Sans；标签含 CJK 时自动查找真实中文字体（Noto Sans CJK SC、思源黑体、微软雅黑、黑体等）并记录；可用 `PUBVIZ_FONT=/path/to/font.ttf` 指定字体，或 `PUBVIZ_DISABLE_CJK=1` 强制走英文回退。若确实无 CJK 字体：标签/标题自动回退为英文标签或列名、图注保留中文说明，并记录 `font_warning=cjk_font_missing_fallback_ascii` 与 `label_fallback`，避免方框乱码；同时写入 `uncertainty`。

### 4. 三格式导出
每图默认生成 `figure_N.pdf`（TrueType 字体嵌入）、`figure_N.png`（默认 600 dpi，不低于 300 dpi）、`figure_N.svg`（文本可编辑、纯矢量色条，无 `<image>`/base64），以及 `figure_N.tsv/csv`、`figure_N_caption.txt`。导出后归一化 PDF 的 CreationDate/ModDate 与 SVG 的日期/随机 id，使同一输入重复运行得到字节一致的 PDF/PNG/SVG（`result.json` 仅 `generated_at` 不同）。请求不支持的格式记录为 `format_gaps`，不静默忽略也不伪造。独立导出审计由 `rules/export_spec.json` 驱动，阈值与检查结果写入 `export_audit.json`（`spec_version` 可追溯）。

### 5. 独立复核、审计与自检
1. **科学表达**：图型、分组、单位、误差线、样本量与图注口径一致；
2. **数值复核**：独立重算分组均值/SD/中位数/n、直方图样本量/均值/中位数、分类计数、堆叠总量、折线/双轴有效点数、OLS/Pearson、相关矩阵及自行计算的显著性 p 值，与图中记录比对；任一失败则整体降为 `partial` 并写入 `warnings`；
3. **导出审计**（`export_audit.json`，阈值来自 `rules/export_spec.json`）：PNG 双向 pHYs DPI + 像素尺寸 + 非空白检测；PDF `/FontFile2/3` 字体嵌入、`/MediaBox` 页面 mm、页数、Type3 检查；SVG XML/可编辑文本/最小字号/纯矢量（无 `<image>` 与 base64 位图）/无替换字符检查；PNG/PDF/SVG 宽高 mm 与请求 `width_mm/height_mm` 容差核对；逐格式文件非零与 TSV/CSV/图注存在；导出前迭代调整画布使 tight 输出物理尺寸贴近请求值；渲染级 `visual_audit` 记录文本越界/重叠计数；
4. **配色审计**（`palette_audit.json`）：Okabe-Ito 两两 CIELAB ΔE、sRGB 灰度差、白底对比度，记录低对比色；不改图；
5. **元素一致性审计**（`artifact_audit.json`）：文件哈希、图注 txt、图注↔轴标签/面板字母/误差线/n/色标范围、绘图 CSV 重算分组统计/OLS 斜率/直方图 n/分类计数与 `analysis`、`data_to_visual_map` 引用逐项核对；全局核对 `code/`/`rules/` 副本哈希、旧图件残留、必需文件、manifest ID 与契约报告；
6. **契约自检**（`validate.py`）：`case_id`、`output_contract` 字段、`status`/`evidence`/`uncertainty`、无 NaN/Inf、无占位串、`complete` 时不含 `not_produced`、证据字段齐全；
7. **端到端复跑**：`evidence_map.reproduce_commands` 给出精确命令，可用随附快照、`code/` 与 `rules/` 重跑得到字节一致交付件（除 `generated_at`）。

自动检查后，Agent 必须查看实际 PNG（必要时再渲染 PDF），检查标签重叠、乱码、遮挡和科学语义；像素检查不等于视觉审查。

## 输出

- `descriptive_statistics` / `descriptive_statistics.json`：全表连续列 n/均值/SD/分位数、分类列计数与最高频占比、时间列范围（清洗后有限值，不插补）；`figure_manifest.json`：图件 ID/面板/图型/文件/绝对路径/图注/QA；`report.md`：与 `result.json` 同源的人类可读报告；`artifacts`：输出目录文件清单（含绝对路径与字节数）；
- `figures`：逐图路由、实际图型、选择/拒绝理由、误差线语义、文件与哈希、分析（均值/SD/SE/CI/中位数/四分位、OLS、分组拟合、相关矩阵、p 值、Cohen's d/Hedges' g/eta²、双轴/点样式、`color_encoding`）、图注、数值复核（`all_passed` 与逐项 checks）、排除行统计、`warnings`、`layout_adjustment`、`format_gaps`、字体回退标记；
- `data_to_visual_map`：源列 → 视觉通道映射（位置/右轴/长度/颜色/形状/分面），可回指 `figure_N.csv`；
- `change_records`：清洗、类型转换、哨兵/缺失替换、重复保留、逐图排除行、字典模糊匹配与布局调整的逐条记录；
- `dictionary_match`、`contract_report`、`audits`（export/artifact/palette 三审计摘要与 `all_passed`）；
- `evidence_map`：原始快照、数据质量、字典匹配、运行计划、规则哈希（含 `theme_hash`/`palette_hash`）、脚本哈希、`code/` 与 `rules/`、依赖版本、三条复现命令、`statistics_method`、SQLite `table_selection`；
- 常用英文别名 `analysis_results`、`quality_and_repro_evidence`、`anomalies`，以及 `质量与复现证据` / `异常说明` / `状态说明`；
- `状态说明` / `uncertainty` / `status`：缺口、异常与不确定性，与 `status.overall` 一致（导出/一致性/配色审计失败会把 `complete` 降为 `partial`）。

所有交付文件位于 `/app/output`。可独立重跑：

```bash
cd /app/output
python3 -B /skills/weekly-skill/scripts/pipeline.py \
  --case /input/case.json --task /input/task.md --out . --work /app/work
```

## 异常处理

| 情况 | 行为 |
|---|---|
| 案例不可解析、重复列名、缺字段 | 写诚实的错误/部分结果和缺口，不伪造图件 |
| 缺失/NaN/Inf/声明哨兵 | 排除该图不可用观测，保留源行号与原因 |
| 完全重复 | 默认保留并报告；仅在明确规则下去重 |
| 某组 n=1 | 画原始点，SD/SE/CI 为 null |
| 常量相关/零 X 方差 | 只画可用点，相关/拟合为 null |
| 类别或系列过多 | 不截断；横向布局/增高画布/收缩字号并记录 |
| 请求对数轴但含非正值、跨度 <2 个数量级或任务要求线性 | 保持线性轴并在 `warnings`/`uncertainty` 记录，不静默丢弃非正值 |
| 环境缺少中文字体且标签含 CJK | 自动回退英文标签/列名并记录 `font_warning` 与 `label_fallback`，图注保留说明，不用方框乱码 |
| 请求双轴但未提供 y2 | 按需求记录/回退并写入 `warnings`，不静默丢数据 |
| 请求分面 `facet` | 单面板渲染并记录 `format_gaps` 与 warning |
| 重跑同一输出目录且图数减少 | 仅清理旧 manifest 未引用的受管 `figure_*` 文件，并记录 `stale_files_removed` |
| 请求不支持的导出格式 | 记录 `format_gaps` 并交付默认三格式，不判 partial、不静默 |
| 任务提供显著性结果 | 透传渲染并注明未计算；分组名匹配不到时写 warning |
| 任务要求计算显著性 | Welch/ANOVA+Holm，结果写入 analysis 与图注，不伪造星号 |
| SQLite 多表 | 按字典匹配/行数/任务提及评分选表并记录候选 |
| 数据文件路径失效 | 多基目录回退；仍失败时报告全部尝试路径 |
| 单图渲染失败 | 其它图继续；该图写 `status=error` 和真实原因 |
| 任一图/QA/审计失败 | 整体状态为 partial，不写 complete |

## 限制

- 仅文本输入（CSV/TSV/JSON/SQLite/内联）；不读 Excel/Parquet、图像或交互式图表；
- 分面小多图未实现（记录 `format_gaps`）；
- 显著性检验仅 Welch t / 单因素 ANOVA + Holm 校正的两两 Welch t，非参数/重复测量/混合模型需案例提供结果或另行分析；
- 不保证与特定期刊模板逐像素一致；主题通过 `rules/theme.json` 调整；
- 依赖 matplotlib 渲染；但确定性导出已做时间戳/ID 归一化，跨机器需相同 matplotlib/font 版本才保证字节一致。

## 导出规范与文件检查

- 目标规格：`rules/export_spec.json`（默认 89×60 mm、≥300 dpi、最小字号 5 pt、PDF 字体嵌入且单页、SVG 纯矢量无 `<image>`/base64、PNG 非空白）；
- 独立审计：`python3 -B /skills/weekly-skill/scripts/audit.py --out /app/output` 生成/刷新 `export_audit.json`、`artifact_audit.json`、`palette_audit.json`，任一失败整体状态降为 `partial`；
- 提交包自检：`python3 -B /skills/weekly-skill/scripts/check_submission.py --dir /skills/weekly-skill` 检查 ≤50 文本文件、单文件 ≤500 KB、总计 ≤2 MB、无符号链接/缓存/密钥、版本一致与 GitHub URL；
- 视觉/数值复核：逐图 `qa.numerical_recheck` 独立重算分组统计/直方图/OLS/分组 OLS/相关矩阵/检验 p 值；统计量额外给出 Cohen's d、Hedges' g 与 ANOVA eta²；`report.md` 与 `result.json` 同源；
- 绝对路径（`files_abs`/`output_dir`）仅在标准 `/app/output` 环境写入；本机其他输出目录使用相对文件名，保证不同目录重跑 `result.json`（除 `generated_at`）一致。

## 方法来源与许可

- 图型路由：`rules/chart_choice.json`；配色：`rules/palette.json`（Okabe-Ito + viridis + RdBu_r）；出版主题：`rules/theme.json`；
- 统计：SD(n-1)/SE/95%CI(t, df=n-1)、Pearson pairwise-complete、OLS+95% 置信带(t, df=n-2)、Welch t、单因素 ANOVA、Holm 校正；scipy 缺失时 t 临界值、t 检验与 OLS p 值由内置正则化不完全 beta 函数精确计算并记录在 `evidence_map.statistics_method`；
- 字体与语言：默认 DejaVu Sans，CJK 自动探测，缺字体时英文回退并记录。

## 文件清单

`SKILL.md`、`README.md`、`INSTALL.md`、`CHANGELOG.md`、`SUBMISSION.md`、`RUBRIC_CHECKLIST.md`、`GITHUB_URL.txt`、`requirements.txt`、`scripts/{vizkit,pipeline,suggest_workorder,validate,audit,check_submission}.py`、`rules/{chart_choice,palette,theme,export_spec}.json`、`examples/min_example/{input/case.json,README.md,EXAMPLE_OUTPUT.md}`。全部为文本文件，共 21 个文件、约 270 KB，符合限制（≤50 文件、单文件 ≤500 KB、总计 ≤2 MB、无符号链接）。
