#!/usr/bin/env python3
"""pubviz 提交包自检：文件数/大小/文本类型/符号链接/版本一致/密钥扫描/GitHub URL。

用法：
    python3 -B scripts/check_submission.py --dir /skills/weekly-skill --json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

TEXT_EXT = {".md", ".txt", ".json", ".py", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".toml", ".cfg", ".ini"}
REQUIRED = [
    "SKILL.md", "README.md", "SUBMISSION.md", "INSTALL.md", "CHANGELOG.md",
    "RUBRIC_CHECKLIST.md", "requirements.txt", "GITHUB_URL.txt",
    "scripts/vizkit.py", "scripts/pipeline.py", "scripts/suggest_workorder.py",
    "scripts/validate.py", "scripts/audit.py", "scripts/check_submission.py",
    "rules/chart_choice.json", "rules/palette.json", "rules/theme.json", "rules/export_spec.json",
]
SECRET_PATTERNS = [
    ("github_token", r"gh[pousr]_[A-Za-z0-9]{20,}"),
    ("playground_token", r"asp_[A-Za-z0-9]{20,}"),
    ("openai_like_key", r"sk-[A-Za-z0-9]{20,}"),
    ("bearer", r"Bearer\s+[A-Za-z0-9._\-]{20,}"),
]


def read_version(text: str, label: str):
    m = re.search(label + r"\s*[:=]\s*[\"']?([0-9]+\.[0-9]+\.[0-9]+)", text)
    return m.group(1) if m else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-files", type=int, default=50)
    ap.add_argument("--max-file-kb", type=int, default=500)
    ap.add_argument("--max-total-mb", type=float, default=2.0)
    args = ap.parse_args()
    root = Path(args.dir).resolve()
    report = {"dir": str(root), "checks": {}, "fails": [], "warnings": [], "files": []}

    def fail(name: str, detail: str):
        report["checks"][name] = False
        report["fails"].append(f"{name}: {detail}")

    def warn(name: str, detail: str):
        report["warnings"].append(f"{name}: {detail}")

    if not root.exists() or not root.is_dir():
        fail("dir_exists", f"目录不存在：{root}")
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else report["fails"])
        return 1
    report["checks"]["dir_exists"] = True

    files = sorted(p for p in root.rglob("*") if p.is_file() or p.is_symlink())
    total_bytes = 0
    symlinks = []
    non_text = []
    too_large = []
    secrets = []
    for p in files:
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            symlinks.append(rel)
            continue
        size = p.stat().st_size
        total_bytes += size
        ext = p.suffix.lower()
        entry = {"path": rel, "bytes": size, "ext": ext}
        report["files"].append(entry)
        if ext not in TEXT_EXT:
            non_text.append(rel)
        if size > args.max_file_kb * 1024:
            too_large.append({"path": rel, "bytes": size})
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            entry["sha256"] = __import__("hashlib").sha256(p.read_bytes()).hexdigest()
            for name, pat in SECRET_PATTERNS:
                if re.search(pat, text):
                    secrets.append({"path": rel, "pattern": name})
        except Exception as exc:
            warn("read_text", f"{rel}: {exc}")
    report["file_count"] = len(report["files"])
    report["total_bytes"] = total_bytes
    report["total_mb"] = round(total_bytes / (1024 * 1024), 3)

    if len(report["files"]) > args.max_files:
        fail("file_count", f"{len(report['files'])} > {args.max_files}")
    else:
        report["checks"]["file_count"] = True
    if total_bytes > args.max_total_mb * 1024 * 1024:
        fail("total_size", f"{total_bytes} bytes > {args.max_total_mb} MB")
    else:
        report["checks"]["total_size"] = True
    if too_large:
        fail("single_file_size", f"超限：{too_large}")
    else:
        report["checks"]["single_file_size"] = True
    if symlinks:
        fail("no_symlinks", f"{symlinks}")
    else:
        report["checks"]["no_symlinks"] = True
    if non_text:
        fail("text_only", f"非文本扩展：{non_text}")
    else:
        report["checks"]["text_only"] = True
    if secrets:
        fail("no_secrets", f"{secrets}")
    else:
        report["checks"]["no_secrets"] = True

    missing = [r for r in REQUIRED if not (root / r).exists()]
    if missing:
        fail("required_files", f"缺少：{missing}")
    else:
        report["checks"]["required_files"] = True

    # SKILL.md frontmatter 与版本一致性
    skill_md = root / "SKILL.md"
    if skill_md.exists():
        s = skill_md.read_text(encoding="utf-8", errors="replace")
        fm = re.match(r"---\s*\n(.*?)\n---", s, re.S)
        if not fm or not re.search(r"^name:\s*[\"']?pubviz", fm.group(1), re.M) or \
                not re.search(r"^description:\s*\S", fm.group(1), re.M):
            fail("skill_frontmatter", "SKILL.md 缺少合法 YAML frontmatter（name: pubviz / description）")
        else:
            report["checks"]["skill_frontmatter"] = True
    else:
        s = ""
    versions = {"vizkit": read_version(s, r"VERSION"), "theme": None, "export_spec": None, "skill_doc": None}
    vk = root / "scripts" / "vizkit.py"
    if vk.exists():
        versions["vizkit"] = read_version(vk.read_text(encoding="utf-8", errors="replace"), r"VERSION")
    for key, rel in (("theme", "rules/theme.json"), ("export_spec", "rules/export_spec.json")):
        p = root / rel
        if p.exists():
            try:
                versions[key] = json.loads(p.read_text(encoding="utf-8")).get("version")
            except Exception:
                versions[key] = None
    if s:
        m = re.search(r"(?:pubviz\s+|skill\.version\s*[:=]\s*)([0-9]+\.[0-9]+\.[0-9]+)", s)
        versions["skill_doc"] = m.group(1) if m else None
    report["versions"] = versions
    present = {k: v for k, v in versions.items() if v}
    if len(set(present.values())) > 1:
        fail("version_consistent", f"版本不一致：{present}")
    else:
        report["checks"]["version_consistent"] = True

    gh = root / "GITHUB_URL.txt"
    if gh.exists():
        first = gh.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        url = first[0].strip() if first else ""
        if not re.match(r"^https?://github\.com/[^/\s]+/[^/\s]+", url):
            fail("github_url", f"首行不是有效 GitHub URL：{url!r}")
        else:
            report["checks"]["github_url"] = True
            report["github_url"] = url
    else:
        fail("github_url", "缺少 GITHUB_URL.txt")

    # 无缓存/临时文件
    bad_dirs = [str(p.relative_to(root).as_posix()) for p in root.rglob("__pycache__")]
    bad_files = [str(p.relative_to(root).as_posix()) for p in root.rglob("*.pyc")]
    if bad_dirs or bad_files:
        fail("no_cache", f"发现缓存：{bad_dirs + bad_files}")
    else:
        report["checks"]["no_cache"] = True

    report["passed"] = len(report["fails"]) == 0
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"files={report['file_count']} size={report['total_mb']}MB passed={report['passed']}")
        for f in report["fails"]:
            print("FAIL", f)
        for w in report["warnings"]:
            print("WARN", w)
        if report["passed"]:
            print("VERSION", versions)
            print("GITHUB", report.get("github_url"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
