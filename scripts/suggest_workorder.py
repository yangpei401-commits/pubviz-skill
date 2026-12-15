#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""suggest_workorder.py —— 从数据字典与任务文本确定性路由出图工单（仅当 case 缺 figure_requests）。

用法：
    python3 -B /skills/weekly-skill/scripts/suggest_workorder.py \
        --case /input/case.json --out /app/work/case.json
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vizkit  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--task", default="/input/task.md")
    ap.add_argument("--out", default="/app/work/case.json")
    args = ap.parse_args(argv)
    case_path = Path(args.case)
    if not case_path.exists():
        print(json.dumps({"error": f"case 不存在：{case_path}"}, ensure_ascii=False))
        return 1
    case = vizkit.load_case(case_path)
    case_dir = vizkit.resolve_case_root(case_path)
    ds = vizkit.load_dataset(case, case_dir, Path("/app/work"))
    df = ds.get("dataframe")
    task_text = ""
    if args.task and Path(args.task).exists():
        task_text = Path(args.task).read_text(encoding="utf-8", errors="replace")
    wd = vizkit.suggest_workorder(case, df, task_text=task_text or None)
    out = dict(case)
    out["figure_requests"] = wd.get("figure_requests") or []
    out["_workorder_assumptions"] = wd.get("workorder_assumptions") or []
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    vizkit._write_json(out_path, out)
    print(json.dumps({"figure_requests": len(out["figure_requests"]),
                      "assumptions": out["_workorder_assumptions"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
