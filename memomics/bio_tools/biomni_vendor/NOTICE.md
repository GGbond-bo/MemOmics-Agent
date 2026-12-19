# Vendored Biomni tool source

- Upstream: `snap-stanford/biomni`, version `0.0.8` (from local snapshot `work/Biomni_src/biomni`).
- License: Apache License 2.0 — see `LICENSE-Biomni-Apache-2.0.txt`.
- Vendored for MemOmics P0 action-space execution: `biomni/tool/*.py` plus the minimal package
  modules needed by their imports (`config.py`, `llm.py`, `utils.py`, etc.).
- Local modification (2026-12-19): in `biomni/tool/bioimaging.py` the optional `nnunet` import
  is guarded; when `nnunet` is absent the module still imports and only nnUNet-based calls raise
  `ModuleNotFoundError(name="nnunet")`, which MemOmics' on-demand dependency runtime handles at
  execution time.
- Local modification (2026-12-19): `biomni/tool/__init__.py` lazily forwards
  `get_tool_decorated_functions`; importing an individual tool module no longer eagerly imports
  `biomni.utils`/`langchain_core`.
- No Python dependencies are bundled or preinstalled by this vendor copy. Dependencies are
  installed on demand by `memomics/bio_tools/on_demand_env.py` into the interpreter that runs the
  action, with records in `memomics_home/env_on_demand.json`.
