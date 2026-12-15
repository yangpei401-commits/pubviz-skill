#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit.py — 独立审计导出规格、配色可读性与元素一致性。

用法：
  python3 -B /skills/weekly-skill/scripts/audit.py --out /app/output
  python3 -B /skills/weekly-skill/scripts/audit.py --out /app/output --result /app/output/result.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import vizkit


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="pubviz 导出/配色/一致性审计")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--result", default=None)
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    result_path = Path(args.result) if args.result else out_dir / "result.json"
    if not result_path.exists():
        print(json.dumps({"error": f"result 不存在：{result_path}"}, ensure_ascii=False))
        return 2
    result = vizkit._load_json(result_path)
    audits = vizkit.audit_all(out_dir, result)
    if not args.no_write:
        vizkit._write_json(out_dir / "export_audit.json", audits["export_audit"])
        vizkit._write_json(out_dir / "artifact_audit.json", audits["artifact_audit"])
        vizkit._write_json(out_dir / "palette_audit.json", audits["palette_audit"])
    summary = {
        "all_passed": audits["all_passed"],
        "export_passed": audits["export_audit"]["all_passed"],
        "consistency_passed": audits["artifact_audit"]["all_passed"],
        "palette_passed": audits["palette_audit"]["all_passed"],
        "figures_audited": len(audits["export_audit"]["figures"]),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if audits["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
