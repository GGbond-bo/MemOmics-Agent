#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""script_find 工具：按用途检索已沉淀的用户/生成脚本。

薄封装：真正逻辑在 `memomics/script_harvest.py`（与 bio_tools 其余工具一致的自注册模式）。
"""
from __future__ import annotations

from memomics import script_harvest as _sh


def script_find(query: str = "", limit: int = 5) -> str:
    return _sh.script_find(query, limit)


def _register():
    try:
        from tools.registry import registry
    except Exception:
        return

    registry.register(
        name="script_find",
        toolset="memomics",
        schema={
            "name": "script_find",
            "description": (
                "按用途检索已沉淀的脚本（从历次分析里提炼、按结构去重后保留的代表版本）。"
                "要画某类图/做某类分析前先查一次，能直接拿到可改参数的现成脚本，"
                "而不是从零重写。查询用短词：volcano / heatmap / umap / trajectory / qc / "
                "enrich / cellchat / archr；也可以给库名（pheatmap、ComplexHeatmap）。"
                "返回 stored（副本路径，直接复制改）、source（原会话路径）、variants（历史迭代数）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "用途或库名，越短越好"},
                    "limit": {"type": "integer", "default": 5},
                },
                "required": ["query"],
            },
        },
        handler=lambda args, **kw: script_find(
            args.get("query", ""), int(args.get("limit", 5) or 5)),
        emoji="📜",
        max_result_size_chars=20_000,
    )


_register()
