#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""MemOmics data lake 小文件资源管理 CLI。

用法（从仓库根目录运行）：
    python scripts/data_resources_cli.py status
    python scripts/data_resources_cli.py verify
    python scripts/data_resources_cli.py fetch-small
    python scripts/data_resources_cli.py fetch <pack> [--allow-large]

默认只下载 <=10 MiB 的小文件包（ddinter / czi_census / hpo）。
大文件包（txgnn / sgrna_human / sgrna_mouse）需显式 --allow-large 才会下载。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from memomics.bio_tools import data_resources as dr  # noqa: E402


def _out(payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    stream = getattr(sys.stdout, "buffer", None)
    if stream is not None:
        stream.write(text.encode("utf-8"))
        stream.flush()
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="MemOmics data lake small-file resource manager")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show data resources and ledger")
    sub.add_parser("verify", help="verify SHA256 of installed small files")
    sub.add_parser("fetch-small", help="fetch/repair all small data packs (<=10 MiB files)")
    p_fetch = sub.add_parser("fetch", help="fetch one named data pack")
    p_fetch.add_argument("pack")
    p_fetch.add_argument("--allow-large", action="store_true",
                         help="explicit opt-in to download large files (>10 MiB)")
    args = ap.parse_args(argv)

    if args.cmd == "status":
        _out(dr.status())
        return 0
    if args.cmd == "verify":
        view = dr.status(verify_hashes=True)
        ok = bool(view.get("packs")) and view.get("installed_files") == view.get("total_files")
        _out({"ok": ok, "digest": dr.compact_digest(view), "status": view})
        return 0 if ok else 1
    if args.cmd == "fetch-small":
        man = dr.load_manifest()
        results = []
        ok = True
        for pid in (man.get("packs") or {}):
            r = dr.fetch_pack(pid)
            results.append(r)
            ok = ok and bool(r.get("ok"))
        _out({"ok": ok, "results": results, "digest": dr.compact_digest()})
        return 0 if ok else (2 if any(r.get("error_type") == "MissingData" for r in results) else 3)
    if args.cmd == "fetch":
        r = dr.fetch_pack(args.pack, allow_large=bool(args.allow_large))
        _out(r)
        if r.get("ok"):
            return 0
        return 2 if r.get("error_type") == "LargeDataOptional" else 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
