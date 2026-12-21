# pubviz — 科研数据可视化 Skill

确定性、可复跑的科研数据表 → 可投稿图件管线：声明式清洗与行级血缘、按数据形状与任务意图选图、色盲安全配色与出版主题、单位/误差线/样本量/图注齐全、真实时间轴与合规对数轴、显著性透传与可选 Welch/ANOVA+Holm 检验（含 Cohen's d/Hedges' g/eta²）、双轴图、多子句任务拆解、分组散点/分组拟合/连续色阶、低基数有序列分组比较、SQLite 多表选择、字典归一化匹配、描述统计与人类可读报告，PDF/300+dpi PNG/纯矢量可编辑 SVG 三格式字节级可复跑（导出前迭代匹配请求 mm 物理尺寸），并带独立数值复核、导出规范/配色/一致性审计、渲染级文本越界检查、契约自检与提交包自检（`rules/export_spec.json` 定义 DPI/字号/纯矢量/PNG 非空白/PDF 单页等阈值）。

仓库地址：https://github.com/yangpei401-commits/pubviz-skill

## 文档

- [SKILL.md](SKILL.md)：完整 Skill 说明（输入、流程、图型路由、输出、异常处理、限制）
- [SUBMISSION.md](SUBMISSION.md)：挑战提交说明与相对基础 Agent 的改进
- [INSTALL.md](INSTALL.md)：安装、依赖与字体配置
- [CHANGELOG.md](CHANGELOG.md)：版本变更
- [RUBRIC_CHECKLIST.md](RUBRIC_CHECKLIST.md)：评分维度覆盖自查
- [rules/export_spec.json](rules/export_spec.json)：导出规范阈值（DPI/字号/纯矢量 SVG/PDF/PNG 检查）
- [examples/min_example/README.md](examples/min_example/README.md)：最小合成示例
- [examples/min_example/EXAMPLE_OUTPUT.md](examples/min_example/EXAMPLE_OUTPUT.md)：示例输出摘要（合成数据，非正式测试结果）

## 快速开始

```bash
python3 -m pip install -r requirements.txt
python3 -B scripts/pipeline.py --case examples/min_example/input/case.json --out /tmp/pubviz-demo
python3 -B scripts/validate.py --case examples/min_example/input/case.json --result /tmp/pubviz-demo/result.json
python3 -B scripts/audit.py --out /tmp/pubviz-demo
python3 -B scripts/check_submission.py --dir .
```

Harbor 评测环境：

```bash
python3 -B /skills/weekly-skill/scripts/pipeline.py --case /input/case.json --task /input/task.md --out /app/output --work /app/work
python3 -B /skills/weekly-skill/scripts/validate.py --case /input/case.json --result /app/output/result.json
```

依赖 Python 3.10+、numpy、pandas、matplotlib；scipy 可选。全部资源为文本文件，符合 Skill 打包限制。
