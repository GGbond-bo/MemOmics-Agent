# -*- coding: utf-8 -*-
"""持久化的待选决策（PendingDecision）—— 修复“用户回复 1 却忘了选什么”。

根因：选项只存在上一轮 assistant 文本里；上下文压缩、重启或模型忽略临时提示后，
“1” 就退化成裸数字。这里把最终回答中的可选菜单登记成持久状态；用户回复编号/字母时
确定性解析、锁定选择，并生成强约束的上下文交给下一轮模型。

文件：memomics_home/pending_decisions.json（每会话保留最近若干条决策）。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any

LEDGER_VERSION = 1
MAX_DECISIONS_PER_SESSION = 30
_STORE_THREAD_LOCK = threading.Lock()

_ITEM_PREFIX = r"^\s*(?:(?:[-*+]\s+)|(?:#{1,6}\s+)|(?:>\s*))?"
_NUM_ITEM_RE = re.compile(
    _ITEM_PREFIX + r"(?:\*\*)?(?:选项\s*)?(?:[（(]\s*(?P<paren>\d{1,2})\s*[）)]"
    r"|(?P<plain>\d{1,2})(?:\*\*)?\s*[.、．:：)）])\s*(?:\*\*)?\s*(?P<text>\S.*?)\s*$"
)
_ALPHA_ITEM_RE = re.compile(
    _ITEM_PREFIX + r"(?:\*\*)?(?:选项\s*)?(?:[（(]\s*(?P<paren>[A-Za-z])\s*[）)]"
    r"|(?P<plain>[A-Za-z])(?:\*\*)?\s*[.、．:：)）—–-])\s*(?:\*\*)?\s*(?P<text>\S.*?)\s*$"
)

# 只有出现“让用户选”的语境才登记，避免把普通步骤清单当成菜单
_CHOICE_CUE_RE = re.compile(
    r"(可选(?:处理|方案|项|版本)?|备选(?:方案|项)?|选项(?:如下|有|：|:)|你选|请选择|请选|"
    r"选哪(?:一)?[个项版]?|哪一版|哪一项|哪一个|按哪(?:一)?版?|要哪(?:一)?[版个项]?|"
    r"请选|请回复|回复(?:序号|编号|数字|选项)|输入(?:序号|编号|数字|选项)|"
    r"你更倾向|倾向哪|用哪(?:一)?[版个项]?|要哪个|选哪版|确认后回复|决定后|"
    r"你定|由你定|你来定|选一个|选哪个|回复\s*[“\"'‘]?(?:\d|[A-Za-z]|[一二三])|"
    r"直接回复|说一声|告诉我.{0,12}(?:选|哪)|建议\s*(?:\d|[一二三]\s*[或和/、]|[A-Za-z]\s*[或和/、])|"
    r"\b(?:choose|pick one|select one|which option|reply with)\b)",
    re.I,
)

_NUM_SELECTION_PATTERNS = [
    re.compile(r"^[（(#]?\s*(\d{1,2})\s*[）)]?\s*$"),
    re.compile(r"^(?:我选|选|选项|选择|按|要|就|走|用|按第|选第|第)\s*[（(#]?\s*(\d{1,2})\s*[）)]?\s*(?:项|版|方案|个)?\s*(?:吧|的|来)?$"),
    re.compile(r"^[（(#]?\s*(\d{1,2})\s*[）)]?\s*(?:项|版|方案|个)\s*(?:吧|的|来)?$"),
]
_ALPHA_SELECTION_PATTERNS = [
    re.compile(r"^[（(#]?\s*([A-Za-z])\s*[）)]?\s*$"),
    re.compile(r"^(?:我选|选|选项|选择|按|要|就|走|用|方案|第)\s*[（(#]?\s*([A-Za-z])\s*[）)]?\s*(?:项|方案|个)?\s*(?:吧|的|来)?$"),
    re.compile(r"^[（(#]?\s*([A-Za-z])\s*[）)]?\s*方案\s*(?:吧|的|来)?$"),
]
_CN_DIGITS = {"一": "1", "二": "2", "两": "2", "三": "3", "四": "4", "五": "5",
              "六": "6", "七": "7", "八": "8", "九": "9"}
_CN_SELECTION_RE = re.compile(r"^(?:我选|选|按|要|就|走|用|第)?\s*第?\s*([一二两三四五六七八九])\s*(?:个|项|版|方案)?\s*(?:吧|的|来)?$")
_CANCEL_RE = re.compile(r"^(?:算了|不用了|不用|不要了|不需要了|先不|先不用|取消|都别|都不要|drop it|cancel)$", re.I)


def default_store_path() -> Path:
    env = (os.environ.get("MEMOMICS_PENDING_DECISIONS_PATH") or "").strip()
    if env:
        return Path(env)
    home = (os.environ.get("MEMOMICS_HOME") or "").strip()
    if home:
        return Path(home) / "pending_decisions.json"
    return Path(__file__).resolve().parent / "memomics_home" / "pending_decisions.json"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _empty() -> dict[str, Any]:
    return {"version": LEDGER_VERSION, "updated_at": "", "sessions": {}}


def _load(path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else default_store_path()
    if not p.is_file():
        return _empty()
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return _empty()
        data.setdefault("version", LEDGER_VERSION)
        data.setdefault("updated_at", "")
        if not isinstance(data.get("sessions"), dict):
            data["sessions"] = {}
        return data
    except Exception:
        return _empty()


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _lock(path: Path, timeout: float = 15.0):
    lock = path.with_name(f".{path.name}.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    if not _STORE_THREAD_LOCK.acquire(timeout=timeout):
        raise TimeoutError(f"pending_decisions thread lock timeout: {lock}")
    deadline = time.time() + timeout
    fd = None
    fh = None
    win_locked = False
    try:
        if os.name == "nt":
            import msvcrt
            fh = open(lock, "a+b")
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    win_locked = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        raise TimeoutError(f"pending_decisions lock timeout: {lock}")
                    time.sleep(0.05)
        else:
            while True:
                try:
                    fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.write(fd, f"{os.getpid()}@{time.time()}".encode("ascii"))
                    break
                except FileExistsError:
                    try:
                        if time.time() - lock.stat().st_mtime > 120:
                            lock.unlink(missing_ok=True)
                            continue
                    except OSError:
                        pass
                    if time.time() >= deadline:
                        raise TimeoutError(f"pending_decisions lock timeout: {lock}")
                    time.sleep(0.05)
        yield
    finally:
        if win_locked and fh is not None:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                lock.unlink(missing_ok=True)
            except OSError:
                pass
        _STORE_THREAD_LOCK.release()


def _update(mutator, path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else default_store_path()
    with _lock(p):
        data = _load(p)
        mutator(data)
        data["updated_at"] = _now_iso()
        _atomic_write(p, data)
        return data


def _match_item(line: str, alpha: bool):
    m = (_ALPHA_ITEM_RE if alpha else _NUM_ITEM_RE).match(line)
    if not m:
        return None, None
    key = (m.group("paren") or m.group("plain") or "").strip()
    if alpha:
        key = key.upper()
    return key, (m.group("text") or "").strip()


def _extract_blocks(text: str, alpha: bool) -> list[dict[str, Any]]:
    lines = str(text or "").splitlines()
    blocks: list[dict[str, Any]] = []
    i = 0
    expected_first = "A" if alpha else "1"
    while i < len(lines):
        key, desc = _match_item(lines[i], alpha)
        if key != expected_first:
            i += 1
            continue
        items: list[dict[str, str]] = []
        j = i
        expected = 1
        while j < len(lines):
            k, d = _match_item(lines[j], alpha)
            want = chr(ord("A") + expected - 1) if alpha else str(expected)
            if k != want:
                break
            # 续行（缩进段落）合并到当前项
            buf = [d or ""]
            nxt = j + 1
            while nxt < len(lines):
                ln = lines[nxt]
                if not ln.strip() or _match_item(ln, alpha)[0] is not None:
                    break
                if re.match(r"^\s*(?:#{1,6}\s|[-*+]\s|\|)", ln):
                    break
                if re.match(r"^\s{2,}\S", ln):
                    buf.append(ln.strip())
                    nxt += 1
                    continue
                break
            desc_full = re.sub(r"\s+", " ", " ".join(buf)).strip()
            if desc_full:
                items.append({"key": k, "text": desc_full[:600]})
            expected += 1
            j = nxt
        if len(items) >= 2:
            blocks.append({"kind": "alpha" if alpha else "number", "start": i, "end": j - 1,
                           "items": items})
        i = max(i + 1, j)
    return blocks


def _cue_info(text: str) -> tuple[str, list[int]]:
    lines = str(text or "").splitlines()
    idxs = [i for i, ln in enumerate(lines) if ln.strip() and _CHOICE_CUE_RE.search(ln)]
    if not idxs:
        return "", []
    return lines[idxs[-1]].strip()[:300], idxs


def _choose_block(blocks: list[dict[str, Any]], cue_idxs: list[int]) -> dict[str, Any]:
    """靠近“请选择/哪一版/回复编号”等选择语境的菜单优先；其次条目多、位置靠后。"""
    if not blocks:
        return {}
    best = None
    best_score = None
    for b in blocks:
        if cue_idxs:
            d = min(abs(ci - (b["start"] - 1)) if ci < b["start"] else
                    abs(ci - (b["end"] + 1)) if ci > b["end"] else 0
                    for ci in cue_idxs)
            near = 1 if d <= 10 else 0
        else:
            d, near = 999, 0
        score = (near, -d, min(len(b["items"]), 6), b["start"],
                 1 if b["kind"] == "number" else 0)
        if best_score is None or score > best_score:
            best, best_score = b, score
    return best or {}


def parse_options(assistant_text: str) -> dict[str, Any] | None:
    """从最终回答中提取真正的“可选菜单”（需有选择语境 + ≥2 连续选项）。"""
    text = str(assistant_text or "")
    if not text.strip() or not _CHOICE_CUE_RE.search(text):
        return None
    cue, cue_idxs = _cue_info(text)
    blocks = _extract_blocks(text, alpha=False) + _extract_blocks(text, alpha=True)
    block = _choose_block(blocks, cue_idxs)
    if not block:
        return None
    excerpt = "\n".join(text.splitlines()[block["start"]: block["end"] + 1])[:1200]
    return {
        "kind": block["kind"],
        "options": block["items"],
        "question": cue,
        "excerpt": excerpt,
        "all_keys": [i["key"] for i in block["items"]],
    }


def register_from_assistant(session_id: str, assistant_text: str,
                            path: Path | str | None = None) -> dict[str, Any] | None:
    """在最终回答落盘后调用：登记菜单为 open 决策；无菜单不覆盖已有 open。"""
    if not session_id:
        return None
    parsed = parse_options(assistant_text)
    if not parsed:
        return None
    decision = {
        "id": uuid.uuid4().hex[:12],
        "created_at": _now_iso(),
        "created_ts": time.time(),
        "status": "open",
        "question": parsed["question"],
        "options": parsed["options"],
        "kind": parsed["kind"],
        "excerpt": parsed["excerpt"],
        "selected_key": None,
        "selected_text": None,
        "resolved_at": None,
        "resolved_user_text": None,
    }

    def mutate(data):
        sess = data.setdefault("sessions", {}).setdefault(session_id, {"decisions": []})
        for d in sess.get("decisions") or []:
            if d.get("status") == "open":
                d["status"] = "superseded"
                d["superseded_at"] = _now_iso()
        sess.setdefault("decisions", []).append(decision)
        if len(sess["decisions"]) > MAX_DECISIONS_PER_SESSION:
            sess["decisions"] = sess["decisions"][-MAX_DECISIONS_PER_SESSION:]
        sess["updated_at"] = _now_iso()

    _update(mutate, path)
    return decision


def get_open(session_id: str, path: Path | str | None = None) -> dict[str, Any] | None:
    data = _load(path)
    sess = (data.get("sessions") or {}).get(session_id) or {}
    for d in reversed(sess.get("decisions") or []):
        if isinstance(d, dict) and d.get("status") == "open":
            return d
    return None


def _normalize_reply(text: str) -> str:
    t = unicodedata.normalize("NFKC", str(text or "")).strip()
    t = t.strip(" \t\r\n。.!！?？~～")
    t = re.sub(r"\s+", " ", t)
    # 容忍用户把编号加粗/加引号/放进行内代码，如 **1**、`1`、“1”
    for _ in range(2):
        t = t.strip("`*“”\"'‘’ ").strip()
    return t


def parse_selection_key(user_text: str, options: list[dict[str, Any]]) -> str | None:
    """仅解析整条就是选择答复的消息；带条件/多选/普通句不绑定。"""
    t = _normalize_reply(user_text)
    if not t or len(t) > 24:
        return None
    keys = {str(o.get("key")) for o in options or []}
    # 数字
    for pat in _NUM_SELECTION_PATTERNS:
        m = pat.match(t)
        if m and m.group(1) in keys:
            return m.group(1)
    # 字母
    for pat in _ALPHA_SELECTION_PATTERNS:
        m = pat.match(t)
        if m and m.group(1).upper() in keys:
            return m.group(1).upper()
    # 中文数字：一/二/三…（仅在数字菜单中）
    m = _CN_SELECTION_RE.match(t)
    if m:
        k = _CN_DIGITS.get(m.group(1))
        if k in keys:
            return k
    return None


def consume_selection_info(session_id: str, user_text: str,
                           path: Path | str | None = None) -> dict[str, Any]:
    """用户回复编号/字母：锁定选择，返回 {action, context, decision, selected_key, selected_text}。"""
    if not session_id:
        return {}
    p = Path(path) if path else default_store_path()
    try:
        with _lock(p):
            data = _load(p)
            sess = (data.get("sessions") or {}).get(session_id)
            if not sess:
                return {}
            open_dec = None
            for d in reversed(sess.get("decisions") or []):
                if isinstance(d, dict) and d.get("status") == "open":
                    open_dec = d
                    break
            if not open_dec:
                return {}
            reply_norm = _normalize_reply(user_text).lower()
            if _CANCEL_RE.match(reply_norm):
                open_dec["status"] = "cancelled"
                open_dec["resolved_at"] = _now_iso()
                open_dec["resolved_user_text"] = str(user_text)[:120]
                sess["updated_at"] = _now_iso()
                _atomic_write(p, data)
                return {
                    "action": "cancelled", "decision": open_dec, "selected_key": None,
                    "selected_text": None,
                    "context": (
                    "【待选决策已取消 — 用户本轮明确表示取消/不做】\n"
                    f"用户回复：{str(user_text)[:80]}\n"
                    "请不要再执行上一轮待选的任何一项，也不要自动推进；等待用户的新指示。"
                    ),
                }
            key = parse_selection_key(user_text, open_dec.get("options") or [])
            if not key:
                return {}
            chosen = next((o for o in open_dec.get("options") or [] if str(o.get("key")) == key), None)
            if not chosen:
                return {}
            open_dec["status"] = "resolved"
            open_dec["selected_key"] = key
            open_dec["selected_text"] = chosen.get("text") or ""
            open_dec["resolved_at"] = _now_iso()
            open_dec["resolved_user_text"] = str(user_text)[:120]
            sess["updated_at"] = _now_iso()
            _atomic_write(p, data)
    except Exception:
        return {}
    question = open_dec.get("question") or "上一轮给出的可选方案"
    selected_text = str(chosen.get("text") or "")
    context = (
        "【已确认的用户选择 — 持久化交接，最高优先级】\n"
        f"上一轮待选问题/提示：{question[:300]}\n"
        f"用户本轮回复：{str(user_text).strip()[:80]!r} → 已确定性解析为第 {key} 项：\n"
        f"**{selected_text}**\n"
        f"（决策 ID：{open_dec.get('id')}；状态已锁定为 selected={key}，不依赖对话历史是否被压缩。）\n"
        f"执行要求：你已经获得用户对“{selected_text[:240]}”的明确确认。"
        "直接按这一项执行并交付真实结果/产物；不要再次询问“选哪一版/选哪项”，不要改选其他项，"
        "也不要把用户回复‘1’当误触或闲聊。先用一句“收到，按第 "
        f"{key} 项执行：……”确认，再调用工具完成实际修改/重出/验证。"
    )
    return {
        "action": "selected", "context": context, "decision": dict(open_dec),
        "selected_key": key, "selected_text": selected_text,
    }


def consume_selection(session_id: str, user_text: str,
                      path: Path | str | None = None) -> str:
    """兼容接口：只返回强约束上下文（无命中/取消时为空串）。"""
    return str(consume_selection_info(session_id, user_text, path=path).get("context") or "")


def attach_todo(session_id: str, decision_id: str, todo_id: str,
                path: Path | str | None = None) -> bool:
    """把已选决策与自动创建的待办项绑定，便于 UI/API 追踪“选了以后有没有真做”。"""
    if not session_id or not decision_id or not todo_id:
        return False
    p = Path(path) if path else default_store_path()
    try:
        with _lock(p):
            data = _load(p)
            sess = (data.get("sessions") or {}).get(session_id) or {}
            for d in reversed(sess.get("decisions") or []):
                if d.get("id") == decision_id:
                    d["todo_id"] = todo_id
                    d["todo_created_at"] = _now_iso()
                    _atomic_write(p, data)
                    return True
    except Exception:
        pass
    return False


def snapshot(session_id: str, path: Path | str | None = None) -> dict[str, Any]:
    data = _load(path)
    sess = (data.get("sessions") or {}).get(session_id) or {}
    decisions = list(sess.get("decisions") or [])
    open_dec = next((d for d in reversed(decisions) if d.get("status") == "open"), None)
    return {"ok": True, "session_id": session_id, "open": open_dec,
            "decisions": decisions[-10:], "path": str(path or default_store_path())}


__all__ = [
    "attach_todo", "consume_selection", "consume_selection_info", "default_store_path", "get_open",
    "parse_options", "parse_selection_key", "register_from_assistant", "snapshot",
]
