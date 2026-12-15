#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pipeline.py —— pubviz 主入口：读取 case.json → 清洗 → 选图 → 渲染 → 导出 → QA → result.json。

用法：
    python3 -B /skills/weekly-skill/scripts/pipeline.py \
        --case /input/case.json --task /input/task.md --out /app/output --work /app/work
"""
import os
import sys

# 允许脚本所在目录直接 import vizkit（Harbor 只把脚本目录加入 sys.path）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from vizkit import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
