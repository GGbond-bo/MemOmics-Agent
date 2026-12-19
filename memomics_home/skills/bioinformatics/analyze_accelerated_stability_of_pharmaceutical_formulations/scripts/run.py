#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""analyze_accelerated_stability_of_pharmaceutical_formulations — MemOmics executable action entrypoint.

Thin wrapper only: delegates to memomics.bio_tools.biomni_actions.cli_main.
Missing Python packages are installed on demand into the interpreter executing this
script and recorded in MemOmics environment ledger (memomics_home/env_on_demand.json).
"""
import sys
from pathlib import Path


def _repo_root():
    for parent in Path(__file__).resolve().parents:
        if (parent / "memomics" / "bio_tools" / "biomni_actions.py").is_file():
            return parent
    raise RuntimeError("MemOmics repo root not found from " + __file__)


_ROOT = _repo_root()
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from memomics.bio_tools.biomni_actions import cli_main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(cli_main("analyze_accelerated_stability_of_pharmaceutical_formulations", sys.argv[1:]))
