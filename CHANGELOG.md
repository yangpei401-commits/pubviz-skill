# CHANGELOG

## 1.5.0

- 修复组名数值/字符串不一致导致箱线图/散点叠加跳过全部组、只画空坐标轴的问题（Wine 整型 class 等）；新增 `_group_mask` 统一稳健组匹配；
- 精确画布迭代：导出前根据 tight bbox 迭代调整画布，扣除 `pad_inches`，使 PNG/PDF/SVG 物理尺寸贴近请求 `width_mm/height_mm`（min 示例 89×62 mm 实测约 89.1×62.0 mm）；
- `export_audit` 增加 PNG/PDF/SVG 宽高 mm 与请求尺寸容差校验、`png_dpi_ge_requested`；
- 热图最小字号提升至 5 pt（避免与 `export_spec` 最小字号 5 pt 冲突），记录 `canvas_mm_requested`；
- 新增渲染级 `visual_audit`（文本越界/重叠计数，写入 `figures[*]` 与 `figure_manifest.json`）；
- 20 案例回归与确定性检查通过（Wine F1 箱线图/原始点恢复渲染，审计全部通过）。

## 1.4.0

- 新增 `rules/export_spec.json`：机器可读导出规范（DPI、最小字号、纯矢量 SVG、PNG 空白阈值、PDF 单页、文件清单）；`export_audit` 以其为阈值基准并记录 `spec_version`；
- 增强导出审计：PNG 双向 pHYs DPI、像素宽高 mm、像素 std/非白占比非空白检测；PDF `/MediaBox` 页面 mm、页数、Type3、元数据字段；SVG 纯矢量（无 `<image>`/base64）、可编辑文本数、最小/最大字号、字体族、替换字符；逐格式文件非零与 TSV/CSV/图注存在；
- 相关系数热图改用 `pcolormesh` + 纯矢量矩形色条；散点连续色阶改用矢量矩形 colorbar，SVG 无位图内嵌（全部 20 案例 `svg_pure_vector` 通过）；
- 一致性审计增强：图注↔面板字母/轴标签/误差线语义/样本量/色标范围交叉检查；全局核对 `code/` 与 `rules/` 副本哈希、旧 `figure_*` 残留、必需输出文件、manifest ID 一致与契约报告；
- 重跑输出目录时仅清理未引用的受管 `figure_*` 旧文件并记录 `stale_files_removed`；
- 显著性统计增加 Cohen's d、Hedges' g 与 ANOVA eta²；
- 新增 `scripts/check_submission.py`：检查文件数/单文件大小/总大小/纯文本/无符号链接/无缓存/无密钥/版本一致/SKILL frontmatter/GitHub URL；
- 文档与示例同步更新；20 案例回归与确定性检查通过。

## 1.3.0

- 列类型语义修正：`class`/`target`/`group` 等低基数整型标签列判为分类；`Age`/`time`/`dose` 等有序低基数连续列保持连续（Concrete 的 11 个龄期不再被误判为无序分类）；
- 自然语言任务解析增强：识别 `colored by` / `按…分色` / `grouped by` 等分组线索，将分组列写入散点/折线/直方图请求；排除分组列后再选 x/y，避免把 "Cement vs Strength colored by Age" 误配成 Cement vs Age；显式图型子句抑制重复 auto 图；低基数有序列可作为比较/趋势的 x；修复 "all" 子串误触发与子句编号切分误伤 "直方图"；
- 散点图支持连续数值分组（>6 个水平）使用 viridis 连续色阶 + colorbar 并记录 `color_encoding`；分类分组使用颜色+形状图例；`regression by group`/`per group` 自动设置 `fit_group=true`；分组 OLS 纳入独立数值复核（`group_ols`）；
- 图注补充分组/颜色编码与分组拟合说明（图例对应、连续色阶或分组叠加）；
- 新增全表描述统计 `descriptive_statistics.json`、`figure_manifest.json`（含绝对路径）、`report.md` 人类可读报告与 `artifacts` 清单；`figures[*]` 增加 `files_abs` 与 `output_dir`；
- 数据字典支持字符串列表格式；新增 Concrete/Wine/Iris 风格英文任务回归案例；全部 20 个本地案例 validate PASS、三审计通过。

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
