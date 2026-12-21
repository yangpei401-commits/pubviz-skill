# 安装与运行

## 依赖

- Python 3.10+
- numpy、pandas、matplotlib（版本见 `requirements.txt`，运行时实际版本写入 `run_plan.json`）
- scipy 可选：存在时使用 `scipy.stats`；缺失时使用脚本内置正则化不完全 beta 函数给出精确 t 分布结果

```bash
python3 -m pip install -r requirements.txt
```

## Harbor / 评测环境

Skill 位于 `/skills/weekly-skill`，运行：

```bash
python3 -B /skills/weekly-skill/scripts/pipeline.py \
  --case /input/case.json --task /input/task.md --out /app/output --work /app/work
python3 -B /skills/weekly-skill/scripts/validate.py \
  --case /input/case.json --result /app/output/result.json
python3 -B /skills/weekly-skill/scripts/audit.py --out /app/output
```

## 本地验证（合成示例，非正式测试案例）

```bash
cd /skills/weekly-skill
python3 -B scripts/pipeline.py --case examples/min_example/input/case.json --out /tmp/pubviz-demo
python3 -B scripts/validate.py --case examples/min_example/input/case.json --result /tmp/pubviz-demo/result.json
```

## 字体

- 默认 DejaVu Sans；标签含 CJK 时自动查找 Noto Sans CJK SC / 思源黑体 / 微软雅黑 / 黑体等；
- 可用 `PUBVIZ_FONT=/path/to/font.ttf` 显式指定；
- 无 CJK 字体时自动回退英文标签/列名并记录 `font_warning=cjk_font_missing_fallback_ascii`；
- `PUBVIZ_DISABLE_CJK=1` 可用于验证英文回退路径。

## 版本

当前 `pubviz 1.4.0`（`SKILL.md`、`scripts/vizkit.py`、`rules/theme.json`、`rules/export_spec.json` 一致）。变更见 `CHANGELOG.md`。
