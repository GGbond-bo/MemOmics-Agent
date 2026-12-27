# -*- coding: utf-8 -*-
"""文献库项目目录（用户自定义项目文件夹与文献归属）（2026-12-26）。

与知识库的「物种分类」完全解耦：项目目录是文献库自己的逻辑目录。
- 存在 papers/.projects.json（原子写 + 跨进程文件锁），不改动 PDF 磁盘路径、不改 .pdf_index.json，
  因此 PDF 阅读器、批注、对照翻译、体检去重完全不受影响；
- 支持多级目录（parent_id）、新建/重命名/删除（删除目录绝不删文献，文献与子目录上移到父目录，
  根目录删除时文献移回「未归档」）、移动文献到指定目录（也可移回未归档）。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import uuid
from datetime import datetime

logger = logging.getLogger("memomics.literature_projects")

SCHEMA = "memomics.paper-projects.v1"
MAX_NAME_LEN = 80
MAX_DEPTH = 8
_PROJ_LOCK = threading.RLock()


def _ll():
    from memomics.bio_tools import literature_library as LL
    return LL


def _proj_path() -> str:
    return os.path.join(_ll()._library_dir(), ".projects.json")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _clean_name(name) -> str:
    s = str(name or "").strip()
    if not s:
        raise ValueError("项目目录名不能为空")
    if len(s) > MAX_NAME_LEN:
        raise ValueError(f"项目目录名不能超过 {MAX_NAME_LEN} 个字符")
    if "/" in s or "\\" in s or any(ord(c) < 32 for c in s):
        raise ValueError("项目目录名不能包含 / 、\\ 或控制字符")
    return s


def _clean_file_name(fn) -> str:
    s = str(fn or "").strip()
    if not s or "/" in s or "\\" in s or s in (".", "..") or "\x00" in s:
        raise ValueError(f"非法文献文件名: {s!r}")
    return s


def _default_data() -> dict:
    return {"schema": SCHEMA, "projects": [], "assignments": {}, "updated": ""}


def _load_unlocked() -> dict:
    p = _proj_path()
    if not os.path.isfile(p):
        return _default_data()
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:
        raise RuntimeError(f"项目目录文件读取失败（已保护不覆盖）: {e}") from e
    if not isinstance(d, dict):
        raise RuntimeError("项目目录文件根节点不是对象")
    if not isinstance(d.get("projects"), list):
        d["projects"] = []
    if not isinstance(d.get("assignments"), dict):
        d["assignments"] = {}
    d.setdefault("schema", SCHEMA)
    return d


def _save_unlocked(data: dict) -> None:
    data["schema"] = SCHEMA
    data["updated"] = _now()
    _ll()._write_json_atomic(_proj_path(), data)


def _by_id(data: dict) -> dict:
    return {p["id"]: p for p in data["projects"] if isinstance(p, dict) and p.get("id")}


def _depth_of(bid: dict, pid: str) -> int:
    depth, cur, seen = 0, pid, set()
    while cur and cur in bid and cur not in seen:
        seen.add(cur)
        depth += 1
        cur = bid[cur].get("parent_id") or ""
    return depth


def _check_sibling_name(data: dict, parent_id: str, name: str, exclude_id: str = ""):
    for p in data["projects"]:
        if not isinstance(p, dict) or p.get("id") == exclude_id:
            continue
        if (p.get("parent_id") or "") == (parent_id or "") and str(p.get("name") or "").strip().lower() == name.lower():
            raise ValueError(f"同一目录下已存在同名项目「{name}」，请换一个名字")


def _prune_assignments_unlocked(data: dict) -> None:
    LL = _ll()
    idx_path = os.path.join(LL._library_dir(), ".pdf_index.json")
    if not os.path.isfile(idx_path):
        return
    try:
        idx = LL._load_index(idx_path)
    except Exception:
        return
    if not isinstance(idx, list):
        return
    valid_files = {e.get("file") for e in idx if isinstance(e, dict) and e.get("file")}
    valid_pids = set(_by_id(data).keys())
    am = data["assignments"]
    for k in list(am.keys()):
        if k not in valid_files or am[k] not in valid_pids:
            am.pop(k, None)


def list_projects() -> dict:
    """返回项目目录树数据、当前归属映射与统计（只读）。"""
    LL = _ll()
    with _PROJ_LOCK:
        try:
            data = _load_unlocked()
        except Exception as e:
            return {"ok": False, "error": str(e)}
        projects = [copy.deepcopy(p) for p in data["projects"] if isinstance(p, dict) and p.get("id")]
        am_raw = dict(data["assignments"])

    bid = _by_id({"projects": projects})
    idx_path = os.path.join(LL._library_dir(), ".pdf_index.json")
    try:
        idx = LL._load_index(idx_path) if os.path.isfile(idx_path) else []
    except Exception:
        idx = []
    valid_files = sorted({e.get("file") for e in (idx or []) if isinstance(e, dict) and e.get("file")})
    file_set = set(valid_files)

    # 只保留指向有效项目、有效文件的归属（目录已删或文件已移除时不计入）
    assignments = {f: am_raw[f] for f in valid_files if am_raw.get(f) in bid}
    for p in projects:
        p["direct_count"] = 0
    for f, pid in assignments.items():
        if pid in bid:
            bid[pid]["direct_count"] = bid[pid].get("direct_count", 0) + 1

    # total_count = 本目录 direct_count + 所有后代目录 direct_count（防环 DFS）
    children = {}
    for p in projects:
        pid = p["id"]
        par = p.get("parent_id") or ""
        if par not in bid or par == pid:
            par = ""
        p["parent_id"] = par
        children.setdefault(par, []).append(pid)

    sys_tot = {}

    def _calc_total(pid, stack):
        if pid in sys_tot:
            return sys_tot[pid]
        if pid in stack:
            return 0
        stack.add(pid)
        t = int(bid[pid].get("direct_count") or 0)
        for ch in children.get(pid, []):
            t += _calc_total(ch, stack)
        stack.discard(pid)
        sys_tot[pid] = t
        return t

    for p in projects:
        p["total_count"] = _calc_total(p["id"], set())
        p["child_count"] = len(children.get(p["id"], []))

    unassigned = len([f for f in file_set if f not in assignments])
    return {
        "ok": True,
        "schema": SCHEMA,
        "projects": projects,
        "assignments": assignments,
        "total_count": len(valid_files),
        "unassigned_count": unassigned,
    }


def create_project(name, parent_id: str = "") -> dict:
    name = _clean_name(name)
    parent_id = str(parent_id or "").strip()
    with _PROJ_LOCK:
        LL = _ll()
        with LL._index_file_lock(_proj_path()):
            data = _load_unlocked()
            bid = _by_id(data)
            if parent_id and parent_id not in bid:
                raise ValueError("父项目目录不存在（可能已被删除）")
            if parent_id and _depth_of(bid, parent_id) >= MAX_DEPTH:
                raise ValueError(f"项目目录层级最多 {MAX_DEPTH} 层")
            _check_sibling_name(data, parent_id, name)
            proj = {
                "id": "proj_" + uuid.uuid4().hex[:10],
                "name": name,
                "parent_id": parent_id,
                "created_at": _now(),
                "updated_at": _now(),
            }
            data["projects"].append(proj)
            _save_unlocked(data)
    return {"ok": True, "project": proj}


def rename_project(project_id: str, name) -> dict:
    project_id = str(project_id or "").strip()
    name = _clean_name(name)
    with _PROJ_LOCK:
        LL = _ll()
        with LL._index_file_lock(_proj_path()):
            data = _load_unlocked()
            bid = _by_id(data)
            if project_id not in bid:
                raise ValueError("项目目录不存在")
            _check_sibling_name(data, bid[project_id].get("parent_id") or "", name, exclude_id=project_id)
            bid[project_id]["name"] = name
            bid[project_id]["updated_at"] = _now()
            out = copy.deepcopy(bid[project_id])
            _save_unlocked(data)
    return {"ok": True, "project": out}


def delete_project(project_id: str) -> dict:
    """删除项目目录节点：文献与子目录上移到父目录（根目录则文献回「未归档」），绝不删文献。"""
    project_id = str(project_id or "").strip()
    with _PROJ_LOCK:
        LL = _ll()
        with LL._index_file_lock(_proj_path()):
            data = _load_unlocked()
            bid = _by_id(data)
            if project_id not in bid:
                raise ValueError("项目目录不存在")
            parent_up = bid[project_id].get("parent_id") or ""
            if parent_up not in bid:
                parent_up = ""

            # 1) 子目录改挂到上级目录（同级重名时自动加「(移入)」消歧）
            children_moved = 0
            for p in data["projects"]:
                if isinstance(p, dict) and (p.get("parent_id") or "") == project_id:
                    base_name = p.get("name") or "子项目"
                    new_name = base_name
                    k = 1
                    while True:
                        clash = any(
                            isinstance(q, dict) and q.get("id") != p["id"]
                            and (q.get("parent_id") or "") == parent_up
                            and str(q.get("name") or "").lower() == new_name.lower()
                            for q in data["projects"]
                        )
                        if not clash:
                            break
                        k += 1
                        new_name = f"{base_name} (移入{k})"
                    p["name"] = new_name[:MAX_NAME_LEN]
                    p["parent_id"] = parent_up
                    p["updated_at"] = _now()
                    children_moved += 1

            # 2) 直接归属在被删目录的文献上移到 parent_up 或清空（未归档）
            papers_moved = 0
            for f in list(data["assignments"].keys()):
                if data["assignments"][f] == project_id:
                    if parent_up:
                        data["assignments"][f] = parent_up
                    else:
                        data["assignments"].pop(f, None)
                    papers_moved += 1

            data["projects"] = [p for p in data["projects"] if p.get("id") != project_id]
            _prune_assignments_unlocked(data)
            _save_unlocked(data)
    return {"ok": True, "deleted_id": project_id, "papers_moved": papers_moved,
            "children_reparented": children_moved, "target_project_id": parent_up}


def move_papers(files, project_id: str = "") -> dict:
    """把一批文献移动到项目目录；project_id 为空 / '__none__' 表示移回「未归档」。"""
    raw_pid = str(project_id or "").strip()
    target = "" if raw_pid in ("", "__none__", "__inbox__", "unassigned") else raw_pid
    if not isinstance(files, (list, tuple)):
        raise ValueError("files 必须是文件名数组")
    clean_files = []
    for fn in files:
        fn = _clean_file_name(fn)
        if fn not in clean_files:
            clean_files.append(fn)

    LL = _ll()
    idx_path = os.path.join(LL._library_dir(), ".pdf_index.json")
    idx = LL._load_index(idx_path) if os.path.isfile(idx_path) else []
    valid_files = {e.get("file") for e in (idx or []) if isinstance(e, dict) and e.get("file")}

    with _PROJ_LOCK:
        with LL._index_file_lock(_proj_path()):
            data = _load_unlocked()
            if target and target not in _by_id(data):
                raise ValueError("目标项目目录不存在（请刷新后重试）")
            moved, skipped_unknown = [], []
            for fn in clean_files:
                if fn not in valid_files:
                    skipped_unknown.append(fn)
                    continue
                if target:
                    data["assignments"][fn] = target
                else:
                    data["assignments"].pop(fn, None)
                moved.append(fn)
            if moved or not data["assignments"]:
                _save_unlocked(data)
    return {"ok": True, "moved": len(moved), "moved_files": moved,
            "project_id": target, "skipped_unknown": skipped_unknown}


def mutate_projects(action: str, payload: dict | None = None) -> dict:
    payload = payload or {}
    a = str(action or payload.get("action") or "").strip().lower()
    if a == "create":
        return create_project(payload.get("name"), payload.get("parent_id") or "")
    if a == "rename":
        return rename_project(payload.get("id") or payload.get("project_id"), payload.get("name"))
    if a == "delete":
        return delete_project(payload.get("id") or payload.get("project_id"))
    if a == "move":
        return move_papers(payload.get("files") or [], payload.get("project_id") or "")
    raise ValueError(f"不支持的项目目录操作 action={action!r}（支持 create/rename/delete/move）")
