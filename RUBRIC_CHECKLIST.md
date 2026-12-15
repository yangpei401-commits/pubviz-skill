# 评分维度覆盖自查（v1.2.0）

仅用于说明本 Skill 如何对应挑战评分维度，不虚构平台得分。平台实际评分与权重见挑战说明。

| 维度 | 覆盖证据 |
|---|---|
| 实际效果·完成度 | `pipeline.py` 一条命令完成清洗→选图→渲染→图注→三格式导出→复核；17 个本地合成案例回归全部 `status=complete` 且 `validate PASS`（另有 1 个 input_error 案例按设计返回 `input_error`） |
| 实际效果·正确性 | 独立数值复核（`qa.numerical_recheck`）：分组均值/SD/中位数/n、直方图、分类计数、堆叠总量、折线/双轴点数、OLS/Pearson/相关矩阵、自算检验 p 值；`artifact_audit.json` 再从导出 CSV 重算交叉核对 |
| 实际效果·完整性 | PDF/PNG/SVG + TSV/CSV + caption + cleansed data + evidence + audits；`output_contract` 按类型绑定并输出 `contract_report` |
| 实际效果·可核验性 | 源快照、行级血缘、`change_records`、字典匹配、脚本/规则/主题哈希与副本、三条复现命令、文件哈希 |
| 使用增益·质量 | 图型路由与拒绝理由；Okabe-Ito + 主题；单位/误差线/样本量/图注；双轴、显著性、多子句任务、SQLite 选表、字典归一化；缺字体英文回退；大样本点径自适应 |
| 使用增益·效率 | 一条命令确定性出全套交付件；`workorder.json`/`run_plan.json` 记录决策；无需手写 matplotlib |
| 使用增益·可验证 | `validate.py` 契约自检、`audit.py` 独立审计、9 项数值复核、复跑哈希一致（除 `generated_at`） |
| 创新增益 | 确定性导出（PDF/SVG 归一化）；精确 t 内置实现（无 scipy 依赖）；多子句自然语言拆解；可选 Welch/ANOVA+Holm 且独立重算；SQLite 多表评分；字典归一化匹配；无 CJK 字体时英文回退而非乱码 |
| 可靠体验 | 缺失/非有限/哨兵不插补；重复默认保留；n=1/常量/零方差返回 null；对数轴合规检查；分面/不支持格式显式记录；审计失败降 partial；不伪造结果 |
| 生态贡献 | 文本 Skill 可安装、依赖明确（`requirements.txt`/`INSTALL.md`）、主题与规则可复用、输出证据可独立复跑；GitHub 仓库链接需作者提供真实地址，当前未填写以避免伪造 |

已知未完成项：分面小多图（`facet`）记录为 `format_gaps`；非参数/重复测量检验需案例提供结果；GitHub URL 留待用户提供真实仓库。
