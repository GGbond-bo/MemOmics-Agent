# -*- coding: utf-8 -*-
"""task_done：以真实执行证据申请任务完成。

普通历史任务沿用“最新/指定成功回执 + 四个执行 hash”的完成协议。
科学待办可以额外绑定 execution_contract；此时工具调用、预期产物、阶段、
Claim 等级和验证报告必须彼此对应。所有证据通过后才会 mark_done/disarm/purge。
"""
import glob as _glob
import json
import os


_CLAIM_LEVELS = {f"C{index}": index for index in range(5)}
_CONTRACT_FIELDS = (
    "todo_id", "run_id", "tool_call_ids", "expected_artifacts", "validator_report",
    "validation_report", "claim_id", "claim_ids",
)
_MAX_CONTRACT_ITEMS = 256
_MAX_CONTRACT_PATH_CHARS = 1024

SCHEMA = {
    "name": "task_done",
    "description": (
        "申请当前会话任务完成。先核验真实执行回执；科学待办还须满足 execution_contract、"
        "实际产物、完整阶段、最低 Claim 等级和验证报告。验收通过后才置为 done、"
        "停止自动唤醒并清除 task_plan 残留；证据不足时保持未完成且不清理计划文件。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "一句话说明完成依据（产出文件/结论/交付物）"},
            "results_dir": {"type": "string", "description": "可选：会话 results 目录（默认自动取上下文）"},
            "run_id": {"type": "string", "description": "完成所依据的真实执行回执 ID；科学契约必须明确绑定"},
            "todo_id": {"type": "string", "description": "科学待办 ID；从当前 TodoStore 读取其执行契约"},
            "execution_contract": {
                "type": "object",
                "description": "科学完成契约：run_id、tool_call_ids、expected_artifacts，可含 validator_report/claim_ids",
                "properties": {
                    "todo_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "tool_call_ids": {"type": "array", "items": {"type": "string"}},
                    "expected_artifacts": {"type": "array", "items": {"type": "string"}},
                    "validator_report": {"type": "string"},
                    "claim_id": {"type": "string"},
                    "claim_ids": {"type": "array", "items": {"type": "string"}},
                },
            },
            "validation_report": {"type": "string", "description": "可选：results 目录内的 validator_report.json 相对路径"},
            "validator_report": {"type": "string", "description": "validation_report 的兼容别名"},
        },
        "required": [],
    },
}


def _enabled(value) -> bool:
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "on", "required")


def _load_manifest(results_dir: str) -> dict:
    """Missing manifests are legacy; an existing unreadable manifest fails closed."""
    path = os.path.join(results_dir, "analysis_manifest.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            manifest = json.load(handle)
    except Exception as exc:
        raise ValueError(f"analysis_manifest.json 读取失败: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("analysis_manifest.json 必须是 JSON object")
    return manifest


def _report_path(value, field: str = "validation_report") -> str:
    if isinstance(value, dict):
        value = value.get("path") or value.get("report")
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空路径字符串")
    return value.strip()


def _validation_requirement(results_dir: str, explicit_report: str = "",
                            contract_report: str = "", manifest: dict = None) -> tuple:
    """Read task-level validation requirements without trusting inline reports."""
    manifest = _load_manifest(results_dir) if manifest is None else manifest
    validation = manifest.get("validation") if isinstance(manifest.get("validation"), dict) else {}
    required = _enabled(manifest.get("validation_required")) or _enabled(validation.get("required"))
    explicit = _report_path(explicit_report)
    contracted = _report_path(contract_report, "execution_contract.validator_report")
    if explicit and contracted and os.path.normpath(explicit) != os.path.normpath(contracted):
        raise ValueError("validation_report 与 execution_contract.validator_report 不一致")
    declared = _report_path(
        manifest.get("validation_report") or manifest.get("validator_report")
        or validation.get("report") or validation.get("validator_report")
    )
    report = explicit or contracted or declared or os.path.join("claims", "validator_report.json")
    return required or bool(explicit) or bool(contracted), report


def _minimum_claim_level(manifest: dict) -> str:
    validation = manifest.get("validation") if isinstance(manifest.get("validation"), dict) else {}
    value = manifest.get("minimum_claim_level")
    if value in (None, ""):
        value = validation.get("minimum_claim_level")
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or value.strip().upper() not in _CLAIM_LEVELS:
        raise ValueError("minimum_claim_level 必须是 C0/C1/C2/C3/C4")
    return value.strip().upper()


def _read_validator_report(results_dir: str, report_path: str, run_id: str) -> tuple:
    """Read the exact versioned report bytes and validate all completion fields."""
    from memomics.bio_tools.scientific_validation import load_validation_evidence

    try:
        return load_validation_evidence(
            results_dir,
            report_path,
            kind="validator",
            expected_schema="memomics.validator_report.v1",
            expected_run_ids=[run_id],
            require_passed=True,
        )
    except ValueError as exc:
        raise ValueError(f"科学验证报告验收失败: {exc}") from exc


def _contract_values(contract: dict) -> dict:
    nested = contract.get("execution_contract")
    values = dict(nested) if isinstance(nested, dict) else {}
    values.update({key: contract[key] for key in _CONTRACT_FIELDS if key in contract})
    return values


def _comparable_contract_value(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return [_comparable_contract_value(item) for item in value]
    return value


def _store_items(todo_store) -> list:
    if todo_store is None:
        return []
    if isinstance(todo_store, list):
        items = todo_store
    elif callable(getattr(todo_store, "read", None)):
        items = todo_store.read()
    else:
        raise ValueError("todo_store 必须提供 read()")
    if not isinstance(items, list):
        raise ValueError("TodoStore.read() 必须返回 list")
    return items


def _resolve_execution_contract(todo_id: str = "", execution_contract: dict = None,
                                todo_store=None) -> tuple:
    """Resolve todo_id against the live store; an explicit contract is the other path."""
    requested_id = str(todo_id or "").strip()
    if execution_contract is not None and not isinstance(execution_contract, dict):
        raise ValueError("execution_contract 必须是 JSON object")
    explicit = dict(execution_contract) if isinstance(execution_contract, dict) else None
    explicit_values = _contract_values(explicit or {})
    contract_id = str(explicit_values.get("todo_id") or (explicit or {}).get("id") or "").strip()
    if requested_id and contract_id and requested_id != contract_id:
        raise ValueError("todo_id 与 execution_contract.todo_id 不一致")
    effective_id = requested_id or contract_id

    if effective_id and todo_store is not None:
        matches = [item for item in _store_items(todo_store)
                   if isinstance(item, dict) and str(item.get("id") or "") == effective_id]
        if len(matches) != 1:
            raise ValueError(f"科学待办 todo_id 未唯一匹配: {effective_id!r}")
        stored = matches[0]
        stored_values = _contract_values(stored)
        stored_is_scientific = any(key in stored_values for key in
                                   ("run_id", "tool_call_ids", "expected_artifacts",
                                    "validator_report", "validation_report"))
        if stored_is_scientific:
            # The live todo is authoritative.  A caller may repeat its contract,
            # but may not replace/add bindings at completion time.
            for key in ("run_id", "tool_call_ids", "expected_artifacts",
                        "validator_report", "validation_report"):
                if key in explicit_values:
                    if key not in stored_values or _comparable_contract_value(explicit_values[key]) != \
                            _comparable_contract_value(stored_values[key]):
                        raise ValueError(f"execution_contract.{key} 与 TodoStore 绑定不一致")
            return stored, effective_id
        if explicit is None:
            raise ValueError(f"待办 {effective_id!r} 没有科学 execution_contract")
        return explicit, effective_id

    if explicit is not None:
        return explicit, effective_id
    if requested_id:
        raise ValueError("仅传 todo_id 时必须提供当前 TodoStore，且待办需绑定科学执行契约")
    return None, ""


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside_results(root: str, path: str) -> bool:
    try:
        return os.path.commonpath((root, path)) == root
    except ValueError:
        return False


def _validate_expected_artifacts(results_dir: str, receipt: dict, contract: dict) -> list:
    values = _contract_values(contract)
    expected = values.get("expected_artifacts")
    if not isinstance(expected, list) or not expected:
        raise ValueError("execution_contract.expected_artifacts 必须是非空路径列表")
    if len(expected) > _MAX_CONTRACT_ITEMS:
        raise ValueError(f"expected_artifacts 超过 {_MAX_CONTRACT_ITEMS} 项上限")

    root = os.path.realpath(os.path.abspath(results_dir))
    expected_rows = []
    for index, declared in enumerate(expected):
        if not isinstance(declared, str) or not declared.strip():
            raise ValueError(f"expected_artifacts[{index}] 必须是非空字符串")
        declared = declared.strip()
        if len(declared) > _MAX_CONTRACT_PATH_CHARS:
            raise ValueError(f"expected_artifacts[{index}] 路径过长")
        absolute = os.path.abspath(declared if os.path.isabs(declared)
                                   else os.path.join(root, declared))
        real = os.path.realpath(absolute)
        if not _inside_results(root, real):
            raise ValueError(f"expected_artifacts 禁止逃逸 results_dir: {declared!r}")
        try:
            valid = os.path.isfile(real) and os.path.getsize(real) > 0
        except OSError:
            valid = False
        if not valid:
            raise ValueError(f"expected_artifacts 文件不存在、不是文件或为空: {declared!r}")
        expected_rows.append((declared, _path_key(real)))

    receipt_outputs = receipt.get("outputs")
    if not isinstance(receipt_outputs, list) or not receipt_outputs:
        raise ValueError("科学执行回执 outputs 必须覆盖 expected_artifacts")
    output_keys = set()
    for declared in receipt_outputs:
        if not isinstance(declared, str) or not declared.strip():
            raise ValueError("科学执行回执 outputs 含无效路径")
        declared = declared.strip()
        absolute = os.path.abspath(declared if os.path.isabs(declared)
                                   else os.path.join(root, declared))
        output_keys.add(_path_key(absolute))
    missing = [declared for declared, key in expected_rows if key not in output_keys]
    if missing:
        raise ValueError("expected_artifacts 未由执行回执 outputs 声明: " + ", ".join(missing))
    return [declared for declared, _ in expected_rows]


def _validate_scientific_receipt(results_dir: str, receipt: dict, contract: dict) -> dict:
    from memomics.bio_tools.execution_receipts import normalize_tool_call_ids

    values = _contract_values(contract)
    try:
        expected_ids = normalize_tool_call_ids(values.get("tool_call_ids"), required=True)
    except ValueError as exc:
        raise ValueError(f"execution_contract.tool_call_ids 无效: {exc}") from exc
    receipt_ids = normalize_tool_call_ids(receipt.get("tool_call_ids"), required=True)
    if len(expected_ids) != len(receipt_ids) or set(expected_ids) != set(receipt_ids):
        raise ValueError(
            "执行回执 tool_call_ids 与 execution_contract 不一致: "
            f"receipt={receipt_ids!r}, contract={expected_ids!r}"
        )

    stages = receipt.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("科学执行回执 stages 必须非空")
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict) or not str(stage.get("name") or "").strip():
            raise ValueError(f"科学执行回执 stages[{index}] 缺少 name")
        if stage.get("status") != "done":
            raise ValueError(
                f"科学执行回执阶段未完成: stages[{index}] "
                f"{stage.get('name')!r}={stage.get('status')!r}"
            )
    artifacts = _validate_expected_artifacts(results_dir, receipt, contract)
    return {"tool_call_ids": receipt_ids, "expected_artifacts": artifacts}


def _declared_claim_ids(source: dict) -> list:
    if not isinstance(source, dict):
        return []
    validation = source.get("validation") if isinstance(source.get("validation"), dict) else {}
    values = _contract_values(source)
    value = values.get("claim_ids")
    if value in (None, ""):
        value = validation.get("claim_ids")
    single = values.get("claim_id") or validation.get("claim_id")
    if value in (None, "") and single:
        value = [single]
    if value in (None, ""):
        return []
    if not isinstance(value, list) or not value:
        raise ValueError("claim_ids 必须是非空字符串列表")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("claim_ids 必须是非空字符串列表")
        item = item.strip()
        if item in result:
            raise ValueError(f"claim_ids 含重复项: {item!r}")
        result.append(item)
    return result


def _claim_rows(index: dict) -> dict:
    raw = index.get("claims") if isinstance(index, dict) and "claims" in index else index
    rows = []
    if isinstance(raw, dict):
        rows = list(raw.items())
    elif isinstance(raw, list):
        rows = [(None, item) for item in raw]
    else:
        raise ValueError("claims/index.json 必须是 claim 映射或包含 claims 列表")
    result = {}
    for key, claim in rows:
        if not isinstance(claim, dict):
            if raw is index:
                continue  # tolerate unrelated metadata in a legacy index
            raise ValueError("claims/index.json 含非 object claim")
        claim_id = str(claim.get("claim_id") or key or "").strip()
        if not claim_id:
            raise ValueError("claims/index.json 含缺少 claim_id 的记录")
        if claim_id in result:
            raise ValueError(f"claims/index.json 含重复 claim_id: {claim_id}")
        result[claim_id] = claim
    return result


def _claim_mentions_run(value, run_id: str) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "run_id" and isinstance(item, str) and item == run_id:
                return True
            if key == "run_ids" and isinstance(item, list) and run_id in item:
                return True
            if _claim_mentions_run(item, run_id):
                return True
    elif isinstance(value, list):
        return any(_claim_mentions_run(item, run_id) for item in value)
    return False


def _check_minimum_claims(results_dir: str, manifest: dict, contract: dict,
                          run_id: str) -> tuple:
    minimum = _minimum_claim_level(manifest)
    if not minimum:
        return "", []
    path = os.path.join(results_dir, "claims", "index.json")
    try:
        with open(path, encoding="utf-8") as handle:
            index = json.load(handle)
    except Exception as exc:
        raise ValueError(f"minimum_claim_level={minimum} 但 claims/index.json 读取失败: {exc}") from exc
    claims = _claim_rows(index)

    contract_ids = _declared_claim_ids(contract or {})
    manifest_ids = _declared_claim_ids(manifest)
    if contract_ids and manifest_ids and set(contract_ids) != set(manifest_ids):
        raise ValueError("execution_contract.claim_ids 与 manifest.claim_ids 不一致")
    selected_ids = contract_ids or manifest_ids
    if selected_ids:
        missing = [claim_id for claim_id in selected_ids if claim_id not in claims]
        if missing:
            raise ValueError("相关 claim 不存在: " + ", ".join(missing))
        selected = [(claim_id, claims[claim_id]) for claim_id in selected_ids]
    else:
        # Prefer claims explicitly tied to this execution.  If the legacy ledger
        # has no run links, the current session's claim index is the related set.
        linked = [(claim_id, claim) for claim_id, claim in claims.items()
                  if _claim_mentions_run(claim, run_id)]
        selected = linked or list(claims.items())
    if not selected:
        raise ValueError(f"minimum_claim_level={minimum} 但当前会话没有相关 claim")

    required_rank = _CLAIM_LEVELS[minimum]
    for claim_id, claim in selected:
        level = str(claim.get("level") or "").strip().upper()
        if level not in _CLAIM_LEVELS or _CLAIM_LEVELS[level] < required_rank:
            raise ValueError(
                f"claim {claim_id} level={level or 'missing'} 低于 minimum_claim_level={minimum}"
            )
        if str(claim.get("status") or "").strip().lower() != "confirmed":
            raise ValueError(f"claim {claim_id} status 必须为 confirmed")
    return minimum, [claim_id for claim_id, _ in selected]


def _completion_evidence(results_dir: str, run_id: str = "", validation_report: str = "",
                         execution_contract: dict = None) -> tuple:
    from memomics.bio_tools.execution_receipts import load_successful_receipt, successful_receipts

    contract_values = _contract_values(execution_contract or {})
    contract_run_id = contract_values.get("run_id")
    if execution_contract is not None:
        if not isinstance(contract_run_id, str) or not contract_run_id.strip():
            raise ValueError("科学 execution_contract 必须绑定非空 run_id")
        contract_run_id = contract_run_id.strip()
    if run_id and contract_run_id and str(run_id) != contract_run_id:
        raise ValueError("run_id 与 execution_contract.run_id 不一致")
    effective_run_id = str(run_id or contract_run_id or "").strip()
    if execution_contract is not None and not effective_run_id:
        raise ValueError("科学完成必须指定真实 run_id")

    if effective_run_id:
        receipt = load_successful_receipt(results_dir, effective_run_id)
    else:
        candidates = [item for item in successful_receipts(results_dir)
                      if item.get("execution_proof") is True]
        if not candidates:
            raise ValueError("没有带完整执行证明的成功回执，不能申请任务完成")
        receipt = max(candidates, key=lambda item: str(
            item.get("finished_at") or item.get("updated_at") or item["run_id"]))
    if receipt.get("execution_proof") is not True:
        raise ValueError("执行回执缺少 input/code/environment/output hash，不能用于任务完成")

    science = _validate_scientific_receipt(results_dir, receipt, execution_contract) \
        if execution_contract is not None else {}
    manifest = _load_manifest(results_dir)
    contract_report = contract_values.get("validator_report") or contract_values.get("validation_report") or ""
    required, report_path = _validation_requirement(
        results_dir, validation_report, contract_report, manifest)
    report = None
    report_reference = None
    if required:
        report, report_reference = _read_validator_report(results_dir, report_path, receipt["run_id"])
    minimum, claim_ids = _check_minimum_claims(
        results_dir, manifest, execution_contract or {}, receipt["run_id"])
    science.update({
        "minimum_claim_level": minimum,
        "claim_ids": claim_ids,
        "validator_reference": report_reference,
    })
    return receipt, report, report_path if required else "", science


def _purge(results_dir: str, reason: str) -> list:
    removed = []
    if not results_dir or not os.path.isdir(results_dir):
        return removed
    targets = [os.path.join(results_dir, "task_plan.md"), os.path.join(results_dir, "task_plan.done.md")]
    targets += _glob.glob(os.path.join(results_dir, ".wakeup*")) + _glob.glob(os.path.join(results_dir, ".self_check*"))
    for path in targets:
        try:
            if os.path.isfile(path):
                if os.path.basename(path).startswith("task_plan"):
                    try:
                        text = open(path, encoding="utf-8", errors="replace").read()
                        log_dir = os.path.join(results_dir, "log")
                        os.makedirs(log_dir, exist_ok=True)
                        with open(os.path.join(log_dir, "task_purge.log"), "a", encoding="utf-8") as log:
                            log.write(f"purged {os.path.basename(path)} ({len(text)} chars) reason={reason}\n")
                    except Exception:
                        pass
                os.remove(path)
                removed.append(os.path.basename(path))
        except Exception:
            continue
    return removed


def task_done(reason: str = "", results_dir: str = "", run_id: str = "",
              validation_report: str = "", todo_id: str = "",
              execution_contract: dict = None, todo_store=None,
              validator_report: str = "") -> str:
    rd = str(results_dir or "").strip()
    if not rd:
        try:
            from memomics.bio_tools.debate_analysis import get_session_results_dir
            rd = get_session_results_dir() or ""
        except Exception:
            rd = ""
    if not rd:
        return json.dumps({"ok": False, "error": "拿不到会话 results_dir，请显式传 results_dir 参数"},
                          ensure_ascii=False)
    out = {"ok": True, "results_dir": rd, "reason": reason}
    effective_todo_id = str(todo_id or "").strip()
    try:
        if validation_report and validator_report and os.path.normpath(validation_report) != os.path.normpath(validator_report):
            raise ValueError("validation_report 与 validator_report 参数不一致")
        explicit_report = validation_report or validator_report
        contract, effective_todo_id = _resolve_execution_contract(
            effective_todo_id, execution_contract, todo_store)
        receipt, report, report_path, science = _completion_evidence(
            rd, run_id, explicit_report, contract)
        out["run_id"] = receipt["run_id"]
        out["execution_proof"] = True
        if effective_todo_id:
            out["todo_id"] = effective_todo_id
        if contract is not None:
            out["execution_contract_verified"] = True
            out["tool_call_ids"] = science["tool_call_ids"]
            out["expected_artifacts"] = science["expected_artifacts"]
        if report is not None:
            out["validation_report"] = report_path
            out["validator"] = report
            out["validator_reference"] = science.get("validator_reference")
        if science.get("minimum_claim_level"):
            out["minimum_claim_level"] = science["minimum_claim_level"]
            out["claim_ids"] = science["claim_ids"]
    except Exception as exc:
        return json.dumps({
            "ok": False, "code": "COMPLETION_EVIDENCE_REQUIRED", "error": str(exc),
            "run_id": run_id, "todo_id": effective_todo_id, "results_dir": rd,
        }, ensure_ascii=False, indent=2)

    # This is the first mutation point.  Every evidence failure above returns
    # before mark_done/disarm/purge, so a declaration-only call changes nothing.
    try:
        from webui.runtime.run_gate import mark_done, disarm
        out["mark_done"] = bool(mark_done(rd, reason or "task_done 工具调用"))
        out["disarmed"] = bool(disarm(rd, "task_done: 任务已完成"))
    except Exception as exc:
        out["gate_error"] = str(exc)
    try:
        out["purged"] = _purge(rd, reason or "task_done")
    except Exception:
        out["purged"] = []
    return json.dumps(out, ensure_ascii=False, indent=2)


def _register():
    try:
        from tools.registry import registry
        registry.register(
            name="task_done",
            toolset="memomics",
            schema=SCHEMA,
            handler=lambda args, **kw: task_done(
                reason=args.get("reason", ""), results_dir=args.get("results_dir", ""),
                run_id=args.get("run_id", ""), validation_report=args.get("validation_report", ""),
                todo_id=args.get("todo_id", ""), execution_contract=args.get("execution_contract"),
                todo_store=kw.get("todo_store", kw.get("store")),
                validator_report=args.get("validator_report", "")),
        )
    except Exception:
        pass


_register()
