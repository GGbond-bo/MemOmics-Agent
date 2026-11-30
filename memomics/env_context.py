#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""环境上下文识别：这条错误发生在**哪**、用什么**语言**、缺**什么包**、上次怎么**处置**。

用户 2026-11-22 的明确要求：错误日志要一眼看出
  · 集群还是本地？   · R 还是 Python？
  · 来自哪个环境？   · 缺哪个包？
  · 上次怎么处理（放弃 / 在某个环境重新装）？
  · 因版本差异导致的错误，单独收纳成简短总结。

本模块只做**推断**：能从错误文本/脚本路径/环境清单里读出来的就填，读不出来留 "-"。
真实值仍以 record_error 显式传参为准（显式 > 推断）。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent

# 处置方式（固定枚举，便于统计）
RESOLUTIONS = {
    "installed": "在该环境装上了",
    "switched_env": "换到另一个环境跑",
    "workaround": "绕过（改写法/换包）",
    "gave_up": "放弃该路径",
    "unfixed": "未修复/待定",
}

# 语言特征
_R_PAT = re.compile(
    r"there is no package called|unable to find an inherited method|"
    r"could not find function|subscript out of bounds|non-numeric argument|"
    r"Error in |ggsave|ggplot|Seurat|BiocManager|DESeq2|"
    # 中文 locale 的 R 报错（本机实测大量出现，原先一条都没识别出来）
    r"错误于|无法分配大小|量度数目不正确|参数没有用|选择了未定义的列|"
    r"没有适用于|程辑包|无法载入|grid\.draw|readBigWig|rtracklayer|"
    r"execute_r|exec\(open\(|addGene|Heatmap|CellChat|monocle|ArchR", re.I)
_PY_PAT = re.compile(r"Traceback \(most recent call last\)|ModuleNotFoundError|"
                     r"ImportError|KeyError|AttributeError|IndexError|ValueError|"
                     r"TypeError|Image size of|pip install|numpy|pandas|anndata|scanpy", re.I)
_SHELL_PAT = re.compile(r"command not found|No such file or directory|Permission denied|"
                        r"exit_code|EXIT=|非零退出|qsub|sbatch|cmd\.exe|bash:", re.I)

# 集群特征
_CLUSTER_PAT = re.compile(
    r"/hwfssz\d*|/jdfsms|SGE|qsub|qstat|sbatch|slurm|PBS|"
    r"remote_cluster|cluster[_-]job|cngb|超算|集群", re.I)

# 缺包
_MISSING_PAT = (
    re.compile(r"there is no package called ['\"]([\w.]+)['\"]", re.I),
    re.compile(r"could not find (?:function )?['\"]?([\w.]+)['\"]?", re.I),
    re.compile(r"No module named ['\"]([\w.]+)['\"]", re.I),
    re.compile(r"there is no package called ([\w.]+)", re.I),
    re.compile(r"PackageNotFoundError[^\n]*?['\"]([\w.]+)['\"]", re.I),
)

# 版本线索
_VERSION_PAT = re.compile(
    r"(?:packageVersion\(['\"]?([\w.]+)|([\w.]+)\s*(?:包)?版本|"
    r"(?:was built under R version|requires R version)|"
    r"\b(v[0-9]+)\b|(?<![\w.])([0-9]+\.[0-9]+(?:\.[0-9]+)?)(?![\w.]))", re.I)


def _home(home: Optional[str] = None) -> Path:
    if home:
        return Path(home)
    env = os.environ.get("MEMOMICS_HOME")
    return Path(env) if env else REPO_ROOT / "memomics_home"


def _load_env_json(home: Path) -> dict:
    """环境清单可能在两处：仓库根（人工维护的 _canonical）与 memomics_home（缓存）。

    实测：memomics_home/environment.json 只有 packages/paths/cached_at 137 字节；
    带 `_canonical`（R 版本、库路径、venv 位置）的是**仓库根**那份。优先取带 canonical 的。
    """
    best: dict = {}
    for p in (home / "environment.json", REPO_ROOT / "environment.json"):
        if not p.is_file():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("_canonical"):
            return d
        best = best or d
    return best


def detect_lang(error_text: str = "", script_path: str = "") -> str:
    """R / Py / shell / other。脚本扩展名优先，其次错误文本特征。"""
    ext = Path(script_path).suffix.lower() if script_path else ""
    if ext in (".r", ".rmd"):
        return "R"
    if ext == ".py":
        return "Py"
    if ext in (".sh", ".bash"):
        return "shell"
    t = error_text or ""
    if _R_PAT.search(t):
        return "R"
    if _PY_PAT.search(t):
        return "Py"
    if _SHELL_PAT.search(t):
        return "shell"
    return "-"


def detect_location(error_text: str = "", script_path: str = "",
                    params_used: str = "") -> str:
    """local / cluster（尽量带集群标识）。"""
    blob = " ".join([error_text or "", script_path or "", params_used or ""])
    if _CLUSTER_PAT.search(blob):
        m = re.search(r"(/hwfssz\d*\S*|cnbg\S*|SGE|slurm)", blob, re.I)
        tag = (m.group(1)[:24] if m else "cluster")
        return f"cluster:{tag}" if tag and tag.lower() != "cluster" else "cluster"
    # 只有能确认时才说 local：有脚本路径（本机路径）或文本明确指向本机。
    # 历史记录多为散文式描述，硬标 local 会让「集群还是本地」这个字段失去意义。
    if script_path and not _CLUSTER_PAT.search(script_path):
        return "local"
    if re.search(r"本机|本地|local(?:ly)?\b", error_text or "", re.I):
        return "local"
    return "-"


def detect_env(lang: str = "", home: Optional[Path] = None) -> str:
    """环境标签：读 environment.json 的 canonical 声明，取对应语言的简短标识。"""
    env = _load_env_json(home or _home())
    canon = (env.get("_canonical") or {}) if isinstance(env, dict) else {}
    if lang == "R":
        r = canon.get("R") or ""
        m = re.search(r"R-?([0-9]+\.[0-9]+\.[0-9]+)", r)
        libs = re.search(r"(R-[0-9.]+)", r.split("库")[-1]) if "库" in r else None
        if m:
            return f"R{m.group(1)}" + (f"@{libs.group(1)}" if libs else "")
    if lang == "Py":
        p = canon.get("python_app") or ""
        m = re.search(r"([\w.\-]+)/\.venv", p)
        return f"venv@{m.group(1)}" if m else "venv"
    return "-"


def detect_missing(error_text: str = "") -> str:
    for pat in _MISSING_PAT:
        m = pat.search(error_text or "")
        if m and m.group(1):
            cand = m.group(1).strip()
            if cand and len(cand) <= 40:
                return cand
    return "-"


def detect_version_note(error_text: str = "") -> str:
    """版本线索摘要（只在明显涉及版本时给，避免把普通数字当版本）。"""
    t = error_text or ""
    if not re.search(r"version|版本|built under|requires R|Seurat ?[45]|v[0-9]+\b",
                     t, re.I):
        return "-"
    bits = []
    m = re.search(r"built under R version ([\d.]+)", t, re.I)
    if m:
        bits.append(f"R 构建版本 {m.group(1)}")
    for m in re.finditer(
            r"\b(Seurat|monocle3|ArchR|pheatmap|ComplexHeatmap|numpy|pandas|anndata|scanpy)"
            r"['\")，,\s]*(?:version|版本)?['\")，,\s]*([\d]+\.[\d]+(?:\.[\d]+)?)",
            t, re.I):
        bits.append(f"{m.group(1)} {m.group(2)}")
    m = re.search(r"([\d]+\.[\d]+(?:\.[\d]+)?)\s*(?:vs|对比|→|->)\s*([\d]+\.[\d]+(?:\.[\d]+)?)", t)
    if m:
        bits.append(f"版本对比 {m.group(1)}→{m.group(2)}")
    m = re.search(r"(v[0-9]+)\s*(?:写法|接口|API)", t, re.I)
    if m:
        bits.append(m.group(1))
    return "；".join(dict.fromkeys(bits))[:80] if bits else "-"


def detect(error_text: str = "", script_path: str = "", params_used: str = "",
           lang: str = "", location: str = "", env: str = "",
           missing_pkg: str = "", version_note: str = "",
           home: Optional[Path] = None) -> Dict[str, str]:
    """显式参数优先，缺的才推断。"""
    lg = lang or detect_lang(error_text, script_path)
    return {
        "lang": lg or "-",
        "location": location or detect_location(error_text, script_path, params_used),
        "env": env or detect_env(lg, home),
        "missing_pkg": missing_pkg or detect_missing(error_text),
        "version_note": version_note or detect_version_note(error_text),
    }


ENV_PROFILE_TEMPLATE = """# 环境档案（{skill}）

> 由 MemOmics 首次记录错误时创建，**不会自动覆盖**；请按实际情况补全。
> 目的：下次报错时能一眼看出「集群还是本地、什么语言、哪个环境、缺什么包、上次怎么处置」。

## 本地
- 语言 / 解释器：
- 主环境路径：
- 关键包与版本：

## 集群
- 集群名 / 登录方式：
- 环境根（如 conda / R library）：
- 作业提交方式（qsub / sbatch / 直跑）：
- 与本地不一致的关键包：

## 版本口径
| 包 | 本机版本 | 集群版本 | 差异导致的现象 | 处置 |
|----|---------|---------|--------------|------|
|    |         |         |              |      |

## 处置约定
- 缺包：优先在**该环境内**安装（记录环境名），不要跨环境混用库路径
- 版本冲突：先确认是哪一侧版本不同，再决定降级还是改写法
- 放弃某路径时，务必在这里写明原因，避免下次重复尝试
"""


def ensure_env_profile(skill_dir: Path, skill_name: str = "") -> Optional[Path]:
    """创建 logs/env_profile.md 模板（已存在则不动）。"""
    logs = Path(skill_dir) / "logs"
    p = logs / "env_profile.md"
    if p.is_file():
        return None
    try:
        logs.mkdir(parents=True, exist_ok=True)
        p.write_text(ENV_PROFILE_TEMPLATE.format(skill=skill_name or Path(skill_dir).name),
                     encoding="utf-8")
        return p
    except OSError:
        return None


if __name__ == "__main__":
    import sys
    sample = sys.argv[1] if len(sys.argv) > 1 else "there is no package called 'MAST'"
    print(json.dumps(detect(sample), ensure_ascii=False, indent=2))
