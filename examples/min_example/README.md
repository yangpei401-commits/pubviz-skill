# pubviz 最小示例

本目录是 pubviz 的最小可运行示例（合成数据，非正式测试案例），用于验证管线接口与完整出图流程：

```bash
cd /skills/weekly-skill
python3 -B scripts/pipeline.py \
  --case examples/min_example/input/case.json --out /tmp/pubviz-demo
python3 -B scripts/validate.py \
  --case examples/min_example/input/case.json --result /tmp/pubviz-demo/result.json
```

输入 `case.json` 含 24 行合成数据（3 站点 × 8 样地），覆盖：

- 组间比较（柱 + SD 误差线 + 原始点）；
- 两变量相关（散点 + 总体 OLS 拟合，按站点分色）；
- 一个缺失值（P-08 的产量），验证「缺失不插补、只计数」。

预期输出位于 `/tmp/pubviz-demo/`：`result.json`、`cleaned_data.tsv/csv`、`data_quality.json`、`figure_F1.{pdf,png,svg,tsv,csv}`、`figure_F2.{pdf,png,svg,tsv,csv}`、`export_audit.json`、`artifact_audit.json`、`palette_audit.json`。契约自检应输出 `PASS`；示意输出摘要见 `EXAMPLE_OUTPUT.md`（合成示例，非正式测试结果）。
