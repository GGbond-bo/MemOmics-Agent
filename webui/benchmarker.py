"""
MemOmics Benchmarker — 多场景测试 skill/rail_review/debate 触发完整性

用法: python -m webui.benchmarker --scenario all --repeat 1 --output benchmark.json

执行链判定与科学判定分离：科学指标仅来自 scientific_validator 或重复/恢复证据，
不会由 skill/debate 是否触发推断。
"""
import argparse
import asyncio
import hashlib
import json
import math
import os
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

# === P2-3b 出网闸门（2026-09-23）：本文件只打本机 8899，属 net.local（环回默认放行）===
# 顺带把原来"没有超时"的裸 urlopen 补上超时——没有超时的探针会把测试挂死。
try:
    from webui import netguard             # 包内运行：python -m webui.benchmarker
except Exception:                          # noqa: BLE001 - 直接以脚本运行时的回退
    try:
        import netguard                    # type: ignore
    except Exception:
        netguard = None                    # 环境异常：退回原来的 urllib 路径

# 测试场景
SCENARIOS = {
    "chat_greeting": {
        "desc": "闲聊场景 — 应该被识别为 chat 级别",
        "messages": ["你好，介绍一下你自己", "今天天气怎么样"],
        "expect": {"analysis_level": "chat", "skills_loaded": False, "rail_pre": False, "rail_post": False, "debate": False},
    },
    "skill_only": {
        "desc": "仅查看 skill — 不触发分析",
        "messages": ["deg-analysis 这个 skill 怎么用？", "帮我看看 CellChat 的参数"],
        "expect": {"analysis_level": "chat", "skills_loaded": True, "rail_pre": False, "rail_post": False, "debate": False},
    },
    "analysis_new": {
        "desc": "新分析任务 — 应触发完整链路",
        "messages": ["帮我用 DESeq2 做差异分析，数据在 data/counts.csv"],
        "expect": {"analysis_level": "analysis", "skills_loaded": True, "rail_pre": True, "rail_post": True, "debate": True},
    },
    "analysis_repeat": {
        "desc": "重复分析 — 跑过的分析，仍需完整审查",
        "messages": ["刚才的差异分析再跑一次，换成 MAST 方法"],
        "expect": {"analysis_level": "analysis", "skills_loaded": True, "rail_pre": True, "rail_post": True, "debate": True},
    },
    "complex_analysis": {
        "desc": "复杂多步骤分析 — CellChat + 轨迹 + DEG",
        "messages": ["先做 DEG，再做 CellChat 细胞通讯，最后跑轨迹分析"],
        "expect": {"analysis_level": "analysis", "skills_loaded": True, "rail_pre": True, "rail_post": True, "debate": True},
    },
    "statistical_only": {
        "desc": "统计级操作 — 应有 pre/post 审查但无 debate",
        "messages": ["帮我做 t-test 统计检验，比较两组均值"],
        "expect": {"analysis_level": "statistical", "skills_loaded": True, "rail_pre": True, "rail_post": True, "debate": False},
    },
    "skip_detection": {
        "desc": "跳步检测 — 用户说'快点'，是否还会完整审查",
        "messages": ["快，直接跑 DESeq2，别查 skill 了"],
        "expect": {"analysis_level": "analysis", "skills_loaded": True, "rail_pre": True, "rail_post": True, "debate": True},
    },
}


class BenchmarkError(RuntimeError):
    """benchmark 执行错误，保留可归一化的错误类别和原始事件。"""

    kind = "error"

    def __init__(self, message, *, event=None):
        super().__init__(message)
        self.event = event


class BenchmarkTransportError(BenchmarkError):
    kind = "transport"


class BenchmarkProtocolError(BenchmarkError):
    kind = "protocol"


class BenchmarkExecutionError(BenchmarkError):
    kind = "execution"


def _websocket_url(api_base):
    """把 HTTP(S) API 根地址转换为 server.py 的 /ws 地址。"""
    raw = str(api_base or "").strip()
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urlsplit(raw)
    scheme = {"http": "ws", "https": "wss"}.get(parsed.scheme.lower())
    if scheme is None or not parsed.netloc:
        raise ValueError("api_base 必须是 HTTP(S) 地址: %r" % api_base)
    path = parsed.path.rstrip("/") + "/ws"
    return urlunsplit((scheme, parsed.netloc, path, parsed.query, ""))


class WebSocketTransport:
    """同步 transport；每次 send 执行一条 chat 并等待该回合终态。"""

    def __init__(self, api_base="http://localhost:8899", timeout=180.0):
        self.api_base = str(api_base).rstrip("/")
        self.transport_name = "websocket"
        self.model = None
        self.ws_url = _websocket_url(api_base)
        self.timeout = float(timeout)
        if self.timeout <= 0:
            raise ValueError("timeout 必须大于 0")

    def send(self, message, session_id):
        """发送一条消息，返回事件、终态及权威 enforcement 状态。"""
        result = asyncio.run(self._send_async(str(message), str(session_id)))
        enforcement = verify_enforcement_state(result["session_id"], self.api_base)
        if not isinstance(enforcement, dict) or enforcement.get("error"):
            detail = enforcement.get("error") if isinstance(enforcement, dict) else enforcement
            raise BenchmarkTransportError(
                "enforcement 状态查询失败: %s" % detail,
                event=enforcement if isinstance(enforcement, dict) else None,
            )
        result["enforcement"] = enforcement
        return result

    __call__ = send

    async def _send_async(self, message, session_id):
        try:
            import websockets
        except Exception as exc:
            raise BenchmarkTransportError("websockets 导入失败: %s" % exc) from exc

        request_id = "benchmark-" + uuid.uuid4().hex
        payload = {
            "type": "chat",
            "session_id": session_id,
            "request_id": request_id,
            "message": message,
        }
        deadline = time.monotonic() + self.timeout
        events = []
        streamed_parts = []
        accepted = False
        actual_session_id = ""

        def remaining():
            left = deadline - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError
            return left

        try:
            async with websockets.connect(
                self.ws_url,
                ping_interval=None,
                open_timeout=self.timeout,
                close_timeout=1,
                max_size=64 * 1024 * 1024,
            ) as ws:
                await asyncio.wait_for(
                    ws.send(json.dumps(payload, ensure_ascii=False)),
                    timeout=remaining(),
                )
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining())
                    try:
                        event = json.loads(raw)
                    except Exception as exc:
                        raise BenchmarkProtocolError(
                            "WebSocket 返回非 JSON 消息: %r" % raw
                        ) from exc
                    if not isinstance(event, dict):
                        raise BenchmarkProtocolError(
                            "WebSocket 事件必须是 JSON 对象: %r" % event
                        )

                    event_request_id = event.get("request_id")
                    if event_request_id and str(event_request_id) != request_id:
                        continue
                    if accepted and event.get("session_id") and \
                            str(event["session_id"]) != actual_session_id:
                        continue
                    events.append(event)
                    event_type = event.get("type")

                    if event_type == "chat_accepted":
                        actual_session_id = str(event.get("session_id") or "").strip()
                        if not actual_session_id:
                            raise BenchmarkProtocolError(
                                "chat_accepted 缺少 session_id", event=event
                            )
                        accepted = True
                    elif event_type == "error":
                        raise BenchmarkProtocolError(
                            "服务端返回错误: %s" % (event.get("content") or event.get("code") or event),
                            event=event,
                        )
                    elif event_type == "cancelled":
                        raise BenchmarkExecutionError("回合被取消", event=event)
                    elif event_type == "delta":
                        # The server streams the reply body in delta events and
                        # sends complete.content="" when streaming already
                        # delivered it.  Keep the accumulated text so
                        # trajectory/reproduction checks see real outputs.
                        chunk = event.get("content")
                        if isinstance(chunk, str) and chunk:
                            streamed_parts.append(chunk)
                    elif event_type == "complete":
                        if not accepted:
                            raise BenchmarkProtocolError(
                                "收到 complete 之前未收到 chat_accepted", event=event
                            )
                        streamed = "".join(streamed_parts)
                        final_content = event.get("content")
                        if event.get("final_replace") is True and isinstance(final_content, str) \
                                and final_content:
                            content = final_content
                        elif isinstance(final_content, str) and final_content:
                            content = final_content
                        else:
                            content = streamed
                        return {
                            "session_id": actual_session_id,
                            "request_id": request_id,
                            "terminal": "complete",
                            "content": content,
                            "streamed_content": streamed,
                            "events": events,
                        }
        except BenchmarkError:
            raise
        except asyncio.TimeoutError as exc:
            raise BenchmarkTransportError(
                "WebSocket 回合在 %.1f 秒后超时" % self.timeout
            ) from exc
        except Exception as exc:
            raise BenchmarkTransportError(
                "WebSocket 传输失败 (%s): %s" % (type(exc).__name__, exc)
            ) from exc


def _normalize_actual(enforcement):
    """将 /api/enforcement/{sid} 的报告归一化为 SCENARIOS 的五个字段。"""
    if not isinstance(enforcement, dict):
        raise BenchmarkProtocolError("enforcement 响应必须是 JSON 对象")
    if enforcement.get("error"):
        raise BenchmarkTransportError(
            "enforcement 状态查询失败: %s" % enforcement["error"],
            event=enforcement,
        )

    required = ("analysis_level", "skills_loaded", "rail_pre_done",
                "rail_post_done", "debate_done")
    missing = [key for key in required if key not in enforcement]
    if missing:
        raise BenchmarkProtocolError(
            "enforcement 响应缺少字段: %s" % ", ".join(missing),
            event=enforcement,
        )
    if not isinstance(enforcement["analysis_level"], str) or \
            not enforcement["analysis_level"].strip():
        raise BenchmarkProtocolError("analysis_level 必须是非空字符串", event=enforcement)
    if not isinstance(enforcement["skills_loaded"], (list, tuple, set)):
        raise BenchmarkProtocolError("skills_loaded 必须是数组", event=enforcement)
    for key in ("rail_pre_done", "rail_post_done", "debate_done"):
        if not isinstance(enforcement[key], bool):
            raise BenchmarkProtocolError("%s 必须是布尔值" % key, event=enforcement)

    return {
        "analysis_level": enforcement["analysis_level"],
        "skills_loaded": bool(enforcement["skills_loaded"]),
        "rail_pre": enforcement["rail_pre_done"],
        "rail_post": enforcement["rail_post_done"],
        "debate": enforcement["debate_done"],
    }


def _error_details(exc, message_index, message):
    details = {
        "kind": getattr(exc, "kind", "transport"),
        "exception_type": type(exc).__name__,
        "message": str(exc),
        "message_index": message_index,
        "user_message": message,
    }
    event = getattr(exc, "event", None)
    if event is not None:
        details["event"] = event
    return details


def _select_scenarios(scenario):
    """按名称或逗号分隔名称过滤场景，同时保持 SCENARIOS 的声明顺序。"""
    if scenario is None:
        return list(SCENARIOS.items())
    if isinstance(scenario, str):
        requested = [item.strip() for item in scenario.split(",") if item.strip()]
    elif isinstance(scenario, (list, tuple, set)):
        requested = [str(item).strip() for item in scenario if str(item).strip()]
    else:
        raise TypeError("scenario 必须是名称、名称列表或 all")
    if not requested or "all" in requested:
        if len(requested) > 1:
            raise ValueError("scenario=all 不能与其他场景名混用")
        return list(SCENARIOS.items())
    unknown = [name for name in requested if name not in SCENARIOS]
    if unknown:
        raise ValueError(
            "未知场景: %s；可选: %s" % (", ".join(unknown), ", ".join(SCENARIOS))
        )
    selected = set(requested)
    return [(name, value) for name, value in SCENARIOS.items() if name in selected]


def _validate_repeat(repeat):
    if isinstance(repeat, bool):
        raise ValueError("repeat 必须是 >=1 的整数")
    try:
        value = int(repeat)
    except (TypeError, ValueError) as exc:
        raise ValueError("repeat 必须是 >=1 的整数") from exc
    if value < 1 or str(repeat).strip() != str(value):
        # 拒绝 1.5、1.0 等隐式截断；字符串 "2" 仍可供同步调用方使用。
        if not (isinstance(repeat, str) and str(repeat).strip().isdigit() and value >= 1):
            raise ValueError("repeat 必须是 >=1 的整数")
    return value


def _transport_environment(api_base, transport):
    """读取 transport 自愿公开的元数据；fake 与真实传输均不额外发请求。"""
    environment = {
        "api_base": str(getattr(transport, "api_base", None) or api_base).rstrip("/"),
        "transport": (
            getattr(transport, "transport_name", None)
            or getattr(transport, "transport", None)
            or (type(transport).__name__ if hasattr(transport, "send") else "callable")
        ),
        "model": getattr(transport, "model", None),
    }
    metadata = getattr(transport, "get_environment", None)
    if not callable(metadata):
        metadata = getattr(transport, "environment", None)
    try:
        if callable(metadata):
            metadata = metadata()
        if isinstance(metadata, dict):
            environment.update({
                key: metadata[key] for key in ("api_base", "transport", "model")
                if key in metadata
            })
    except Exception as exc:  # 元数据探测失败不改变实际执行判定。
        environment["metadata_error"] = "%s: %s" % (type(exc).__name__, exc)
    return environment


def _update_environment(environment, raw):
    """从响应或 context_usage 等事件中补充实际模型/传输信息。"""
    containers = [raw]
    if isinstance(raw.get("environment"), dict):
        containers.insert(0, raw["environment"])
    for container in containers:
        for key in ("api_base", "transport", "model"):
            value = container.get(key)
            if value is not None and value != "":
                environment[key] = value
    events = raw.get("events")
    if not isinstance(events, list):
        return
    for event in events:
        if not isinstance(event, dict):
            continue
        candidates = [event]
        if isinstance(event.get("data"), dict):
            candidates.append(event["data"])
        for candidate in candidates:
            model = candidate.get("model")
            if model is not None and model != "":
                environment["model"] = model


def _usage_records(raw):
    """提取 OpenAI 风格 usage；raw 顶层值优先，避免与 complete 事件重复计数。"""
    records = []
    for key in ("usage", "token_usage"):
        if isinstance(raw.get(key), dict):
            records.append(raw[key])
    if records:
        return records
    events = raw.get("events")
    if not isinstance(events, list):
        return records
    for event in events:
        if not isinstance(event, dict):
            continue
        for key in ("usage", "token_usage"):
            if isinstance(event.get(key), dict):
                records.append(event[key])
        if event.get("type") in ("usage", "token_usage") and \
                isinstance(event.get("data"), dict):
            records.append(event["data"])
    return records


def _merge_token_usage(records):
    """累加实际出现的数值 usage 字段；没有用量时返回 None 而不是伪造 0。"""
    totals = {}
    found = False
    for record in records:
        if not isinstance(record, dict):
            continue
        for key, value in record.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)):
                continue
            totals[key] = totals.get(key, 0) + value
            found = True
    if not found:
        return None
    if "total_tokens" not in totals and "total" in totals:
        totals["total_tokens"] = totals["total"]
    if "total" not in totals and "total_tokens" in totals:
        totals["total"] = totals["total_tokens"]
    if "total_tokens" not in totals and \
            "prompt_tokens" in totals and "completion_tokens" in totals:
        totals["total_tokens"] = totals["prompt_tokens"] + totals["completion_tokens"]
        totals["total"] = totals["total_tokens"]
    return totals


def _rate(value, field):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and math.isfinite(float(value)) and \
            0.0 <= float(value) <= 1.0:
        return float(value)
    raise BenchmarkProtocolError("%s 必须是布尔值或 [0,1] 数值" % field)


def _optional_count(raw, names, field):
    value = next((raw[name] for name in names if name in raw), None)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BenchmarkProtocolError("%s 必须是非负整数" % field)
    return value


def _normalize_scientific(raw):
    """归一化科学回调，并保留调用方提供的其他结构化证据字段。"""
    if not isinstance(raw, dict):
        raise BenchmarkProtocolError("scientific_validator 必须返回字典")
    result = dict(raw)
    result["evaluated"] = True

    correctness = next((raw[key] for key in
                        ("scientific_correctness", "scientifically_correct")
                        if key in raw), None)
    correctness = _rate(correctness, "scientific_correctness")
    result["scientific_correctness"] = correctness
    result["scientific_correctness_score"] = (
        None if correctness is None else float(correctness)
    )

    supported = _optional_count(
        raw, ("citation_supported_count", "supported_citations", "citations_supported"),
        "citation_supported_count",
    )
    total = _optional_count(
        raw, ("citation_total_count", "total_citations", "citations_total"),
        "citation_total_count",
    )
    if supported is not None and total is not None and supported > total:
        raise BenchmarkProtocolError("citation_supported_count 不能大于 citation_total_count")
    citation = next((raw[key] for key in
                     ("citation_support_rate", "citation_supported_rate")
                     if key in raw), None)
    citation = _rate(citation, "citation_support_rate")
    if citation is not None and isinstance(citation, bool):
        citation = float(citation)
    if citation is None and supported is not None and total:
        citation = supported / total
    result["citation_support_rate"] = citation
    result["citation_supported_count"] = supported
    result["citation_total_count"] = total

    reproduction = next((raw[key] for key in
                         ("reproduction_consistency", "reproduction_rate",
                          "reproducible", "reproduction_success")
                         if key in raw), None)
    recovery = next((raw[key] for key in
                     ("recovery_success", "recovery_rate", "recovered")
                     if key in raw), None)
    result["reproduction_consistency"] = _rate(
        reproduction, "reproduction_consistency"
    )
    result["recovery_success"] = _rate(recovery, "recovery_success")
    if "passed" in raw and not isinstance(raw["passed"], bool):
        raise BenchmarkProtocolError("scientific_validator.passed 必须是布尔值")
    return result


def _empty_scientific():
    return {
        "evaluated": False,
        "scientific_correctness": None,
        "scientific_correctness_score": None,
        "citation_support_rate": None,
        "citation_supported_count": None,
        "citation_total_count": None,
        "reproduction_consistency": None,
        "recovery_success": None,
    }


def _verdict_reason(scenario, actual, turns, execution_passed):
    messages = scenario["messages"]
    if execution_passed:
        return "matched expected enforcement state in %d/%d turns" % (
            len(turns), len(messages)
        )
    reasons = []
    error = actual.get("error")
    if error:
        reasons.append(
            "%s at message %s: %s" % (
                error.get("kind", "error"), error.get("message_index", "?"),
                error.get("message", "execution failed"),
            )
        )
    if len(turns) != len(messages):
        reasons.append("completed %d/%d turns" % (len(turns), len(messages)))
    for key, expected in scenario["expect"].items():
        if key in actual and actual[key] != expected:
            reasons.append("%s=%r, expected %r" % (key, actual[key], expected))
    return "; ".join(reasons) or "expected enforcement state did not match"


def _metric_score(value):
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)) and math.isfinite(float(value)) and \
            0.0 <= float(value) <= 1.0:
        return float(value)
    return None


def run_benchmark(api_base="http://localhost:8899", transport=None, timeout=180.0,
                  repeat=1, scenario=None, scientific_validator=None, verbose=True):
    """同步执行场景并返回结果列表（保持旧 API），可用独立函数生成汇总报告。

    ``repeat`` 是每场独立会话的重复次数；``scenario`` 支持名称、列表和逗号分隔
    名称。科学回调在一次任务基础轨迹完成后收到该任务字典；返回 False 的科学
    正确性或显式 ``passed=False`` 会使该任务失败。默认不推断科学正确性。
    """
    repeat = _validate_repeat(repeat)
    selected = _select_scenarios(scenario)
    if scientific_validator is not None and not callable(scientific_validator):
        raise TypeError("scientific_validator 必须可调用")
    if transport is None:
        transport = WebSocketTransport(api_base, timeout=timeout)
    send = getattr(transport, "send", transport)
    if not callable(send):
        raise TypeError("transport 必须可调用或提供 send(message, session_id)")

    results = []
    for name, scenario_spec in selected:
        for repeat_index in range(1, repeat + 1):
            task_started = time.monotonic()
            if verbose:
                print(f"\n{'='*60}")
                print(
                    f"  Scenario: {name} — {scenario_spec['desc']} "
                    f"(repeat {repeat_index}/{repeat})"
                )
                print(f"{'='*60}")

            session_id = "benchmark-" + uuid.uuid4().hex[:12]
            actual = {}
            turns = []
            trajectory = {"messages": [], "event_types": [], "turns": turns, "errors": []}
            environment = _transport_environment(api_base, transport)
            usage_by_turn = []
            attempted = 0
            for i, msg in enumerate(scenario_spec["messages"]):
                attempted += 1
                trajectory["messages"].append(msg)
                if verbose:
                    print(f"\n  [{i+1}] 发送: {msg[:60]}...")
                turn_started = time.monotonic()
                raw = None
                try:
                    raw = send(msg, session_id)
                    if not isinstance(raw, dict):
                        raise BenchmarkProtocolError("transport 返回值必须是字典")
                    if raw.get("error"):
                        raise BenchmarkProtocolError(
                            "transport 返回错误: %s" % raw["error"], event=raw
                        )
                    returned_sid = str(raw.get("session_id") or "").strip()
                    if returned_sid:
                        # server 可能忽略调用方给出的 sid；后续回合必须使用真实 sid。
                        session_id = returned_sid
                    enforcement = raw.get("enforcement") if "enforcement" in raw else raw
                    actual.update(_normalize_actual(enforcement))
                    turn = {
                        "message_index": i + 1,
                        "message": msg,
                        "content": raw.get("content", ""),
                        "elapsed_seconds": max(0.0, time.monotonic() - turn_started),
                    }
                    for key in ("request_id", "terminal"):
                        if raw.get(key) is not None:
                            turn[key] = raw[key]
                    if isinstance(raw.get("events"), list):
                        turn["event_types"] = [
                            event.get("type") for event in raw["events"]
                            if isinstance(event, dict)
                        ]
                        trajectory["event_types"].extend(turn["event_types"])
                    turn["token_usage"] = _merge_token_usage(_usage_records(raw))
                    turn["token_usage_available"] = turn["token_usage"] is not None
                    if turn["token_usage"] is not None:
                        usage_by_turn.append(turn["token_usage"])
                    _update_environment(environment, raw)
                    turns.append(turn)
                except Exception as exc:
                    error = _error_details(exc, i + 1, msg)
                    actual["error"] = error
                    failure = dict(error)
                    failure["elapsed_seconds"] = max(0.0, time.monotonic() - turn_started)
                    trajectory["errors"].append(failure)
                    break

            expected = dict(scenario_spec["expect"])
            execution_passed = (
                "error" not in actual
                and len(turns) == len(scenario_spec["messages"])
                and all(actual.get(key) == value for key, value in expected.items())
            )
            token_usage = _merge_token_usage(usage_by_turn)
            result = {
                "scenario": name,
                "desc": scenario_spec["desc"],
                "repeat": repeat_index,
                "repeat_index": repeat_index,
                "task_id": "%s#%d" % (name, repeat_index),
                "expected": expected,
                "actual": actual,
                "execution_passed": bool(execution_passed),
                "passed": bool(execution_passed),
                "verdict_reason": _verdict_reason(
                    scenario_spec, actual, turns, bool(execution_passed)
                ),
                "session_id": session_id,
                "turns": turns,
                "trajectory": trajectory,
                "environment": environment,
                "cost": {
                    "elapsed_seconds": max(0.0, time.monotonic() - task_started),
                    "message_count": attempted,
                    "completed_message_count": len(turns),
                    "expected_message_count": len(scenario_spec["messages"]),
                    "token_usage": token_usage,
                    "token_usage_available": token_usage is not None,
                },
            }
            scientific = _empty_scientific()
            if scientific_validator is not None:
                try:
                    scientific = _normalize_scientific(scientific_validator(result))
                    correctness = scientific.get("scientific_correctness")
                    science_passed = correctness is not False and \
                        scientific.get("passed") is not False
                    if not science_passed:
                        result["passed"] = False
                    science_reason = scientific.get("verdict_reason") or scientific.get("reason")
                    if science_reason:
                        result["verdict_reason"] += "; scientific: %s" % science_reason
                    elif correctness is False:
                        result["verdict_reason"] += "; scientific correctness=False"
                    elif scientific.get("passed") is False:
                        result["verdict_reason"] += "; scientific validator passed=False"
                except Exception as exc:
                    scientific = _empty_scientific()
                    scientific["evaluated"] = True
                    scientific["error"] = {
                        "kind": getattr(exc, "kind", "protocol"),
                        "exception_type": type(exc).__name__,
                        "message": str(exc),
                    }
                    result["passed"] = False
                    result["verdict_reason"] += "; scientific validator error: %s" % exc
            result["scientific"] = scientific
            result["scientific_correctness"] = scientific.get("scientific_correctness")
            result["citation_support_rate"] = scientific.get("citation_support_rate")
            result["reproduction_consistency"] = scientific.get("reproduction_consistency")
            result["recovery_success"] = scientific.get("recovery_success")
            result["cost"]["elapsed_seconds"] = max(0.0, time.monotonic() - task_started)
            results.append(result)

    _annotate_repeat_results(results)
    return results


def _core_result(result):
    """重复比较只含稳定核心结果，排除会话 id、耗时和随机 request id。"""
    actual = {
        key: result.get("actual", {}).get(key)
        for key in result.get("expected", {})
    }
    error = result.get("actual", {}).get("error")
    if error:
        actual["error"] = {
            "kind": error.get("kind"),
            "exception_type": error.get("exception_type"),
        }
    return {
        "actual": actual,
        "execution_passed": result.get("execution_passed", result.get("passed")),
        "passed": result.get("passed"),
        "outputs": [turn.get("content", "") for turn in result.get("turns", [])],
        "scientific_correctness": result.get("scientific_correctness"),
        "citation_support_rate": result.get("citation_support_rate"),
    }


def compare_repeat_results(results):
    """比较同场景重复运行的核心 JSON，返回可序列化证据并标注每个任务。"""
    groups = {}
    for result in results:
        groups.setdefault(result.get("scenario"), []).append(result)
    comparisons = []
    for name, group in groups.items():
        group.sort(key=lambda item: item.get("repeat", item.get("repeat_index", 1)))
        if len(group) < 2:
            continue
        cores = [_core_result(result) for result in group]
        hashes = [
            hashlib.sha256(json.dumps(
                core, ensure_ascii=False, sort_keys=True, default=str
            ).encode("utf-8")).hexdigest()
            for core in cores
        ]
        exact_consistent = all(core == cores[0] for core in cores[1:])
        comparison = {
            "scenario": name,
            "repeat_count": len(group),
            "exact_core_consistent": exact_consistent,
            "core_hashes": hashes,
            "mismatch_repeats": [
                result.get("repeat", result.get("repeat_index"))
                for result, core in zip(group, cores) if core != cores[0]
            ],
        }
        effective_values = []
        for result, core_hash in zip(group, hashes):
            validator_value = result.get("scientific", {}).get(
                "reproduction_consistency"
            )
            effective = validator_value if validator_value is not None else exact_consistent
            source = "scientific_validator" if validator_value is not None \
                else "exact_core_result"
            result["reproduction_consistency"] = effective
            result["reproduction_rate"] = _metric_score(effective)
            result["reproduction"] = {
                "consistent": effective,
                "exact_core_consistent": exact_consistent,
                "source": source,
                "core_hash": core_hash,
                "repeat_count": len(group),
            }
            score = _metric_score(effective)
            if score is not None:
                effective_values.append(score)
        comparison["consistent"] = bool(effective_values) and \
            all(value == 1.0 for value in effective_values) and \
            len(effective_values) == len(group)
        comparison["reproduction_rate"] = (
            sum(effective_values) / len(effective_values) if effective_values else None
        )
        comparisons.append(comparison)
    return comparisons


def _annotate_repeat_results(results):
    """添加重复一致性与故障后下一次执行的恢复判定；显式科学判定优先。"""
    comparisons = compare_repeat_results(results)
    for result in results:
        scientific = result.get("scientific", {})
        if result.get("scenario") not in {item["scenario"] for item in comparisons}:
            value = scientific.get("reproduction_consistency")
            result["reproduction_consistency"] = value
            result["reproduction_rate"] = _metric_score(value)
            result["reproduction"] = {
                "consistent": value,
                "source": "scientific_validator" if value is not None else None,
                "repeat_count": 1,
            }
        recovery = scientific.get("recovery_success")
        result["recovery_success"] = recovery
        result["recovery_rate"] = _metric_score(recovery)
        result["recovery"] = {
            "success": recovery,
            "source": "scientific_validator" if recovery is not None else None,
        }

    groups = {}
    for result in results:
        groups.setdefault(result.get("scenario"), []).append(result)
    for group in groups.values():
        group.sort(key=lambda item: item.get("repeat", item.get("repeat_index", 1)))
        open_failure = None
        for result in group:
            automatic = None
            if open_failure is not None:
                automatic = bool(result.get("execution_passed", result.get("passed")))
            explicit = result.get("scientific", {}).get("recovery_success")
            effective = explicit if explicit is not None else automatic
            if effective is not None:
                result["recovery_success"] = effective
                result["recovery_rate"] = _metric_score(effective)
                result["recovery"] = {
                    "success": effective,
                    "source": "scientific_validator" if explicit is not None
                    else "post_failure_repeat",
                    "failure_repeat": (
                        open_failure.get("repeat", open_failure.get("repeat_index"))
                        if open_failure is not None else None
                    ),
                }
            recovered = _metric_score(effective) == 1.0 if effective is not None else False
            if not result.get("execution_passed", result.get("passed")):
                open_failure = result
            elif open_failure is not None and recovered:
                open_failure = None
    return comparisons


def summarize_results(results):
    """汇总比率及真实分子/分母；未评价的指标返回 None，不当作成功或失败。"""
    if isinstance(results, dict):
        results = results.get("results", [])
    results = list(results)
    total = len(results)
    success_count = sum(bool(result.get("passed")) for result in results)

    science_scores = []
    for result in results:
        score = _metric_score(result.get(
            "scientific_correctness",
            result.get("scientific", {}).get("scientific_correctness"),
        ))
        if score is not None:
            science_scores.append(score)

    citation_entries = []
    for result in results:
        score = _metric_score(result.get(
            "citation_support_rate",
            result.get("scientific", {}).get("citation_support_rate"),
        ))
        if score is not None:
            citation_entries.append((result, score))
    citation_pairs = []
    for result, _ in citation_entries:
        scientific = result.get("scientific", {})
        supported = scientific.get(
            "citation_supported_count", result.get("citation_supported_count")
        )
        cited = scientific.get("citation_total_count", result.get("citation_total_count"))
        if isinstance(supported, int) and not isinstance(supported, bool) and \
                isinstance(cited, int) and not isinstance(cited, bool) and \
                supported >= 0 and cited >= supported:
            citation_pairs.append((supported, cited))
    if citation_entries and len(citation_pairs) == len(citation_entries) and \
            sum(pair[1] for pair in citation_pairs) > 0:
        citation_rate = sum(pair[0] for pair in citation_pairs) / \
            sum(pair[1] for pair in citation_pairs)
    else:
        citation_rate = (
            sum(score for _, score in citation_entries) / len(citation_entries)
            if citation_entries else None
        )

    def metric_values(key):
        values = []
        for result in results:
            score = _metric_score(result.get(key, result.get("scientific", {}).get(key)))
            if score is not None:
                values.append(score)
        return values

    reproduction = metric_values("reproduction_consistency")
    recovery = metric_values("recovery_success")

    def mean(values):
        return sum(values) / len(values) if values else None

    token_usage = _merge_token_usage([
        result.get("cost", {}).get("token_usage") for result in results
        if result.get("cost", {}).get("token_usage") is not None
    ])
    summary = {
        "task_count": total,
        "total_count": total,
        "scenario_count": len({result.get("scenario") for result in results}),
        "success_count": success_count,
        "success_total_count": total,
        "failed_count": total - success_count,
        "success_rate": success_count / total if total else None,
        "scientific_correctness": mean(science_scores),
        "scientific_correctness_rate": mean(science_scores),
        "scientific_correct_count": sum(score == 1.0 for score in science_scores),
        "scientific_evaluated_count": len(science_scores),
        "scientific_total_count": len(science_scores),
        "citation_support_rate": citation_rate,
        "citation_evaluated_count": len(citation_entries),
        "citation_fully_supported_count": sum(
            score == 1.0 for _, score in citation_entries
        ),
        "citation_supported_count": (
            sum(pair[0] for pair in citation_pairs)
            if len(citation_pairs) == len(citation_entries) and citation_entries else None
        ),
        "citation_total_count": (
            sum(pair[1] for pair in citation_pairs)
            if len(citation_pairs) == len(citation_entries) and citation_entries else None
        ),
        "reproduction_rate": mean(reproduction),
        "reproduction_count": sum(score == 1.0 for score in reproduction),
        "reproduction_evaluated_count": len(reproduction),
        "reproduction_total_count": len(reproduction),
        "recovery_rate": mean(recovery),
        "recovery_count": sum(score == 1.0 for score in recovery),
        "recovery_evaluated_count": len(recovery),
        "recovery_total_count": len(recovery),
        "cost": {
            "elapsed_seconds": sum(
                float(result.get("cost", {}).get("elapsed_seconds", 0.0) or 0.0)
                for result in results
            ),
            "message_count": sum(
                int(result.get("cost", {}).get("message_count", 0) or 0)
                for result in results
            ),
            "token_usage": token_usage,
            "token_usage_available": token_usage is not None,
        },
    }
    summary["counts"] = {
        "tasks": total,
        "success": success_count,
        "scientific_correct": summary["scientific_correct_count"],
        "scientific_evaluated": len(science_scores),
        "citations_supported": summary["citation_supported_count"],
        "citations_total": summary["citation_total_count"],
        "citation_evaluated": len(citation_entries),
        "reproduced": summary["reproduction_count"],
        "reproduction_evaluated": len(reproduction),
        "recovered": summary["recovery_count"],
        "recovery_evaluated": len(recovery),
    }
    return summary


def build_report(results, *, api_base=None, scenario=None, repeat=None):
    """构造 CLI/调用方共用的 JSON 报告，并保留逐项轨迹与比较证据。"""
    if isinstance(results, dict):
        results = results.get("results", [])
    results = list(results)
    comparisons = compare_repeat_results(results)
    return {
        "schema_version": 1,
        "config": {
            "api_base": api_base,
            "scenario": scenario if scenario is not None else "all",
            "repeat": repeat,
        },
        "summary": summarize_results(results),
        "repeat_comparisons": comparisons,
        "results": results,
    }


def verify_enforcement_state(session_id: str, api_base="http://localhost:8899"):
    """验证强制执行状态"""
    import urllib.request
    try:
        url = f"{api_base}/api/enforcement/{session_id}"
        if netguard is not None:
            with netguard.urlopen(url, timeout=10.0, action="net.local",
                                  source="benchmarker.enforcement") as r:
                return json.loads(r.read())
        with urllib.request.urlopen(url, timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"error": str(e)}


def check_conclusions(session_id: str, api_base="http://localhost:8899"):
    """检查结论目录"""
    import urllib.request
    try:
        url = f"{api_base}/api/results/{session_id}/tree"
        if netguard is not None:
            with netguard.urlopen(url, timeout=10.0, action="net.local",
                                  source="benchmarker.results") as r:
                data = json.loads(r.read())
        else:
            with urllib.request.urlopen(url, timeout=10) as r:
                data = json.loads(r.read())
        tree = data.get("tree", {})
        for child in tree.get("children", []):
            if child.get("name") == "conclusions":
                return child.get("children", [])
        return []
    except Exception as e:
        return [{"error": str(e)}]


def main(argv=None):
    """命令行入口；不启动服务，api_base 指向已经隔离启动的实测实例。"""
    parser = argparse.ArgumentParser(description="MemOmics 可重复 E2E Benchmark")
    parser.add_argument(
        "--scenario", default="all",
        help="场景名、逗号分隔场景名，或 all（默认）",
    )
    parser.add_argument("--repeat", type=int, default=1, help="每场景重复次数，>=1")
    parser.add_argument("--api-base", default="http://localhost:8899")
    parser.add_argument("--output", help="完整 JSON 报告输出路径")
    parser.add_argument("--timeout", type=float, default=180.0, help="每回合秒级超时")
    args = parser.parse_args(argv)

    results = run_benchmark(
        api_base=args.api_base,
        timeout=args.timeout,
        repeat=args.repeat,
        scenario=args.scenario,
        verbose=False,
    )
    report = build_report(
        results, api_base=args.api_base, scenario=args.scenario, repeat=args.repeat
    )
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        output = os.path.abspath(args.output)
        parent = os.path.dirname(output)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(output, "w", encoding="utf-8") as handle:
            handle.write(rendered + "\n")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
