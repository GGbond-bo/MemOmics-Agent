#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自进化总入口：判定 → 沉淀 → 评审 → 同步 → 检索。

这不是「把更多话写进记忆」，而是一套可审计的经验生命周期：
  · route/sediment 明确为什么沉、沉到哪里；dry_run 全流程零写入。
  · 每条记录带来源/会话/证据；发生过不等于已验证。
  · review 用四步闸门接收 verified/stale/rejected，历史记录只追加不改写。
  · sync 把仍有效的经验派生到技能侧车；失效经验不再注入。
  · run_all 加跨进程锁、原子记账和耗时/错误状态，可重复执行。

沉淀位置跟着「谁来读」走：每轮看的放短卡片，触发技能才看的放技能侧车，
长文与事实放 knowledge/，可复用脚本放 knowledge/scripts/ 并保留验证标记。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Iterator, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ".self_evolve_state.json"
LOCK_FILE = ".self_evolve.lock"
LOCK_STALE_SECONDS = 2 * 3600

KIND_ISSUE = "issue"
KIND_PREFLIGHT = "preflight"
KIND_FIX = "fix"
KIND_USER = "user"
KIND_RULE = "rule"
KIND_FACT = "fact"
KIND_SCRIPT = "script"
KIND_NONE = "none"

KIND_LABEL = {
    KIND_ISSUE: "代码缺陷 → knowledge/incidents.md（留证并修代码）",
    KIND_PREFLIGHT: "环境缺依赖 → 技能 logs/ + EVOLVED.md（候选预检）",
    KIND_FIX: "报错+修法 → 技能 logs/errors.jsonl（先候选，后验证）",
    KIND_USER: "用户偏好 → memories/USER.md 卡片 + knowledge/facts.md 全文",
    KIND_RULE: "领域规则 → knowledge/rules.md",
    KIND_FACT: "事实/参数 → knowledge/facts.md",
    KIND_SCRIPT: "可复用脚本 → knowledge/scripts/<簇>/ + scripts_catalog.json",
    KIND_NONE: "会话临时状态 → 不沉淀",
}

_PKG_MISS = re.compile(
    r"there is no package called|No module named|could not find function|"
    r"PackageNotFoundError|command not found|不是内部或外部命令|未安装|缺包|程辑包", re.I)
_CODE_DEFECT = re.compile(
    r"Traceback \(most recent call last\)|NameError|AttributeError|TypeError|"
    r"KeyError|IndexError|UnboundLocalError|SyntaxError|ImportError|"
    r"File \"[^\"]*\.py\", line \d+|at line \d+ of .*\.py", re.I)
_REPO_PATH = re.compile(r"(memomics|hermes-agent|webui)[/\\][\w./\\-]+\.py", re.I)
_USER_PREF = re.compile(
    r"用户(明确)?(要求|指定|偏好|喜欢|不喜欢|希望|强调)|以后(都|一律)|"
    r"不要再|必须记住|记住这一点|我的习惯|统一用|不要用", re.I)
_RULE = re.compile(
    r"必须|禁止|不得|一律|标准是|口径|优先(级)?|优先用|规则[:：]|约定[:：]|"
    r"阈值|判据|才算|显著|上限|下限|不要超过|至少|至多", re.I)
_FACT = re.compile(r"版本|参数|阈值|默认|路径|地址|端口|等于|=|：\s*\d")
_HAS_FIX = re.compile(r"→|->|修法|修复|改为|改成|改用|workaround|绕过|install\(", re.I)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _home(home: Optional[str] = None) -> Path:
    if home:
        return Path(home)
    env = os.environ.get("MEMOMICS_HOME")
    return Path(env) if env else REPO_ROOT / "memomics_home"


def _short(text: str, limit: int = 160) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s[:limit] + ("…" if len(s) > limit else "")


def _decision(kind: str, text: str, skill: str, script_path: str,
              why: str, confidence: float = 0.8) -> Dict:
    dest = {
        KIND_ISSUE: "knowledge/incidents.md",
        KIND_PREFLIGHT: f"skills/<{skill or '技能'}>/logs/errors.jsonl + EVOLVED.md",
        KIND_FIX: f"skills/<{skill or '技能'}>/logs/errors.jsonl + reviews.jsonl",
        KIND_USER: "memories/USER.md + knowledge/facts.md",
        KIND_RULE: "knowledge/rules.md",
        KIND_FACT: "knowledge/facts.md",
        KIND_SCRIPT: "knowledge/scripts/<簇>/ + scripts_catalog.json",
        KIND_NONE: "（不写盘）",
    }[kind]
    missing = []
    if kind in (KIND_FIX, KIND_PREFLIGHT) and not skill:
        missing.append("skill（未指定时只写全局知识，不产生技能侧车）")
    if kind == KIND_SCRIPT and not script_path:
        missing.append("script_path")
    return {
        "kind": kind, "label": KIND_LABEL[kind], "dest": dest, "why": why,
        "skill": skill, "preview": _short(text, 120),
        "should_sediment": kind != KIND_NONE,
        "confidence": confidence,
        "verification": "candidate" if kind in (KIND_FIX, KIND_PREFLIGHT, KIND_SCRIPT) else "observed",
        "missing": missing,
        "digest": hashlib.sha1(
            f"{kind}|{skill}|{_short(text, 400)}|{script_path}".encode("utf-8")
        ).hexdigest()[:12],
    }


def classify(text: str, *, skill: str = "", has_fix: bool = False,
             script_path: str = "", hint: str = "") -> Dict:
    """只判定不写盘；显式 hint 优先，其余规则可解释。"""
    t = str(text or "").strip()
    if hint in (KIND_ISSUE, KIND_PREFLIGHT, KIND_FIX, KIND_USER, KIND_RULE,
                KIND_FACT, KIND_SCRIPT, KIND_NONE):
        return _decision(hint, t, skill, script_path, "调用方显式指定类别", 1.0)
    if not t and not script_path:
        return _decision(KIND_NONE, t, skill, script_path, "内容为空", 1.0)
    if script_path:
        return _decision(KIND_SCRIPT, t, skill, script_path,
                         "带脚本路径 → 走脚本归簇与验证标记", 0.95)
    if _PKG_MISS.search(t):
        return _decision(KIND_PREFLIGHT, t, skill, script_path,
                         "命中缺依赖特征；先记候选预检，不宣称已经修好", 0.95)
    if _CODE_DEFECT.search(t) and (_REPO_PATH.search(t) or "Traceback" in t):
        return _decision(KIND_ISSUE, t, skill, script_path,
                         "命中异常栈/本仓库代码路径 → 留证并修代码", 0.9)
    if has_fix or _HAS_FIX.search(t):
        if skill:
            return _decision(KIND_FIX, t, skill, script_path,
                             "有修法且归属技能 → 记候选修法，等待四步闸门", 0.9)
        return _decision(KIND_RULE, t, skill, script_path,
                         "有修法但未指定技能 → 先归领域规则", 0.75)
    if _USER_PREF.search(t):
        return _decision(KIND_USER, t, skill, script_path,
                         "命中用户偏好/长期指令 → 常驻卡片 + 外置全文", 0.9)
    if _RULE.search(t):
        return _decision(KIND_RULE, t, skill, script_path, "命中规则/阈值/判据特征", 0.85)
    if _FACT.search(t):
        return _decision(KIND_FACT, t, skill, script_path, "命中事实/参数/路径特征", 0.75)
    return _decision(KIND_NONE, t, skill, script_path,
                     "没有可复用证据 → 会话上下文不固化", 0.9)


def _resolve_skill_dir(skill: str, home: Path) -> Optional[Path]:
    """优先在给定 home 内解析，避免测试/外部 home 误写真实技能。"""
    if not skill:
        return None
    root = home / "skills"
    if root.is_dir():
        direct = root / skill
        if (direct / "SKILL.md").is_file():
            return direct
        matches = sorted(p.parent for p in root.glob(f"*/{skill}/SKILL.md"))
        if len(matches) == 1:
            return matches[0]
    try:
        from memomics.bio_tools.skill_evolution import resolve_skill_dir
        detail = resolve_skill_dir(skill)
        path = Path(detail.get("path") or "")
        # 显式 home 时禁止逃逸到另一个 home。
        if path.is_dir() and (home.resolve() in path.resolve().parents or home.resolve() == REPO_ROOT / "memomics_home"):
            return path
    except Exception:
        pass
    return None


def _file_knowledge(text: str, kind: str, home: Path, source: str,
                    session: str, evidence: str) -> Dict:
    from memomics import knowledge_store as ks
    target = {"rule": "rules", "fact": "facts", "issue": "incidents", "user": "facts"}[kind]
    filed = ks.file_long_entry(
        text, target, home=home,
        metadata={"source": source or "self_evolve", "session": session,
                  "evidence": evidence, "verification": "observed"},
    )
    path = filed.get("file", "") if isinstance(filed, dict) else str(filed or "")
    out = {"path": str(path), "written": bool(filed.get("ok") and path),
           "knowledge_id": filed.get("id", "") if isinstance(filed, dict) else ""}
    if filed.get("ok"):
        out["card"] = ks.pointer_card(text, filed)
        out["created"] = bool(filed.get("created"))
    else:
        out["error"] = filed.get("error", "knowledge write failed")
    return out


def _write_user_card(text: str, filed: Dict, home: Path) -> Dict:
    """通过 MemoryStore 写 USER.md 卡片，复用注入扫描、去重与长度闸门。"""
    card = filed.get("card") or ""
    if not card:
        return {"written": False, "error": "没有可用卡片"}
    card = "[用户偏好] " + card
    try:
        from tools.memory_tool import MemoryStore
        store = MemoryStore(memory_char_limit=6000, user_char_limit=4000,
                            max_entry_chars=300)
        store.load_from_disk()
        actual = store._path_for("user").resolve()
        expected = (home / "memories" / "USER.md").resolve()
        if actual != expected:
            return {"written": False, "memory_path": str(actual),
                    "error": f"记忆目录与 MEMOMICS_HOME 不一致，未写入（期望 {expected}）"}
        result = store.add("user", card)
        return {"written": bool(result.get("success")), "memory_result": result,
                "memory_path": str(actual), "effective": "next_session"}
    except Exception as exc:
        return {"written": False, "error": f"{exc.__class__.__name__}: {exc}"}


def _record_skill_error(kind: str, text: str, skill: str, home: Path,
                        source: str, session: str, evidence: str,
                        maintenance: Optional[Dict] = None) -> Dict:
    from memomics import error_record as er
    sdir = _resolve_skill_dir(skill, home)
    if not sdir:
        return {"written": False, "error": f"技能 {skill or '(空)'} 目录不存在或名称不唯一"}
    rec = er.make_record(
        skill, text, "missing_package" if kind == KIND_PREFLIGHT else "runtime_error",
        fix_applied=text if kind == KIND_FIX else "", session=session,
        source=source or "self_evolve", evidence=evidence, verification="candidate",
        maintenance=maintenance,
    )
    rep = er.record(sdir, rec)
    out = {"written": True, "path": str(sdir / "logs" / er.JSONL),
           "signature": rec["signature"], "is_recurrence": rep["is_recurrence"],
           "verification": "candidate"}
    # 让下一次 skill_view 立即看到，而不是等六小时后的自动同步。
    try:
        from memomics.skill_experience import sync_one_skill
        out["sidecar"] = sync_one_skill(sdir)
    except Exception as exc:
        out["sidecar_error"] = f"{exc.__class__.__name__}: {exc}"
    return out


def sediment(text: str, *, skill: str = "", has_fix: bool = False,
             script_path: str = "", hint: str = "", home: Optional[str] = None,
             dry_run: bool = False, source: str = "agent", session: str = "",
             evidence: str = "", maintenance: Optional[Dict] = None) -> Dict:
    """按判定写盘；全流程幂等，dry_run 零副作用。"""
    d = classify(text, skill=skill, has_fix=has_fix, script_path=script_path, hint=hint)
    d.update({"written": False, "path": "", "source": source or "agent",
              "session": session, "verification": "candidate"})
    if d["kind"] == KIND_NONE:
        return d
    h = _home(home)
    if dry_run:
        d["would_write"] = d["dest"]
        return d
    if d["kind"] == KIND_SCRIPT:
        script = Path(script_path)
        if not script.is_file():
            d["error"] = f"脚本不存在：{script}"
            return d
        try:
            from memomics import script_harvest as sh
            res = sh.harvest(dry_run=False, home=str(h))
            d.update({"written": bool(res.get("ok")), "path": res.get("catalog", ""),
                      "clusters": res.get("clusters"),
                      "verification": "candidate",
                      "note": "脚本已归簇；仅 proven_script 指向的版本会标 verified=true"})
        except Exception as exc:
            d["error"] = f"{exc.__class__.__name__}: {exc}"
        return d

    try:
        if d["kind"] in (KIND_RULE, KIND_FACT, KIND_ISSUE, KIND_USER):
            # 全局知识也保留 Maintenance 块，便于按需复验而非永久冻结易变事实。
            if maintenance:
                from memomics.evolution_maintenance import normalize_maintenance
                maint = normalize_maintenance(maintenance)
                text = (text + "\n\n[maintenance] " +
                        json.dumps(maint, ensure_ascii=False, separators=(",", ":")))
            filed = _file_knowledge(text, d["kind"], h, source, session, evidence)
            d.update(filed)
            if d["kind"] == KIND_USER and filed.get("written"):
                d["memory"] = _write_user_card(text, filed, h)
                d["note"] = "全文在 knowledge/facts.md；USER.md 只写卡片，下个会话进入快照"
        elif d["kind"] in (KIND_FIX, KIND_PREFLIGHT):
            result = _record_skill_error(d["kind"], text, skill, h, source, session, evidence,
                                         maintenance=maintenance)
            d.update(result)
            if not result.get("written") and skill:
                # 技能不存在时不伪造成功；保留全文到 incidents，便于之后补挂技能。
                fallback = _file_knowledge(text, KIND_ISSUE, h, source, session, evidence)
                d["fallback"] = fallback
                d["path"] = fallback.get("path", "")
                d["written"] = bool(fallback.get("written"))
                d["note"] = "技能未定位，已先留证到 incidents；补齐技能后再 sediment 一次"
    except Exception as exc:
        d["error"] = f"{exc.__class__.__name__}: {exc}"
        if not d.get("path"):
            d["written"] = False
    return d


def review_experience(skill: str = "", signature: str = "", verdict: str = "",
                      evidence: str = "", gate: Optional[Dict] = None,
                      source: str = "agent", session: str = "",
                      home: Optional[str] = None,
                      maintenance: Optional[Dict] = None,
                      validation_result: str = "") -> Dict:
    """不给 signature 时返回待评审队列；给了就追加一条生命周期评审。"""
    from memomics import evolution_review as er
    h = _home(home)
    if not signature:
        return er.queue(h)
    sdir = _resolve_skill_dir(skill, h)
    if not sdir:
        return {"ok": False, "error": f"技能 {skill or '(空)'} 目录不存在或名称不唯一"}
    result = er.review(sdir, signature, verdict, evidence, gate, source, session,
                       maintenance=maintenance, validation_result=validation_result)
    if result.get("ok"):
        try:
            from memomics.skill_experience import sync_one_skill
            result["sidecar"] = sync_one_skill(sdir)
        except Exception as exc:
            result["sidecar_error"] = f"{exc.__class__.__name__}: {exc}"
    return result


def sweep_session(messages: List[Dict], session: str, home: Optional[str] = None,
                  source: str = "turn_end") -> Dict:
    """有界扫描当前会话/回合，只写候选；重复调用幂等。"""
    from memomics.evolution_sweep import sweep_messages
    return sweep_messages(messages, session_id=session, home=_home(home), source=source)


def propose_promotion(claim: str, source_id: str, evidence: str,
                      target: str = "knowledge", skill: str = "",
                      maintenance: Optional[Dict] = None,
                      home: Optional[str] = None) -> Dict:
    from memomics.evolution_promotion import propose
    return propose(_home(home), claim=claim, source_id=source_id, evidence=evidence,
                   target=target, skill=skill, maintenance=maintenance)


def apply_promotion(proposal_id: str, confirmed: bool = False,
                    home: Optional[str] = None) -> Dict:
    from memomics.evolution_promotion import apply
    return apply(_home(home), proposal_id, confirmed=confirmed)


def sync(home: Optional[str] = None) -> Dict:
    h = _home(home)
    out: Dict = {}
    try:
        from memomics import skill_experience as se
        out["skill_blocks"] = se.sync_skill_experience(str(h / "skills"))
    except Exception as exc:
        out["skill_blocks"] = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
    try:
        from memomics import script_harvest as sh
        out["scripts"] = {k: v for k, v in sh.harvest(dry_run=False, home=str(h)).items()
                          if k in ("ok", "scanned", "clusters", "stored_copies", "pruned_copies", "reason")}
    except Exception as exc:
        out["scripts"] = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
    return out


def distill(home: Optional[str] = None) -> Dict:
    h = _home(home)
    try:
        from memomics import memory_insight as mi
        r = mi.distill_logs(logs_dir=str(h / "logs"), out_dir=str(h / "experience"),
                            sync_skills=True)
        return {k: r.get(k) for k in ("ok", "entries", "by_form", "log_lines", "sidecar")
                if k in r} or {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}


def _read_state(home: Path) -> Dict:
    p = home / STATE_FILE
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(home: Path, data: Dict) -> None:
    """原子替换，避免两个实例同时运行时留下半个 JSON。"""
    home.mkdir(parents=True, exist_ok=True)
    tmp = home / (STATE_FILE + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, home / STATE_FILE)


@contextmanager
def _run_lock(home: Path) -> Iterator[bool]:
    home.mkdir(parents=True, exist_ok=True)
    lock = home / LOCK_FILE
    fd = None
    acquired = False
    try:
        if lock.is_file() and time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS:
            lock.unlink(missing_ok=True)
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            acquired = True
            os.write(fd, str(os.getpid()).encode("ascii"))
        except FileExistsError:
            acquired = False
        yield acquired
    finally:
        if fd is not None:
            os.close(fd)
        if acquired:
            try:
                lock.unlink()
            except OSError:
                pass


def _component_errors(result: Dict) -> List[str]:
    errors = []
    for stage, payload in result.items():
        if not isinstance(payload, dict):
            continue
        if payload.get("error"):
            errors.append(f"{stage}: {payload['error']}")
        for name, child in payload.items():
            if isinstance(child, dict) and child.get("error"):
                errors.append(f"{stage}.{name}: {child['error']}")
    return errors


def run_all(home: Optional[str] = None, *, do_distill: bool = True) -> Dict:
    """完整闭环；跨进程互斥，部分失败也会记账，绝不静默。"""
    h = _home(home)
    with _run_lock(h) as acquired:
        if not acquired:
            return {"ok": False, "skipped": "already_running", "started": _now()}
        started = _now()
        t0 = time.monotonic()
        out: Dict = {"started": started}
        if do_distill:
            out["distill"] = distill(home=str(h))
        out["sync"] = sync(home=str(h))
        errors = _component_errors({k: v for k, v in out.items() if k in ("distill", "sync")})
        out["ok"] = not errors
        out["errors"] = errors
        out["duration_seconds"] = round(time.monotonic() - t0, 3)
        previous = _read_state(h)
        state = {
            "last_run": started, "last_ok": out["ok"],
            "duration_seconds": out["duration_seconds"], "errors": errors,
            "attempts": int(previous.get("attempts", 0)) + 1,
            "distill": out.get("distill", {}),
            "sync": {k: (v if not isinstance(v, dict) else
                         {kk: vv for kk, vv in v.items() if kk != "skills"})
                     for k, v in out["sync"].items()},
        }
        _write_state(h, state)
        out["status"] = status(home=str(h))
        return out


def auto_run_schedule(home: Optional[str] = None, hours: float = 6.0) -> Dict:
    """返回真实自动调度计划：成功 6 小时，失败 15 分钟；从未运行则立即到期。"""
    state = _read_state(_home(home))
    now = datetime.now()
    interval_hours = 0.25 if state.get("last_ok") is False else float(hours)
    last_raw = str(state.get("last_run") or "")
    last = None
    if last_raw:
        try:
            last = datetime.strptime(last_raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            last = None
    next_at = now if last is None else last + timedelta(hours=interval_hours)
    seconds = max(0, int((next_at - now).total_seconds()))
    return {
        "due": last is None or now >= next_at,
        "last_run": last_raw,
        "next_run": next_at.strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": seconds,
        "interval_hours": interval_hours,
    }


def should_auto_run(home: Optional[str] = None, hours: float = 6.0) -> bool:
    return bool(auto_run_schedule(home, hours)["due"])


def status(home: Optional[str] = None) -> Dict:
    h = _home(home)
    out: Dict = {"home": str(h)}

    def _size(p: Path) -> int:
        return p.stat().st_size if p.is_file() else 0

    def _chars(p: Path) -> int:
        try:
            return len(p.read_text(encoding="utf-8", errors="replace")) if p.is_file() else 0
        except OSError:
            return 0

    mem = h / "memories"
    out["memory"] = {
        name: {"bytes": _size(mem / name), "chars": _chars(mem / name)}
        for name in ("MEMORY.md", "USER.md")
    }
    kdir = h / "knowledge"
    out["knowledge"] = {
        p.name: {"bytes": _size(p), "entries": len(re.findall(r"^###\s", p.read_text(
            encoding="utf-8", errors="replace"), re.M))}
        for p in sorted(kdir.glob("*.md"))
    } if kdir.is_dir() else {}
    scripts = kdir / "scripts"
    out["scripts"] = {
        "files": sum(1 for f in scripts.rglob("*") if f.is_file()) if scripts.is_dir() else 0,
        "catalog": _size(kdir / "scripts_catalog.json"),
    }
    skills = h / "skills"
    sidecars = list(skills.rglob("EVOLVED.md")) if skills.is_dir() else []
    logs = list(skills.rglob("logs/errors.jsonl")) if skills.is_dir() else []
    records = 0
    from memomics import error_record as er
    for j in logs:
        records += len(er.read_jsonl(j.parent.parent))
    from memomics import evolution_review as review_mod
    review_queue = review_mod.queue(h)
    out["skills"] = {
        "evolved_sidecars": len(sidecars), "error_logs": len(logs),
        "error_records": records,
        "env_profiles": sum(1 for _ in skills.rglob("logs/env_profile.md")) if skills.is_dir() else 0,
    }
    out["review"] = {k: v for k, v in review_queue.items() if k != "candidates"}
    state = _read_state(h)
    out["last_run"] = state.get("last_run", "")
    out["last_ok"] = state.get("last_ok")
    out["last_errors"] = state.get("errors", [])
    out["attempts"] = state.get("attempts", 0)
    out["auto_run"] = auto_run_schedule(h)
    return out


def render_report(st: Optional[Dict] = None) -> str:
    st = st or status()
    mem = st["memory"]
    lines = ["# 自进化现状", "",
             f"- 记忆：MEMORY.md {mem['MEMORY.md']['chars']} 字符 / "
             f"USER.md {mem['USER.md']['chars']} 字符"]
    if st.get("knowledge"):
        lines.append("- 知识库：" + "、".join(
            f"{k} {v['entries']}条" for k, v in st["knowledge"].items()))
    lines.append(f"- 脚本：{st['scripts']['files']} 个副本")
    sk = st["skills"]
    lines.append(f"- 技能：{sk['evolved_sidecars']} 个经验侧车 / {sk['error_records']} 条错误记录")
    rv = st.get("review", {})
    lines.append(f"- 评审：待验证 {rv.get('candidate_total', 0)} / 已验证 {rv.get('verified', 0)} / "
                 f"失效 {rv.get('stale', 0)} / 驳回 {rv.get('rejected', 0)}")
    lines.append(f"- 上次运行：{st.get('last_run') or '（从未）'}；"
                 f"结果={st.get('last_ok') if st.get('last_ok') is not None else '未知'}")
    auto = st.get("auto_run") or {}
    if auto:
        lines.append(f"- 下次自动运行：{auto.get('next_run') or '待计算'}")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="MemOmics 自进化总入口")
    ap.add_argument("action", choices=["status", "run", "sync", "distill", "classify", "review"],
                    nargs="?", default="status")
    ap.add_argument("text", nargs="?", default="")
    a = ap.parse_args()
    if a.action == "run":
        print(json.dumps(run_all(), ensure_ascii=False, indent=2))
    elif a.action == "sync":
        print(json.dumps(sync(), ensure_ascii=False, indent=2))
    elif a.action == "distill":
        print(json.dumps(distill(), ensure_ascii=False, indent=2))
    elif a.action == "classify":
        print(json.dumps(classify(a.text), ensure_ascii=False, indent=2))
    elif a.action == "review":
        print(json.dumps(review_experience(), ensure_ascii=False, indent=2))
    else:
        print(render_report())
