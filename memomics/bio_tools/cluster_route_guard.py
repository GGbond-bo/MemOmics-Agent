# -*- coding: utf-8 -*-
"""Keep configured-cluster traffic on the ``remote_cluster`` tool channel.

The agent may inspect ``~/.ssh/config`` or grep an old script, but it must not open
a second, hand-written SSH/SCP/SFTP route to a node or gateway already managed by
MemOmics.  The pure detector is kept separate from WebUI enforcement so it can be
tested without an agent, a live server, or a real cluster.
"""
from __future__ import annotations

import re
from typing import Any

_EXEC_TOOLS = {
    "terminal", "execute_code", "execute_python", "execute_r", "run_script", "run_command",
}
_TEXT_KEYS = ("command", "code", "script", "script_text", "content")

# Command positions only.  This deliberately does not match prose such as
# ``grep -R 'ssh -vv' scripts`` or ``cat ~/.ssh/config``.
_DIRECT_REMOTE_RE = re.compile(
    r"(?im)(?:^|[\n;&|]\s*|\$\(\s*|"
    r"\b(?:sudo|command|nohup|setsid)\s+|"
    r"\btimeout\s+(?:\d+\s+)?|"
    r"\b(?:ba|z|k)?sh\s+-c\s+[\"\']?\s*|"
    r"\b(?:pwsh|powershell)(?:\.exe)?\s+-command\s+[\"\']?\s*)"
    r"(?:[A-Za-z]:[\\/][^\s]*[\\/]|/(?:usr/)?bin/)?"
    r"(ssh|scp|sftp|pscp|plink|rsync)(?:\.exe)?\b"
)
_PROCESS_API_RE = re.compile(
    r"(?i)(?:subprocess\.(?:run|popen|call|check_call|check_output)|"
    r"\bos\.(?:system|popen)\b|\bsystem2?\s*\()")
_QUOTED_REMOTE_RE = re.compile(
    r"(?i)[\"'](?:[A-Za-z]:[\\/][^\"']*[\\/])?"
    r"(?:ssh|scp|sftp|pscp|plink|rsync)(?:\.exe)?(?:\s|[\"'])"
)
_PROXY_RE = re.compile(r"(?i)(?:\bproxyjump\s*=|\s-J\s+)")


def _tool_text(tool_name: str, args: Any) -> str:
    if isinstance(args, str):
        return args
    if not isinstance(args, dict):
        return ""
    for key in _TEXT_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _add_target(targets: set[str], value: Any) -> None:
    text = str(value or "").strip()
    if not text or text.startswith("-"):
        return
    # Keep host aliases, DNS names, IPs and user@host forms; discard option noise.
    for token in re.split(r"[\s,]+", text):
        token = token.strip().strip("\"'[]()")
        if token.startswith("ProxyJump="):
            token = token.split("=", 1)[1]
        if token.startswith("-"):
            continue
        if token.lower().startswith(("identityfile=", "stricthostkeychecking=", "batchmode=")):
            continue
        if len(token) >= 3 and re.search(r"[A-Za-z0-9]", token):
            targets.add(token)
            if "@" in token:
                targets.add(token.split("@", 1)[1])
            if ":" in token and token.count(":") == 1 and token.rsplit(":", 1)[1].isdigit():
                targets.add(token.rsplit(":", 1)[0])


def _config_targets(cfg: dict) -> tuple[set[str], dict[str, str]]:
    targets: set[str] = set()
    node_names: dict[str, str] = {}

    def map_node(key: str, alias: str) -> None:
        normalized = str(key or "").strip().lower()
        if not normalized:
            return
        previous = node_names.get(normalized)
        # Legacy aliases and catalog connection IDs can point to the same host.
        # Keep an exact node alias, but never guess when a host maps to two IDs.
        node_names[normalized] = alias if previous is None or previous == alias else ""

    def visit(obj: Any, key: str = "") -> None:
        if isinstance(obj, dict):
            if key == "nodes":
                for alias, node in obj.items():
                    alias_text = str(alias or "").strip()
                    if alias_text:
                        targets.add(alias_text)
                        node_names[alias_text.lower()] = alias_text
                    if isinstance(node, dict) and alias_text:
                        host = str(node.get("host") or node.get("hostname") or "").strip()
                        if host:
                            map_node(host, alias_text)
                            if node.get("user"):
                                map_node("%s@%s" % (node.get("user"), host), alias_text)
                    visit(node, "node")
                return
            host = obj.get("host") or obj.get("hostname")
            if host:
                _add_target(targets, host)
                if obj.get("user"):
                    _add_target(targets, "%s@%s" % (obj.get("user"), host))
            for name in ("_name", "catalog_v5_target_alias", "catalog_v5_gateway_alias",
                         "catalog_v5_gateway_host", "proxy_jump", "jump", "jump_host"):
                if obj.get(name):
                    _add_target(targets, obj.get(name))
            extra = obj.get("extra_ssh_options") or []
            if isinstance(extra, (list, tuple)):
                for idx, option in enumerate(extra):
                    text = str(option)
                    if "proxyjump=" in text.lower():
                        _add_target(targets, text.split("=", 1)[1])
                    elif text == "-J" and idx + 1 < len(extra):
                        _add_target(targets, extra[idx + 1])
            for child_key, child in obj.items():
                if isinstance(child, (dict, list)):
                    visit(child, str(child_key))
        elif isinstance(obj, list):
            for child in obj:
                if isinstance(child, (dict, list)):
                    visit(child, key)

    visit(cfg or {})
    # Substring checks are enough for routing, but tiny tokens create false hits.
    targets = {x for x in targets if len(x) >= 3 and x.lower() not in {"none", "auto", "true", "false"}}
    return targets, node_names


def _has_remote_invocation(text: str) -> bool:
    if _DIRECT_REMOTE_RE.search(text or ""):
        return True
    return bool(_PROCESS_API_RE.search(text or "") and _QUOTED_REMOTE_RE.search(text or ""))


def detect_manual_cluster_route(tool_name: str, args: Any, cfg: dict,
                                enabled: bool = True) -> dict | None:
    """Return a routing violation, or ``None`` for an allowed/irrelevant call."""
    if not enabled or tool_name not in _EXEC_TOOLS:
        return None
    text = _tool_text(tool_name, args)
    if not text or not _has_remote_invocation(text):
        return None
    targets, node_names = _config_targets(cfg)
    lowered = text.lower()
    matched = sorted((t for t in targets if t.lower() in lowered), key=len, reverse=True)
    explicit_proxy = bool(_PROXY_RE.search(text))
    if not matched and not explicit_proxy:
        return None
    node = ""
    # In ``ssh -J gateway user@target`` the target appears after the gateway.
    # Prefer that later match so the corrective check names the intended node,
    # not the gateway/connection profile used to reach it.
    for item in sorted(matched, key=lambda x: lowered.rfind(x.lower()), reverse=True):
        candidate = node_names.get(item.lower())
        if candidate:
            node = candidate
            break
    call = "remote_cluster(action='check'%s)" % (", node='%s'" % node if node else "")
    message = (
        "⛔ 已配置集群的连接、传输和排障统一走 remote_cluster 专用通道；"
        "本次手写 SSH/SCP/SFTP/跳板命令未执行。"
        + (" 匹配目标：" + "、".join(matched[:3]) + "。" if matched else " 命中手写 ProxyJump/-J。")
        + "\n正确做法：先用 " + call + "；需要全网对照时调用 remote_cluster(action='nodes')。"
        "连接失败就依据专用工具返回的 output/error/hint 做一次有界重试并汇报，"
        "不要再通过 terminal、execute_python、execute_code、execute_r 或脚本手写 ssh -vv、"
        "ProxyJump、scp/sftp/rsync 绕过。远端文件传输用 remote_cluster(action='push'/'pull')，"
        "远端命令用 run/submit。"
    )
    return {"ok": False, "node": node, "matched": matched[:6], "message": message}


def check_manual_cluster_route(tool_name: str, args: Any) -> dict | None:
    """Live wrapper: read the exact remote config used by ``remote_cluster``."""
    if tool_name not in _EXEC_TOOLS:
        return None
    try:
        from memomics.bio_tools import remote_cluster as rc
        if not rc.remote_cluster_enabled():
            return None
        cfg = rc._load_remote_config()
    except Exception:
        # A routing guard must not break unrelated local execution when the
        # optional cluster configuration cannot be loaded.
        return None
    return detect_manual_cluster_route(tool_name, args, cfg, enabled=True)
