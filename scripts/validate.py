#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""validate.py —— result.json 契约自检（纯标准库，随 skill 交付）。

用法：
    python3 -B /skills/weekly-skill/scripts/validate.py \
        --case /input/case.json --result /app/output/result.json [--json]

检查项：case_id 一致、output_contract 字段齐备且非空、status.overall 合法、
status.completed/unmet 为列表、evidence 非空、uncertainty 为列表、无 NaN/Inf、无占位符、
complete 不得含 unmet/not_produced。
"""
import argparse
import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vizkit  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="result.json 契约自检")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--result", default="/app/output/result.json")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    case = vizkit.load_case(Path(args.case))
    result = vizkit._load_json(Path(args.result))
    report = vizkit.validate_result(case, result)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        for c in report["checks"]:
            print(f"[{c['result']:4}] {c['check']}: {c['detail']}")
        print("-" * 60)
        print("FAIL" if report["fails"] else "PASS")
    return 1 if report["fails"] else 0


if __name__ == "__main__":
    sys.exit(main())
