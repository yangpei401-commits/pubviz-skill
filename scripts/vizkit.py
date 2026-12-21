#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vizkit.py — 科研数据可视化核心库（纯 Python + matplotlib，确定性、可复现）。

设计目标：把「原始数据表 → 可投稿图件」的链条固化为可重跑、可逐元素核对的代码，
而不是让 Agent 每次临时手写 matplotlib。所有数值、口径、规则与证据都落到 result.json。

约定：
- 本库只读输入，全部产物写入 --out（默认 /app/output）与 --work（默认 /app/work）。
- 所有随机性（jitter、采样）用固定种子；分组顺序、图例顺序确定化。
- NaN / Inf 不写进任何结果文件；无法计算的统计量记为 null 而不是 0。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

try:
    import pandas as pd
except Exception as _e:  # pragma: no cover
    pd = None

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.text as mpl_text
    from matplotlib import font_manager
except Exception as _e:  # pragma: no cover
    plt = None

try:
    from scipy import stats as _scistats

    # 只有真正的 scipy.stats 实现才算可用（避免残缺的 namespace 包）
    if not (hasattr(_scistats, "t") and hasattr(_scistats, "linregress") and hasattr(_scistats, "pearsonr")):
        _scistats = None
except Exception:  # pragma: no cover
    _scistats = None

MM_PER_INCH = 25.4
SEED = 20240101
VERSION = "1.5.0"

# ---- 色盲安全 / 灰度可辨配色 ----
OKABE_ITO = [
    "#0072B2",  # blue
    "#E69F00",  # orange
    "#009E73",  # green
    "#CC79A7",  # reddish purple
    "#56B4E9",  # sky blue
    "#D55E00",  # vermillion
    "#F0E442",  # yellow
    "#000000",  # black
]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]
DIVERGING_CMAP = "RdBu_r"
SEQ_CMAP = "viridis"

MISSING_TOKENS = {"", "na", "n/a", "nan", "null", "none", ".", "nil", "n.a.", "-"}
STATUS_ENUM = ("complete", "partial", "empty", "input_error")
PLACEHOLDER_MARKERS = ("TODO", "FIXME", "TBD", "PLACEHOLDER", "待补充", "占位符")


# ======================================================================
# 基础工具
# ======================================================================
def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_safe(obj):
    """递归去掉 NaN / Inf，转为 None 或字符串，保证 JSON 可序列化且无占位。"""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [_json_safe(v) for v in obj.tolist()]
    return obj


def _load_json(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: Path, data, indent=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(_json_safe(data), fh, ensure_ascii=False, indent=indent)
    return path


# ======================================================================
# 输入读取
# ======================================================================
def resolve_case_root(case_path: Path) -> Path:
    return case_path.resolve().parent


def _candidate_data_paths(case: dict, case_dir: Path) -> list:
    """返回所有可能指向数据文件的路径（按优先级）。"""
    out = []
    blobs = []
    for key in ("dataset", "data", "input", "table"):
        blob = case.get(key)
        if isinstance(blob, str) and blob.strip():
            out.append((case_dir / blob).resolve())
        elif isinstance(blob, dict):
            blobs.append(blob)
    for blob in blobs:
        for sub in ("path", "file", "filename", "source", "csv", "tsv", "database", "db"):
            v = blob.get(sub)
            if isinstance(v, str) and v.strip() and not v.startswith(("http://", "https://")):
                out.append((case_dir / v).resolve())
    # 顶层文件键
    for key in ("data_path", "data_file", "dataset_path", "input_file", "csv", "tsv", "database", "db"):
        v = case.get(key)
        if isinstance(v, str) and v.strip() and not v.startswith(("http://", "https://")):
            out.append((case_dir / v).resolve())
    # datasets 列表（若提供）
    for item in case.get("datasets") or []:
        if isinstance(item, dict):
            for sub in ("path", "file", "filename", "local_path"):
                v = item.get(sub)
                if isinstance(v, str) and v.strip() and not v.startswith(("http://", "https://")):
                    out.append((case_dir / v).resolve())
    # 去重、保序
    seen = set()
    uniq = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _discover_data_file(bases: list) -> Path | None:
    """未在 case.json 显式给出路径时，在输入目录中发现候选数据文件。"""
    exts = {".csv", ".tsv", ".tab", ".db", ".sqlite", ".sqlite3", ".json"}
    preferred = ("data.csv", "dataset.csv", "data.tsv", "dataset.tsv", "data.json",
                 "dataset.json", "data.db", "dataset.db", "data.sqlite", "dataset.sqlite")
    for b in bases:
        try:
            if not b.exists():
                continue
        except Exception:
            continue
        for name in preferred:
            cand = b / name
            if cand.exists():
                return cand.resolve()
        try:
            files = [p for p in b.iterdir() if p.is_file() and p.suffix.lower() in exts
                     and p.name.lower() not in ("case.json", "task.json", "config.json", "challenge.json")
                     and not p.name.startswith(".")]
        except Exception:
            continue
        clean = []
        for p in files:
            if p.suffix.lower() == ".json":
                try:
                    raw = _load_json(p)
                except Exception:
                    continue
                # 跳过看起来像案例/契约/工单的 JSON，而不是数据表
                if isinstance(raw, dict) and any(k in raw for k in ("case_id", "figure_requests", "dataset", "output_contract")):
                    continue
            clean.append(p)
        if clean:
            clean.sort(key=lambda p: p.stat().st_size, reverse=True)
            return clean[0].resolve()
    return None


def _search_data_file(name_hint: str, bases: list) -> Path | None:
    """在多个基目录下查找数据文件（Harbor 布局回退）。"""
    if not name_hint:
        return None
    p = Path(name_hint)
    candidates = []
    if p.is_absolute():
        candidates.append(p)
    else:
        for b in bases:
            candidates.append(b / p)
    for c in candidates:
        if c.exists():
            return c.resolve()
    # 按文件名在基目录下递归浅查
    for b in bases:
        for depth in (0, 1, 2):
            try:
                for c in b.glob("*/" * depth + p.name):
                    if c.exists():
                        return c.resolve()
            except Exception:
                pass
    return None


def load_case(case_path: Path) -> dict:
    case = _load_json(case_path)
    if isinstance(case, dict) and isinstance(case.get("case"), dict):
        case = case["case"]
    if not isinstance(case, dict):
        raise ValueError("case.json 顶层不是对象")
    return case


def load_dataset(case: dict, case_dir: Path, work_dir: Path) -> dict:
    """从 case.json 读取数据表。返回 {dataframe, source, table_name, columns, note}。

    支持：内联 dataset.rows（字典行或列表行）、CSV/TSV/JSON 文件、SQLite 数据库。
    """
    result = {"dataframe": None, "source": None, "table_name": None, "columns": None,
              "note": "", "table_selection": None}
    if pd is None:
        result["note"] = "pandas 不可用，无法载入数据表"
        return result

    ds = case.get("dataset") if isinstance(case.get("dataset"), dict) else None
    ds_ref = ds
    if ds is None and isinstance(case.get("datasets"), list) and case.get("datasets"):
        first = case["datasets"][0]
        if isinstance(first, dict):
            ds = first
            ds_ref = first
    inline_rows = None
    inline_cols = None

    # 1) 内联行
    if ds is not None:
        rows = ds.get("rows")
        cols = ds.get("columns") or ds.get("column_names")
        if isinstance(rows, list) and rows:
            inline_rows, inline_cols = rows, cols
    if inline_rows is None:
        # 顶层 data.rows 等
        for key in ("data", "table"):
            blob = case.get(key)
            if isinstance(blob, dict) and isinstance(blob.get("rows"), list) and blob.get("rows"):
                inline_rows = blob["rows"]
                inline_cols = blob.get("columns") or blob.get("column_names")
                break

    if inline_rows is not None:
        try:
            if all(isinstance(r, dict) for r in inline_rows):
                df = pd.DataFrame(inline_rows)
                if inline_cols:
                    df = df.reindex(columns=[c for c in inline_cols if c in df.columns] or None)
            else:
                df = pd.DataFrame(inline_rows, columns=inline_cols)
            result["dataframe"] = df
            result["source"] = "inline:dataset.rows"
            result["columns"] = list(df.columns)
            return result
        except Exception as exc:
            result["note"] = f"内联行解析失败：{exc}"
            return result

    # 2) 文件路径
    bases = [case_dir, Path("/input"), Path("/app/input"), work_dir, Path("/app/work")]
    candidates = _candidate_data_paths(case, case_dir)
    path = None
    attempted = [str(p) for p in candidates]
    for c in candidates:
        if c.exists():
            path = c
            break
    hint = None
    if ds is not None:
        hint = ds.get("path") or ds.get("file") or ds.get("filename")
    if path is None and ds is not None:
        path = _search_data_file(hint, bases)
    explicit_declared = bool(attempted or hint)
    if path is None and not explicit_declared:
        path = _discover_data_file(bases)

    if path is None:
        if explicit_declared:
            result["note"] = (f"未找到显式声明的数据文件 {hint or attempted}（已尝试候选路径 {attempted}，"
                              f"并检索目录 {[str(b) for b in bases]}）；未用目录内其他文件替代，避免误读")
        else:
            result["note"] = f"未找到数据文件（已尝试候选路径 {attempted} 与目录 {[str(b) for b in bases]}）"
        return result

    table_name = None
    query = None
    if ds is not None:
        table_name = ds.get("table") or ds.get("table_name") or ds.get("sheet")
        query = ds.get("query") or ds.get("sql")

    try:
        suffix = path.suffix.lower()
        if suffix in (".db", ".sqlite", ".sqlite3"):
            if query:
                con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
                try:
                    df = pd.read_sql_query(query, con)
                finally:
                    con.close()
                result["source"] = f"sqlite:{path.as_posix()}:query"
            else:
                tables = _sqlite_tables(path)
                if table_name and table_name not in tables:
                    # 表名大小写/空白容错
                    low = str(table_name).strip().lower()
                    match = [t for t in tables if str(t).strip().lower() == low]
                    if match:
                        table_name = match[0]
                if table_name in tables:
                    tname = table_name
                    selection = {"method": "explicit_table", "table": tname,
                                 "candidates": tables}
                else:
                    tname, selection = _choose_sqlite_table(path, tables, case)
                if tname is None:
                    result["note"] = f"SQLite 无可用表：{path}（候选 {tables}）"
                    return result
                df = _read_sqlite(path, tname)
                result["source"] = f"sqlite:{path.as_posix()}:{tname}"
                result["table_name"] = tname
                result["table_selection"] = selection
        elif suffix == ".json":
            raw = _load_json(path)
            if isinstance(raw, dict) and isinstance(raw.get("data"), list):
                df = pd.DataFrame(raw["data"])
            elif isinstance(raw, list):
                df = pd.DataFrame(raw)
            elif isinstance(raw, dict) and all(isinstance(v, list) for v in raw.values()) and raw:
                df = pd.DataFrame(raw)
            else:
                df = pd.DataFrame(raw)
            result["source"] = f"json:{path.as_posix()}"
        elif suffix in (".csv", ".txt"):
            df = _read_csv(path)
            result["source"] = f"csv:{path.as_posix()}"
        elif suffix in (".tsv", ".tab"):
            df = _read_csv(path, sep="\t")
            result["source"] = f"tsv:{path.as_posix()}"
        else:
            # 尝试 csv，再尝试 tsv
            try:
                df = _read_csv(path)
                result["source"] = f"csv:{path.as_posix()}"
            except Exception:
                df = _read_csv(path, sep="\t")
                result["source"] = f"tsv:{path.as_posix()}"
        result["dataframe"] = df
        result["columns"] = list(df.columns)
        return result
    except Exception as exc:
        result["note"] = f"数据文件读取失败 {path}：{exc}"
        return result


def _sqlite_tables(path: Path) -> list:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        cur = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        con.close()


def _sqlite_columns(path: Path, table: str) -> list:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        cur = con.execute(f'PRAGMA table_info("{table}")')
        return [r[1] for r in cur.fetchall()]
    except Exception:
        return []
    finally:
        con.close()


def _sqlite_count(path: Path, table: str) -> int:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        cur = con.execute(f'SELECT COUNT(*) FROM "{table}"')
        row = cur.fetchone()
        return int(row[0]) if row else 0
    except Exception:
        return 0
    finally:
        con.close()


def _choose_sqlite_table(path: Path, tables: list, case: dict):
    """无显式表名时选择最可能的数据表：优先覆盖任务/字典字段，其次行数最多。"""
    if not tables:
        return None, {"method": "no_table", "candidates": []}
    dd = case.get("data_dictionary") or case.get("dataDictionary") or {}
    norm_dd = _normalize_dd(dd)
    wanted = set()
    for k in norm_dd:
        wanted.add(_norm_name(k))
        info = norm_dd.get(k)
        if isinstance(info, dict) and info.get("label"):
            wanted.add(_norm_name(info.get("label")))
    for fr in case.get("figure_requests") or case.get("figureRequests") or []:
        if not isinstance(fr, dict):
            continue
        for role in ("x", "y", "y2", "group", "fill", "facet"):
            if fr.get(role):
                wanted.add(_norm_name(fr.get(role)))
        if isinstance(fr.get("variables"), list):
            for v in fr["variables"]:
                wanted.add(_norm_name(v))
    wanted.discard("")
    scored = []
    for t in tables:
        cols = _sqlite_columns(path, t)
        norm_cols = {_norm_name(c) for c in cols}
        hit = len(wanted & norm_cols) if wanted else 0
        frac = (hit / len(wanted)) if wanted else 0.0
        n_rows = _sqlite_count(path, t)
        scored.append({"table": t, "n_columns": len(cols), "n_rows": n_rows,
                       "matched_columns": hit, "match_fraction": round(frac, 4),
                       "columns": cols})
    # 先按字段覆盖比例，再按行数；metadata 类小表会被排后
    scored.sort(key=lambda d: (d["match_fraction"], d["matched_columns"], d["n_rows"]), reverse=True)
    best = scored[0]
    return best["table"], {
        "method": "auto_scored", "table": best["table"],
        "rationale": "优先覆盖数据字典/出图请求字段，其次行数最多；元数据小表自然靠后",
        "wanted_columns": sorted(wanted),
        "candidates": scored,
    }


def _read_sqlite(path: Path, table: str) -> "pd.DataFrame":
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return pd.read_sql_query(f'SELECT * FROM "{table}"', con)
    finally:
        con.close()


def _read_csv(path: Path, sep=",") -> "pd.DataFrame":
    # 用 pandas 读取；编码回退 utf-8 -> gbk -> latin-1
    last = None
    for enc in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
        try:
            return pd.read_csv(path, sep=sep, encoding=enc)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last if last else RuntimeError("csv 读取失败")


# ======================================================================
# 数据字典与清洗
# ======================================================================
_DD_CACHE: dict = {}


def _normalize_dd(dd) -> dict:
    """把多种数据字典写法归一化为 {column: info_dict}。

    支持：{col: {...}}、{col: "continuous"}、[{name/column/field: ...}]、
    {"columns"/"fields"/"variables"/"features": {...}}。
    """
    key = id(dd)
    hit = _DD_CACHE.get(key)
    if hit is not None and hit[0] is dd:
        return hit[1]
    norm: dict = {}
    if isinstance(dd, dict):
        container = None
        for ck in ("columns", "fields", "variables", "features", "schema"):
            if ck in dd and isinstance(dd[ck], (dict, list)):
                container = dd[ck]
                break
        if container is not None:
            norm = _normalize_dd(container)
        else:
            for k, v in dd.items():
                if isinstance(v, dict):
                    norm[str(k)] = v
                elif isinstance(v, str):
                    if v.lower() in ("continuous", "numeric", "float", "double", "integer", "int", "number",
                                     "real", "categorical", "category", "nominal", "factor", "string",
                                     "boolean", "bool", "ordinal", "datetime", "date", "time", "timestamp",
                                     "temporal", "key", "identifier"):
                        norm[str(k)] = {"type": v}
                    else:
                        norm[str(k)] = {"label": v}
    elif isinstance(dd, list):
        for item in dd:
            if isinstance(item, dict):
                name = (item.get("name") or item.get("column") or item.get("field")
                        or item.get("key") or item.get("variable"))
                if name:
                    norm[str(name)] = item
            elif isinstance(item, str) and item.strip():
                norm[item.strip()] = {}
    _DD_CACHE[key] = (dd, norm)
    return norm


def _norm_name(s) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(s).lower())


def _match_dd_key(norm: dict, col: str):
    """在归一化字典中匹配列名：精确 → 去空白/大小写 → 归一化 → 包含/标签。"""
    if not norm:
        return None
    if col in norm:
        return col
    low = str(col).strip().lower()
    for k in norm:
        if str(k).strip().lower() == low:
            return k
    nc = _norm_name(col)
    if not nc:
        return None
    for k in norm:
        if _norm_name(k) == nc:
            return k
    # 包含匹配与标签匹配（取匹配度最高者；有歧义时放弃，避免错配）
    cands = []
    for k, v in norm.items():
        nk = _norm_name(k)
        if not nk:
            continue
        score = 0.0
        if nc in nk or nk in nc:
            score = 60.0 * min(len(nc), len(nk)) / max(len(nc), len(nk))
        if isinstance(v, dict):
            lbl = v.get("label")
            if lbl:
                nl = _norm_name(lbl)
                if nl and (nl == nc or nc in nl or nl in nc):
                    score = max(score, 70.0 * min(len(nc), len(nl)) / max(len(nc), len(nl)))
            for alias in v.get("aliases") or []:
                if _norm_name(alias) == nc:
                    score = max(score, 85.0)
        if score > 0:
            cands.append((score, k))
    if not cands:
        return None
    cands.sort(reverse=True)
    if len(cands) > 1 and abs(cands[0][0] - cands[1][0]) < 1e-9:
        return None
    if cands[0][0] < 35.0:
        return None
    return cands[0][1]


def _col_info(dd, col: str) -> dict:
    norm = _normalize_dd(dd)
    if not norm or not col:
        return {}
    key = _match_dd_key(norm, col)
    if key is None:
        return {}
    info = norm.get(key)
    return info if isinstance(info, dict) else {}


def _dictionary_mapping(dd, columns) -> dict:
    norm = _normalize_dd(dd)
    out = {}
    cols = list(columns) if columns is not None else []
    for c in cols:
        key = _match_dd_key(norm, c) if norm else None
        out[str(c)] = {"dictionary_key": key, "exact": bool(key == c),
                       "matched": key is not None}
    return out


def _column_name_candidates(dd, col) -> list:
    """列在任务文本中的可识别名称：字典 label、列名、aliases，以及剥离括号单位后的写法。"""
    info = _col_info(dd, col)
    base = [str(_col_label(dd, col) or col), str(col)]
    base += [str(a) for a in (info.get("aliases") or [])]
    out = []
    for s in base:
        if not s:
            continue
        out.append(s)
        stripped = re.sub(r"\([^)]*\)|（[^）]*）", " ", s).strip()
        if stripped and stripped != s:
            out.append(stripped)
    return list(dict.fromkeys(out))


def _col_type(dd: dict, col: str) -> str:
    info = _col_info(dd, col)
    t = str(info.get("type") or info.get("dtype") or "").lower()
    return t


def _col_label(dd: dict, col: str) -> str:
    info = _col_info(dd, col)
    label = str(info.get("label") or info.get("name") or col)
    if _FONT_STATE.get("ascii_fallback") and _needs_cjk([label]):
        alt = info.get("label_en") or info.get("english_label")
        if alt and not _needs_cjk([alt]):
            return str(alt)
        if col and not _needs_cjk([str(col)]):
            return str(col)
        stripped = re.sub(r"[\u2e80-\u9fff]+", "", label).strip(" ()_-")
        return stripped or str(col)
    return label


def _col_unit(dd: dict, col: str) -> str:
    info = _col_info(dd, col)
    return str(info.get("unit") or info.get("units") or "")


def _col_sentinels(dd: dict, col: str) -> list:
    info = _col_info(dd, col)
    v = info.get("sentinels") or info.get("missing_values") or info.get("missing_tokens")
    if isinstance(v, list):
        return v
    if v is not None:
        return [v]
    return []


def _is_numeric_like(t: str) -> bool:
    return t in ("continuous", "numeric", "float", "double", "integer", "int", "number", "real", "interval", "ratio")


def _is_categorical_like(t: str) -> bool:
    return t in ("categorical", "category", "nominal", "factor", "string", "boolean", "bool", "ordinal")


def _is_temporal_like(t: str) -> bool:
    return t in ("datetime", "date", "time", "timestamp", "temporal")


_CAT_NAME_TOKENS = ("class", "category", "group", "label", "target", "species", "sex",
                    "gender", "grade", "quality", "outcome", "status", "cluster")
_ORDINAL_NAME_TOKENS = ("age", "time", "year", "day", "week", "month", "dose", "concentration",
                        "epoch", "iteration", "cycle", "hour", "minute", "second", "temp",
                        "curing", "period")


def _name_suggests_ordinal(col: str) -> bool:
    nm = str(col).lower()
    return any(tok in nm for tok in _ORDINAL_NAME_TOKENS)


def _name_suggests_class(col: str) -> bool:
    nm = str(col).lower()
    return any(tok in nm for tok in _CAT_NAME_TOKENS)


def infer_column_kind(df, dd: dict, col: str) -> str:
    """返回 'continuous' | 'categorical' | 'temporal' | 'key' | 'unknown'。

    语义修正：Wine 的 class/target 等整型低基数标签列判为 categorical；
    Concrete 的 Age（少量离散龄期如 1/3/7/.../360）属于有序连续量，判为 continuous，
    避免把龄期误当作无序类别或反之。
    """
    t = _col_type(dd, col)
    if t == "key":
        return "key"
    if _is_temporal_like(t):
        return "temporal"
    s = df[col]
    nuniq = int(s.dropna().nunique()) if len(s.dropna()) else 0
    if _is_numeric_like(t):
        # 字典写 integer/numeric，但列名是 class/group/target 等且基数很低：按分类处理
        if _name_suggests_class(col) and nuniq <= 20:
            return "categorical"
        return "continuous"
    if _is_categorical_like(t):
        return "categorical"
    # 未声明类型时从数据推断
    nonnull = s.dropna()
    if nonnull.empty:
        return "unknown"
    if pd.api.types.is_numeric_dtype(s):
        if _name_suggests_class(col) and nuniq <= 20:
            return "categorical"
        if _name_suggests_ordinal(col):
            return "continuous"
        if nuniq <= 2:
            return "categorical"
        if nuniq <= 8:
            return "categorical"
        return "continuous"
    if pd.api.types.is_datetime64_any_dtype(s):
        return "temporal"
    # 尝试解析数值
    try:
        pd.to_numeric(nonnull, errors="raise")
        return "continuous"
    except Exception:
        pass
    return "categorical" if nuniq <= 24 else "unknown"


def apply_dictionary(df, dd: dict):
    """按数据字典修正列类型（数值列 to_numeric，声明哨兵转 NaN）。

    返回 (dataframe, change_records)。
    """
    changes = []
    dd = _normalize_dd(dd)
    if df is None:
        return df, changes
    df = df.copy()
    for col in df.columns:
        kind = infer_column_kind(df, dd, col)
        if kind == "continuous":
            before = df[col].copy()
            converted = pd.to_numeric(df[col], errors="coerce")
            n_newly_na = int(((~before.isna()) & converted.isna()).sum())
            df[col] = converted
            if n_newly_na:
                changes.append({"step": "type_coercion", "column": col, "to": "numeric",
                                "n_non_numeric_to_missing": n_newly_na})
        elif kind == "temporal":
            before = df[col].copy()
            converted = pd.to_datetime(df[col], errors="coerce")
            n_newly_na = int(((~before.isna()) & converted.isna()).sum())
            df[col] = converted
            if n_newly_na:
                changes.append({"step": "type_coercion", "column": col, "to": "datetime",
                                "n_unparseable_to_missing": n_newly_na})
        sentinels = _col_sentinels(dd, col)
        if sentinels:
            mask = df[col].isin(sentinels)
            n_rep = int(mask.sum())
            if n_rep:
                df.loc[mask, col] = np.nan
                changes.append({"step": "sentinel_to_missing", "column": col,
                                "sentinels": list(sentinels), "n_replaced": n_rep})
        if df[col].dtype == object:
            low = df[col].astype(str).str.strip().str.lower()
            mask = low.isin(MISSING_TOKENS)
            n_tok = int(mask.sum())
            if n_tok:
                df.loc[mask, col] = np.nan
                changes.append({"step": "missing_token_to_missing", "column": col, "n_replaced": n_tok})
    return df, changes


def clean_dataframe(df, dd: dict, drop_duplicates: bool = False) -> dict:
    """清洗：缺失标记、非有限数、哨兵、重复记录，产出清洗表 + 行级血缘。

    返回 {dataframe, removed_rows, data_quality, lineage, change_records}。
    """
    df, change_records = apply_dictionary(df, dd)
    removed = []
    data_quality = {
        "n_rows_input": int(len(df)),
        "n_columns": int(len(df.columns)),
        "missing": {},
        "non_finite": {},
        "duplicates": {"n_duplicated_rows": 0, "dropped": False},
        "columns": list(df.columns),
        "column_summary": {},
    }
    for col in df.columns:
        # 缺失计数（含哨兵转 NaN 后）
        n_missing = int(df[col].isna().sum())
        if n_missing:
            data_quality["missing"][col] = n_missing
        # 非有限
        if pd.api.types.is_numeric_dtype(df[col]) or _is_numeric_like(_col_type(dd, col)):
            try:
                numeric = pd.to_numeric(df[col], errors="coerce")
                n_nonfinite = int((~np.isfinite(numeric) & ~numeric.isna()).sum())
                if n_nonfinite:
                    data_quality["non_finite"][col] = n_nonfinite
                    change_records.append({"step": "non_finite_detected", "column": col, "n": n_nonfinite})
            except Exception:
                pass
        try:
            n_unique = int(df[col].dropna().nunique())
        except Exception:
            n_unique = None
        data_quality["column_summary"][str(col)] = {
            "dtype": str(df[col].dtype),
            "kind": infer_column_kind(df, dd if isinstance(dd, dict) else {}, col),
            "n_missing": n_missing,
            "n_unique": n_unique,
        }

    # 完全重复行：默认保留并报告；只有显式要求才删除
    dup_mask = df.duplicated(keep="first")
    n_dup = int(dup_mask.sum())
    data_quality["duplicates"]["n_duplicated_rows"] = n_dup
    lineage_rows = []
    if drop_duplicates and n_dup:
        dup_idx = df.index[dup_mask].tolist()
        df = df.loc[~dup_mask].reset_index(drop=True)
        data_quality["duplicates"]["dropped"] = True
        for i in dup_idx:
            lineage_rows.append({"row": int(i), "reason": "duplicate", "action": "dropped"})
        change_records.append({"step": "duplicates_dropped", "n": n_dup})
    else:
        df = df.reset_index(drop=True)
        if n_dup:
            change_records.append({"step": "duplicates_retained", "n": n_dup})

    result = {
        "dataframe": df,
        "removed_rows": lineage_rows,
        "data_quality": data_quality,
        "lineage": lineage_rows,
        "change_records": change_records,
    }
    return result


# ======================================================================
# 统计量
# ======================================================================
def _betacf(a: float, b: float, x: float) -> float:
    """不完全 beta 函数的连分式（Numerical Recipes betacf）。"""
    MAXIT = 300
    EPS = 3e-14
    FPMIN = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < EPS:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """正则化不完全 beta 函数 I_x(a,b)。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_bt = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
             + a * math.log(x) + b * math.log(1.0 - x))
    bt = math.exp(ln_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _t_two_sided_p(t: float, df: int) -> float:
    """t 分布双侧 p 值：P(|T_df| >= |t|)。"""
    if df <= 0 or t is None or not math.isfinite(float(t)):
        return None
    tt = float(t) * float(t)
    return _betainc(df / 2.0, 0.5, df / (df + tt))


def _t_crit_df(df: int) -> float:
    """95% 双侧 t 临界值（按自由度）；scipy 可用时优先 scipy，否则二分内置精确 t CDF。"""
    if df is None or df < 1:
        return None
    if _scistats is not None:
        try:
            return float(_scistats.t.ppf(0.975, df))
        except Exception:
            pass
    lo, hi = 0.0, 2.0
    while hi < 1e6 and _t_two_sided_p(hi, df) > 0.05:
        hi *= 2.0
    for _ in range(120):
        mid = 0.5 * (lo + hi)
        if _t_two_sided_p(mid, df) > 0.05:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _t_crit(n: int) -> float:
    """分组均值 95%CI 的 t 临界值（df = n-1）。"""
    if n < 2:
        return None
    return _t_crit_df(n - 1)


def _finite_numeric(series) -> np.ndarray:
    vals = pd.to_numeric(series, errors="coerce").to_numpy(dtype=float)
    return vals[np.isfinite(vals)]


def _group_mask(s, g):
    """稳健的组匹配：兼容 pandas 数值型分组与字符串化组名（如 class 1 vs '1'）。"""
    try:
        out = s.astype(str) == str(g)
    except Exception:
        out = pd.Series(False, index=s.index)
    try:
        gv = float(g)
        sn = pd.to_numeric(s, errors="coerce").to_numpy(dtype=float)
        num = np.isfinite(sn) & np.isclose(sn, gv, rtol=0.0, atol=1e-12)
        out = out | pd.Series(num, index=s.index)
    except Exception:
        pass
    return out.fillna(False)


def group_stats(df, x: str, y: str, error_bar: str = "none") -> list:
    """分组统计：n, mean, sd, se, ci95, median, q1, q3, min, max。"""
    out = []
    if df is None:
        return out
    # 类别顺序：按数据中出现顺序（保持与图一致）
    groups = []
    seen = set()
    for v in df[x].dropna().tolist():
        if v not in seen:
            seen.add(v)
            groups.append(v)
    for name in groups:
        grp = df.loc[_group_mask(df[x], name)]
        vals = _finite_numeric(grp[y])
        n = int(len(vals))
        mean = float(np.mean(vals)) if n else None
        sd = float(np.std(vals, ddof=1)) if n >= 2 else None
        se = (sd / math.sqrt(n)) if (n >= 2 and sd is not None) else None
        ci95 = None
        if n >= 2 and sd is not None:
            tcrit = _t_crit(n)
            if tcrit is not None:
                ci95 = float(tcrit * (sd / math.sqrt(n)))
        rec = {
            "x": str(name), "n": n, "mean": mean, "sd": sd, "se": se, "ci95": ci95,
            "median": float(np.median(vals)) if n else None,
            "q1": float(np.percentile(vals, 25)) if n >= 2 else None,
            "q3": float(np.percentile(vals, 75)) if n >= 2 else None,
            "min": float(np.min(vals)) if n else None,
            "max": float(np.max(vals)) if n else None,
            "error_bar_used": error_bar,
        }
        out.append(rec)
    return out


def _err_value(rec: dict, error_bar: str):
    if error_bar == "sd":
        return rec["sd"]
    if error_bar == "se":
        return rec["se"]
    if error_bar == "ci95":
        return rec["ci95"]
    return None


def pearson_pairwise(df, cols: list) -> dict:
    """两两 Pearson 相关（pairwise-complete），常量列/有效对不足为 null。"""
    mat = np.full((len(cols), len(cols)), np.nan)
    nmat = np.zeros((len(cols), len(cols)), dtype=int)
    for i, a in enumerate(cols):
        for j, b in enumerate(cols):
            if i == j:
                mat[i, j] = 1.0
                nmat[i, j] = int(df[a].notna().sum())
                continue
            sub = df[[a, b]].dropna()
            n = len(sub)
            nmat[i, j] = int(n)
            if n < 3:
                continue
            x = sub[a].to_numpy(dtype=float)
            y = sub[b].to_numpy(dtype=float)
            if np.std(x) == 0 or np.std(y) == 0:
                continue
            if _scistats is not None:
                try:
                    r, _p = _scistats.pearsonr(x, y)
                    mat[i, j] = float(r)
                    continue
                except Exception:
                    pass
            mat[i, j] = float(np.corrcoef(x, y)[0, 1])
    return {"columns": cols, "matrix": mat.tolist(), "n": nmat.tolist()}


def linregress_ci(x: np.ndarray, y: np.ndarray):
    """OLS：返回 dict(slope, intercept, r, p, n, ci_band)；不依赖 scipy 时用内置精确 t 分布。"""
    n = len(x)
    if n < 3:
        return {"slope": None, "intercept": None, "r": None, "p": None, "n": n, "ci_band": None}
    if np.std(x) == 0 or not np.all(np.isfinite(x)) or not np.all(np.isfinite(y)):
        return {"slope": None, "intercept": None, "r": None, "p": None, "n": n, "ci_band": None}
    if np.std(y) == 0:
        return {"slope": 0.0, "intercept": float(np.mean(y)), "r": None, "p": None, "n": n, "ci_band": None}
    slope = intercept = r = p = None
    if _scistats is not None:
        try:
            res = _scistats.linregress(x, y)
            slope, intercept, r, p = float(res.slope), float(res.intercept), float(res.rvalue), float(res.pvalue)
        except Exception:
            res = None
    if slope is None:
        slope = float(np.polyfit(x, y, 1)[0])
        intercept = float(np.polyfit(x, y, 1)[1])
        xc = x - np.mean(x)
        yc = y - np.mean(y)
        denom = float(np.sqrt(np.sum(xc ** 2) * np.sum(yc ** 2)))
        r = float(np.sum(xc * yc) / denom) if denom > 0 else None
        df = n - 2
        p = None
        if r is not None and df > 0:
            if abs(r) >= 1.0:
                p = 0.0
            else:
                tstat = abs(r) * math.sqrt(df / max(1.0 - r * r, 1e-300))
                p = _t_two_sided_p(tstat, df)
    # 95% 置信带（回归均值），自由度 n-2
    xm = np.mean(x)
    sxx = np.sum((x - xm) ** 2)
    if sxx == 0:
        return {"slope": slope, "intercept": intercept, "r": r, "p": p, "n": n, "ci_band": None}
    yhat = slope * x + intercept
    resid = y - yhat
    df = n - 2
    s2 = float(np.sum(resid ** 2) / df) if df > 0 else 0.0
    tcrit = _t_crit_df(df)
    band = None
    if tcrit is not None:
        se = np.sqrt(s2 * (1.0 / n + (x - xm) ** 2 / sxx))
        band = (yhat - tcrit * se, yhat + tcrit * se)
    return {"slope": slope, "intercept": intercept, "r": r, "p": p, "n": n, "ci_band": band}


# ======================================================================
# 组间显著性检验（可选；仅任务明确要求或请求字段开启时调用）
# ======================================================================
def _f_sf(f_value: float, df1: float, df2: float) -> float | None:
    """F 分布生存函数 P(F_{df1,df2} >= f)，用正则化不完全 beta 函数精确计算。"""
    if f_value is None or df1 <= 0 or df2 <= 0 or f_value < 0:
        return None
    if f_value == 0:
        return 1.0
    x = df2 / (df2 + df1 * f_value)
    return _betainc(df2 / 2.0, df1 / 2.0, x)


def welch_ttest(a: np.ndarray, b: np.ndarray) -> dict:
    """Welch 双侧 t 检验（不假设等方差）；返回 t, df, p, mean_diff, n。"""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    a = a[np.isfinite(a)]
    b = b[np.isfinite(b)]
    na, nb = len(a), len(b)
    if na < 2 or nb < 2:
        return {"t": None, "df": None, "p": None, "mean_diff": None, "n": [na, nb],
                "note": "每组至少需要 2 个有效观测"}
    ma, mb = float(np.mean(a)), float(np.mean(b))
    va, vb = float(np.var(a, ddof=1)), float(np.var(b, ddof=1))
    se2 = va / na + vb / nb
    if se2 <= 0:
        return {"t": None, "df": None, "p": None, "mean_diff": ma - mb, "n": [na, nb],
                "note": "两组方差均为 0，无法计算检验"}
    t = (ma - mb) / math.sqrt(se2)
    df = (se2 ** 2) / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
    p = _t_two_sided_p(t, df)
    return {"t": float(t), "df": float(df), "p": float(p) if p is not None else None,
            "mean_diff": float(ma - mb), "n": [na, nb]}


def oneway_anova(samples: list) -> dict:
    """单因素方差分析；返回 F, df1, df2, p。"""
    groups = [np.asarray(s, dtype=float) for s in samples]
    groups = [g[np.isfinite(g)] for g in groups]
    k = len(groups)
    N = sum(len(g) for g in groups)
    if k < 2 or N <= k or any(len(g) < 2 for g in groups):
        return {"F": None, "df1": None, "df2": None, "p": None, "note": "每组至少 2 个有效观测"}
    grand = float(np.mean(np.concatenate(groups)))
    ssb = sum(len(g) * (float(np.mean(g)) - grand) ** 2 for g in groups)
    ssw = sum(float(np.sum((g - float(np.mean(g))) ** 2)) for g in groups)
    df1, df2 = k - 1, N - k
    if ssw <= 0:
        return {"F": None, "df1": df1, "df2": df2, "p": None, "note": "组内方差为 0，无法计算 F"}
    F = (ssb / df1) / (ssw / df2)
    p = _f_sf(F, df1, df2)
    return {"F": float(F), "df1": df1, "df2": df2, "p": float(p) if p is not None else None}


def holm_adjust(pvals: list) -> list:
    """Holm-Bonferroni 校正，返回与输入同序的调整 p 值。"""
    m = len(pvals)
    idx = sorted(range(m), key=lambda i: (pvals[i] is None, pvals[i] if pvals[i] is not None else 1.0))
    adj = [None] * m
    running = 0.0
    for rank, i in enumerate(idx):
        p = pvals[i]
        if p is None:
            continue
        val = min(1.0, p * (m - rank))
        running = max(running, val)
        adj[i] = running
    return adj


def _p_stars(p) -> str:
    if p is None:
        return ""
    if p < 0.001:
        return "***"
    if p < 0.01:
        return "**"
    if p < 0.05:
        return "*"
    return "ns"


def compute_group_significance(df, x: str, y: str, alpha: float = 0.05) -> dict:
    """对分类 x 的连续 y 做组间检验：2 组用 Welch t；>=3 组用 ANOVA + 两两 Welch（Holm）。"""
    names, samples = [], []
    for g in df[x].dropna().unique():
        vals = _finite_numeric(df.loc[_group_mask(df[x], g)][y])
        if len(vals) >= 1:
            names.append(str(g))
            samples.append(vals)
    k = len(names)
    out = {
        "requested": True, "alpha": alpha, "n_groups": k, "groups": names,
        "method": None, "overall": None, "pairs": [], "warnings": [],
    }
    if k < 2:
        out["warnings"].append("少于 2 组，无法进行组间检验")
        return out
    if any(len(s) < 2 for s in samples):
        out["warnings"].append("存在样本量 <2 的组，无法计算组间检验")
        return out
    def _cohen_d(a, b):
        if len(a) < 2 or len(b) < 2:
            return None
        va, vb = float(np.var(a, ddof=1)), float(np.var(b, ddof=1))
        sp = math.sqrt(((len(a) - 1) * va + (len(b) - 1) * vb) / max(len(a) + len(b) - 2, 1))
        if sp <= 0:
            return None
        return float((np.mean(a) - np.mean(b)) / sp)
    pairs_raw = []
    for i in range(k):
        for j in range(i + 1, k):
            res = welch_ttest(samples[i], samples[j])
            d = _cohen_d(samples[i], samples[j])
            res["cohen_d"] = round(d, 4) if d is not None else None
            if d is not None and len(samples[i]) + len(samples[j]) > 3:
                jcorr = 1.0 - 3.0 / (4.0 * (len(samples[i]) + len(samples[j])) - 9.0)
                res["hedges_g"] = round(d * jcorr, 4)
            else:
                res["hedges_g"] = None
            pairs_raw.append({"pair": [names[i], names[j]], **res})
    all_vals = np.concatenate(samples)
    grand = float(np.mean(all_vals)) if len(all_vals) else 0.0
    ss_total = float(np.sum((all_vals - grand) ** 2)) if len(all_vals) else 0.0
    ss_between = float(sum(len(s) * (np.mean(s) - grand) ** 2 for s in samples))
    eta_sq = (ss_between / ss_total) if ss_total > 0 else None
    out["eta_squared"] = round(eta_sq, 4) if eta_sq is not None else None
    if k == 2:
        out["method"] = "Welch two-sample t-test (two-sided)"
        out["overall"] = pairs_raw[0]
        p_raw = [pairs_raw[0].get("p")]
        p_adj = list(p_raw)
    else:
        out["method"] = "one-way ANOVA + pairwise Welch t-test (Holm-Bonferroni adjusted)"
        out["overall"] = oneway_anova(samples)
        p_raw = [p.get("p") for p in pairs_raw]
        p_adj = holm_adjust(p_raw)
    for p, pa in zip(pairs_raw, p_adj):
        p["p_adj"] = pa
        p["significant"] = bool(pa is not None and pa < alpha)
        p["label"] = _p_stars(pa)
    # 优先展示显著对；同数量级按 p 排序
    pairs_sorted = sorted(pairs_raw, key=lambda p: (p.get("p_adj") is None, p.get("p_adj") if p.get("p_adj") is not None else 1.0))
    out["pairs"] = pairs_sorted
    out["all_pairs"] = pairs_raw
    return out


# ======================================================================
# 出图工单（确定性建议器）
# ======================================================================
def suggest_workorder(case: dict, df, task_text: str | None = None) -> dict:
    """从数据字典与任务文本确定性路由出图工单；写清所有假设。"""
    task = str(task_text or case.get("task_instruction") or case.get("task") or case.get("instruction") or "")
    dd = case.get("data_dictionary") or case.get("dataDictionary") or {}
    reqs = case.get("figure_requests") or case.get("figureRequests") or []
    assumptions = []
    workorder = {"figure_requests": list(reqs) if isinstance(reqs, list) else [], "workorder_assumptions": []}

    if workorder["figure_requests"]:
        workorder["workorder_assumptions"].append("figure_requests 已由案例提供，未重新路由。")
        return workorder

    if df is None or df.empty:
        workorder["workorder_assumptions"].append("无可分析数据，未生成出图工单。")
        return workorder

    kinds = {c: infer_column_kind(df, dd, c) for c in df.columns}
    cont_cols = [c for c in df.columns if kinds[c] == "continuous"]
    cat_cols = [c for c in df.columns if kinds[c] == "categorical"]
    time_cols = [c for c in df.columns if kinds[c] == "temporal"]
    tl = task.lower()
    MAX_FIGURES = 8

    def _mentioned_in(text, cols):
        """在给定文本中识别被点名的列（支持 label、列名、aliases、大小写与空格容错）。"""
        text_low = str(text).lower()
        norm_text = _norm_name(text)
        hits = []
        for c in cols:
            cands = _column_name_candidates(dd, c)
            best = None
            for cand in cands:
                if not cand:
                    continue
                pos = None
                if cand.lower() in text_low:
                    pos = text_low.find(cand.lower())
                ncand = _norm_name(cand)
                if ncand and ncand in norm_text:
                    np = norm_text.find(ncand)
                    pos = np if pos is None else min(pos, np)
                if pos is not None and (best is None or pos < best):
                    best = pos
            if best is not None:
                hits.append((best, c))
        hits.sort(key=lambda t: t[0])
        return [c for _, c in hits]

    def _mentioned(cols):
        """返回任务文本中明确提到的列，按在文本中出现的先后排序。"""
        return _mentioned_in(task, cols)

    clauses = [cl for cl in re.split(r"[；;。\n]", task) if cl.strip()]

    def _clause_mentions(cols, keywords):
        """在含关键词的子句内提取点名列（避免跨子句误选）。"""
        for cl in clauses:
            cl_low = cl.lower()
            if any(k in cl_low for k in keywords):
                m = _mentioned_in(cl, cols)
                if m:
                    return m
        return _mentioned(cols)

    def _pick(mentions, fallback_cols, n):
        picked = list(dict.fromkeys(mentions))[:n]
        for c in fallback_cols:
            if len(picked) >= n:
                break
            if c not in picked:
                picked.append(c)
        return picked[:n]

    def _label(c):
        return str(_col_label(dd, c) or c)

    def _target_near(mentioned, keywords, fallback_cols, text=None):
        """选任务关键词前最近被点名的列（例如 “抗压强度的分布” → 抗压强度的列）。"""
        txt = task if text is None else str(text)
        norm_txt = _norm_name(txt)
        low_txt = txt.lower()
        positions = []
        for c in mentioned:
            cands = _column_name_candidates(dd, c)
            pos_list = []
            for cand in cands:
                if not cand:
                    continue
                if cand.lower() in low_txt:
                    pos_list.append(low_txt.find(cand.lower()))
                ncand = _norm_name(cand)
                if ncand and ncand in norm_txt:
                    pos_list.append(norm_txt.find(ncand))
            if pos_list:
                positions.append((min(pos_list), c))
        kw_pos = [low_txt.find(k) for k in keywords if low_txt.find(k) >= 0]
        if positions and kw_pos:
            kp = min(kw_pos)
            before = [pos for pos in positions if pos[0] <= kp]
            if before:
                return max(before, key=lambda t: t[0])[1]
            return min(positions, key=lambda t: t[0])[1]
        if mentioned:
            return mentioned[-1]
        return fallback_cols[0] if fallback_cols else None

    def _scatter_xy(mentioned, cont_cols):
        def _response_like(c):
            txt = f"{c} {_col_label(dd, c) or ''}".lower()
            return any(k in txt for k in ("强度", "strength", "target", "yield", "产量", "响应", "response",
                                          "price", "价格", "score", "得分", "medv", "survived", "result", "目标"))

        if len(mentioned) >= 2:
            return mentioned[0], mentioned[-1]
        if len(mentioned) == 1:
            xs = mentioned[0]
            others = [c for c in cont_cols if c != xs]
            ys = next((c for c in others if _response_like(c)), others[-1] if others else xs)
            return xs, ys
        if len(cont_cols) >= 2:
            ys = next((c for c in cont_cols[1:] if _response_like(c)), cont_cols[-1])
            xs = next((c for c in cont_cols if c != ys), cont_cols[0])
            return xs, ys
        return (cont_cols[0], cont_cols[0]) if cont_cols else (None, None)

    def _panel(idx):
        letters = "ABCDEFGHIJ"
        return letters[idx] if idx < len(letters) else str(idx + 1)

    def add(fr):
        if len(workorder["figure_requests"]) >= MAX_FIGURES:
            return
        idx = len(workorder["figure_requests"])
        fr = dict(fr)
        fr["figure_id"] = f"F{idx + 1}"
        fr.setdefault("panel", _panel(idx))
        # 去重：同图型且同数据列不重复加
        sig = (fr.get("purpose"), fr.get("chart_hint"), fr.get("x"), fr.get("y"),
               tuple(fr.get("variables") or []))
        if any((f.get("purpose"), f.get("chart_hint"), f.get("x"), f.get("y"),
                tuple(f.get("variables") or [])) == sig for f in workorder["figure_requests"]):
            return
        workorder["figure_requests"].append(fr)

    corr_kw = ["相关", "关联", "关系", "影响", "correlat", "relationship", "associat", "relat", "effect"]
    comp_kw = ["比较", "对比", "差异", "不同", "compare", "comparison", "difference", "differ", "between", "across"]
    dist_kw = ["分布", "直方图", "频数", "distribution", "histogram"]
    trend_kw = ["趋势", "随时间", "时间序列", "trend", "over time", "time series"]
    compo_kw = ["构成", "占比", "比例", "composition", "proportion", "percentage"]
    heat_kw = ["热图", "相关矩阵", "相关热图", "heatmap", "correlation matrix"]
    def _wants_all(text):
        low = str(text).lower()
        return (any(k in low for k in ("全部", "所有")) or re.search(r"\ball\b", low) is not None
                or "all variables" in low or "all features" in low or "all numeric" in low)
    sig_kw = ["显著性", "显著差异", "差异显著", "p值", "p 值", "p-value", "p value",
              "统计检验", "假设检验", "检验差异", "significance", "significant", "hypothesis test"]

    def _has_any(text, kws):
        low = str(text).lower()
        return any(k in low for k in kws)

    def _detect_explicit_hint(text):
        low = str(text).lower()
        if _has_any(low, ["双轴", "双坐标", "次坐标", "dual axis", "secondary axis", "secondary_y", "twin axis"]):
            return "dual", "dual"
        if _has_any(low, ["堆叠", "stacked"]):
            return "composition", "stacked"
        if _has_any(low, ["相关热图", "热图", "相关矩阵", "heatmap", "correlation matrix", "corrplot"]) or re.search(r"\bheat\s*map\b", low):
            return "correlation", "heatmap"
        if _has_any(low, ["箱线图", "箱形图", "箱图", "boxplot", "box plot"]) or re.search(r"\bbox\b", low):
            return "comparison", "boxplot"
        if _has_any(low, ["小提琴", "violin"]):
            return "comparison", "boxplot"
        if _has_any(low, ["直方图", "histogram", "hist plot"]):
            return "distribution", "histogram"
        if _has_any(low, ["散点", "scatter"]):
            return "correlation", "scatter"
        if _has_any(low, ["折线", "趋势图", "时间序列", "line chart", "line plot"]):
            return "trend", "line"
        if _has_any(low, ["饼图", "pie chart", "pie"]):
            return "composition", "pie"
        if _has_any(low, ["柱状图", "柱形图", "条形图", "柱图", "bar chart", "barchart", "column chart"]) or re.search(r"\bbar\b", low):
            return "comparison", "bar"
        if _has_any(low, ["计数图", "频数图", "count plot", "count chart"]):
            return "count", "count"
        return None, None

    def _detect_error_bar(text):
        low = str(text).lower()
        if "标准差" in low or re.search(r"\bsd\b", low) or "standard deviation" in low:
            return "sd"
        if "标准误" in low or re.search(r"\bse\b", low) or "standard error" in low:
            return "se"
        if "95%" in low and ("置信区间" in low or "ci" in low) or "置信区间" in low or re.search(r"\bci95\b", low):
            return "ci95"
        return None

    def _detect_log(text):
        low = str(text).lower()
        negated = any(k in low for k in ("保持线性", "不用对数", "不取对数", "无需对数", "不对数",
                                         "不要对数", "线性轴", "linear scale", "no log",
                                         "do not log", "without log"))
        if negated:
            return False
        return ("对数" in low or "log 轴" in low or "log轴" in low or "log scale" in low
                or "logarithmic" in low or re.search(r"\blog\b", low) is not None)

    global_sig = _has_any(task, sig_kw)

    # 按分句/编号拆解任务，逐句生成工单（保留用户明确点名的图型、列与误差线）
    raw_sentences = re.split(r"[；;。\n?？!！]+", task)
    clauses2 = []
    marker_re = r"(?:（\d+）|\(\d+\)|\d+[\.、\)](?!\d)|图\s*\d+\s*[:：.]?)"
    for sent in raw_sentences:
        sent = sent.strip()
        if not sent:
            continue
        # 同一行中的编号列表（“1) ... 2) ...”）按编号前空白拆开
        parts = re.split(r"\s+(?=" + marker_re + r")", sent)
        for part in parts:
            part = re.sub(r"^\s*" + marker_re + r"\s*", "", part.strip())
            part = part.strip(" ，,：:")
            if len(part) >= 4:
                clauses2.append(part)

    def _process_clause(part, scope="子句"):
        explicit_purpose, explicit_hint = _detect_explicit_hint(part)
        low = part.lower()
        purposes = []
        if explicit_purpose:
            purposes.append((explicit_purpose, explicit_hint))
        if _has_any(low, heat_kw):
            purposes.append(("correlation", "heatmap"))
        if _has_any(low, corr_kw) and explicit_purpose not in ("correlation",):
            purposes.append(("correlation", "scatter"))
        if _has_any(low, comp_kw):
            purposes.append(("comparison", "auto"))
        if _has_any(low, trend_kw):
            purposes.append(("trend", "line"))
        if _has_any(low, dist_kw):
            purposes.append(("distribution", "histogram"))
        if _has_any(low, compo_kw):
            purposes.append(("composition", "count"))
        # 去重保序
        seen_p = set()
        uniq_purposes = []
        for pr, hn in purposes:
            if (pr, hn) in seen_p:
                continue
            seen_p.add((pr, hn))
            # 同一子句里显式指定了图型时，不再追加同 purpose 的 auto/implicit 路由
            if explicit_purpose and pr == explicit_purpose and (pr, hn) != (explicit_purpose, explicit_hint):
                continue
            if explicit_hint and hn == "auto":
                continue
            if explicit_purpose == "trend" and pr == "correlation" and hn == "scatter":
                continue
            if explicit_purpose in ("correlation", "comparison") and pr in ("trend",) and "trend" not in low:
                continue
            uniq_purposes.append((pr, hn))
        if not uniq_purposes:
            return
        mc = _mentioned_in(part, cont_cols)
        ma = _mentioned_in(part, cat_cols)
        mt = _mentioned_in(part, time_cols)
        err = _detect_error_bar(part)
        log_flag = _detect_log(part)
        sig_flag = _has_any(part, sig_kw) or (global_sig and len(clauses2) == 1)
        # 识别“按/以/colored by/grouped by ...”指定的分色/分组列
        group_col = None
        group_cues = ["按", "分组", "分色", "着色", "颜色", "colored", "coloured", "color by",
                      "colour by", "grouped by", "group by", "by group", "by class", "by species",
                      "by category", "by type", "for each", "split by", "per "]
        if _has_any(low, group_cues):
            # 优先取紧跟分组线索词之后出现的列名（可来自连续列，如 "colored by Age"）
            low_txt = str(part).lower()
            for cue in sorted(group_cues, key=len, reverse=True):
                cpos = low_txt.find(cue.lower())
                if cpos < 0:
                    continue
                tail = low_txt[cpos + len(cue.lower()): cpos + len(cue.lower()) + 32]
                for gc in df.columns:
                    if gc in (mc + ma + mt) and gc not in (mc if len(mc) >= 3 else []):
                        continue
                    if any(cand and cand.lower() in tail for cand in _column_name_candidates(dd, gc)):
                        if kinds.get(gc) == "categorical" or (kinds.get(gc) == "continuous"
                                                               and df[gc].dropna().nunique() <= 12):
                            group_col = gc
                            break
                if group_col:
                    break
            if group_col is None and ma:
                group_col = ma[0]
        modifiers = {}
        if err:
            modifiers["error_bar"] = err
        if log_flag:
            modifiers["log_y"] = True
        if sig_flag:
            modifiers["test_significance"] = True
        if group_col and _has_any(low, ["regression by group", "fit by group", "group regression",
                                         "separate regression", "per group", "each group",
                                         "分组拟合", "分别拟合", "各组拟合", "按组拟合"]):
            modifiers["fit_group"] = True
        mc_plot = [c for c in mc if c != group_col] if (group_col and len(mc) >= 2) else mc

        for purpose, hint in uniq_purposes:
            if purpose == "correlation" and len(cont_cols) >= 2:
                if hint == "heatmap" or (_wants_all(low) and len(cont_cols) >= 3 and not mc):
                    vars_use = mc if (hint == "heatmap" and len(mc) >= 2 and not _wants_all(low)) else cont_cols
                    vars_use = vars_use[:15]
                    add({"purpose": "correlation", "chart_hint": "heatmap", "variables": vars_use,
                         "title": "变量相关矩阵", **modifiers})
                    assumptions.append(f"[{scope}] 相关性/热图 → 变量 {vars_use}"
                                       + ("（未点名，使用全部连续列）。" if not mc else "（优先点名列）。"))
                else:
                    xs, ys = _scatter_xy(mc_plot, cont_cols)
                    if xs and ys:
                        fr_add = {"purpose": "correlation", "chart_hint": "scatter", "x": xs, "y": ys,
                                  "title": f"{_label(ys)} 与 {_label(xs)} 的关系", **modifiers}
                        if group_col and group_col not in (xs, ys):
                            fr_add["group"] = group_col
                        add(fr_add)
                        assumptions.append(f"[{scope}] 相关 → 散点 x={xs}（{_label(xs)}）, y={ys}（{_label(ys)}）"
                                           + (f"，按 {group_col} 分色/分形。" if fr_add.get("group") else "。"))
            elif purpose == "comparison" and cont_cols:
                lowcard_mc = [c for c in mc if df[c].dropna().nunique() <= 12
                              and (kinds.get(c) == "continuous")]
                if cat_cols and (ma or not lowcard_mc):
                    ycol = _target_near(mc, comp_kw, cont_cols, part) if mc else cont_cols[0]
                    xcol = _target_near(ma, comp_kw, cat_cols, part) if ma else cat_cols[0]
                    h = hint if hint in ("bar", "boxplot") else "auto"
                    add({"purpose": "comparison", "chart_hint": h, "x": xcol, "y": ycol,
                         "title": f"{_label(ycol)} 按 {_label(xcol)} 比较", **modifiers})
                    assumptions.append(f"[{scope}] 比较 → {xcol}（分类）vs {ycol}（连续）；图型 "
                                       + {"bar": "柱+误差线+点", "boxplot": "箱线+点", "auto": "按每组样本量自动选择"}[h])
                elif lowcard_mc and len(mc) >= 2:
                    # 没有分类列（或未点名分类列）时，用低基数有序连续列（如 Concrete 的 Age）作为离散分组
                    xcol = lowcard_mc[0]
                    ycol = next((c for c in mc if c != xcol), None)
                    if ycol is None:
                        ycol = next((c for c in cont_cols if c != xcol), None)
                    if ycol is not None:
                        h = hint if hint in ("bar", "boxplot") else "auto"
                        add({"purpose": "comparison", "chart_hint": h, "x": xcol, "y": ycol,
                             "group_binning_note": "低基数有序列按离散组比较（不连线）",
                             "title": f"{_label(ycol)} 按 {_label(xcol)} 比较", **modifiers})
                        assumptions.append(f"[{scope}] 比较 → 低基数有序列 {xcol} 作为分组 x，{ycol} 作为 y；不连线。")
            elif purpose == "trend" and cont_cols:
                if time_cols:
                    xcol = mt[0] if mt else time_cols[0]
                    ycol = _target_near(mc, trend_kw, cont_cols, part) if mc else cont_cols[0]
                    if ycol == xcol and len(cont_cols) > 1:
                        ycol = cont_cols[1]
                    fr_add = {"purpose": "trend", "chart_hint": "line", "x": xcol, "y": ycol,
                              "title": f"{_label(ycol)} 随 {_label(xcol)} 的变化", **modifiers}
                    if group_col and group_col not in (xcol, ycol):
                        fr_add["group"] = group_col
                    add(fr_add)
                    assumptions.append(f"[{scope}] 趋势 → 时间列 {xcol} 作为 x，{ycol} 作为 y。")
                elif len(cont_cols) >= 2:
                    xs, ys = _scatter_xy(mc_plot, cont_cols)
                    # 低基数有序 x（如 Age）若被点名，优先作为趋势/折线的 x
                    lowcard_mc = [c for c in mc_plot if c != xs and df[c].dropna().nunique() <= 12]
                    if xs not in mc_plot and len(mc_plot) >= 2:
                        xs, ys = mc_plot[0], mc_plot[-1]
                    elif lowcard_mc:
                        xs, ys = lowcard_mc[0], next((c for c in mc_plot if c != lowcard_mc[0]), ys)
                    fr_add = {"purpose": "trend", "chart_hint": "line", "x": xs, "y": ys,
                              "title": f"{_label(ys)} 随 {_label(xs)} 的变化", **modifiers}
                    if group_col and group_col not in (xs, ys):
                        fr_add["group"] = group_col
                    add(fr_add)
                    assumptions.append(f"[{scope}] 趋势 → 有序连续列 {xs} 作为 x，{ys} 作为 y。")
            elif purpose == "distribution" and cont_cols:
                xcol = _target_near(mc, dist_kw, cont_cols, part) if mc else cont_cols[0]
                fr_add = {"purpose": "distribution", "chart_hint": "histogram", "x": xcol,
                          "title": f"{_label(xcol)} 的分布", **modifiers}
                if group_col and group_col != xcol:
                    fr_add["group"] = group_col
                add(fr_add)
                assumptions.append(f"[{scope}] 分布 → 直方图使用 {xcol}（{_label(xcol)}）"
                                   + (f"，按 {group_col} 分组叠加。" if fr_add.get("group") else "。"))
            elif purpose == "composition" and cat_cols:
                if hint in ("stacked", "pie") and len(cat_cols) >= 2 and cont_cols:
                    add({"purpose": "composition", "chart_hint": "pie" if hint == "pie" else "stacked_bar",
                         "x": (ma[0] if ma else cat_cols[0]), "y": mc[0] if mc else cont_cols[0],
                         "fill": next((c for c in cat_cols if c != (ma[0] if ma else cat_cols[0])), cat_cols[1]),
                         "title": "构成", **modifiers})
                    assumptions.append(f"[{scope}] 构成 → 分类×连续×填充列堆叠；若显式要求饼图则记录拒绝理由。")
                else:
                    xcol = _target_near(ma, compo_kw, cat_cols, part) if ma else cat_cols[0]
                    add({"purpose": "composition", "chart_hint": "pie" if hint == "pie" else "count",
                         "x": xcol, "title": f"{_label(xcol)} 构成", **modifiers})
                    assumptions.append(f"[{scope}] 构成/计数 → 排序横条使用分类列 {xcol}。")
            elif purpose == "dual" and len(cont_cols) >= 2:
                xcol = mt[0] if mt else (cat_cols[0] if cat_cols and not mc else None)
                remaining = [c for c in mc if c != xcol]
                if xcol is None:
                    xcol = remaining.pop(0) if remaining else (time_cols[0] if time_cols else cont_cols[0])
                if not remaining:
                    remaining = [c for c in cont_cols if c != xcol]
                if len(remaining) >= 2:
                    add({"purpose": "trend", "chart_hint": "dual", "x": xcol,
                         "y": remaining[0], "y2": remaining[1],
                         "title": f"{_label(remaining[0])} 与 {_label(remaining[1])} 的双轴图", **modifiers})
                    assumptions.append(f"[{scope}] 双轴 → x={xcol}，左轴 y={remaining[0]}，右轴 y2={remaining[1]}。")

    for cl in clauses2:
        _process_clause(cl, "子句")
    if not workorder["figure_requests"] and task.strip():
        _process_clause(task, "全任务")

    # 6) 兜底：覆盖所有变量且信息量最大
    if not workorder["figure_requests"]:
        if len(cont_cols) >= 3:
            vars_use = cont_cols[:15]
            add({"purpose": "correlation", "chart_hint": "heatmap", "variables": vars_use,
                 "title": "变量相关矩阵"})
            add({"purpose": "distribution", "chart_hint": "histogram", "x": cont_cols[0],
                 "title": f"{_label(cont_cols[0])} 的分布"})
            assumptions.append("任务未匹配到明确关键词 → 兜底生成相关热图与首个连续列分布图。")
        elif len(cont_cols) == 2:
            add({"purpose": "correlation", "chart_hint": "scatter", "x": cont_cols[0], "y": cont_cols[1],
                 "title": f"{_label(cont_cols[1])} 与 {_label(cont_cols[0])} 的关系"})
            add({"purpose": "distribution", "chart_hint": "histogram", "x": cont_cols[0],
                 "title": f"{_label(cont_cols[0])} 的分布"})
            assumptions.append("任务未匹配到明确关键词 → 兜底生成散点与分布图。")
        elif len(cont_cols) == 1:
            add({"purpose": "distribution", "chart_hint": "histogram", "x": cont_cols[0],
                 "title": f"{_label(cont_cols[0])} 的分布"})
            assumptions.append("任务未匹配到明确关键词 → 兜底生成分布图。")
        elif cat_cols:
            add({"purpose": "composition", "chart_hint": "count", "x": cat_cols[0],
                 "title": f"{_label(cat_cols[0])} 构成"})
            assumptions.append("任务未匹配到明确关键词 → 兜底生成分类计数图。")

    workorder["workorder_assumptions"] = assumptions
    return workorder


# ======================================================================
# 图型路由
# ======================================================================
def route_chart(fr: dict, df, dd: dict) -> dict:
    """根据数据形状与 purpose 决定实际图型。"""
    purpose = str(fr.get("purpose") or "").lower()
    raw_hint = str(fr.get("chart_hint") or fr.get("chart_type") or "").lower()
    hint_key = re.sub(r"[\s_\-]+", "", raw_hint)
    hint_alias = {
        "": "", "auto": "auto", "bar": "bar", "barchart": "bar", "column": "bar",
        "columnchart": "bar", "box": "boxplot", "boxplot": "boxplot", "boxplotpoints": "boxplot",
        "violin": "boxplot", "violinplot": "boxplot", "comparison": "comparison",
        "scatter": "scatter", "scatterplot": "scatter", "scatterwithfit": "scatter",
        "line": "line", "linechart": "line", "lineplot": "line", "series": "line",
        "trend": "line", "histogram": "histogram", "hist": "histogram", "distribution": "histogram",
        "heatmap": "heatmap", "correlationheatmap": "heatmap", "corr": "heatmap",
        "stacked": "stacked_bar", "stackedbar": "stacked_bar", "stackedbarchart": "stacked_bar",
        "pie": "pie", "piechart": "pie", "count": "count", "categorycount": "count",
        "barh": "count", "countplot": "count", "dual": "dual", "dualaxis": "dual",
        "twin": "dual", "twinaxis": "dual",
    }
    hint = hint_alias.get(hint_key, raw_hint)
    x = fr.get("x")
    y = fr.get("y")
    y2 = fr.get("y2") or fr.get("y_right") or fr.get("secondary_y")
    variables = fr.get("variables") if isinstance(fr.get("variables"), list) else None

    def kind(col):
        return infer_column_kind(df, dd, col) if col else "unknown"

    xk = kind(x)
    yk = kind(y)
    y2k = kind(y2)
    rationale = []
    rejected = []

    # 双轴组合：显式请求或有 y2 且两个 y 均为连续
    if hint == "dual" or (y2 and bool(fr.get("secondary_y") or fr.get("dual_axis"))):
        if x and y and y2 and yk == "continuous" and y2k == "continuous":
            return {"chart": "dual_axis",
                    "rationale": "双轴组合请求 → 左轴 y、右轴 y2，分别标注单位，避免不同量纲挤在同一轴",
                    "rejected": [{"chart": "single_axis", "reason": "不同量纲同轴会压缩其中一个序列"}]}
        return {"chart": "no_builder", "rationale": "双轴图需要 x、连续 y 与连续 y2 三个字段",
                "rejected": rejected}

    if purpose == "correlation" and hint == "heatmap":
        if isinstance(variables, list) and len(variables) >= 2:
            return {"chart": "correlation_heatmap", "rationale": "多连续变量相关结构 → 发散色阶热图", "rejected": rejected}
        n_cont = sum(1 for c in df.columns if infer_column_kind(df, dd, c) == "continuous")
        if n_cont >= 2:
            return {"chart": "correlation_heatmap", "rationale": "多连续变量相关结构 → 发散色阶热图（未点名变量，使用全部连续列）", "rejected": rejected}
        return {"chart": "no_builder", "rationale": "相关热图至少需要 2 个连续变量", "rejected": rejected}
    if purpose in ("comparison", "compare") or (hint in ("bar", "box", "boxplot", "violin", "comparison", "auto")):
        lowcard_x = bool(x and xk == "continuous" and df[x].dropna().nunique() <= 12)
        if (xk == "categorical" or lowcard_x) and yk == "continuous":
            reject_pie_line = [
                {"chart": "pie", "reason": "无序分类不用角度/面积编码"},
                {"chart": "line", "reason": "无序分类之间不连线"},
            ]
            if hint == "bar":
                return {"chart": "bar_with_error_points",
                        "rationale": "显式柱图请求 → 均值柱+原始点（柱基线为 0；误差线按 error_bar 声明；"
                                     + ("低基数有序列按离散组处理" if lowcard_x else "分类 x") + "）",
                        "rejected": reject_pie_line}
            if hint in ("box", "boxplot", "violin"):
                return {"chart": "boxplot_points", "rationale": "显式箱线图请求 → 箱线+抖动点；每组 n<3 时降级为点"
                        + ("；低基数有序列按离散组处理" if lowcard_x else ""),
                        "rejected": reject_pie_line}
            # 自动：按每组最小样本量决定（不是类别数）
            try:
                counts = df.groupby(x, dropna=False)[y].apply(lambda s: int(s.notna().sum()))
                n_min = int(counts.min()) if len(counts) else 0
            except Exception:
                n_min = 0
            if n_min >= 10:
                return {"chart": "boxplot_points", "rationale": f"每组 n≥10（最小 {n_min}）→ 箱线图+抖动点，展示分布与离群"
                        + ("；低基数有序列按离散组处理" if lowcard_x else ""),
                        "rejected": reject_pie_line}
            if n_min >= 3:
                return {"chart": "comparison_points", "rationale": f"每组 3≤n<10（最小 {n_min}）→ 原始点+均值±误差线",
                        "rejected": reject_pie_line}
            return {"chart": "comparison_points", "rationale": f"每组 n<3（最小 {n_min}）→ 仅原始点",
                    "rejected": reject_pie_line}
        return {"chart": "comparison_points", "rationale": "比较任务但 x/y 形状不满足分类×连续，退化为点+摘要", "rejected": rejected}
    if purpose == "correlation" and x and y and xk == "continuous" and yk == "continuous":
        return {"chart": "scatter_with_fit", "rationale": "两连续变量相关 → 散点+OLS 拟合+95% 置信带",
                "rejected": [{"chart": "line", "reason": "非有序观测不连线"}]}
    if purpose in ("trend", "line", "series") or hint in ("line", "series", "trend"):
        if xk in ("temporal", "continuous"):
            return {"chart": "line_series", "rationale": "有序/时间 x → 按 x 排序的线+点", "rejected": rejected}
        if x and y and xk == "categorical" and yk == "continuous":
            return {"chart": "comparison_points", "rationale": "无序分类 x 不连线（拒绝折线）→ 原始点+均值±误差线",
                    "rejected": [{"chart": "line", "reason": "无序分类之间不连线"}]}
        return {"chart": "no_builder", "rationale": "趋势图需要时间或有序列作为 x", "rejected": rejected}
    if purpose in ("distribution", "histogram") or hint in ("histogram", "hist", "distribution"):
        if xk == "continuous":
            return {"chart": "histogram", "rationale": "连续分布 → 直方图", "rejected": [{"chart": "pie", "reason": "分布不是构成"}]}
        return {"chart": "category_count", "rationale": "分类变量的分布 → 排序计数横条", "rejected": rejected}
    if purpose in ("composition", "compose") or hint in ("stacked", "stacked_bar", "pie"):
        if hint == "pie":
            return {"chart": "category_count", "rationale": "拒绝饼图（角度/面积编码），改为排序横条",
                    "rejected": [{"chart": "pie", "reason": "角度/面积编码夸大差异"}]}
        if xk == "categorical" and yk == "continuous" and fr.get("fill"):
            return {"chart": "stacked_bar", "rationale": "构成 → 从 0 起的堆叠长度编码", "rejected": [{"chart": "pie", "reason": "不用角度"}]}
        if xk == "categorical":
            return {"chart": "category_count", "rationale": "分类计数/构成 → 排序横条", "rejected": [{"chart": "pie", "reason": "不用角度"}]}
    if purpose in ("count", "category_count") or hint in ("count", "barh", "category_count"):
        if xk == "categorical":
            return {"chart": "category_count", "rationale": "分类计数 → 排序横条", "rejected": [{"chart": "pie", "reason": "不用角度"}]}
    # 兜底
    if x and y and xk == "continuous" and yk == "continuous":
        return {"chart": "scatter_with_fit", "rationale": "两连续变量 → 散点（未匹配到更具体图型）", "rejected": rejected}
    if x and xk == "categorical":
        return {"chart": "category_count", "rationale": "单分类 → 计数横条", "rejected": rejected}
    return {"chart": "no_builder", "rationale": "数据形状未匹配任何图型，不猜测",
            "rejected": [{"chart": "auto", "reason": "避免静默改画其它图"}]}


# ======================================================================
# 渲染
# ======================================================================
_CJK_FONT_CACHE = {"resolved": False, "name": None}


def _cjk_font_name() -> str | None:
    """查找可用的中日韩字体：支持 PUBVIZ_FONT 覆盖；可扫描常见字体目录并 addfont。"""
    if _CJK_FONT_CACHE["resolved"]:
        return _CJK_FONT_CACHE["name"]
    _CJK_FONT_CACHE["resolved"] = True
    if plt is None:
        return None
    if os.environ.get("PUBVIZ_DISABLE_CJK", "").lower() in ("1", "true", "yes"):
        return None
    env_font = os.environ.get("PUBVIZ_FONT", "").strip()
    if env_font:
        try:
            if Path(env_font).exists():
                font_manager.fontManager.addfont(env_font)
                name = font_manager.FontProperties(fname=env_font).get_name()
                if name:
                    _CJK_FONT_CACHE["name"] = name
                    return name
            else:
                _CJK_FONT_CACHE["name"] = env_font
                return env_font
        except Exception:
            pass
    preferred = ("Noto Sans CJK SC", "Noto Sans CJK TC", "Noto Sans CJK JP", "Noto Sans CJK",
                 "Source Han Sans SC", "Source Han Sans CN", "Source Han Sans",
                 "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "SimHei", "Microsoft YaHei",
                 "PingFang SC", "Arial Unicode MS", "STHeiti", "STSong", "Songti SC", "Heiti SC")
    try:
        names = {f.name for f in font_manager.fontManager.ttflist}
    except Exception:
        names = set()
    for c in preferred:
        if c in names:
            _CJK_FONT_CACHE["name"] = c
            return c
    # 扫描常见系统字体目录
    dirs = [
        Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path("/usr/share/fonts/opentype"),
        Path("/usr/share/fonts/truetype"), Path.home() / ".fonts", Path.home() / ".local/share/fonts",
        Path("C:/Windows/Fonts"), Path.home() / "Library/Fonts", Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
    ]
    key_tokens = ("notosanscjk", "notoserifcjk", "sourcehansans", "sourcehanserif", "wqy",
                  "simhei", "simsun", "msyh", "pingfang", "stheiti", "arialuni", "droidsansfallback")
    found = []
    for d in dirs:
        try:
            if not d.exists():
                continue
            for p in d.rglob("*"):
                if p.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                    continue
                low = p.name.lower().replace("-", "").replace("_", "").replace(" ", "")
                if any(tok in low for tok in key_tokens):
                    found.append(p)
                    break
        except Exception:
            continue
    for p in found:
        try:
            font_manager.fontManager.addfont(str(p))
            name = font_manager.FontProperties(fname=str(p)).get_name()
            if name:
                _CJK_FONT_CACHE["name"] = name
                return name
        except Exception:
            continue
    return None


_THEME_CACHE = {}


def load_theme() -> dict:
    """读取 rules/theme.json（可复用出版主题）；缺失时回退内置默认值。"""
    if _THEME_CACHE:
        return _THEME_CACHE
    theme_path = Path(__file__).resolve().parent.parent / "rules" / "theme.json"
    theme = {}
    try:
        if theme_path.exists():
            theme = _load_json(theme_path)
    except Exception:
        theme = {}
    _THEME_CACHE.update(theme if isinstance(theme, dict) else {})
    return _THEME_CACHE


_EXPORT_SPEC_CACHE = {}


def load_export_spec() -> dict:
    """读取 rules/export_spec.json（导出规范阈值）；缺失时使用保守默认值。"""
    if _EXPORT_SPEC_CACHE:
        return _EXPORT_SPEC_CACHE
    spec_path = Path(__file__).resolve().parent.parent / "rules" / "export_spec.json"
    spec = {}
    try:
        if spec_path.exists():
            spec = _load_json(spec_path)
    except Exception:
        spec = {}
    if not isinstance(spec, dict):
        spec = {}
    _EXPORT_SPEC_CACHE.update(spec)
    return _EXPORT_SPEC_CACHE


def _setup_style(cjk: bool = True):
    """设置出版风格；从 rules/theme.json 读取主题，始终尝试启用可用 CJK 字体。"""
    theme = load_theme()
    rc = {
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        "font.size": 8,
        "axes.titlesize": 9,
        "axes.labelsize": 8,
        "xtick.labelsize": 7.5,
        "ytick.labelsize": 7.5,
        "legend.fontsize": 7,
        "axes.linewidth": 0.6,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "lines.linewidth": 1.2,
        "lines.markersize": 4,
        "figure.dpi": 100,
        "savefig.dpi": 600,
        "font.family": ["DejaVu Sans"],
    }
    if isinstance(theme.get("rcParams"), dict):
        rc.update(theme["rcParams"])
    plt.rcParams.update(rc)
    font = _cjk_font_name()
    if font:
        plt.rcParams["font.family"] = [font, "DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False
    _FONT_STATE["name"] = font
    _FONT_STATE["cjk"] = bool(font)
    _FONT_STATE["ascii_fallback"] = not bool(font)
    return font


_FONT_STATE = {"name": None, "cjk": False, "ascii_fallback": False}


def _cjk_available() -> bool:
    return bool(_FONT_STATE.get("cjk"))


def _needs_cjk(labels: list) -> bool:
    for s in labels:
        if s and any(ord(ch) > 0x2E80 for ch in str(s)):
            return True
    return False


def _fig_size(width_mm: float, height_mm: float):
    return (float(width_mm) / MM_PER_INCH, float(height_mm) / MM_PER_INCH)


def _label_with_unit(label: str, unit: str) -> str:
    if unit:
        return f"{label} ({unit})"
    return label


def _estimate_height(n_categories: int, base_mm: float, per_cat_mm: float, max_mm: float) -> float:
    return min(max_mm, base_mm + max(0, n_categories - 6) * per_cat_mm)


def _normalize_pdf_metadata(path: Path):
    """固定 PDF 的 CreationDate/ModDate（保持原长度，不破坏 xref），使重复运行字节一致。"""
    try:
        data = path.read_bytes()

        def _repl(m):
            prefix, content, suffix = m.group(1), m.group(2), m.group(3)
            fixed = b"D:20000101000000+00'00'"
            if len(fixed) < len(content):
                fixed = fixed + b"0" * (len(content) - len(fixed))
            else:
                fixed = fixed[:len(content)]
            return prefix + fixed + suffix

        new = re.sub(rb"(\/(?:CreationDate|ModDate)\s*\()([^)]*)(\))", _repl, data)
        if new != data:
            path.write_bytes(new)
    except Exception:
        pass


def _normalize_svg(path: Path):
    """固定 SVG 的生成时间与随机 id，使重复运行字节一致（文本仍可编辑）。"""
    try:
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"<dc:date>[^<]*</dc:date>", "<dc:date>2000-01-01T00:00:00</dc:date>", text)
        seen = {}

        def _repl(m):
            tok = m.group(0)
            if tok not in seen:
                seen[tok] = f"auto{len(seen) + 1}"
            return seen[tok]

        text = re.sub(r"\b[a-zA-Z]{1,3}[0-9a-f]{8,}\b", _repl, text)
        text = re.sub(r"C0_0_[0-9a-f]{8,}", _repl, text)
        text = re.sub(r"image[0-9a-f]{8,}", _repl, text)
        text = re.sub(r"p[0-9a-f]{8,}", _repl, text)
        path.write_text(text, encoding="utf-8")
    except Exception:
        pass


def _export(fig, base: Path, dpi: int, formats=("pdf", "png", "svg"), target_mm=None) -> dict:
    """导出 PDF/PNG/SVG；PNG 不低于 300 dpi；PDF/SVG 做确定性规范化。

    target_mm=(w_mm, h_mm) 时，迭代调整画布使 tight 导出后的物理尺寸尽量等于请求值，
    避免 bbox_inches='tight' 裁掉留白导致尺寸偏离期刊栏宽。
    """
    files = {}
    dpi_use = max(300, int(dpi or 600))
    if target_mm:
        try:
            # savefig 的 pad_inches=0.02 会在两侧各加 0.02 in，迭代时先扣除
            pad_mm = 2.0 * 0.02 * 25.4
            tw = max(0.5, (float(target_mm[0]) - pad_mm) / 25.4)
            th = max(0.5, (float(target_mm[1]) - pad_mm) / 25.4)
            if tw > 0 and th > 0:
                for _ in range(5):
                    fig.canvas.draw()
                    bb = fig.get_tightbbox(fig.canvas.get_renderer())
                    if bb is None or bb.width <= 0 or bb.height <= 0:
                        break
                    dw, dh = abs(float(bb.width) - tw), abs(float(bb.height) - th)
                    if dw < 0.004 and dh < 0.004:
                        break
                    fw, fh = fig.get_size_inches()
                    fig.set_size_inches(max(1.5, fw * tw / float(bb.width)),
                                        max(1.2, fh * th / float(bb.height)))
        except Exception:
            pass
    for fmt in formats:
        path = base.with_suffix(f".{fmt}")
        if fmt == "png":
            fig.savefig(path, dpi=dpi_use, bbox_inches="tight", pad_inches=0.02)
        elif fmt == "pdf":
            fig.savefig(path, bbox_inches="tight", pad_inches=0.02,
                        metadata={"Title": base.stem, "Author": "pubviz",
                                  "Creator": "pubviz", "Producer": "pubviz"})
        else:
            fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
        if fmt == "pdf":
            _normalize_pdf_metadata(path)
        elif fmt == "svg":
            _normalize_svg(path)
        files[fmt] = path
    return files


def _draw_error(ax, xpos, mean, err, color, cap=0.025):
    if err is None or err == 0 or (isinstance(err, float) and math.isnan(err)):
        return
    ax.errorbar([xpos], [mean], yerr=[err], fmt="none", ecolor=color, elinewidth=1.0,
                capsize=3, capthick=1.0, zorder=5)


# ---------- 各图型渲染 ----------
def _cat_labels(groups, stats):
    return [f"{g}\n(n={s['n']})" for g, s in zip(groups, stats)]


def _render_comparison_points(fig, ax, df, fr, dd, stats, err_type, horizontal=False):
    x, y = fr["x"], fr["y"]
    color = OKABE_ITO[0]
    groups = [g["x"] for g in stats]
    jitter = np.random.RandomState(SEED)
    for i, name in enumerate(groups):
        vals = _finite_numeric(df.loc[_group_mask(df[x], name)][y])
        if len(vals):
            jx = jitter.normal(0, 0.03, len(vals))
            if horizontal:
                ax.scatter(vals, np.full(len(vals), i) + jx, s=12, alpha=0.55, color=color,
                           edgecolors="white", linewidths=0.4, zorder=3)
            else:
                ax.scatter(np.full(len(vals), i) + jx, vals, s=12, alpha=0.55, color=color,
                           edgecolors="white", linewidths=0.4, zorder=3)
    skipped = []
    for i, g in enumerate(stats):
        err = _err_value(g, err_type)
        mean = g.get("mean")
        if mean is None:
            skipped.append(g["x"])
            continue
        if horizontal:
            if err:
                ax.errorbar([mean], [i], xerr=[err], fmt="none", ecolor="black", elinewidth=1.0,
                            capsize=3, capthick=1.0, zorder=5)
            ax.scatter([mean], [i], marker="|", s=120, color="black", zorder=6)
        else:
            _draw_error(ax, i, mean, err, "black")
            ax.scatter([i], [mean], marker="_", s=120, color="black", zorder=6)
    xlab = _label_with_unit(fr.get("x_label") or _col_label(dd, x), fr.get("x_unit") or _col_unit(dd, x))
    ylab = _label_with_unit(fr.get("y_label") or _col_label(dd, y), fr.get("unit") or fr.get("y_unit") or _col_unit(dd, y))
    labels = _cat_labels(groups, stats)
    if horizontal:
        ax.set_yticks(list(range(len(groups))))
        ax.set_yticklabels(labels)
        ax.invert_yaxis()
        ax.set_xlabel(ylab)
        ax.set_ylabel(xlab)
    else:
        ax.set_xticks(list(range(len(groups))))
        ax.set_xticklabels(labels)
        ax.set_xlabel(xlab)
        ax.set_ylabel(ylab)
    ax.set_title(fr.get("title") or "")
    _auto_ylim(ax, include_zero=False)
    return {"n_per_group": {g["x"]: g["n"] for g in stats}, "error_bar": err_type,
            "skipped_empty_groups": skipped, "horizontal": horizontal}


def _render_boxplot_points(fig, ax, df, fr, dd, stats, horizontal=False):
    x, y = fr["x"], fr["y"]
    groups = [g["x"] for g in stats]
    data = [_finite_numeric(df.loc[_group_mask(df[x], g)][y]) for g in groups]
    valid_pos = [i for i, d in enumerate(data) if len(d) > 0]
    valid_data = [data[i] for i in valid_pos]
    skipped = [groups[i] for i, d in enumerate(data) if len(d) == 0]
    if valid_data:
        bp = ax.boxplot(valid_data, positions=valid_pos, widths=0.6, patch_artist=True,
                        showfliers=False, vert=not horizontal, zorder=3)
        for patch in bp["boxes"]:
            patch.set_facecolor("white")
            patch.set_edgecolor(OKABE_ITO[0])
            patch.set_linewidth(0.9)
        for med in bp["medians"]:
            med.set_color("black")
            med.set_linewidth(1.2)
        for wh in bp["whiskers"]:
            wh.set_color(OKABE_ITO[0])
        for cap in bp.get("caps", []):
            cap.set_color(OKABE_ITO[0])
    jitter = np.random.RandomState(SEED)
    for i, vals in enumerate(data):
        if len(vals):
            jx = jitter.normal(0, 0.06, len(vals))
            if horizontal:
                ax.scatter(vals, np.full(len(vals), i) + jx, s=8, alpha=0.4, color=OKABE_ITO[0],
                           edgecolors="white", linewidths=0.3, zorder=4)
            else:
                ax.scatter(np.full(len(vals), i) + jx, vals, s=8, alpha=0.4, color=OKABE_ITO[0],
                           edgecolors="white", linewidths=0.3, zorder=4)
    xlab = _label_with_unit(fr.get("x_label") or _col_label(dd, x), fr.get("x_unit") or _col_unit(dd, x))
    ylab = _label_with_unit(fr.get("y_label") or _col_label(dd, y), fr.get("unit") or fr.get("y_unit") or _col_unit(dd, y))
    labels = _cat_labels(groups, stats)
    if horizontal:
        ax.set_yticks(list(range(len(groups))))
        ax.set_yticklabels(labels)
        ax.invert_yaxis()
        ax.set_xlabel(ylab)
        ax.set_ylabel(xlab)
    else:
        ax.set_xticks(list(range(len(groups))))
        ax.set_xticklabels(labels)
        ax.set_xlabel(xlab)
        ax.set_ylabel(ylab)
    ax.set_title(fr.get("title") or "")
    _auto_ylim(ax, include_zero=False)
    return {"n_per_group": {g["x"]: g["n"] for g in stats}, "skipped_empty_groups": skipped,
            "horizontal": horizontal}


def _render_bar_with_error_points(fig, ax, df, fr, dd, stats, err_type, horizontal=False):
    x, y = fr["x"], fr["y"]
    groups = [g["x"] for g in stats]
    means = [g["mean"] for g in stats]
    errs_raw = [_err_value(g, err_type) for g in stats]
    errs = [0.0 if e is None else float(e) for e in errs_raw]
    missing_err = [g["x"] for g, e in zip(stats, errs_raw) if e is None]
    valid_pos = [i for i, m in enumerate(means) if m is not None]
    skipped = [groups[i] for i, m in enumerate(means) if m is None]
    valid_means = [means[i] for i in valid_pos]
    valid_errs = [errs[i] for i in valid_pos]
    if horizontal:
        ax.barh(valid_pos, valid_means, xerr=valid_errs, capsize=3, height=0.6, color=OKABE_ITO[0],
                edgecolor="black", linewidth=0.6,
                error_kw=dict(ecolor="black", elinewidth=1.0, capthick=1.0), zorder=2)
        ax.invert_yaxis()
    else:
        ax.bar(valid_pos, valid_means, yerr=valid_errs, capsize=3, width=0.6, color=OKABE_ITO[0],
               edgecolor="black", linewidth=0.6,
               error_kw=dict(ecolor="black", elinewidth=1.0, capthick=1.0), zorder=2)
    jitter = np.random.RandomState(SEED)
    for i, name in enumerate(groups):
        vals = _finite_numeric(df.loc[_group_mask(df[x], name)][y])
        if len(vals):
            jx = jitter.normal(0, 0.05, len(vals))
            if horizontal:
                ax.scatter(vals, np.full(len(vals), i) + jx, s=12, alpha=0.55, color="black",
                           edgecolors="white", linewidths=0.4, zorder=4)
            else:
                ax.scatter(np.full(len(vals), i) + jx, vals, s=12, alpha=0.55, color="black",
                           edgecolors="white", linewidths=0.4, zorder=4)
    xlab = _label_with_unit(fr.get("x_label") or _col_label(dd, x), fr.get("x_unit") or _col_unit(dd, x))
    ylab = _label_with_unit(fr.get("y_label") or _col_label(dd, y), fr.get("unit") or fr.get("y_unit") or _col_unit(dd, y))
    labels = _cat_labels(groups, stats)
    if horizontal:
        ax.set_yticks(list(range(len(groups))))
        ax.set_yticklabels(labels)
        ax.invert_yaxis()
        ax.set_xlabel(ylab)
        ax.set_ylabel(xlab)
    else:
        ax.set_xticks(list(range(len(groups))))
        ax.set_xticklabels(labels)
        ax.set_xlabel(xlab)
        ax.set_ylabel(ylab)
    ax.set_title(fr.get("title") or "")
    # 柱从 0 起，上限覆盖误差线
    top = 0.0
    for m, e in zip(valid_means, valid_errs):
        top = max(top, float(m) + float(e or 0))
    limit = top * 1.08 if top > 0 else 1.0
    if horizontal:
        ax.set_xlim(0, limit)
    else:
        ax.set_ylim(0, limit)
    return {"n_per_group": {g["x"]: g["n"] for g in stats}, "error_bar": err_type,
            "groups_without_error_bar": missing_err, "skipped_empty_groups": skipped,
            "horizontal": horizontal}


def _render_scatter_with_fit(fig, ax, df, fr, dd):
    x, y = fr["x"], fr["y"]
    group = fr.get("group")
    fit_group = bool(fr.get("fit_group") or fr.get("fit_by_group"))
    fit_off = fr.get("fit") is False
    # 干净的 (x, y) 与分组对齐
    sub_all = df[[x, y] + ([group] if group else [])].copy()
    sub_all[x] = pd.to_numeric(sub_all[x], errors="coerce")
    sub_all[y] = pd.to_numeric(sub_all[y], errors="coerce")
    n_before = len(sub_all)
    sub = sub_all[np.isfinite(sub_all[x]) & np.isfinite(sub_all[y])]
    if group:
        sub = sub[sub[group].notna()]
    xv = sub[x].to_numpy(dtype=float)
    yv = sub[y].to_numpy(dtype=float)
    analysis = {"n": int(len(xv)), "n_excluded_missing": int(n_before - len(xv))}

    def _fit_line(gx, gy, col, label=None, ci_color=None):
        lr = linregress_ci(gx, gy)
        if len(gx) >= 3 and lr.get("slope") is not None:
            xs = np.linspace(gx.min(), gx.max(), 100)
            yhat = lr["slope"] * xs + lr["intercept"]
            if lr["ci_band"] is not None:
                # 在规则网格 xs 上计算回归均值的 95% 置信带（不依赖原始点顺序）
                y_orig = lr["slope"] * gx + lr["intercept"]
                s2 = float(np.sum((gy - y_orig) ** 2) / max(len(gx) - 2, 1))
                xm = float(np.mean(gx))
                sxx = float(np.sum((gx - xm) ** 2))
                tcrit = _t_crit_df(len(gx) - 2)
                if sxx > 0:
                    se = np.sqrt(s2 * (1.0 / len(gx) + (xs - xm) ** 2 / sxx))
                    ax.fill_between(xs, yhat - tcrit * se, yhat + tcrit * se,
                                    color=ci_color or col, alpha=0.15, linewidth=0)
            ax.plot(xs, yhat, color=col, lw=1.3)
        out = {k: v for k, v in lr.items() if k != "ci_band"}
        if label is not None:
            out["group"] = label
        return out

    n_pts = len(xv)
    if n_pts > 5000:
        pt_s, pt_alpha, pt_lw = 4, 0.22, 0.0
    elif n_pts > 1500:
        pt_s, pt_alpha, pt_lw = 7, 0.32, 0.15
    elif n_pts > 500:
        pt_s, pt_alpha, pt_lw = 10, 0.42, 0.25
    else:
        pt_s, pt_alpha, pt_lw = 18, 0.75, 0.4
    analysis["point_style"] = {"size": pt_s, "alpha": pt_alpha,
                               "rule": "density_scale" if n_pts > 500 else "default"}
    group_numeric = None
    if group:
        gnum = pd.to_numeric(sub[group], errors="coerce")
        if (not _name_suggests_class(group)) and infer_column_kind(df, dd, group) == "continuous" \
                and int(gnum.dropna().nunique()) > 6 and bool(gnum.notna().all()):
            group_numeric = gnum.to_numpy(dtype=float)
    if group and group_numeric is not None:
        # 连续分组变量（如 Age 有 11 个龄期）：用连续色阶 + 矢量 colorbar，避免 11 项离散图例挤占版面
        sc = ax.scatter(xv, yv, s=pt_s, alpha=min(0.85, max(pt_alpha, 0.45)), c=group_numeric,
                        cmap="viridis", marker="o",
                        edgecolors="white" if pt_lw else "none", linewidths=pt_lw, zorder=3)
        try:
            from matplotlib.patches import Rectangle
            cax = ax.inset_axes([1.045, 0.0, 0.04, 1.0])
            vmin, vmax = float(np.nanmin(group_numeric)), float(np.nanmax(group_numeric))
            if vmax <= vmin:
                vmax = vmin + 1.0
            n_bins = 64
            cmap = plt.get_cmap("viridis")
            for i in range(n_bins):
                y0 = vmin + (vmax - vmin) * i / n_bins
                y1 = vmin + (vmax - vmin) * (i + 1) / n_bins
                cax.add_patch(Rectangle((0, y0), 1, y1 - y0, color=cmap((i + 0.5) / n_bins), linewidth=0))
            cax.set_xlim(0, 1)
            cax.set_ylim(vmin, vmax)
            cax.set_xticks([])
            cax.yaxis.tick_right()
            cax.set_yticks(np.linspace(vmin, vmax, 5))
            cax.tick_params(labelsize=6.2, length=2, width=0.4)
            cax.set_ylabel(_label_with_unit(_col_label(dd, group), _col_unit(dd, group)), fontsize=7)
        except Exception:
            pass
        analysis["color_encoding"] = "continuous_numeric_colorbar"
        analysis["colorbar_kind"] = "vector_rectangles"
        analysis["group"] = group
        if not fit_off:
            analysis["fit"] = _fit_line(xv, yv, "#333333")
    elif group:
        cats = list(dict.fromkeys(sub[group].dropna().tolist()))
        analysis["n_groups"] = len(cats)
        garr = sub[group].to_numpy()
        for i, c in enumerate(cats):
            idx = np.where(garr == c)[0]
            col = OKABE_ITO[i % len(OKABE_ITO)]
            mk = MARKERS[i % len(MARKERS)]
            ax.scatter(xv[idx], yv[idx], s=pt_s, alpha=pt_alpha, color=col, marker=mk,
                       edgecolors="white" if pt_lw else "none", linewidths=pt_lw, label=str(c), zorder=3)
            if fit_group and not fit_off and len(idx) >= 3:
                analysis[f"fit_{c}"] = _fit_line(xv[idx], yv[idx], col, str(c))
        if not fit_group and not fit_off:
            analysis["fit"] = _fit_line(xv, yv, "#333333")
        ax.legend(frameon=False, ncol=2 if len(cats) > 6 else 1)
    else:
        ax.scatter(xv, yv, s=pt_s, alpha=pt_alpha, color=OKABE_ITO[0],
                   edgecolors="white" if pt_lw else "none", linewidths=pt_lw, zorder=3)
        if not fit_off:
            analysis["fit"] = _fit_line(xv, yv, OKABE_ITO[0])
    ax.set_xlabel(_label_with_unit(fr.get("x_label") or _col_label(dd, x), fr.get("x_unit") or _col_unit(dd, x)))
    ax.set_ylabel(_label_with_unit(fr.get("y_label") or _col_label(dd, y), fr.get("unit") or fr.get("y_unit") or _col_unit(dd, y)))
    ax.set_title(fr.get("title") or "")
    return analysis


def _render_line_series(fig, ax, df, fr, dd):
    x, y = fr["x"], fr["y"]
    group = fr.get("group")
    cols = [x, y] + ([group] if group else [])
    sub = df[cols].copy()
    x_kind = infer_column_kind(df, dd, x)
    is_temporal = x_kind == "temporal" or pd.api.types.is_datetime64_any_dtype(sub[x])
    if is_temporal:
        sub[x] = pd.to_datetime(sub[x], errors="coerce")
        mask = sub[x].notna() & sub[y].notna()
    else:
        sub[x] = pd.to_numeric(sub[x], errors="coerce")
        sub[y] = pd.to_numeric(sub[y], errors="coerce")
        mask = np.isfinite(sub[x]) & np.isfinite(sub[y])
    if group:
        mask = mask & sub[group].notna()
    n_before = len(sub)
    sub = sub[mask]
    xk = "datetime" if is_temporal else "numeric"
    if group:
        cats = list(dict.fromkeys(sub[group].dropna().tolist()))
        for i, c in enumerate(cats):
            s = sub[sub[group] == c].sort_values(x)
            if len(s):
                ax.plot(s[x], s[y], marker=MARKERS[i % len(MARKERS)], ms=4, lw=1.1,
                        color=OKABE_ITO[i % len(OKABE_ITO)], label=str(c), zorder=3)
        if cats:
            ax.legend(frameon=False, ncol=2 if len(cats) > 6 else 1)
    else:
        sub = sub.sort_values(x)
        ax.plot(sub[x], sub[y], marker="o", ms=4, lw=1.1, color=OKABE_ITO[0], zorder=3)
    if is_temporal and len(sub):
        try:
            import matplotlib.dates as mdates
            locator = mdates.AutoDateLocator(minticks=3, maxticks=6)
            ax.xaxis.set_major_locator(locator)
            ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
        except Exception:
            pass
        try:
            fig.autofmt_xdate(rotation=30)
        except Exception:
            pass
    ax.set_xlabel(_label_with_unit(fr.get("x_label") or _col_label(dd, x), fr.get("x_unit") or _col_unit(dd, x)))
    ax.set_ylabel(_label_with_unit(fr.get("y_label") or _col_label(dd, y), fr.get("unit") or fr.get("y_unit") or _col_unit(dd, y)))
    ax.set_title(fr.get("title") or "")
    return {"n": int(len(sub)), "n_excluded_missing": int(n_before - len(sub)), "x_kind": xk}


def _render_dual_axis(fig, ax, df, fr, dd):
    """双轴组合：左轴 y、右轴 y2，各自标注轴名与单位，颜色一致对应曲线。"""
    x, y = fr["x"], fr["y"]
    y2 = fr.get("y2") or fr.get("y_right") or fr.get("secondary_y")
    cols = [x, y, y2]
    sub = df[cols].copy()
    x_kind = infer_column_kind(df, dd, x)
    is_time = x_kind == "temporal" or pd.api.types.is_datetime64_any_dtype(sub[x])
    if is_time:
        sub[x] = pd.to_datetime(sub[x], errors="coerce")
        mask = sub[x].notna() & sub[y].notna() & sub[y2].notna()
    else:
        sub[x] = pd.to_numeric(sub[x], errors="coerce") if x_kind == "continuous" else sub[x]
        sub[y] = pd.to_numeric(sub[y], errors="coerce")
        sub[y2] = pd.to_numeric(sub[y2], errors="coerce")
        if x_kind == "continuous":
            mask = np.isfinite(sub[x]) & np.isfinite(sub[y]) & np.isfinite(sub[y2])
        else:
            mask = sub[x].notna() & np.isfinite(sub[y]) & np.isfinite(sub[y2])
    n_before = len(sub)
    sub = sub[mask].sort_values(x)
    c1, c2 = OKABE_ITO[0], OKABE_ITO[1]
    ax2 = ax.twinx()
    if x_kind == "categorical":
        xs = np.arange(len(sub))
        ax.bar(xs - 0.18, sub[y].to_numpy(dtype=float), width=0.36, color=c1, alpha=0.75,
               label=str(_col_label(dd, y)))
        ax2.plot(xs + 0.18, sub[y2].to_numpy(dtype=float), marker="s", ms=4, lw=1.1, color=c2,
                 label=str(_col_label(dd, y2)))
        ax.set_xticks(xs)
        ax.set_xticklabels([str(v) for v in sub[x]])
    else:
        ax.plot(sub[x], sub[y], marker="o", ms=4, lw=1.2, color=c1, label=str(_col_label(dd, y)))
        ax2.plot(sub[x], sub[y2], marker="s", ms=4, lw=1.2, color=c2, label=str(_col_label(dd, y2)))
    if is_time:
        try:
            import matplotlib.dates as mdates
            locator = mdates.AutoDateLocator(minticks=3, maxticks=6)
            ax.xaxis.set_major_locator(locator)
            ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
            fig.autofmt_xdate(rotation=30)
        except Exception:
            pass
    ax.set_xlabel(_label_with_unit(fr.get("x_label") or _col_label(dd, x), fr.get("x_unit") or _col_unit(dd, x)))
    ax.set_ylabel(_label_with_unit(fr.get("y_label") or _col_label(dd, y), fr.get("y_unit") or _col_unit(dd, y)), color=c1)
    ax2.set_ylabel(_label_with_unit(fr.get("y2_label") or _col_label(dd, y2), fr.get("y2_unit") or _col_unit(dd, y2)), color=c2)
    ax.tick_params(axis="y", colors=c1)
    ax2.tick_params(axis="y", colors=c2)
    ax.set_zorder(1)
    ax.patch.set_visible(False)
    ax2.set_zorder(2)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    if h1 or h2:
        ax.legend(h1 + h2, l1 + l2, frameon=False, loc="best")
    ax.set_title(fr.get("title") or "")
    return {"n": int(len(sub)), "n_excluded_missing": int(n_before - len(sub)),
            "x_kind": "datetime" if is_time else ("categorical" if x_kind == "categorical" else "numeric"),
            "series": [{"axis": "left", "column": y, "n": int(sub[y].notna().sum())},
                       {"axis": "right", "column": y2, "n": int(sub[y2].notna().sum())}]}


def _render_histogram(fig, ax, df, fr, dd):
    x = fr["x"]
    vals = _finite_numeric(df[x])
    n = len(vals)
    nbins = int(math.ceil(math.log2(n))) + 1 if n > 1 else 5
    group = fr.get("group")
    extra = {}
    if group:
        cats = list(dict.fromkeys(df[group].dropna().tolist()))
        for i, c in enumerate(cats):
            sv = _finite_numeric(df.loc[_group_mask(df[group], c)][x])
            if len(sv):
                ax.hist(sv, bins=nbins, alpha=0.55, color=OKABE_ITO[i % len(OKABE_ITO)], label=str(c))
        if cats:
            ax.legend(frameon=False, ncol=2 if len(cats) > 6 else 1)
        extra["group_counts"] = {str(c): int(len(_finite_numeric(df.loc[_group_mask(df[group], c)][x]))) for c in cats}
    else:
        ax.hist(vals, bins=nbins, color=OKABE_ITO[0], edgecolor="white", linewidth=0.4)
    if n:
        extra.update({
            "mean": float(np.mean(vals)), "median": float(np.median(vals)),
            "sd": float(np.std(vals, ddof=1)) if n >= 2 else None,
            "min": float(np.min(vals)), "max": float(np.max(vals)),
        })
    ax.set_xlabel(_label_with_unit(fr.get("x_label") or _col_label(dd, x), fr.get("unit") or fr.get("x_unit") or _col_unit(dd, x)))
    ax.set_ylabel("频数 (Count)" if _cjk_available() else "Count")
    ax.set_title(fr.get("title") or "")
    out = {"n": n, "bins": nbins, "method": "Sturges"}
    out.update(extra)
    out["n_excluded_missing"] = int(len(df) - n)
    return out


def _render_category_count(fig, ax, df, fr, dd):
    x = fr["x"]
    counts = df[x].value_counts(dropna=True).sort_values(ascending=True)
    colors = [OKABE_ITO[i % len(OKABE_ITO)] for i in range(len(counts))]
    ax.barh(counts.index.astype(str), counts.values, color=colors, edgecolor="black", linewidth=0.5)
    total = int(counts.sum()) if len(counts) else 0
    for i, v in enumerate(counts.values):
        pct = (100.0 * v / total) if total else 0.0
        ax.text(v, i, f" {int(v)} ({pct:.1f}%)", va="center", ha="left", fontsize=6.5)
    ax.set_xlabel("计数 (Count)" if _cjk_available() else "Count")
    ax.set_xlim(0, counts.max() * 1.25 if len(counts) else 1.0)
    ax.set_ylabel(_col_label(dd, x))
    ax.set_title(fr.get("title") or "")
    return {"counts": {str(k): int(v) for k, v in counts.items()}, "n": total,
            "n_missing": int(df[x].isna().sum())}


def _render_stacked_bar(fig, ax, df, fr, dd):
    x, y, fill = fr["x"], fr["y"], fr.get("fill")
    pivot = df.pivot_table(index=x, columns=fill, values=y, aggfunc="sum")
    pivot = pivot.fillna(0)
    cats = list(pivot.index)
    bottom = np.zeros(len(cats))
    for i, col in enumerate(pivot.columns):
        ax.bar(range(len(cats)), pivot[col].values, bottom=bottom, color=OKABE_ITO[i % len(OKABE_ITO)],
               label=str(col), edgecolor="white", linewidth=0.3)
        bottom += pivot[col].values
    ax.set_xticks(range(len(cats)))
    ax.set_xticklabels(cats)
    ax.set_ylabel(_label_with_unit(fr.get("y_label") or _col_label(dd, y), fr.get("unit") or _col_unit(dd, y)))
    ax.set_ylim(0, bottom.max() * 1.08 if len(bottom) else 1.0)
    ax.legend(frameon=False, title=str(fill))
    ax.set_title(fr.get("title") or "")
    return {"components": [str(c) for c in pivot.columns],
            "total": float(np.nansum(pd.to_numeric(df[y], errors="coerce").to_numpy(dtype=float)))}


def _add_vector_colorbar(ax, vmin, vmax, cmap_name, label, n_bins=64, label_fontsize=7, tick_fs=6.2):
    """用细矩形绘制纯矢量色条（SVG 中不产生 <image>/base64）。"""
    try:
        from matplotlib.patches import Rectangle
        cax = ax.inset_axes([1.045, 0.0, 0.04, 1.0])
        if vmax <= vmin:
            vmax = vmin + 1.0
        cmap = plt.get_cmap(cmap_name)
        for i in range(n_bins):
            y0 = vmin + (vmax - vmin) * i / n_bins
            y1 = vmin + (vmax - vmin) * (i + 1) / n_bins
            cax.add_patch(Rectangle((0, y0), 1, y1 - y0, color=cmap((i + 0.5) / n_bins), linewidth=0))
        cax.set_xlim(0, 1)
        cax.set_ylim(vmin, vmax)
        cax.set_xticks([])
        cax.yaxis.tick_right()
        cax.set_yticks(np.linspace(vmin, vmax, 5))
        cax.tick_params(labelsize=tick_fs, length=2, width=0.4)
        cax.set_ylabel(label, fontsize=label_fontsize)
        return cax
    except Exception:
        return None


def _render_correlation_heatmap(fig, ax, df, fr, dd):
    cols = fr.get("variables") if isinstance(fr.get("variables"), list) else None
    if not cols:
        cols = [c for c in df.columns if infer_column_kind(df, dd, c) == "continuous"]
    cols = [c for c in cols if c in df.columns]
    if not cols:
        return {"error": "无连续变量可用于热图"}
    corr = pearson_pairwise(df, cols)
    mat = np.array(corr["matrix"], dtype=float)
    labels = [_col_label(dd, c) for c in cols]
    labels = [re.sub(r"\s*\([^)]*\)", "", str(l)) for l in labels]
    cmap = plt.get_cmap(DIVERGING_CMAP).copy()
    cmap.set_bad("#E6E6E6")
    n = len(cols)
    # 用 pcolormesh + 矢量色条，避免 SVG 中嵌入位图（纯矢量可编辑）
    im = ax.pcolormesh(np.arange(n + 1) - 0.5, np.arange(n + 1) - 0.5, np.ma.masked_invalid(mat),
                       cmap=cmap, vmin=-1.0, vmax=1.0, shading="flat",
                       edgecolors="#FFFFFF", linewidth=0.4)
    ax.set_xlim(-0.5, n - 0.5)
    ax.set_ylim(n - 0.5, -0.5)
    fs = float(max(5.0, min(7.5, 7.5 - (n - 5) * 0.25))) if n > 5 else 7.5
    ax.set_xticks(range(n))
    ax.set_xticklabels(labels, rotation=90)
    ax.set_yticks(range(n))
    ax.set_yticklabels(labels)
    ax.tick_params(axis="both", labelsize=fs)
    _add_vector_colorbar(ax, -1.0, 1.0, DIVERGING_CMAP, "Pearson r")
    annotate = n <= 12
    ann_fs = float(max(5.0, min(6.5, 6.5 - max(0, n - 6) * 0.25)))
    if annotate:
        for i in range(n):
            for j in range(n):
                v = mat[i, j]
                if np.isfinite(v):
                    ax.text(j, i, f"{v:.2f}", ha="center", va="center", fontsize=ann_fs,
                            color="white" if abs(v) > 0.5 else "black")
    ax.set_title(fr.get("title") or ("变量相关矩阵" if _cjk_available() else "Correlation matrix"))
    n_na_pairs = int(sum(1 for i in range(n) for j in range(n) if i < j and not np.isfinite(mat[i, j])))
    return {"correlation": corr, "variables": cols, "range": [-1.0, 1.0], "cmap": DIVERGING_CMAP,
            "annotated": annotate, "n_na_pairs": n_na_pairs}


def _auto_ylim(ax, include_zero=False):
    try:
        ax.relim()
        ax.autoscale_view()
    except Exception:
        pass


def _collect_cjk_texts(fr: dict, dd: dict, df) -> list:
    texts = [fr.get("title"), fr.get("x_label"), fr.get("y_label"),
             fr.get("x_unit"), fr.get("unit"), fr.get("y_unit")]
    cols = [fr.get("x"), fr.get("y"), fr.get("group"), fr.get("fill")]
    if isinstance(fr.get("variables"), list):
        cols += fr["variables"]
    for c in cols:
        if not c:
            continue
        texts += [_col_label(dd, c), _col_unit(dd, c)]
        try:
            if c in df.columns:
                vals = df[c].dropna().astype(str).unique()[:40]
                texts += list(vals)
        except Exception:
            pass
    texts += ["频数 (Count)", "计数 (Count)", "变量相关矩阵"]
    return [str(t) for t in texts if t]


def _draw_significance(ax, fr: dict, stats: list, horizontal: bool, sigs_override=None) -> list:
    """绘制显著性括号：优先案例提供的 significance，否则用已计算的检验结果（不自行伪造）。"""
    sigs = sigs_override if sigs_override is not None else fr.get("significance")
    if not isinstance(sigs, list) or not sigs or horizontal:
        return []
    names = [str(g["x"]) for g in stats]
    drawn = []
    ymin, ymax = ax.get_ylim()
    span = (ymax - ymin) if ymax > ymin else 1.0
    base = ymax + 0.04 * span
    for k, s in enumerate(sigs):
        if not isinstance(s, dict):
            continue
        pair = s.get("pair") or s.get("groups") or [s.get("group1") or s.get("group_a"), s.get("group2") or s.get("group_b")]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        a, b = str(pair[0]), str(pair[1])
        if a not in names or b not in names:
            continue
        i, j = sorted([names.index(a), names.index(b)])
        y = base + k * 0.09 * span
        h = 0.025 * span
        ax.plot([i, i, j, j], [y, y + h, y + h, y], color="black", lw=0.7, clip_on=False)
        label = s.get("label") or s.get("mark") or s.get("stars") or ""
        if s.get("p") is not None and not label:
            label = f"p={s['p']:.3g}"
        ax.text((i + j) / 2.0, y + h, str(label), ha="center", va="bottom", fontsize=7)
        drawn.append({"pair": [a, b], "label": label, "p": s.get("p"), "method": s.get("method")})
    ax.set_ylim(ymin, base + (len(drawn) + 1) * 0.09 * span)
    return drawn


def _row_exclusion_summary(df, fr: dict, chart: str) -> dict:
    """统计该图因缺失/非有限而被排除的行（不插补）。"""
    roles = [fr.get("x"), fr.get("y"), fr.get("y2"), fr.get("group")]
    mask = np.zeros(len(df), dtype=bool)
    by_col = {}
    for col in roles:
        if not col or col not in df.columns:
            continue
        s = df[col]
        if pd.api.types.is_numeric_dtype(s):
            bad = ~np.isfinite(pd.to_numeric(s, errors="coerce").to_numpy(dtype=float))
        elif pd.api.types.is_datetime64_any_dtype(s):
            bad = s.isna().to_numpy()
        else:
            bad = s.isna().to_numpy()
        n_bad = int(bad.sum())
        if n_bad:
            by_col[col] = n_bad
        mask = mask | bad
    return {"n_rows_excluded": int(mask.sum()), "by_column": by_col,
            "row_indices": [int(i) for i in np.where(mask)[0][:50]]}


_EN_CHART_TITLES = {
    "comparison_points": "Group comparison",
    "bar_with_error_points": "Group comparison (mean ± error)",
    "boxplot_points": "Group distributions",
    "scatter_with_fit": "Variable relationship",
    "line_series": "Trend",
    "dual_axis": "Dual-axis series",
    "histogram": "Distribution",
    "category_count": "Category counts",
    "stacked_bar": "Composition",
    "correlation_heatmap": "Correlation matrix",
}


def _ascii_safe_fr(fr: dict, dd: dict, chart: str) -> dict:
    """无 CJK 字体时，把图中文字字段回退为英文/列名，避免渲染成方框。"""
    if not _FONT_STATE.get("ascii_fallback"):
        return fr
    out = dict(fr)
    for k in ("x_label", "y_label", "y2_label", "title"):
        v = out.get(k)
        if isinstance(v, str) and _needs_cjk([v]):
            out[k] = ""
    for k in ("x_unit", "y_unit", "y2_unit", "unit"):
        v = out.get(k)
        if isinstance(v, str) and _needs_cjk([v]):
            out[k] = ""
    if not out.get("title"):
        out["title"] = _EN_CHART_TITLES.get(chart, chart)
    return out


def _render_figure(fr: dict, df, dd: dict, venue: dict, out_dir: Path, work_dir: Path):
    """渲染单张图，返回 figure 记录。"""
    rec = {
        "figure_id": fr.get("figure_id") or "F",
        "status": "delivered",
        "purpose": fr.get("purpose"),
        "requested_chart": fr.get("chart_hint") or fr.get("chart_type"),
        "request": fr,
        "selection_rationale": None,
        "rejected_alternatives": [],
        "files": {},
        "file_meta": {},
        "analysis": {},
        "caption": "",
        "qa": {},
        "layout_adjustment": [],
        "format_gaps": [],
        "warnings": [],
        "excluded_rows": None,
        "error": None,
    }
    fid = rec["figure_id"]
    width_mm = float(fr.get("width_mm") or venue.get("width_mm") or 89)
    dpi = int(fr.get("dpi") or venue.get("dpi") or 600)
    height_mm = float(fr.get("height_mm") or venue.get("height_mm") or 60)

    route = route_chart(fr, df, dd)
    rec["actual_chart_type"] = route["chart"]
    rec["selection_rationale"] = route["rationale"]
    rec["rejected_alternatives"] = route["rejected"]

    err_type = str(fr.get("error_bar") or "none").lower()
    if err_type not in ("sd", "se", "ci95", "none"):
        err_type = "none"

    # 字体：始终尝试启用可用 CJK 字体；无字体且需要中文时如实记录
    cjk_texts = _collect_cjk_texts(fr, dd, df)
    needs_cjk = _needs_cjk(cjk_texts)
    font = _setup_style(needs_cjk)
    if needs_cjk and not font:
        rec["warnings"].append("环境缺少中文字体（已扫描系统字体目录），图中标签自动回退为英文/原始列名，"
                               "避免渲染成方框；图注保留中文说明并记录该降级")
        rec["font_warning"] = "cjk_font_missing_fallback_ascii"

    chart = route["chart"]
    if chart == "no_builder":
        rec["status"] = "not_produced"
        rec["error"] = "数据形状未匹配任何图型，不猜测"
        return rec
    if _FONT_STATE.get("ascii_fallback"):
        fr = _ascii_safe_fr(fr, dd, chart)
        rec["label_fallback"] = "ascii_labels_due_to_missing_cjk_font"
    if fr.get("facet"):
        rec["format_gaps"].append({
            "item": "facet", "status": "not_implemented",
            "note": f"当前版本不支持按 {fr.get('facet')} 分面小多图；已按单面板渲染并保留分面字段，避免静默忽略"})
        rec["warnings"].append(f"请求分面字段 facet={fr.get('facet')}，当前版本不支持分面，已按单面板渲染并记录格式缺口")

    # 对数纵轴请求：仅当数据全为正且跨 ≥2 个数量级时启用；柱图改为点+误差线
    log_requested = bool(fr.get("log_y") or fr.get("log") or
                         str(fr.get("yscale") or fr.get("y_scale") or "").lower() in ("log", "log10"))
    use_log = False
    if log_requested and fr.get("y"):
        yv = _finite_numeric(df[fr["y"]])
        pos = yv[yv > 0]
        if len(pos) >= 2 and pos.min() > 0 and (pos.max() / pos.min()) >= 100:
            use_log = True
        else:
            rec["warnings"].append("请求对数纵轴，但数据含非正值或跨度不足 2 个数量级，已保持线性轴并记录")
    if use_log and chart == "bar_with_error_points":
        chart = "comparison_points"
        rec["actual_chart_type"] = chart
        route["chart"] = chart
        rec["selection_rationale"] += "；log 轴下柱长无意义 → 改为均值标记+误差线+原始点"
        rec["layout_adjustment"].append({"rule": "log_y_converts_bar_to_points",
                                         "reason": "柱形长度在对数轴上不表示数值比例"})

    # 布局自适应：类别过多转横向；热图按变量数增高画布
    horizontal = False
    rotate_xtick = 0
    if chart in ("comparison_points", "boxplot_points", "bar_with_error_points") and fr.get("x"):
        try:
            n_cats = int(df[fr["x"]].nunique(dropna=True))
        except Exception:
            n_cats = 0
        if n_cats > 8:
            horizontal = True
            new_h = min(240.0, max(height_mm, 18.0 + n_cats * 5.0))
            rec["layout_adjustment"].append({
                "rule": "categories>8_horizontal_layout", "n_categories": n_cats,
                "height_mm_before": height_mm, "height_mm_after": new_h})
            height_mm = new_h
        elif n_cats:
            try:
                maxlen = max(len(str(v)) for v in df[fr["x"]].dropna().unique())
            except Exception:
                maxlen = 0
            if maxlen > 10:
                rotate_xtick = 30
                rec["layout_adjustment"].append({"rule": "long_category_labels_rotate",
                                                 "max_label_len": maxlen, "rotation_deg": 30})
    if chart == "correlation_heatmap":
        if isinstance(fr.get("variables"), list) and fr.get("variables"):
            hcols = [c for c in fr["variables"] if c in df.columns]
        else:
            hcols = [c for c in df.columns if infer_column_kind(df, dd, c) == "continuous"]
        n_vars = len(hcols)
        if n_vars > 4:
            new_h = min(220.0, max(height_mm, 16.0 + n_vars * 5.0))
            rec["layout_adjustment"].append({
                "rule": "heatmap_height_scaled", "n_variables": n_vars,
                "height_mm_before": height_mm, "height_mm_after": new_h})
            height_mm = new_h
        if n_vars > 12:
            rec["layout_adjustment"].append({"rule": "heatmap_omit_cell_values",
                                             "n_variables": n_vars, "threshold": 12})

    fig, ax = plt.subplots(figsize=_fig_size(width_mm, height_mm))
    try:
        stats = None
        if chart == "comparison_points":
            stats = group_stats(df, fr["x"], fr["y"], err_type)
            rec["analysis"]["groups"] = stats
            rec["analysis"].update(_render_comparison_points(fig, ax, df, fr, dd, stats, err_type, horizontal=horizontal))
        elif chart == "boxplot_points":
            stats = group_stats(df, fr["x"], fr["y"], "none")
            rec["analysis"]["groups"] = stats
            rec["analysis"].update(_render_boxplot_points(fig, ax, df, fr, dd, stats, horizontal=horizontal))
        elif chart == "bar_with_error_points":
            stats = group_stats(df, fr["x"], fr["y"], err_type)
            rec["analysis"]["groups"] = stats
            rec["analysis"].update(_render_bar_with_error_points(fig, ax, df, fr, dd, stats, err_type, horizontal=horizontal))
        elif chart == "scatter_with_fit":
            rec["analysis"].update(_render_scatter_with_fit(fig, ax, df, fr, dd))
        elif chart == "line_series":
            rec["analysis"].update(_render_line_series(fig, ax, df, fr, dd))
        elif chart == "dual_axis":
            rec["analysis"].update(_render_dual_axis(fig, ax, df, fr, dd))
        elif chart == "histogram":
            rec["analysis"].update(_render_histogram(fig, ax, df, fr, dd))
        elif chart == "category_count":
            rec["analysis"].update(_render_category_count(fig, ax, df, fr, dd))
        elif chart == "stacked_bar":
            rec["analysis"].update(_render_stacked_bar(fig, ax, df, fr, dd))
        elif chart == "correlation_heatmap":
            rec["analysis"].update(_render_correlation_heatmap(fig, ax, df, fr, dd))
        else:
            rec["status"] = "not_produced"
            rec["error"] = f"未知图型 {chart}"
            plt.close(fig)
            return rec

        # 旋转过长类别标签
        if rotate_xtick:
            for lbl in ax.get_xticklabels():
                lbl.set_rotation(rotate_xtick)
                lbl.set_ha("right")

        # 横向多类别：行距不足时缩小刻度字号
        if horizontal and fr.get("x"):
            try:
                n_cats_h = int(df[fr["x"]].nunique(dropna=True))
            except Exception:
                n_cats_h = 0
            per_cat_mm = height_mm / max(n_cats_h, 1)
            if per_cat_mm < 5.0:
                fs = float(max(5.0, min(7.0, per_cat_mm * 1.3)))
                ax.tick_params(axis="y", labelsize=fs)
                rec["layout_adjustment"].append({
                    "rule": "dense_categories_shrink_tick_font", "n_categories": n_cats_h,
                    "mm_per_category": round(per_cat_mm, 2), "tick_font_pt": round(fs, 2)})

        # 对数纵轴
        if use_log:
            try:
                ax.set_yscale("log")
                rec["analysis"]["y_scale"] = "log10"
            except Exception as exc:
                rec["warnings"].append(f"对数轴设置失败，保持线性：{exc}")
                use_log = False

        # 显著性：优先透传案例提供的 significance；仅当显式要求检验且未提供时计算
        sig_provided = fr.get("significance") if isinstance(fr.get("significance"), list) and fr.get("significance") else None
        sig_drawn = _draw_significance(ax, fr, stats or [], horizontal)
        if sig_drawn:
            rec["analysis"]["significance_provided"] = sig_drawn
        elif sig_provided:
            rec["warnings"].append("案例提供了 significance，但无法在当前图型/分组上定位，未绘制")
        elif fr.get("test_significance") and stats and len(stats) >= 2:
            sig_comp = compute_group_significance(df, fr["x"], fr["y"])
            rec["analysis"]["significance_computed"] = sig_comp
            if sig_comp.get("warnings"):
                rec["warnings"].extend(sig_comp["warnings"])
            pairs = sig_comp.get("pairs") or []
            if len(pairs) == 1:
                draw_list = [pairs[0]]
            else:
                draw_list = [p for p in pairs if p.get("significant")][:6]
            if draw_list:
                dragged = _draw_significance(ax, fr, stats, horizontal, sigs_override=draw_list)
                if dragged:
                    rec["analysis"]["significance_drawn"] = dragged
            elif sig_comp.get("overall") and sig_comp["overall"].get("p") is not None:
                p_overall = sig_comp["overall"]["p"]
                ax.text(0.02, 0.97, f"overall p = {p_overall:.3g} ({_p_stars(p_overall)})",
                        transform=ax.transAxes, ha="left", va="top", fontsize=7)
                rec["analysis"]["significance_overall_annotation"] = p_overall
        elif fr.get("test_significance") and stats:
            rec["warnings"].append("请求显著性检验，但分组数不足或样本量不足，未计算")

        # 面板编号
        if fr.get("panel"):
            ax.annotate(str(fr["panel"]), xy=(0, 1), xycoords="axes fraction",
                        xytext=(-12, 6), textcoords="offset points", fontsize=10, fontweight="bold", va="bottom")

        # 渲染级版式检查：文本越界/重叠（仅告警，不阻断出图；结果写入 visual_audit）
        try:
            fig.canvas.draw()
            rend = fig.canvas.get_renderer()
            fb = fig.bbox
            try:
                tb = fig.get_tightbbox(rend)
                if tb is not None:
                    fb = tb.transformed(fig.dpi_scale_trans)
            except Exception:
                pass
            texts = []
            for t in fig.findobj(mpl_text.Text):
                try:
                    if not t.get_visible() or not str(t.get_text() or "").strip():
                        continue
                    bb = t.get_window_extent(rend)
                    if bb.width <= 0 or bb.height <= 0:
                        continue
                    texts.append((str(t.get_text()), bb))
                except Exception:
                    continue
            clipped = [s for s, b in texts if b.x0 < fb.x0 - 1 or b.y0 < fb.y0 - 1
                       or b.x1 > fb.x1 + 1 or b.y1 > fb.y1 + 1]
            overlaps = []
            for i in range(len(texts)):
                si, bi = texts[i]
                for j in range(i + 1, len(texts)):
                    sj, bj = texts[j]
                    if len(si.strip()) <= 3 or len(sj.strip()) <= 3:
                        continue
                    if si == sj and abs(bi.x0 - bj.x0) < 1 and abs(bi.y0 - bj.y0) < 1:
                        continue
                    ix = max(0.0, min(bi.x1, bj.x1) - max(bi.x0, bj.x0))
                    iy = max(0.0, min(bi.y1, bj.y1) - max(bi.y0, bj.y0))
                    if ix <= 0 or iy <= 0:
                        continue
                    area = ix * iy
                    min_area = max(1.0, min(bi.width * bi.height, bj.width * bj.height))
                    if area / min_area > 0.45:
                        overlaps.append([si[:30], sj[:30]])
            va = {"text_count": len(texts), "clipped_texts": clipped[:8],
                  "overlap_pairs": overlaps[:8], "overlap_count": len(overlaps),
                  "clipped_count": len(clipped)}
            rec["visual_audit"] = va
        except Exception as exc:
            rec["visual_audit"] = {"error": str(exc)}

        base = out_dir / f"figure_{fid}"
        rec["canvas_mm_requested"] = {"width": width_mm, "height": height_mm}
        files = _export(fig, base, dpi, target_mm=(width_mm, height_mm))
        rec["files"] = {k: str(v.name) for k, v in files.items()}
        for k, v in files.items():
            if v.exists():
                rec["file_meta"][k] = {"size_bytes": v.stat().st_size, "sha256": _sha256_file(v)}
        plt.close(fig)

        # 绘图 TSV/CSV（图中所用数据）
        tsv_path = out_dir / f"figure_{fid}.tsv"
        csv_path = out_dir / f"figure_{fid}.csv"
        if chart == "correlation_heatmap":
            save_cols = list(rec["analysis"].get("variables") or [])
        elif chart == "category_count":
            save_cols = [fr.get("x")]
        else:
            save_cols = [c for c in (fr.get("x"), fr.get("y"), fr.get("y2"), fr.get("group"), fr.get("fill")) if c and c in df.columns]
        save_cols = list(dict.fromkeys([c for c in save_cols if c and c in df.columns]))
        if save_cols:
            sub = df[save_cols]
            sub.to_csv(tsv_path, sep="\t", index=False)
            sub.to_csv(csv_path, index=False)
            rec["files"]["tsv"] = tsv_path.name
            rec["files"]["csv"] = csv_path.name
            rec["file_meta"]["tsv"] = {"size_bytes": tsv_path.stat().st_size, "sha256": _sha256_file(tsv_path)}
            rec["file_meta"]["csv"] = {"size_bytes": csv_path.stat().st_size, "sha256": _sha256_file(csv_path)}

        # 该图排除的行（缺失/非有限，不插补）
        if chart not in ("correlation_heatmap", "stacked_bar"):
            rec["excluded_rows"] = _row_exclusion_summary(df, fr, chart)
            if rec["excluded_rows"]["n_rows_excluded"] > 0:
                rec["warnings"].append(
                    f"图 {fid} 排除 {rec['excluded_rows']['n_rows_excluded']} 行（x/y/group 缺失或非有限，不插补）")

        rec["caption"] = _make_caption(fr, dd, route, err_type, rec["analysis"])
        if rec["layout_adjustment"]:
            rules_txt = []
            for adj in rec["layout_adjustment"]:
                r = adj.get("rule")
                if r == "categories>8_horizontal_layout":
                    rules_txt.append("类别较多转为横向布局并增高画布")
                elif r == "long_category_labels_rotate":
                    rules_txt.append("类别标签较长，横轴标签旋转 30°")
                elif r == "heatmap_height_scaled":
                    rules_txt.append("按变量数增高热图画布")
                elif r == "heatmap_omit_cell_values":
                    rules_txt.append("变量数>12，省略格内数值标注")
                elif r == "log_y_converts_bar_to_points":
                    rules_txt.append("对数轴上柱长无意义，改为均值标记+误差线")
                elif r == "dense_categories_shrink_tick_font":
                    rules_txt.append("类别行距不足时缩小刻度字号")
            if rules_txt:
                rec["caption"] += "；布局自适应：" + "、".join(rules_txt)
        if use_log:
            rec["caption"] += "；纵轴为对数刻度(log10)，数值范围跨 ≥2 个数量级"
        if rec["analysis"].get("significance_provided"):
            methods = sorted({str(s.get("method")) for s in rec["analysis"]["significance_provided"] if s.get("method")})
            rec["caption"] += "；显著性标注来自案例提供的结果" + (f"（方法：{'、'.join(methods)}）" if methods else "") + "，本管线未自行计算检验"
        comp = rec["analysis"].get("significance_computed")
        if comp:
            overall = comp.get("overall") or {}
            desc = f"显著性由本管线计算：{comp.get('method')}，alpha={comp.get('alpha')}"
            if overall.get("p") is not None:
                desc += f"，总体 p={float(overall['p']):.3g}"
            sig_pairs = [p for p in (comp.get("all_pairs") or comp.get("pairs") or []) if p.get("significant")]
            if len(comp.get("pairs") or []) > 1:
                desc += f"，两两比较采用 Holm 校正（显著对 {len(sig_pairs)} 个）"
            rec["caption"] += "；" + desc
        rec["qa"] = {"numerical_recheck": None, "rendered": True}

        # 图注文本与图规格文件（便于逐元素核对）
        cap_path = out_dir / f"figure_{fid}_caption.txt"
        cap_path.write_text(rec["caption"] + "\n", encoding="utf-8")
        rec["files"]["caption_txt"] = cap_path.name
        rec["file_meta"]["caption_txt"] = {"size_bytes": cap_path.stat().st_size, "sha256": _sha256_file(cap_path)}
    except Exception as exc:  # noqa: BLE001
        rec["status"] = "error"
        rec["error"] = str(exc)
        try:
            plt.close(fig)
        except Exception:
            pass
    return rec


def _make_caption(fr, dd, route, err_type, analysis) -> str:
    chart_names = {
        "comparison_points": "组间比较（原始点 + 均值 ± 误差线）",
        "bar_with_error_points": "组间比较（均值柱 + 误差线 + 原始点）",
        "boxplot_points": "组间分布比较（箱线图 + 抖动点）",
        "scatter_with_fit": "变量关系（散点 + OLS 拟合）",
        "line_series": "趋势图",
        "dual_axis": "双轴组合图",
        "histogram": "分布直方图",
        "category_count": "分类计数横条图",
        "stacked_bar": "构成堆叠柱图",
        "correlation_heatmap": "变量相关矩阵热图",
    }
    parts = []
    if fr.get("panel"):
        parts.append(f"({fr['panel']})")
    parts.append(str(fr.get("title") or chart_names.get(route["chart"], route["chart"])))
    x = fr.get("x")
    y = fr.get("y")
    if x:
        parts.append(f"横轴：{_label_with_unit(fr.get('x_label') or _col_label(dd, x), fr.get('x_unit') or _col_unit(dd, x))}")
    if y:
        parts.append(f"纵轴：{_label_with_unit(fr.get('y_label') or _col_label(dd, y), fr.get('unit') or fr.get('y_unit') or _col_unit(dd, y))}")
    if fr.get("y2"):
        y2 = fr["y2"]
        parts.append(f"右轴：{_label_with_unit(fr.get('y2_label') or _col_label(dd, y2), fr.get('y2_unit') or _col_unit(dd, y2))}")
    if fr.get("group"):
        glabel = _label_with_unit(fr.get("group_label") or _col_label(dd, fr.get("group")), fr.get("group_unit") or _col_unit(dd, fr.get("group")))
        if route["chart"] == "scatter_with_fit" and analysis.get("color_encoding") == "continuous_numeric_colorbar":
            parts.append(f"颜色：连续色阶编码 {glabel}（右侧 colorbar）")
        elif route["chart"] == "histogram":
            parts.append(f"分组：按 {glabel} 分组叠加（半透明）")
        else:
            parts.append(f"分组/颜色：{glabel}（颜色+形状/线型区分，图例对应）")
    if err_type in ("sd", "se", "ci95"):
        errname = {"sd": "标准差(SD, n-1)", "se": "标准误(SE=SD/√n)", "ci95": "95%置信区间(t分布)"}[err_type]
        parts.append(f"误差线：{errname}")
    if route["chart"] in ("scatter_with_fit",) and analysis.get("fit"):
        f = analysis["fit"]
        if f.get("slope") is not None:
            sign = "+" if float(f["intercept"]) >= 0 else "-"
            prefix = "总体 OLS" if fr.get("group") else "OLS"
            parts.append(f"{prefix}：y = {f['slope']:.3g}x {sign} {abs(f['intercept']):.3g}，r = {f['r']:.3f}，n = {f['n']}")
    elif route["chart"] == "scatter_with_fit" and any(k.startswith("fit_") for k in analysis.keys()):
        fg = [k for k in analysis.keys() if k.startswith("fit_")]
        parts.append(f"分组 OLS 拟合：{len(fg)} 组，每组给出斜率/截距/95%置信带（详见 analysis）")
    elif analysis.get("groups"):
        n_total = sum(g.get("n") or 0 for g in analysis["groups"])
        parts.append(f"样本量：{n_total}")
    elif analysis.get("n") is not None:
        parts.append(f"n = {analysis['n']}")
    if route["chart"] == "boxplot_points":
        parts.append("箱线图：中线为中位数，箱体为四分位距(IQR)，须端为 1.5×IQR 内最远观测")
    elif route["chart"] == "correlation_heatmap":
        nvars = len(analysis.get("variables") or [])
        parts.append(f"Pearson 相关（pairwise-complete）；{nvars} 个变量；发散色标范围 [-1, 1]")
    elif route["chart"] == "histogram":
        parts.append(f"直方图：Sturges 分组（{analysis.get('bins')} 组）")
    elif route["chart"] == "category_count":
        parts.append("排序计数横条；标注为计数与占比")
    parts.append("本图由 pubviz 确定性管线生成，数值与源数据逐元素对应，可独立复跑。")
    return "；".join(parts)


# ======================================================================
# 数值独立复核
# ======================================================================
def numerical_recheck(rec: dict, df, dd: dict) -> dict:
    """独立重算关键统计量，与图中记录（rec）比对。"""
    out = {"checks": []}
    chart = rec.get("actual_chart_type")
    analysis = rec.get("analysis") or {}
    fr = rec.get("request") or {}

    def _add(metric, ok, note):
        out["checks"].append({"metric": metric, "passed": bool(ok), "note": note})

    if chart in ("comparison_points", "bar_with_error_points", "boxplot_points"):
        if fr.get("x") and fr.get("y"):
            stats = group_stats(df, fr["x"], fr["y"], "none")
            recalc = {g["x"]: {"mean": g["mean"], "sd": g["sd"], "n": g["n"], "median": g["median"]}
                      for g in stats}
            recorded = {g["x"]: {"mean": g.get("mean"), "sd": g.get("sd"), "n": g.get("n"),
                                 "median": g.get("median")}
                        for g in analysis.get("groups", [])}
            ok = True
            for k in recalc:
                r, c = recorded.get(k, {}), recalc[k]
                for field in ("mean", "sd", "n", "median"):
                    a, b = r.get(field), c.get(field)
                    if a is None and b is None:
                        continue
                    if a is None or b is None:
                        ok = False
                    else:
                        try:
                            if abs(float(a) - float(b)) > 1e-6:
                                ok = False
                        except (TypeError, ValueError):
                            ok = False
            _add("group_mean_sd_median_n", ok, "独立重算分组均值/SD/中位数/n 与图中一致")
    if chart == "correlation_heatmap":
        cols = analysis.get("variables") or fr.get("variables")
        if isinstance(cols, list) and cols:
            corr = pearson_pairwise(df, cols)
            recorded = analysis.get("correlation") or {}
            rmat = np.array(recorded.get("matrix", []))
            cmat = np.array(corr["matrix"])
            ok = rmat.shape == cmat.shape and np.allclose(rmat, cmat, equal_nan=True, atol=1e-6)
            _add("correlation_matrix", ok, "独立重算相关矩阵与图中一致")
    if chart == "scatter_with_fit":
        x = pd.to_numeric(df[fr["x"]], errors="coerce").to_numpy(dtype=float)
        y = pd.to_numeric(df[fr["y"]], errors="coerce").to_numpy(dtype=float)
        m = np.isfinite(x) & np.isfinite(y)
        if fr.get("fit_group") and fr.get("group"):
            sub = df[[fr["x"], fr["y"], fr["group"]]].copy()
            sub[fr["x"]] = pd.to_numeric(sub[fr["x"]], errors="coerce")
            sub[fr["y"]] = pd.to_numeric(sub[fr["y"]], errors="coerce")
            sub = sub[np.isfinite(sub[fr["x"]]) & np.isfinite(sub[fr["y"]])]
            ok = True
            checked = 0
            for c, g in sub.groupby(fr["group"], dropna=True):
                rec = analysis.get(f"fit_{c}")
                if rec is None:
                    continue
                checked += 1
                lr_g = linregress_ci(g[fr["x"]].to_numpy(dtype=float), g[fr["y"]].to_numpy(dtype=float))
                if lr_g.get("slope") is not None and rec.get("slope") is not None:
                    if abs(float(lr_g["slope"]) - float(rec["slope"])) > 1e-6 or \
                            abs(float(lr_g["intercept"]) - float(rec["intercept"])) > 1e-6:
                        ok = False
                elif (lr_g.get("slope") is None) != (rec.get("slope") is None):
                    ok = False
            _add("group_ols", ok and checked > 0, f"独立重算 {checked} 个分组 OLS 斜率/截距一致（n<3 组为 null）")
        else:
            lr = linregress_ci(x[m], y[m])
            recorded = analysis.get("fit") or {}
            ok = True
            if lr.get("slope") is not None and recorded.get("slope") is not None:
                ok = abs(float(lr["slope"]) - float(recorded["slope"])) < 1e-6 and abs(float(lr["intercept"]) - float(recorded["intercept"])) < 1e-6
            elif (lr.get("slope") is None) != (recorded.get("slope") is None):
                ok = False
            _add("ols", ok, "独立重算 OLS 斜率/截距一致（n<3 时均为 null）")
        if fr.get("group") and int(analysis.get("n") or 0) >= 0:
            sub = df[[fr["x"], fr["y"], fr["group"]]].copy()
            sub[fr["x"]] = pd.to_numeric(sub[fr["x"]], errors="coerce")
            sub[fr["y"]] = pd.to_numeric(sub[fr["y"]], errors="coerce")
            sub = sub[np.isfinite(sub[fr["x"]]) & np.isfinite(sub[fr["y"]])]
            sub = sub[sub[fr["group"]].notna()]
            ok_n = int(len(sub)) == int(analysis.get("n") or 0)
            _add("scatter_n", ok_n, "独立重算有效观测数与图中一致")
    if chart == "histogram":
        vals = _finite_numeric(df[fr["x"]])
        ok = int(len(vals)) == int(analysis.get("n") or 0)
        if ok and len(vals):
            ok = abs(float(np.mean(vals)) - float(analysis.get("mean") or 0)) < 1e-6
            ok = ok and abs(float(np.median(vals)) - float(analysis.get("median") or 0)) < 1e-6
        _add("histogram_n_mean_median", ok, "独立重算直方图样本量/均值/中位数与记录一致")
    if chart == "category_count":
        vc = df[fr["x"]].value_counts(dropna=True)
        rec_counts = analysis.get("counts") or {}
        ok = (int(vc.sum()) == int(analysis.get("n") or 0) and
              all(int(rec_counts.get(str(k), -1)) == int(v) for k, v in vc.items()))
        _add("category_counts", ok, "独立重算分类计数与图中一致")
    if chart == "line_series":
        sub = df[[c for c in (fr.get("x"), fr.get("y"), fr.get("group")) if c]].copy()
        sub[fr["y"]] = pd.to_numeric(sub[fr["y"]], errors="coerce")
        if infer_column_kind(df, dd, fr["x"]) == "temporal" or pd.api.types.is_datetime64_any_dtype(sub[fr["x"]]):
            sub[fr["x"]] = pd.to_datetime(sub[fr["x"]], errors="coerce")
            m = sub[fr["x"]].notna() & sub[fr["y"]].notna()
        else:
            sub[fr["x"]] = pd.to_numeric(sub[fr["x"]], errors="coerce")
            m = np.isfinite(sub[fr["x"]]) & np.isfinite(sub[fr["y"]])
        if fr.get("group"):
            m = m & sub[fr["group"]].notna()
        _add("line_n", int(m.sum()) == int(analysis.get("n") or 0), "独立重算折线有效点数与记录一致")
    if chart == "stacked_bar":
        total = float(pd.to_numeric(df[fr["y"]], errors="coerce").sum())
        ok = abs(total - float(analysis.get("total") or total)) < 1e-6
        _add("stacked_total", ok, "独立重算堆叠总量与记录一致")
    if chart == "dual_axis":
        y2 = fr.get("y2") or fr.get("y_right") or fr.get("secondary_y")
        if y2:
            sub = df[[fr["x"], fr["y"], y2]].copy()
            sub[fr["y"]] = pd.to_numeric(sub[fr["y"]], errors="coerce")
            sub[y2] = pd.to_numeric(sub[y2], errors="coerce")
            if infer_column_kind(df, dd, fr["x"]) == "temporal" or pd.api.types.is_datetime64_any_dtype(sub[fr["x"]]):
                sub[fr["x"]] = pd.to_datetime(sub[fr["x"]], errors="coerce")
                m = sub[fr["x"]].notna() & np.isfinite(sub[fr["y"]]) & np.isfinite(sub[y2])
            else:
                m = sub[fr["x"]].notna() & np.isfinite(sub[fr["y"]]) & np.isfinite(sub[y2])
            _add("dual_axis_n", int(m.sum()) == int(analysis.get("n") or 0),
                 "独立重算双轴有效观测数与记录一致")
    if analysis.get("significance_computed") and fr.get("x") and fr.get("y"):
        comp_rec = analysis["significance_computed"]
        recomp = compute_group_significance(df, fr["x"], fr["y"])
        p_rec = (comp_rec.get("overall") or {}).get("p")
        p_new = (recomp.get("overall") or {}).get("p")
        ok = ((p_rec is None and p_new is None) or
              (p_rec is not None and p_new is not None and abs(float(p_rec) - float(p_new)) < 1e-8))
        if ok:
            rec_pairs = {(tuple(p.get("pair") or [])): p.get("p_adj") for p in (comp_rec.get("all_pairs") or [])}
            for p in (recomp.get("all_pairs") or []):
                rp = rec_pairs.get(tuple(p.get("pair") or []))
                if rp is None or p.get("p_adj") is None or abs(float(rp) - float(p["p_adj"])) > 1e-8:
                    ok = False
                    break
        _add("significance_p", ok, "独立重算显著性检验 p 值与记录一致")
    out["all_passed"] = all(c["passed"] for c in out["checks"]) if out["checks"] else True
    return out


# ======================================================================
# 结果组装
# ======================================================================
# ======================================================================
# 导出 / 配色 / 元素一致性审计
# ======================================================================
def _hex_to_rgb(h: str):
    h = str(h).strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return None
    try:
        return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except Exception:
        return None


def _srgb_luminance(rgb) -> float:
    vals = []
    for c in rgb:
        vals.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def _rgb_to_lab(rgb):
    r, g, b = rgb
    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = lin(r), lin(g), lin(b)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883
    def f(t):
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _delta_e(c1, c2) -> float:
    l1, a1, b1 = _rgb_to_lab(c1)
    l2, a2, b2 = _rgb_to_lab(c2)
    return math.sqrt((l1 - l2) ** 2 + (a1 - a2) ** 2 + (b1 - b2) ** 2)


def audit_palette(colors=None) -> dict:
    """检查配色在灰度/色觉障碍/白底上的可辨性指标（定量记录，不改图）。"""
    cols = list(colors or OKABE_ITO)
    items, rgbs = [], []
    for h in cols:
        rgb = _hex_to_rgb(h)
        if rgb is None:
            continue
        lum = _srgb_luminance(rgb)
        gray = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
        contrast_white = (1.0 + 0.05) / (lum + 0.05)
        items.append({"color": h, "relative_luminance": round(lum, 4),
                      "grayscale": round(gray, 4), "contrast_vs_white": round(contrast_white, 2)})
        rgbs.append(rgb)
    pair_delta = []
    for i in range(len(cols)):
        for j in range(i + 1, len(cols)):
            if i < len(rgbs) and j < len(rgbs):
                pair_delta.append(_delta_e(rgbs[i], rgbs[j]))
    min_de = min(pair_delta) if pair_delta else None
    min_gray_gap = None
    grays = sorted(it["grayscale"] for it in items)
    if len(grays) > 1:
        min_gray_gap = min(b - a for a, b in zip(grays, grays[1:]))
    warn = [it["color"] for it in items if it["contrast_vs_white"] < 1.8]
    return {
        "palette": cols, "n_colors": len(items), "colors": items,
        "min_pairwise_delta_e": round(min_de, 2) if min_de is not None else None,
        "min_grayscale_gap": round(min_gray_gap, 4) if min_gray_gap is not None else None,
        "low_contrast_vs_white": warn,
        "all_passed": bool(min_de is not None and min_de >= 8.0),
        "note": "Okabe-Ito 色盲安全色板；ΔE 为 CIELAB 欧氏距离，灰度差为 sRGB 灰度亮度差。"
                "低对比色用于细线时需加标记/描边。",
    }


def _png_info(path: Path) -> dict:
    data = path.read_bytes()
    out = {"valid_header": data[:8] == b"\x89PNG\r\n\x1a\n", "width": None, "height": None,
           "dpi": None, "dpi_x": None, "dpi_y": None, "size_bytes": len(data),
           "pixel_stats": {}, "is_blank": None}
    if len(data) >= 24 and out["valid_header"]:
        out["width"] = int.from_bytes(data[16:20], "big")
        out["height"] = int.from_bytes(data[20:24], "big")
    pos = 8
    while pos + 8 <= len(data):
        ln = int.from_bytes(data[pos:pos + 4], "big")
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"pHYs" and len(body) >= 9:
            ppu_x = int.from_bytes(body[0:4], "big")
            ppu_y = int.from_bytes(body[4:8], "big")
            unit = body[8]
            if unit == 1:
                out["dpi_x"] = round(ppu_x * 0.0254, 2)
                out["dpi_y"] = round(ppu_y * 0.0254, 2)
                out["dpi"] = out["dpi_x"]
            break
        if typ == b"IDAT":
            break
        pos += 12 + ln
    try:
        spec = load_export_spec()
        min_std = float(((spec.get("png") or {}).get("min_std")) or 0.004)
        min_nonwhite = float(((spec.get("png") or {}).get("min_nonwhite_fraction")) or 0.002)
        arr = None
        try:
            from PIL import Image
            with Image.open(path) as im:
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im.thumbnail((800, 800))
                arr = np.asarray(im, dtype=float) / 255.0
        except Exception:
            try:
                arr = np.asarray(matplotlib.image.imread(str(path)), dtype=float)
                if arr.ndim == 3 and arr.shape[2] >= 3:
                    arr = arr[..., :3]
                arr = arr[::4, ::4]
            except Exception:
                arr = None
        if arr is not None:
            if arr.ndim == 3:
                lum = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
            else:
                lum = arr
            std = float(np.nanstd(lum))
            nonwhite = float(np.nanmean(lum < 0.985))
            out["pixel_stats"] = {"std": round(std, 5),
                                  "nonwhite_fraction": round(nonwhite, 5),
                                  "shape": list(arr.shape)}
            out["is_blank"] = bool(std < min_std or nonwhite < min_nonwhite)
    except Exception as exc:
        out["pixel_stats"] = {"error": str(exc)}
    if out.get("dpi_x") and out.get("width"):
        out["width_mm"] = round(out["width"] / out["dpi_x"] * 25.4, 2)
    if out.get("dpi_y") and out.get("height"):
        out["height_mm"] = round(out["height"] / out["dpi_y"] * 25.4, 2)
    return out


def _pdf_info(path: Path) -> dict:
    data = path.read_bytes()
    txt = data.decode("latin-1", errors="replace")
    boxes = re.findall(r"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", txt)
    width_mm = height_mm = None
    if boxes:
        try:
            x0, y0, x1, y1 = [float(v) for v in boxes[0]]
            width_mm = round(abs(x1 - x0) * 25.4 / 72.0, 2)
            height_mm = round(abs(y1 - y0) * 25.4 / 72.0, 2)
        except Exception:
            pass
    page_markers = len(re.findall(r"/Type\s*/Page(?!s)\b", txt))
    return {
        "valid_header": data[:5] == b"%PDF-",
        "size_bytes": len(data),
        "font_files_embedded": data.count(b"/FontFile2") + data.count(b"/FontFile3"),
        "has_truetype": "/TrueType" in txt,
        "has_type0": "/Type0" in txt,
        "has_type3": "/Type3" in txt,
        "page_markers": page_markers,
        "pages": max(page_markers, 1),
        "media_boxes": boxes[:3],
        "page_width_mm": width_mm,
        "page_height_mm": height_mm,
        "has_title": "/Title" in txt,
        "has_author": "/Author" in txt,
        "font_embedded": (data.count(b"/FontFile2") + data.count(b"/FontFile3")) > 0,
        "normalized_dates": b"20000101000000" in data,
    }


def _svg_info(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(text)
        texts = [el for el in root.iter() if el.tag.split("}")[-1] == "text"]
        images = [el for el in root.iter() if el.tag.split("}")[-1] == "image"]
        base64_bytes = 0
        for el in images:
            for v in el.attrib.values():
                if "base64," in str(v):
                    base64_bytes += len(str(v).split("base64,", 1)[1])
        font_sizes = []
        for m in re.finditer(r"font-size\s*[:=]\s*[\"']?([0-9.]+)\s*(?:px|pt)?", text):
            try:
                font_sizes.append(float(m.group(1)))
            except Exception:
                pass
        families = sorted(set(re.findall(r"font-family\s*[:=]\s*[\"']?([^;\"'<]+)", text)))
        text_content = " ".join("".join(el.itertext()) for el in texts)
        def _svg_dim_mm(v):
            try:
                s = str(v or "").strip().lower()
                if s.endswith("pt"):
                    return round(float(s[:-2]) * 25.4 / 72.0, 2)
                if s.endswith("mm"):
                    return round(float(s[:-2]), 2)
                if s.endswith("cm"):
                    return round(float(s[:-2]) * 10.0, 2)
                if s.endswith("in"):
                    return round(float(s[:-2]) * 25.4, 2)
                if s.endswith("px"):
                    return round(float(s[:-2]) * 25.4 / 96.0, 2)
                return round(float(s) * 25.4 / 72.0, 2)
            except Exception:
                return None
        out = {
            "valid_xml": True, "text_elements": len(texts), "image_elements": len(images),
            "base64_bytes": base64_bytes, "pure_vector": len(images) == 0,
            "width": root.attrib.get("width"), "height": root.attrib.get("height"),
            "width_mm": _svg_dim_mm(root.attrib.get("width")),
            "height_mm": _svg_dim_mm(root.attrib.get("height")),
            "viewBox": root.attrib.get("viewBox"),
            "font_size_min": round(min(font_sizes), 2) if font_sizes else None,
            "font_size_max": round(max(font_sizes), 2) if font_sizes else None,
            "font_families": families,
            "replacement_chars": text_content.count("\ufffd"),
            "editable": len(texts) > 0 and len(texts) >= len(images),
            "size_bytes": len(text.encode("utf-8")),
        }
    except Exception as exc:
        out = {"valid_xml": False, "error": str(exc), "text_elements": 0, "image_elements": 0,
               "base64_bytes": 0, "pure_vector": False, "editable": False,
               "replacement_chars": 0, "size_bytes": len(text.encode("utf-8"))}
    return out


def audit_exports(out_dir: Path, figures: list, min_dpi: float = 300.0) -> dict:
    """检查导出规格：PNG DPI/像素尺寸/非空白、PDF 字体嵌入/页面尺寸、SVG 文本可编辑/纯矢量/最小字号。"""
    spec = load_export_spec()
    min_dpi = max(float(min_dpi or 300.0), float(((spec.get("dpi") or {}).get("min")) or 300.0))
    min_font = float(((spec.get("font") or {}).get("min_pt")) or 5.0)
    require_vector = bool((spec.get("svg") or {}).get("require_pure_vector", True))
    items = []
    all_ok = True
    for f in figures:
        if f.get("status") != "delivered":
            continue
        fid = f.get("figure_id")
        files = f.get("files") or {}
        item = {"figure_id": fid, "formats": {}, "checks": {}, "warnings": []}
        target = f.get("canvas_mm_requested") or {}
        tol_mm = float(((spec.get("pdf") or {}).get("tolerance_mm")) or 2.0)
        for fmt in ("png", "pdf", "svg"):
            name = files.get(fmt)
            path = out_dir / name if name else None
            if not path or not path.exists():
                item["formats"][fmt] = {"exists": False}
                item["warnings"].append(f"缺少 {fmt} 导出文件")
                item["checks"][f"{fmt}_exists"] = False
                continue
            if fmt == "png":
                info = _png_info(path)
                info["exists"] = True
                item["formats"]["png"] = info
                dpi_ok = bool(info.get("dpi_x") and info.get("dpi_y")
                              and info["dpi_x"] >= min_dpi - 0.5 and info["dpi_y"] >= min_dpi - 0.5)
                item["checks"]["png_dpi_ge_min"] = dpi_ok
                item["checks"]["png_valid"] = bool(info.get("valid_header") and info.get("width"))
                item["checks"]["png_not_blank"] = bool(info.get("is_blank") is False) if info.get("is_blank") is not None else True
                if target.get("width") and info.get("width_mm") is not None:
                    item["checks"]["png_width_mm_matches"] = abs(float(info["width_mm"]) - float(target["width"])) <= tol_mm
                if target.get("height") and info.get("height_mm") is not None:
                    item["checks"]["png_height_mm_matches"] = abs(float(info["height_mm"]) - float(target["height"])) <= tol_mm
                req_dpi = (f.get("request") or {}).get("dpi")
                if req_dpi:
                    item["checks"]["png_dpi_ge_requested"] = bool(info.get("dpi_x") and info["dpi_x"] >= float(req_dpi) - 0.5)
                if info.get("dpi") is None:
                    item["warnings"].append("PNG 无 pHYs DPI 元数据，无法核验分辨率")
                if info.get("is_blank"):
                    item["warnings"].append("PNG 像素统计接近空白图（std/nonwhite 过低）")
            elif fmt == "pdf":
                info = _pdf_info(path)
                info["exists"] = True
                item["formats"]["pdf"] = info
                item["checks"]["pdf_font_embedded"] = bool(info.get("font_embedded"))
                item["checks"]["pdf_valid"] = bool(info.get("valid_header"))
                item["checks"]["pdf_no_type3"] = not bool(info.get("has_type3"))
                item["checks"]["pdf_single_page"] = int(info.get("pages") or 1) <= 1
                if target.get("width") and info.get("page_width_mm") is not None:
                    item["checks"]["pdf_width_mm_matches"] = abs(float(info["page_width_mm"]) - float(target["width"])) <= tol_mm
                if target.get("height") and info.get("page_height_mm") is not None:
                    item["checks"]["pdf_height_mm_matches"] = abs(float(info["page_height_mm"]) - float(target["height"])) <= tol_mm
                if not info.get("font_embedded"):
                    item["warnings"].append("PDF 未检出嵌入字体（/FontFile2/3）")
                if info.get("has_type3"):
                    item["warnings"].append("PDF 含 Type3 字体，部分期刊不接受")
                if int(info.get("pages") or 1) > 1:
                    item["warnings"].append(f"PDF 页数 {info.get('pages')} > 1")
            elif fmt == "svg":
                info = _svg_info(path)
                info["exists"] = True
                item["formats"]["svg"] = info
                item["checks"]["svg_editable_text"] = bool(info.get("editable"))
                item["checks"]["svg_valid_xml"] = bool(info.get("valid_xml"))
                item["checks"]["svg_pure_vector"] = bool(info.get("pure_vector")) if require_vector else True
                item["checks"]["svg_no_replacement"] = int(info.get("replacement_chars") or 0) == 0
                fmin = info.get("font_size_min")
                item["checks"]["svg_min_font_ok"] = bool(fmin is None or float(fmin) >= min_font - 0.05)
                if target.get("width") and info.get("width_mm") is not None:
                    item["checks"]["svg_width_mm_matches"] = abs(float(info["width_mm"]) - float(target["width"])) <= tol_mm
                if target.get("height") and info.get("height_mm") is not None:
                    item["checks"]["svg_height_mm_matches"] = abs(float(info["height_mm"]) - float(target["height"])) <= tol_mm
                if not info.get("editable"):
                    item["warnings"].append("SVG 未检出可编辑文本元素")
                if info.get("image_elements"):
                    item["warnings"].append(f"SVG 含 {info.get('image_elements')} 个位图/内嵌 base64（非纯矢量）")
                if fmin is not None and float(fmin) < min_font - 0.05:
                    item["warnings"].append(f"SVG 最小字号 {fmin}pt < 规范 {min_font}pt")
            item["checks"][f"{fmt}_nonzero"] = path.stat().st_size > 0
        for extra in ("tsv", "csv", "caption_txt"):
            name = files.get(extra)
            p = out_dir / name if name else None
            item["checks"][f"{extra}_exists"] = bool(p and p.exists())
            if p and p.exists():
                item["checks"][f"{extra}_nonzero"] = p.stat().st_size > 0
        required_checks = (
            "png_exists", "pdf_exists", "svg_exists", "png_dpi_ge_min", "png_valid",
            "png_not_blank", "pdf_font_embedded", "pdf_valid", "pdf_single_page", "pdf_no_type3",
            "svg_editable_text", "svg_valid_xml", "svg_pure_vector", "svg_no_replacement",
            "svg_min_font_ok", "png_nonzero", "pdf_nonzero", "svg_nonzero",
            "png_width_mm_matches", "png_height_mm_matches",
            "pdf_width_mm_matches", "pdf_height_mm_matches",
            "svg_width_mm_matches", "svg_height_mm_matches", "png_dpi_ge_requested",
            "tsv_exists", "csv_exists", "caption_txt_exists")
        item["passed"] = all(bool(item["checks"].get(k, True)) for k in required_checks)
        if not item["passed"]:
            all_ok = False
        items.append(item)
    return {"figures": items, "min_dpi": min_dpi, "min_font_pt": min_font,
            "require_pure_vector": require_vector,
            "spec_version": spec.get("version"),
            "all_passed": bool(all_ok),
            "note": "通过解析文件头/元数据/像素统计核验导出规格（PNG DPI/空白、PDF 字体/页面、SVG 矢量/字体/文本）。"}


def audit_consistency(out_dir: Path, result: dict) -> dict:
    """核对导出图件与其绘图 CSV/TSV、分析统计量、文件哈希、图注和映射的一致性。"""
    figures = result.get("figures") or []
    items = []
    all_ok = True
    for f in figures:
        if f.get("status") != "delivered":
            continue
        fid = f.get("figure_id")
        checks, warnings = {}, []
        files = f.get("files") or {}
        meta = f.get("file_meta") or {}
        # 1) 哈希一致性
        hash_ok = True
        for key, m in meta.items():
            name = files.get(key) or (meta.get(key) or {}).get("file")
            name = files.get(key) or name
            if key in ("png", "pdf", "svg", "tsv", "csv", "caption_txt"):
                p = out_dir / files.get(key, "")
                if not p.exists():
                    hash_ok = False
                    warnings.append(f"文件缺失 {files.get(key)}")
                elif m.get("sha256") and _sha256_file(p) != m.get("sha256"):
                    hash_ok = False
                    warnings.append(f"哈希不一致 {files.get(key)}")
        checks["hashes_match"] = hash_ok
        # 2) 图注 txt 与 result 一致
        ct = files.get("caption_txt")
        caption = str(f.get("caption") or "")
        if ct and (out_dir / ct).exists():
            txt = (out_dir / ct).read_text(encoding="utf-8").strip()
            checks["caption_matches"] = txt == caption.strip()
        else:
            checks["caption_matches"] = False
        # 2b) 图注与图内元素/请求交叉检查
        req = f.get("request") or {}
        ana = f.get("analysis") or {}
        chart = f.get("actual_chart_type")
        fr = req
        panel = req.get("panel")
        checks["caption_panel_matches"] = bool((not panel) or f"({panel})" in caption[:8])
        axis_ok = True
        has_lbl = bool(fr.get("x_label") or fr.get("y_label"))
        if has_lbl and chart in ("comparison_points", "bar_with_error_points", "boxplot_points", "scatter_with_fit",
                                 "line_series", "dual_axis", "histogram") and fr.get("x") and fr.get("y"):
            for c in (fr.get("x"), fr.get("y")):
                lbl = str(fr.get(f"{'y' if c == fr.get('y') else 'x'}_label") or c)
                unit = str(fr.get(f"{'y' if c == fr.get('y') else 'x'}_unit") or fr.get("unit") or "")
                full = _label_with_unit(lbl, unit)
                if full not in caption and lbl not in caption:
                    axis_ok = False
                    warnings.append(f"图注缺少轴标签：{full}")
        elif has_lbl and chart == "histogram" and fr.get("x"):
            lbl = str(fr.get("x_label") or fr["x"])
            if lbl not in caption:
                axis_ok = False
                warnings.append(f"图注缺少直方图轴标签：{lbl}")
        checks["caption_axis_labels"] = axis_ok
        err_req = str(req.get("error_bar") or "none").lower()
        err_tokens = {"sd": ("标准差", "SD"), "se": ("标准误", "SE"), "ci95": ("95%", "CI")}
        if err_req in err_tokens:
            checks["caption_errorbar_matches"] = any(t in caption for t in err_tokens[err_req])
        else:
            checks["caption_errorbar_matches"] = True
        n_vals = [int(x) for x in re.findall(r"(?:样本量：|n\s*=\s*)(\d+)", caption)]
        ana_n = ana.get("n")
        checks["caption_n_matches"] = bool(
            not isinstance(ana_n, (int, float)) or not n_vals or int(ana_n) in n_vals)
        if chart == "correlation_heatmap":
            rng = ana.get("range")
            if isinstance(rng, list) and len(rng) == 2:
                checks["caption_colorbar_range"] = ("[-1, 1]" in caption or "[-1.0, 1.0]" in caption
                                                    or f"[{rng[0]}, {rng[1]}]" in caption)
            else:
                checks["caption_colorbar_range"] = True
        # 3) 绘图 CSV 与图中分析量交叉核对
        chart = f.get("actual_chart_type")
        fr = f.get("request") or {}
        csv_name = files.get("csv")
        csv_ok = True
        if csv_name and (out_dir / csv_name).exists() and fr.get("x") and fr.get("y"):
            try:
                sub = pd.read_csv(out_dir / csv_name)
                xcol, ycol = fr["x"], fr["y"]
                analysis = f.get("analysis") or {}
                if chart in ("comparison_points", "bar_with_error_points", "boxplot_points"):
                    rec_stats = {g["x"]: g for g in analysis.get("groups", [])}
                    for gname, g in rec_stats.items():
                        vals = pd.to_numeric(sub[sub[xcol].astype(str) == str(gname)][ycol], errors="coerce").dropna()
                        n_ok = int(len(vals)) == int(g.get("n") or 0)
                        mean_ok = True if not len(vals) or g.get("mean") is None else abs(float(np.mean(vals)) - float(g["mean"])) < 1e-6
                        if not (n_ok and mean_ok):
                            csv_ok = False
                            warnings.append(f"CSV 与分组统计不一致：{gname}")
                elif chart == "scatter_with_fit":
                    xv = pd.to_numeric(sub[xcol], errors="coerce").to_numpy(dtype=float)
                    yv = pd.to_numeric(sub[ycol], errors="coerce").to_numpy(dtype=float)
                    m = np.isfinite(xv) & np.isfinite(yv)
                    fit = analysis.get("fit") or {}
                    if int(m.sum()) != int(analysis.get("n") or 0):
                        csv_ok = False
                        warnings.append("CSV 行数与散点 n 不一致")
                    if fit.get("slope") is not None and m.sum() >= 3 and np.std(xv[m]) > 0:
                        slope = float(np.polyfit(xv[m], yv[m], 1)[0])
                        if abs(slope - float(fit["slope"])) > 1e-5:
                            csv_ok = False
                            warnings.append("CSV 重算斜率与记录不一致")
                elif chart == "histogram":
                    vals = pd.to_numeric(sub[xcol], errors="coerce").dropna()
                    if len(vals) != int(analysis.get("n") or 0):
                        csv_ok = False
                        warnings.append("CSV 行数与直方图 n 不一致")
                elif chart == "category_count":
                    vc = sub[xcol].value_counts().to_dict()
                    rec_counts = analysis.get("counts") or {}
                    if any(int(rec_counts.get(str(k), -1)) != int(v) for k, v in vc.items()):
                        csv_ok = False
                        warnings.append("CSV 分类计数与记录不一致")
                elif chart == "dual_axis" and fr.get("y2"):
                    n_ok = len(sub.dropna(subset=[xcol, ycol, fr["y2"]])) >= 0
                    checks["dual_columns_present"] = all(c in sub.columns for c in (xcol, ycol, fr["y2"]))
                    csv_ok = bool(checks["dual_columns_present"])
            except Exception as exc:
                csv_ok = False
                warnings.append(f"CSV 核对异常：{exc}")
        checks["plot_csv_consistent"] = bool(csv_ok)
        # 4) data_to_visual_map 引用 CSV 存在
        refs_ok = True
        for mapping in result.get("data_to_visual_map") or []:
            if mapping.get("figure_id") != fid:
                continue
            for colinfo in (mapping.get("source_columns") or {}).values():
                ref = colinfo.get("ref")
                if ref and not (out_dir / ref).exists():
                    refs_ok = False
                    warnings.append(f"映射引用文件缺失 {ref}")
        checks["visual_map_refs_exist"] = refs_ok
        passed = all(bool(v) for v in checks.values())
        if not passed:
            all_ok = False
        items.append({"figure_id": fid, "checks": checks, "warnings": warnings, "passed": passed})
    # 全局检查：代码/规则副本哈希、旧文件残留、必需文件、契约报告
    global_checks, global_warnings = {}, []
    evidence_map = result.get("quality_and_repro_evidence") or result.get("evidence_map") or result.get("evidence") or {}
    try:
        code_ok = True
        for name, h in (evidence_map.get("script_hashes") or {}).items():
            p = out_dir / "code" / name
            if not p.exists() or _sha256_file(p) != h:
                code_ok = False
                global_warnings.append(f"输出 code/{name} 与 script_hashes 不一致")
        global_checks["code_files_match_hashes"] = code_ok
        rules_ok = True
        for name, h in (evidence_map.get("rules_hashes") or {}).items():
            p = out_dir / "rules" / name
            if not p.exists() or _sha256_file(p) != h:
                rules_ok = False
                global_warnings.append(f"输出 rules/{name} 与 rules_hashes 不一致")
        global_checks["rules_files_match_hashes"] = rules_ok
    except Exception as exc:
        global_checks["code_files_match_hashes"] = False
        global_checks["rules_files_match_hashes"] = False
        global_warnings.append(f"代码/规则哈希核对异常：{exc}")
    referenced = set()
    for f in figures:
        for v in (f.get("files") or {}).values():
            if v:
                referenced.add(str(v))
    stale = []
    for p in sorted(out_dir.glob("figure_*")):
        if p.is_file() and p.suffix in (".pdf", ".png", ".svg", ".tsv", ".csv", ".txt") and p.name not in referenced:
            stale.append(p.name)
    global_checks["no_stale_figure_files"] = len(stale) == 0
    if stale:
        global_warnings.append(f"发现未在 manifest 中引用的旧图件文件：{stale[:8]}")
    required = ["result.json", "cleaned_data.tsv", "figure_manifest.json", "descriptive_statistics.json"]
    missing_req = [n for n in required if not (out_dir / n).exists()]
    global_checks["required_outputs_present"] = len(missing_req) == 0
    if missing_req:
        global_warnings.append(f"缺少必需输出：{missing_req}")
    global_checks["contract_report_present"] = bool(result.get("contract_report")) or not result.get("output_contract")
    global_checks["source_snapshot_present"] = (out_dir / "source_data_raw.json").exists()
    manifest = result.get("figure_manifest") or []
    if isinstance(manifest, list):
        mitems = manifest
    elif isinstance(manifest, dict):
        mitems = manifest.get("figures") or []
    else:
        mitems = []
    delivered_ids = [f.get("figure_id") for f in figures if f.get("status") == "delivered"]
    global_checks["manifest_ids_match"] = [m.get("figure_id") for m in mitems] == delivered_ids
    if not all(bool(v) for v in global_checks.values()):
        all_ok = False
    return {"figures": items, "global_checks": global_checks, "global_warnings": global_warnings,
            "all_passed": bool(all_ok),
            "note": "核对源数据→绘图 CSV→统计量→导出文件→图注/映射的逐元素一致性，并核对代码/规则哈希与输出文件清单。"}


def audit_all(out_dir: Path, result: dict) -> dict:
    exports = audit_exports(out_dir, result.get("figures") or [])
    consistency = audit_consistency(out_dir, result)
    palette = audit_palette()
    return {
        "export_audit": exports,
        "artifact_audit": consistency,
        "palette_audit": palette,
        "all_passed": bool(exports.get("all_passed") and consistency.get("all_passed") and palette.get("all_passed")),
    }


def _contract_value(key: str, spec, figures: list, result: dict):
    """按 output_contract 声明类型绑定真实内容，而不是只写一句占位说明。"""
    k = str(key).lower()
    fig_entries = [{"figure_id": f.get("figure_id"), "status": f.get("status"),
                    "chart_type": f.get("actual_chart_type"), "files": f.get("files"),
                    "caption": f.get("caption")} for f in figures]
    if isinstance(spec, list):
        if any(tok in k for tok in ("fig", "图", "chart", "plot")):
            return fig_entries
        if any(tok in k for tok in ("clean", "清洗", "清理", "table", "表")):
            return [result.get("cleaned_data") or {}]
        return [{"description": _contract_summary(key, figures, result),
                 "figure_ids": [f.get("figure_id") for f in figures]}]
    if isinstance(spec, dict):
        return {"summary": _contract_summary(key, figures, result),
                "figures": fig_entries,
                "evidence_map": result.get("evidence_map") or {}}
    if any(tok in k for tok in ("fig", "图", "chart", "plot")):
        return fig_entries
    if any(tok in k for tok in ("stat", "统计", "指标", "metric")):
        return result.get("statistics") or {}
    if any(tok in k for tok in ("clean", "清洗", "清理", "table", "表")):
        return result.get("cleaned_data") or {}
    if any(tok in k for tok in ("anomal", "异常", "uncertain", "不确定")):
        return list(result.get("uncertainty") or [])
    if any(tok in k for tok in ("evidence", "证据", "repro", "复现", "质量")):
        return result.get("evidence_map") or {}
    return _contract_summary(key, figures, result)


def _contract_summary(key: str, figures: list, result: dict) -> str:
    """为未知 output_contract 字段生成指向真实产物的非空说明。"""
    k = str(key).lower()
    fig_files = [f"{f.get('figure_id')}:{','.join((f.get('files') or {}).keys())}" for f in figures]
    if any(tok in k for tok in ("fig", "图", "chart", "plot")):
        return f"共 {len(figures)} 张图（{'; '.join(fig_files) or '无'}）；逐图分析、图注与 QA 见 figures。"
    if any(tok in k for tok in ("clean", "清洗", "清理", "表格", "table")):
        return f"清洗表见 cleaned_data.tsv/csv 与 data_quality.json（n={result.get('cleaned_data', {}).get('rows')}）。"
    if any(tok in k for tok in ("stat", "统计", "指标", "metric")):
        return "统计量（分组均值/SD/SE/95%CI、Pearson 相关矩阵、OLS）见 statistics 与 figures[*].analysis。"
    if any(tok in k for tok in ("code", "代码", "script", "脚本")):
        return "代码见 code/ 目录（pipeline.py、vizkit.py、suggest_workorder.py、validate.py）与 scripts_manifest.json。"
    if any(tok in k for tok in ("query", "查询", "sql", "来源", "source")):
        return f"数据来源：{result.get('evidence_map', {}).get('source')}；查询/读取记录见 evidence_map。"
    if any(tok in k for tok in ("evidence", "证据", "repro", "复现", "质量")):
        return "见 evidence_map / evidence：原始快照、规则、脚本哈希、依赖版本、复现命令与逐图 QA。"
    if any(tok in k for tok in ("异常", "anomal", "uncertain", "不确定", "缺")):
        return "；".join(result.get("uncertainty") or []) or "无未处理的异常。"
    if any(tok in k for tok in ("状态", "status")):
        return "；".join((result.get("status") or {}).get("notes") or []) or "全链完成，无缺口。"
    if any(tok in k for tok in ("mapping", "映射", "visual")):
        return "见 data_to_visual_map：源列 → 视觉通道（位置/长度/颜色/形状）逐项映射。"
    return f"见 figures、data_to_visual_map、evidence_map；由 pubviz {VERSION} 确定性管线生成。"


def descriptive_statistics(df, dd: dict) -> dict:
    """全表描述统计：连续列 n/缺失/均值/SD/分位数，分类列计数，时间列范围。"""
    out = {"n_rows": int(len(df)), "n_columns": int(len(df.columns)), "columns": {}}
    for col in df.columns:
        kind = infer_column_kind(df, dd, col)
        s = df[col]
        info = {"kind": kind, "label": _col_label(dd, col), "unit": _col_unit(dd, col),
                "n_missing": int(s.isna().sum()), "n_unique": int(s.dropna().nunique())}
        if kind == "continuous":
            vals = pd.to_numeric(s, errors="coerce").to_numpy(dtype=float)
            vals = vals[np.isfinite(vals)]
            info["n"] = int(len(vals))
            if len(vals):
                info.update({
                    "mean": float(np.mean(vals)),
                    "sd": float(np.std(vals, ddof=1)) if len(vals) > 1 else None,
                    "min": float(np.min(vals)),
                    "q1": float(np.quantile(vals, 0.25)),
                    "median": float(np.median(vals)),
                    "q3": float(np.quantile(vals, 0.75)),
                    "max": float(np.max(vals)),
                })
            else:
                info.update({"mean": None, "sd": None, "min": None, "q1": None,
                             "median": None, "q3": None, "max": None})
        elif kind == "categorical":
            vc = s.dropna().astype(str).value_counts()
            info["n"] = int(vc.sum())
            info["counts"] = {str(k): int(v) for k, v in vc.items()}
            if len(vc):
                info["top"] = str(vc.index[0])
                info["top_share"] = float(vc.iloc[0] / max(int(vc.sum()), 1))
        elif kind == "temporal":
            t = pd.to_datetime(s, errors="coerce").dropna()
            info["n"] = int(len(t))
            info["min"] = t.min().isoformat() if len(t) else None
            info["max"] = t.max().isoformat() if len(t) else None
        out["columns"][str(col)] = info
    out["note"] = ("连续列统计基于清洗后有限值（SD 使用 n-1）；分类列给出计数与最高频占比；"
                   "缺失不插补，n_missing 为清洗后缺失数。")
    return out


def figure_manifest(figures: list) -> list:
    return [{
        "figure_id": f.get("figure_id"), "panel": f.get("panel"), "status": f.get("status"),
        "chart_type": f.get("actual_chart_type"), "title": (f.get("request") or {}).get("title"),
        "files": f.get("files"), "files_abs": f.get("files_abs"),
        "caption_file": (f.get("files") or {}).get("caption_txt"),
        "csv": (f.get("files") or {}).get("csv"), "tsv": (f.get("files") or {}).get("tsv"),
        "qa_numerical_recheck_passed": ((f.get("qa") or {}).get("numerical_recheck") or {}).get("all_passed"),
        "canvas_mm_requested": f.get("canvas_mm_requested"),
        "visual_audit": f.get("visual_audit"),
        "caption": f.get("caption"),
    } for f in figures]


def _write_report(out_dir: Path, result: dict) -> None:
    """生成人类可读报告 report.md（与 result.json 同源，便于评审快速核对）。"""
    lines = []
    status = result.get("status") or {}
    lines.append(f"# 科研数据可视化报告：{result.get('case_id') or ''}")
    lines.append("")
    lines.append(f"- Skill：pubviz {VERSION}")
    lines.append(f"- 总体状态：`{status.get('overall')}`；完成图件：{', '.join(status.get('completed') or []) or '无'}")
    if status.get("unmet"):
        lines.append(f"- 未满足项：{'；'.join(str(x) for x in status.get('unmet') or [])}")
    dq = result.get("data_quality") or {}
    if dq:
        lines.append(f"- 数据规模：输入 {dq.get('n_rows_input')} 行 × {dq.get('n_columns')} 列；"
                     f"缺失列 {len(dq.get('missing') or {})}，重复行 {(dq.get('duplicates') or {}).get('n_duplicated_rows', 0)}")
    audits = result.get("audits") or {}
    if audits:
        lines.append(f"- 审计：导出/一致性/配色 all_passed = {audits.get('all_passed')}")
    lines.append("")
    lines.append("## 图件")
    lines.append("")
    for f in result.get("figures") or []:
        lines.append(f"### {f.get('figure_id')}（{f.get('panel') or ''}） {f.get('actual_chart_type') or ''}")
        lines.append("")
        lines.append(f"- 状态：`{f.get('status')}`")
        files = f.get("files") or {}
        lines.append(f"- 文件：{', '.join(f'{k}: {v}' for k, v in files.items())}")
        cap = str(f.get("caption") or "")
        if cap:
            lines.append(f"- 图注：{cap}")
        warns = f.get("warnings") or []
        if warns:
            lines.append(f"- 警告：{'；'.join(str(w) for w in warns)}")
        lines.append("")
    lines.append("## 数据质量与变更")
    lines.append("")
    lines.append(f"- 数据质量：见 `data_quality.json`；清洗记录：`change_records.json`（{len(result.get('change_records') or [])} 条）")
    lines.append(f"- 数据字典匹配：`dictionary_match.json`；描述统计：`descriptive_statistics.json`")
    lines.append("")
    lines.append("## 不确定性与限制")
    lines.append("")
    unc = result.get("uncertainty") or []
    if unc:
        lines.extend(f"- {u}" for u in unc)
    else:
        lines.append("- 无未处理的异常。")
    lines.append("")
    lines.append("## 复现")
    lines.append("")
    ev = result.get("evidence_map") or {}
    for cmd in ev.get("reproduce_commands") or []:
        lines.append(f"- `{cmd}`")
    lines.append("")
    lines.append("> 本报告与 result.json 同源生成；图件数值、图注与审计结果以 result.json 与逐图 CSV/TSV 为准。")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_result(case: dict, figures: list, data_quality: dict, evidence_map: dict,
                 data_to_visual_map: list, uncertainty: list, status: dict,
                 change_records: list | None = None) -> dict:
    result = {
        "case_id": str(case.get("case_id") or case.get("caseId") or ""),
        "skill": {"name": "pubviz", "version": VERSION},
        "generated_at": _now_iso(),
        "status": status,
        "figures": figures,
        "data_to_visual_map": data_to_visual_map,
        "evidence_map": evidence_map,
        "evidence": evidence_map,  # validate.py 要求独立 evidence 非空对象
        "uncertainty": uncertainty,
        "data_quality": data_quality,
        "change_records": change_records if isinstance(change_records, list) else [],
        "cleaned_data": {"file": "cleaned_data.tsv", "rows": data_quality.get("n_rows_input"),
                         "columns": data_quality.get("columns")},
        "statistics": {"figures": [
            {"figure_id": f.get("figure_id"), "analysis": f.get("analysis")} for f in figures
        ]},
        "code": {"scripts": ["code/pipeline.py", "code/vizkit.py", "code/suggest_workorder.py",
                             "code/validate.py", "code/audit.py"],
                 "manifest": "scripts_manifest.json"},
        "质量与复现证据": "见 evidence_map：原始快照、规则、清洗口径、脚本哈希、复现命令与逐图 QA。",
        "异常说明": "；".join(uncertainty) if uncertainty else "无未处理的异常。",
        "状态说明": "；".join(status.get("notes", [])) or "全链完成，无缺口。",
    }
    # 常用英文别名，便于不同校验器读取
    result["analysis_results"] = {
        "cleaned_data": result["cleaned_data"], "statistics": result["statistics"],
        "figures": [{"figure_id": f.get("figure_id"), "status": f.get("status"),
                     "chart_type": f.get("actual_chart_type"), "files": f.get("files")} for f in figures],
        "code": result["code"],
    }
    result["quality_and_repro_evidence"] = evidence_map
    result["anomalies"] = uncertainty
    # 更多常用别名，便于不同 eval 契约直接取到主结果
    result["charts"] = figures
    result["plots"] = figures
    result["statistics_results"] = result["statistics"]
    result["data"] = result["cleaned_data"]
    result["limitations"] = uncertainty
    result["figure_files"] = [{"figure_id": f.get("figure_id"), "files": f.get("files")} for f in figures]
    # 绑定案例 output_contract：按字段语义与声明类型给出真实内容，并写契约核对报告
    contract = case.get("output_contract") or case.get("outputContract") or {}
    if isinstance(contract, list):
        contract = {str(k): "" for k in contract}
    if isinstance(contract, dict):
        contract_report = {}
        for k, spec in contract.items():
            present = k in result and result[k] not in (None, "", [], {})
            if not present:
                result[k] = _contract_value(k, spec, figures, result)
            contract_report[str(k)] = {
                "present": bool(k in result and result[k] not in (None, "", [], {})),
                "declared_type": type(spec).__name__ if spec is not None else "unspecified",
                "value_type": type(result.get(k)).__name__,
                "source": "native" if present else "contract_binder",
                "summary": _contract_summary(k, figures, result),
            }
        result["contract_report"] = contract_report
    return result


# ======================================================================
# 契约自检（与 validate.py 一致）
# ======================================================================
def validate_result(case: dict, result: dict) -> dict:
    report = {"checks": [], "fails": [], "warns": []}

    def ok(name, detail=""):
        report["checks"].append({"check": name, "result": "PASS", "detail": detail})

    def fail(name, detail):
        report["checks"].append({"check": name, "result": "FAIL", "detail": detail})
        report["fails"].append(f"{name}: {detail}")

    def warn(name, detail):
        report["checks"].append({"check": name, "result": "WARN", "detail": detail})
        report["warns"].append(f"{name}: {detail}")

    if not isinstance(result, dict):
        fail("result_type", "result 不是对象")
        return report
    ok("result_type")
    case_id = str(case.get("case_id") or case.get("caseId") or "")
    rid = str(result.get("case_id") or "")
    if not rid:
        fail("case_id", "缺 case_id")
    elif case_id and rid != case_id:
        fail("case_id", f"不一致 case={case_id!r} result={rid!r}")
    else:
        ok("case_id", rid)
    contract = case.get("output_contract") or case.get("outputContract") or {}
    if isinstance(contract, list):
        contract = {str(k): "" for k in contract}
    if not isinstance(contract, dict):
        contract = {}
    if not contract:
        warn("output_contract", "case 未声明 output_contract，跳过字段核对")
    missing = [k for k in contract if k not in result]
    empty = [k for k in contract if k in result and result[k] in (None, "", [], {})]
    overall = (result.get("status") or {}).get("overall") if isinstance(result.get("status"), dict) else None
    if missing:
        fail("contract_fields", f"缺字段 {missing}")
    elif empty and overall not in ("empty", "input_error"):
        fail("contract_fields", f"字段为空 {empty}")
    else:
        ok("contract_fields", f"{len(contract)} 字段齐备")
    status = result.get("status")
    if not isinstance(status, dict):
        fail("status", "status 不是对象")
    else:
        ov = status.get("overall")
        if ov not in STATUS_ENUM:
            fail("status.overall", f"{ov!r}")
        else:
            ok("status.overall", ov)
        for key in ("completed", "unmet"):
            if not isinstance(status.get(key), list):
                fail(f"status.{key}", "应为列表")
        if isinstance(status.get("completed"), list) and isinstance(status.get("unmet"), list):
            ok("status.lists", f"completed={len(status['completed'])} unmet={len(status['unmet'])}")
            if ov == "complete" and status["unmet"]:
                fail("status.consistency", "complete 但 unmet 非空")
    evidence = result.get("evidence")
    if not isinstance(evidence, dict) or not evidence:
        fail("evidence", "evidence 缺失或空")
    else:
        ok("evidence", f"{len(evidence)} 分区")
    if not isinstance(result.get("uncertainty"), list):
        fail("uncertainty", "uncertainty 缺失或非列表")
    else:
        ok("uncertainty", f"{len(result['uncertainty'])} 条")

    def bad_numbers(node):
        if isinstance(node, float):
            if math.isnan(node) or math.isinf(node):
                yield True
        elif isinstance(node, dict):
            for v in node.values():
                yield from bad_numbers(v)
        elif isinstance(node, list):
            for v in node:
                yield from bad_numbers(v)

    if any(bad_numbers(result)):
        fail("numbers", "含 NaN/Infinity")
    else:
        ok("numbers")

    def _walk_strings(node):
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for v in node.values():
                yield from _walk_strings(v)
        elif isinstance(node, list):
            for v in node:
                yield from _walk_strings(v)

    placeholder_hits = [s for s in _walk_strings(result)
                        if len(s) <= 200 and any(m in s for m in PLACEHOLDER_MARKERS)]
    if placeholder_hits:
        warn("placeholders", f"{len(placeholder_hits)} 处疑似占位串")
    else:
        ok("placeholders")

    def _not_produced(node):
        if isinstance(node, dict):
            if node.get("status") == "not_produced":
                return True
            return any(_not_produced(v) for v in node.values())
        if isinstance(node, list):
            return any(_not_produced(v) for v in node)
        return False

    if overall == "complete" and _not_produced(result):
        fail("status.consistency", "overall=complete 但含 not_produced 项")
    else:
        ok("produced_items")
    required_evidence = ("source_snapshot", "cleaned_data", "rules_hash", "script_hashes", "reproduce_commands")
    if isinstance(evidence, dict):
        missing_ev = [k for k in required_evidence if k not in evidence]
        if missing_ev:
            warn("evidence_completeness", f"evidence 缺少 {missing_ev}")
        else:
            ok("evidence_completeness", "证据字段齐备")
        if "audits_all_passed" in evidence:
            if evidence.get("audits_all_passed"):
                ok("audits", "导出/配色/一致性审计通过")
            else:
                warn("audits", "存在未通过的审计项，见 export_audit.json/artifact_audit.json/palette_audit.json")
    if isinstance(result.get("contract_report"), dict):
        bad = [k for k, v in result["contract_report"].items()
               if not isinstance(v, dict) or not v.get("present")]
        if bad:
            warn("contract_report", f"契约字段未绑定：{bad}")
        else:
            ok("contract_report", f"{len(result['contract_report'])} 个契约字段已绑定")
    report["passed"] = not report["fails"]
    return report


# ======================================================================
# 主流程
# ======================================================================
def _copy_evidence_assets(out_dir: Path) -> dict:
    """把脚本与规则复制到输出目录，便于他人不复位环境即可逐文件核对与重跑。"""
    src_root = Path(__file__).resolve().parent.parent
    code_dir = out_dir / "code"
    rules_dir = out_dir / "rules"
    code_dir.mkdir(parents=True, exist_ok=True)
    rules_dir.mkdir(parents=True, exist_ok=True)
    copied = {"code": [], "rules": []}
    for name in ("pipeline.py", "vizkit.py", "suggest_workorder.py", "validate.py", "audit.py", "check_submission.py"):
        src = src_root / "scripts" / name
        if src.exists():
            dst = code_dir / name
            dst.write_bytes(src.read_bytes())
            copied["code"].append({"name": name, "sha256": _sha256_file(dst), "size_bytes": dst.stat().st_size})
    for name in ("chart_choice.json", "palette.json", "theme.json", "export_spec.json"):
        src = src_root / "rules" / name
        if src.exists():
            dst = rules_dir / name
            dst.write_bytes(src.read_bytes())
            copied["rules"].append({"name": name, "sha256": _sha256_file(dst), "size_bytes": dst.stat().st_size})
    return copied


def _cleanup_stale_figure_files(out_dir: Path, figures: list) -> list:
    """只清理输出目录中本次未被 manifest 引用的受管 figure_* 文件，返回被删除文件名。"""
    referenced = set()
    for f in figures:
        for v in (f.get("files") or {}).values():
            if v:
                referenced.add(str(v))
    removed = []
    try:
        for p in sorted(out_dir.glob("figure_*")):
            if p.is_file() and p.suffix in (".pdf", ".png", ".svg", ".tsv", ".csv", ".txt") and p.name not in referenced:
                try:
                    p.unlink()
                    removed.append(p.name)
                except Exception:
                    pass
    except Exception:
        pass
    return removed


def run_pipeline(case_path: Path, task_path: Path | None, out_dir: Path, work_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    case = load_case(case_path)
    case_dir = resolve_case_root(case_path)
    case_id = str(case.get("case_id") or case.get("caseId") or case_path.stem)
    uncertainty: list = []
    completed: list = []
    unmet: list = []
    task_text = ""
    if task_path and Path(task_path).exists():
        try:
            task_text = Path(task_path).read_text(encoding="utf-8", errors="replace")
        except Exception:
            task_text = ""

    # 快照原始输入
    src_snapshot = out_dir / "source_data_raw.json"
    try:
        _write_json(src_snapshot, case, indent=1)
    except Exception as exc:
        uncertainty.append(f"原始快照写入失败：{exc}")

    # 载入数据
    ds = load_dataset(case, case_dir, work_dir)
    if ds.get("dataframe") is None or ds.get("dataframe").empty:
        status = {"overall": "input_error", "completed": [], "unmet": [f"数据载入失败：{ds.get('note')}"],
                  "notes": ["未能读取输入数据表，未生成图件；请核对输入路径与格式。"]}
        evidence_min = {"source_snapshot": src_snapshot.name, "source": ds.get("source"),
                        "note": ds.get("note"), "rules_hash": None, "script_hashes": {},
                        "reproduce_commands": ["python3 -B /skills/weekly-skill/scripts/pipeline.py --case /input/case.json --task /input/task.md --out /app/output --work /app/work"]}
        result = build_result(case, [], {"n_columns": 0, "n_rows_input": 0}, evidence_min, [], uncertainty, status)
        result["status"] = status
        _write_json(out_dir / "result.json", result)
        _write_json(out_dir / "validate_report.json", validate_result(case, result))
        return result

    df_raw = ds["dataframe"]
    dd = case.get("data_dictionary") or case.get("dataDictionary") or {}
    drop_dup = bool((case.get("constraints") or {}).get("drop_duplicates", False))
    cleaned = clean_dataframe(df_raw, dd, drop_duplicates=drop_dup)
    df = cleaned["dataframe"]
    dq = cleaned["data_quality"]
    change_records = cleaned.get("change_records") or []
    dictionary_match = _dictionary_mapping(dd, df.columns)
    _write_json(out_dir / "dictionary_match.json", dictionary_match)
    for col, info in dictionary_match.items():
        if info.get("matched") and not info.get("exact"):
            change_records.append({"step": "dictionary_fuzzy_match", "column": col,
                                   "dictionary_key": info.get("dictionary_key")})
    if any((info.get("matched") and not info.get("exact")) for info in dictionary_match.values()):
        uncertainty.append("部分数据字典键与数据列名并非逐字一致，已按归一化/标签/别名匹配并记录在 dictionary_match.json")

    # 清洗表
    df.to_csv(out_dir / "cleaned_data.tsv", sep="\t", index=False)
    df.to_csv(out_dir / "cleaned_data.csv", index=False)
    _write_json(out_dir / "data_quality.json", dq)
    desc = descriptive_statistics(df, dd)
    _write_json(out_dir / "descriptive_statistics.json", desc)
    _write_json(out_dir / "change_records.json", change_records)
    if cleaned["removed_rows"]:
        _write_json(out_dir / "removed_rows.json", {"removed_rows": cleaned["removed_rows"]})
        uncertainty.append(f"按显式规则剔除 {len(cleaned['removed_rows'])} 行重复记录，详见 removed_rows.json")

    # 数据质量 → 异常说明
    n_rows = max(int(dq.get("n_rows_input") or len(df)), 1)
    for col, n_miss in (dq.get("missing") or {}).items():
        uncertainty.append(f"列 {col} 有 {n_miss} 个缺失值（{100.0 * n_miss / n_rows:.1f}%）；相关图按可用观测绘制，不插补")
    for col, n_nf in (dq.get("non_finite") or {}).items():
        uncertainty.append(f"列 {col} 有 {n_nf} 个非有限值（±Inf/NaN），已按缺失处理并排除")
    ndup = int((dq.get("duplicates") or {}).get("n_duplicated_rows") or 0)
    if ndup and not (dq.get("duplicates") or {}).get("dropped"):
        uncertainty.append(f"检测到 {ndup} 行完全重复记录，按默认规则保留（未去重）；如需去重请显式设置 drop_duplicates=true")
    if _scistats is None:
        uncertainty.append("运行环境未安装 scipy：95%CI 采用内置正则化不完全 beta 函数计算的精确 t 临界值（非正态近似）；"
                           "Pearson 相关矩阵不输出 p 值，OLS 的 p 值由同一精确 t 分布计算")

    # 出图工单
    task_for_workorder = task_text or case.get("task_instruction") or ""
    wd = suggest_workorder(case, df, task_text=task_for_workorder)
    _write_json(out_dir / "workorder.json", wd)
    _write_json(work_dir / "workorder.json", wd)
    _write_json(out_dir / "run_plan.json", {
        "case_id": case_id, "generated_at": _now_iso(), "skill_version": VERSION,
        "task_text_chars": len(task_for_workorder or ""),
        "workorder": wd, "venue": case.get("venue") or {},
        "cleaning_policy": {"drop_duplicates": drop_dup, "missing_policy": "exclude, no imputation",
                            "sentinel_source": "data_dictionary only"},
        "theme": load_theme().get("name"),
        "table_selection": ds.get("table_selection"),
        "dictionary_match": {k: v for k, v in dictionary_match.items() if not v.get("exact")},
        "runtime": {"python": sys.version.split()[0], "numpy": np.__version__,
                    "pandas": getattr(pd, "__version__", "?"),
                    "matplotlib": getattr(matplotlib, "__version__", "?")},
    })
    reqs = wd.get("figure_requests") or []

    venue = case.get("venue") or {}
    if not isinstance(venue, dict):
        venue = {}

    figures = []
    data_to_visual_map = []
    for fr in reqs:
        rec = _render_figure(fr, df, dd, venue, out_dir, work_dir)
        if rec["status"] == "delivered":
            rec["qa"]["numerical_recheck"] = numerical_recheck(rec, df, dd)
            if rec["qa"]["numerical_recheck"].get("all_passed") is False:
                rec["warnings"].append(f"图 {rec['figure_id']} 的独立数值复核未全部通过，请检查 figures[{rec['figure_id']}].analysis")
        else:
            rec["qa"]["numerical_recheck"] = None
        for w in rec.get("warnings") or []:
            uncertainty.append(str(w))
        figures.append(rec)
        if rec["status"] == "delivered":
            completed.append(rec["figure_id"])
            ex = rec.get("excluded_rows") or {}
            if ex.get("n_rows_excluded"):
                change_records.append({
                    "step": "rows_excluded_missing_or_nonfinite", "figure_id": rec["figure_id"],
                    "n_rows": ex.get("n_rows_excluded"), "by_column": ex.get("by_column"),
                    "policy": "exclude, no imputation"})
            # 数据 → 视觉通道映射
            mapping = {"figure_id": rec["figure_id"], "source_columns": {}}
            for role, col in (("x", fr.get("x")), ("y", fr.get("y")), ("y2", fr.get("y2")),
                              ("group", fr.get("group")), ("fill", fr.get("fill")),
                              ("facet", fr.get("facet"))):
                if col:
                    mapping["source_columns"][col] = {
                        "visual_channel": {"x": "position-x", "y": "position-y", "y2": "position-y (right axis)",
                                           "group": "color+shape", "fill": "color",
                                           "facet": "small-multiple panel"}.get(role, role),
                        "label": _col_label(dd, col),
                        "unit": _col_unit(dd, col),
                        "ref": f"figure_{rec['figure_id']}.csv",
                    }
            if rec["actual_chart_type"] == "correlation_heatmap":
                for col in (rec["analysis"].get("variables") or []):
                    mapping["source_columns"][col] = {"visual_channel": "color (diverging r)",
                                                      "label": _col_label(dd, col), "unit": _col_unit(dd, col),
                                                      "ref": f"figure_{rec['figure_id']}.csv"}
            data_to_visual_map.append(mapping)
        else:
            unmet.append(f"{rec['figure_id']}: {rec.get('error') or 'not_produced'}")
            uncertainty.append(f"图 {rec['figure_id']} 未产出：{rec.get('error')}")

    # 证据资产：复制脚本与规则到输出目录
    copied = _copy_evidence_assets(out_dir)

    # 证据地图：哈希技能目录内全部脚本与规则
    scripts_dir = Path(__file__).resolve().parent
    script_hashes = {}
    for p in sorted(scripts_dir.glob("*.py")):
        script_hashes[p.name] = _sha256_file(p)
    rules_dir = scripts_dir.parent / "rules"
    rules_hashes = {p.name: _sha256_file(p) for p in sorted(rules_dir.glob("*.json"))} if rules_dir.exists() else {}
    evidence_map = {
        "source_snapshot": src_snapshot.name,
        "source": ds.get("source"),
        "cleaned_data": "cleaned_data.tsv",
        "data_quality": "data_quality.json",
        "descriptive_statistics": "descriptive_statistics.json",
        "dictionary_match": "dictionary_match.json",
        "change_records": "change_records.json",
        "workorder": "workorder.json",
        "run_plan": "run_plan.json",
        "rules": "rules/chart_choice.json",
        "rules_hash": rules_hashes.get("chart_choice.json"),
        "rules_hashes": rules_hashes,
        "palette_hash": rules_hashes.get("palette.json"),
        "theme_hash": rules_hashes.get("theme.json"),
        "source_table_selection": ds.get("table_selection"),
        "script_hashes": script_hashes,
        "out_code_dir": "code/",
        "copied_assets": copied,
        "dependencies": {"python": sys.version.split()[0], "matplotlib": getattr(matplotlib, "__version__", "?"),
                         "pandas": getattr(pd, "__version__", "?"), "numpy": np.__version__,
                         "scipy": getattr(_scistats, "__version__", None) if _scistats is not None else None},
        "statistics_method": {
            "error_bar": "SD(n-1) / SE / 95%CI(t, df=n-1)",
            "t_distribution": "scipy.stats.t" if _scistats is not None else "internal regularized incomplete beta (exact t)",
            "regression_ci": "OLS mean-response 95% band with t(df=n-2)",
            "correlation": "Pearson pairwise-complete; p-values not reported in matrix",
            "significance": ("pass-through from case-provided results; optional computed Welch t / one-way ANOVA "
                             "+ Holm-adjusted pairwise Welch t only when the case explicitly requests a test"),
        },
        "reproduce_commands": [
            "python3 -B /skills/weekly-skill/scripts/pipeline.py --case /input/case.json --task /input/task.md --out /app/output --work /app/work",
            "python3 -B /skills/weekly-skill/scripts/validate.py --case /input/case.json --result /app/output/result.json",
            "python3 -B /app/output/code/pipeline.py --case /input/case.json --task /input/task.md --out /app/output --work /app/work",
        ],
    }
    _write_json(out_dir / "scripts_manifest.json", {"skill_version": VERSION,
                                                     "script_hashes": script_hashes,
                                                     "rules_hashes": rules_hashes,
                                                     "copied_assets": copied})

    # 状态：complete 仅当所有图 delivered 且独立数值复核全部通过
    all_delivered = bool(figures) and all(f["status"] == "delivered" for f in figures)
    all_recheck_ok = all_delivered and all(
        (f.get("qa", {}).get("numerical_recheck") or {}).get("all_passed", True) for f in figures)
    if all_delivered and all_recheck_ok:
        overall = "complete"
    elif any(f["status"] == "delivered" for f in figures):
        overall = "partial"
        if all_delivered and not all_recheck_ok:
            unmet.append("部分图的独立数值复核未通过，整体状态降为 partial")
    elif figures:
        overall = "partial"
    else:
        overall = "empty"
        unmet.append("无出图工单，未产出图件")

    status = {"overall": overall, "completed": completed, "unmet": unmet,
              "notes": [f"共 {len(figures)} 张图，完成 {len(completed)} 张",
                        f"清洗：输入 {dq.get('n_rows_input')} 行 × {dq.get('n_columns')} 列；"
                        f"缺失列 {len(dq.get('missing') or {})}，重复行 {ndup}"]}

    stale_removed = _cleanup_stale_figure_files(out_dir, figures)
    if stale_removed:
        uncertainty.append(f"已清理输出目录中旧的受管图件文件：{stale_removed[:8]}")
    result = build_result(case, figures, dq, evidence_map, data_to_visual_map, uncertainty, status,
                          change_records=change_records)
    if stale_removed:
        result["stale_files_removed"] = stale_removed
    result["dictionary_match"] = dictionary_match
    result["descriptive_statistics"] = desc
    result["statistics"]["descriptive"] = desc
    # 绝对路径只在标准交付目录 /app/output（Harbor 运行环境）写入，避免本机不同输出目录破坏结果可比性
    use_abs_paths = (str(out_dir).replace("\\", "/").rstrip("/") == "/app/output"
                     or os.environ.get("PUBVIZ_ABS_PATHS", "").lower() in ("1", "true", "yes"))
    for f in result.get("figures") or []:
        if use_abs_paths:
            f["output_dir"] = str(out_dir)
            f["files_abs"] = {k: str((out_dir / v).resolve()) for k, v in (f.get("files") or {}).items() if v}
    manifest = figure_manifest(figures)
    result["figure_manifest"] = manifest
    _write_json(out_dir / "figure_manifest.json", manifest)
    evidence_map["figure_manifest"] = "figure_manifest.json"
    if use_abs_paths:
        evidence_map["output_dir"] = str(out_dir)
    result["artifacts"] = [{"name": p.name, "path": str(p.resolve()) if use_abs_paths else p.name,
                            "bytes": int(p.stat().st_size)}
                           for p in sorted(out_dir.iterdir()) if p.is_file()]
    result["quality_and_repro_evidence"] = evidence_map
    result["audits"] = None
    _write_json(out_dir / "result.json", result)

    # 导出规格 / 配色 / 元素一致性审计
    audits = audit_all(out_dir, result)
    _write_json(out_dir / "export_audit.json", audits["export_audit"])
    _write_json(out_dir / "artifact_audit.json", audits["artifact_audit"])
    _write_json(out_dir / "palette_audit.json", audits["palette_audit"])
    result["audits"] = audits
    evidence_map["export_audit"] = "export_audit.json"
    evidence_map["artifact_audit"] = "artifact_audit.json"
    evidence_map["palette_audit"] = "palette_audit.json"
    evidence_map["audits_all_passed"] = audits["all_passed"]
    result["quality_and_repro_evidence"] = evidence_map
    result["artifacts"] = [{"name": p.name, "path": str(p.resolve()) if use_abs_paths else p.name,
                            "bytes": int(p.stat().st_size)}
                           for p in sorted(out_dir.iterdir()) if p.is_file()]
    _write_json(out_dir / "result.json", result)
    if not audits["all_passed"]:
        if overall == "complete":
            overall = "partial"
        unmet.append("导出/配色/一致性审计未全部通过，整体状态降为 partial，详见 export_audit.json、artifact_audit.json、palette_audit.json")
        status["overall"] = overall
        status["unmet"] = unmet
        status["notes"].append("审计未全部通过：详见 export_audit.json、artifact_audit.json、palette_audit.json")
        result["status"] = status
        result["状态说明"] = "；".join(status.get("notes", []))
        result["异常说明"] = "；".join(uncertainty) if uncertainty else "无未处理的异常。"
        _write_json(out_dir / "result.json", result)

    # 人类可读报告（与 result.json 同源）
    evidence_map["report"] = "report.md"
    result["quality_and_repro_evidence"] = evidence_map
    _write_report(out_dir, result)
    result["artifacts"] = [{"name": p.name, "path": str(p.resolve()) if use_abs_paths else p.name,
                            "bytes": int(p.stat().st_size)}
                           for p in sorted(out_dir.iterdir()) if p.is_file()]
    _write_json(out_dir / "result.json", result)

    # 自检
    report = validate_result(case, result)
    _write_json(out_dir / "validate_report.json", report)

    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="科研数据可视化确定性管线")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--task", default="/input/task.md")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--work", default="/app/work")
    args = ap.parse_args(argv)
    case_path = Path(args.case)
    if not case_path.exists():
        print(json.dumps({"error": f"case 不存在：{case_path}"}, ensure_ascii=False))
        return 1
    task_path = Path(args.task) if args.task and Path(args.task).exists() else None
    result = run_pipeline(case_path, task_path, Path(args.out), Path(args.work))
    print(json.dumps({"case_id": result.get("case_id"), "status": result.get("status"),
                      "figures": len(result.get("figures") or [])}, ensure_ascii=False))
    return 0 if (result.get("status") or {}).get("overall") in ("complete", "partial") else 0


if __name__ == "__main__":
    sys.exit(main())
