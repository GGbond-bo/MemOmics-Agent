#!/usr/bin/env python3
"""
Todo Tool Module - Planning & Task Management

Provides an in-memory task list the agent uses to decompose complex tasks,
track progress, and maintain focus across long conversations. The state
lives on the AIAgent instance (one per session) and is re-injected into
the conversation after context compression events.

Design:
- Single `todo` tool: provide `todos` param to write, omit to read
- Every call returns the full current list
- No system prompt mutation, no tool response modification
- Behavioral guidance lives entirely in the tool schema description
"""

import json
import copy
import math
from typing import Dict, Any, List, Optional


# Valid status values for todo items
# 2026-10-02: 补上 waiting_review。webui/server.py 的唤醒提示词一直在指示模型
# 「需要审查→标记 waiting_review」（server.py:2350 附近），紧急唤醒判据也在读它
# （server.py:18712「待审阅任务，触发立即唤醒」），但这里没有它 → _validate 静默改写成
# pending（见本文件 180 行），于是那个状态永远存不进去，那条紧急唤醒分支是死代码。
VALID_STATUSES = {"pending", "in_progress", "completed", "cancelled", "waiting_review"}

# Bounds on persisted todo state. The todo list is a planning aid the model
# re-reads after every context-compression event (see format_for_injection),
# so unbounded item content or count defeats the compression it rides through.
# These caps keep a single oversized item (whether authored by the model or
# replayed from caller-supplied history on the API server) from inflating the
# re-injection block. Generous relative to real plans — a todo item is a short
# task description, and active lists are a handful of items, not hundreds.
MAX_TODO_CONTENT_CHARS = 4000
MAX_TODO_ITEMS = 256
# Upper bound on a single todo tool-result payload accepted during history
# hydration. The gateway/API server replays caller-supplied conversation
# history to rebuild the store, so an oversized forged result is dropped
# before it is parsed and re-injected (see AIAgent._hydrate_todo_store).
MAX_TODO_RESULT_CHARS = 512_000
_TRUNCATION_MARKER = "… [truncated]"

# Scientific todos carry an execution contract alongside the ordinary plan
# fields.  These values are replayed with the todo history, so keep the same
# bounded-input discipline as content/item counts.  Invalid values are omitted
# (matching estimated_minutes semantics); task_done still fails closed when a
# resolved todo does not contain the complete contract it needs.
MAX_TODO_RUN_ID_CHARS = 128
MAX_TODO_TOOL_CALL_IDS = 256
MAX_TODO_TOOL_CALL_ID_CHARS = 256
MAX_TODO_EXPECTED_ARTIFACTS = 256
MAX_TODO_ARTIFACT_PATH_CHARS = 1024
MAX_TODO_VALIDATOR_REPORT_CHARS = 1024
SCIENTIFIC_TODO_FIELDS = (
    "run_id",
    "tool_call_ids",
    "expected_artifacts",
    "validator_report",
    "validation_report",  # backwards-compatible alias used by task_done
)


class TodoStore:
    """
    In-memory todo list. One instance per AIAgent (one per session).

    Items are ordered -- list position is priority. Each item has:
      - id: unique string identifier (agent-chosen)
      - content: task description
      - status: pending | in_progress | waiting_review | completed | cancelled
      - estimated_minutes: optional positive, finite number
    """

    def __init__(self):
        self._items: List[Dict[str, Any]] = []

    def write(self, todos: List[Dict[str, Any]], merge: bool = False) -> List[Dict[str, Any]]:
        """
        Write todos. Returns the full current list after writing.

        Args:
            todos: list of {id, content, status, estimated_minutes?} dicts
            merge: if False, replace the entire list. If True, update
                   existing items by id and append new ones.
        """
        if not merge:
            # Replace mode: new list entirely
            self._items = [self._validate(t) for t in self._dedupe_by_id(todos)]
        else:
            # Merge mode: update existing items by id, append new ones
            existing = {item["id"]: item for item in self._items}
            for t in self._dedupe_by_id(todos):
                item_id = str(t.get("id", "")).strip()
                if not item_id:
                    continue  # Can't merge without an id

                if item_id in existing:
                    # Update only the fields the LLM actually provided
                    if "content" in t and t["content"]:
                        existing[item_id]["content"] = self._cap_content(str(t["content"]).strip())
                    if "status" in t and t["status"]:
                        status = str(t["status"]).strip().lower()
                        if status in VALID_STATUSES:
                            existing[item_id]["status"] = status
                    if "estimated_minutes" in t:
                        estimated_minutes = self._validate_estimated_minutes(
                            t["estimated_minutes"]
                        )
                        if estimated_minutes is not None:
                            existing[item_id]["estimated_minutes"] = estimated_minutes
                    scientific = TodoStore._scientific_source(t)
                    for field in SCIENTIFIC_TODO_FIELDS:
                        if field in scientific:
                            value = TodoStore._validate_scientific_field(field, scientific[field])
                            if value is not None:
                                existing[item_id][field] = value
                else:
                    # New item -- validate fully and append to end
                    validated = self._validate(t)
                    existing[validated["id"]] = validated
                    self._items.append(validated)
            # Rebuild _items preserving order for existing items
            seen = set()
            rebuilt = []
            for item in self._items:
                current = existing.get(item["id"], item)
                if current["id"] not in seen:
                    rebuilt.append(current)
                    seen.add(current["id"])
            self._items = rebuilt
        # Bound total item count so a replayed/oversized list can't grow the
        # re-injection block without limit. Keep the highest-priority head
        # (list order is priority).
        if len(self._items) > MAX_TODO_ITEMS:
            self._items = self._items[:MAX_TODO_ITEMS]
        return self.read()

    def read(self) -> List[Dict[str, Any]]:
        """Return a deep copy so callers cannot mutate contract lists in place."""
        return copy.deepcopy(self._items)

    def has_items(self) -> bool:
        """Check if there are any items in the list."""
        return bool(self._items)

    def format_for_injection(self) -> Optional[str]:
        """
        Render the todo list for post-compression injection.

        Returns a human-readable string to append to the compressed
        message history, or None if the list is empty.
        """
        if not self._items:
            return None

        # Status markers for compact display
        markers = {
            "completed": "[x]",
            "in_progress": "[>]",
            "pending": "[ ]",
            "waiting_review": "[review]",
            "cancelled": "[~]",
        }

        # Inject unfinished items, including work waiting for review.
        # Completed/cancelled items would cause the model to re-do finished
        # work after compression.
        active_items = [
            item for item in self._items
            if item["status"] in {"pending", "in_progress", "waiting_review"}
        ]
        if not active_items:
            return None

        lines = ["[Your active task list was preserved across context compression]"]
        for item in active_items:
            marker = markers.get(item["status"], "[?]")
            lines.append(f"- {marker} {item['id']}. {item['content']} ({item['status']})")

        return "\n".join(lines)

    def format_turn_reminder(self) -> Optional[str]:
        """Render the authoritative unfinished list for EVERY model turn.

        Compression snapshots alone are insufficient: a long running task can
        span many ordinary turns before compaction happens. This compact,
        ephemeral system-prompt tail is regenerated from the live store each
        turn, so earlier pending work remains visible without accumulating
        duplicate reminder messages in the transcript.
        """
        markers = {
            "in_progress": "[>]",
            "pending": "[ ]",
            "waiting_review": "[review]",
        }
        active = [
            item for item in self._items
            if item.get("status") in markers
        ]
        if not active:
            return None
        lines = [
            "[ACTIVE TODO REMINDER — regenerated every turn from the live task list]",
            "Earlier unfinished work remains mandatory; long context must not make you forget it.",
        ]
        for item in active[:20]:
            status = item["status"]
            content = str(item.get("content") or "")[:300]
            lines.append(f"- {markers[status]} {item['id']}. {content} ({status})")
        if len(active) > 20:
            lines.append(f"- … {len(active) - 20} more active items; call todo with no arguments to read them.")
        lines += [
            "Execution contract:",
            "1. The current user message has priority. On execution/automatic-continuation turns, work from this list in order.",
            "2. Keep exactly one item in_progress. After real output is verified, mark that item completed IMMEDIATELY, then advance the next pending item.",
            "3. Never claim the whole task is complete while any item above remains. Completed items disappear from this reminder; cancelled items require an explicit scope change.",
            "4. If the user changes scope, revise the list with todo instead of silently dropping earlier tasks.",
        ]
        return "\n".join(lines)

    @staticmethod
    def _cap_content(content: str) -> str:
        """Truncate oversized todo content to MAX_TODO_CONTENT_CHARS.

        A single huge item would otherwise inflate the post-compression
        re-injection block (format_for_injection) without bound. Keep the
        head — the actionable part of a task description — plus a marker.
        """
        if len(content) > MAX_TODO_CONTENT_CHARS:
            keep = MAX_TODO_CONTENT_CHARS - len(_TRUNCATION_MARKER)
            return content[:keep] + _TRUNCATION_MARKER
        return content

    @staticmethod
    def _validate(item: Dict[str, Any]) -> Dict[str, Any]:
        """
        Validate and normalize a todo item.

        Ensures required fields exist and status is valid.
        Returns a clean dict with {id, content, status} and, only when
        supplied and valid, estimated_minutes.
        """
        if not isinstance(item, dict):
            return {"id": "?", "content": "(invalid item)", "status": "pending"}

        item_id = str(item.get("id", "")).strip()
        if not item_id:
            item_id = "?"

        content = str(item.get("content", "")).strip()
        if not content:
            content = "(no description)"
        else:
            content = TodoStore._cap_content(content)

        status = str(item.get("status", "pending")).strip().lower()
        if status not in VALID_STATUSES:
            status = "pending"

        validated: Dict[str, Any] = {
            "id": item_id,
            "content": content,
            "status": status,
        }
        if "estimated_minutes" in item:
            estimated_minutes = TodoStore._validate_estimated_minutes(
                item["estimated_minutes"]
            )
            if estimated_minutes is not None:
                validated["estimated_minutes"] = estimated_minutes
        scientific = TodoStore._scientific_source(item)
        for field in SCIENTIFIC_TODO_FIELDS:
            if field in scientific:
                value = TodoStore._validate_scientific_field(field, scientific[field])
                if value is not None:
                    validated[field] = value
        return validated

    @staticmethod
    def _scientific_source(item: Dict[str, Any]) -> Dict[str, Any]:
        """Read top-level fields, also accepting a nested execution_contract."""
        nested = item.get("execution_contract")
        source = dict(nested) if isinstance(nested, dict) else {}
        source.update({field: item[field] for field in SCIENTIFIC_TODO_FIELDS if field in item})
        return source

    @staticmethod
    def _validate_scientific_field(field: str, value: Any):
        """Return a bounded, JSON-safe scientific field or ``None``."""
        if field == "run_id":
            if not isinstance(value, str):
                return None
            value = value.strip()
            return value if value and len(value) <= MAX_TODO_RUN_ID_CHARS else None
        if field in ("validator_report", "validation_report"):
            if not isinstance(value, str):
                return None
            value = value.strip()
            return value if value and len(value) <= MAX_TODO_VALIDATOR_REPORT_CHARS else None

        if field == "tool_call_ids":
            max_items = MAX_TODO_TOOL_CALL_IDS
            max_chars = MAX_TODO_TOOL_CALL_ID_CHARS
        elif field == "expected_artifacts":
            max_items = MAX_TODO_EXPECTED_ARTIFACTS
            max_chars = MAX_TODO_ARTIFACT_PATH_CHARS
        else:
            return None
        if not isinstance(value, list) or len(value) > max_items:
            return None
        normalized = []
        for entry in value:
            if not isinstance(entry, str):
                return None
            entry = entry.strip()
            if not entry or len(entry) > max_chars:
                return None
            normalized.append(entry)
        # Empty lists are retained deliberately: task_done must see and reject
        # an incomplete scientific contract instead of treating it as legacy.
        return normalized

    @staticmethod
    def _validate_estimated_minutes(value: Any) -> Optional[float]:
        """Return a positive finite int/float, or None for invalid values."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if value <= 0:
            return None
        # math.isfinite converts ints to float and can overflow on huge ints;
        # integers are inherently finite, so only floats need this check.
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value

    @staticmethod
    def _dedupe_by_id(todos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Collapse duplicate ids, keeping the last occurrence in its position."""
        last_index: Dict[str, int] = {}
        for i, item in enumerate(todos):
            if not isinstance(item, dict):
                # Non-dict items get a synthetic key so _validate can handle them
                last_index[f"__invalid_{i}"] = i
                continue
            item_id = str(item.get("id", "")).strip() or "?"
            last_index[item_id] = i
        return [todos[i] for i in sorted(last_index.values())]


def todo_tool(
    todos: Optional[List[Dict[str, Any]]] = None,
    merge: bool = False,
    store: Optional[TodoStore] = None,
) -> str:
    """
    Single entry point for the todo tool. Reads or writes depending on params.

    Args:
        todos: if provided, write these items. If None, read current list.
        merge: if True, update by id. If False (default), replace entire list.
        store: the TodoStore instance from the AIAgent.

    Returns:
        JSON string with the full current list and summary metadata.
    """
    if store is None:
        return tool_error("TodoStore not initialized")

    if todos is not None:
        # Guard: LLM sometimes sends todos as a JSON string instead of a list
        if isinstance(todos, str):
            try:
                todos = json.loads(todos)
            except (json.JSONDecodeError, TypeError):
                return tool_error("todos must be a list of objects, got unparseable string")
        if not isinstance(todos, list):
            return tool_error(
                f"todos must be a list, got {type(todos).__name__}"
            )
        items = store.write(todos, merge)
    else:
        items = store.read()

    # Build summary counts
    pending = sum(1 for i in items if i["status"] == "pending")
    in_progress = sum(1 for i in items if i["status"] == "in_progress")
    waiting_review = sum(1 for i in items if i["status"] == "waiting_review")
    completed = sum(1 for i in items if i["status"] == "completed")
    cancelled = sum(1 for i in items if i["status"] == "cancelled")

    return json.dumps({
        "todos": items,
        "summary": {
            "total": len(items),
            "pending": pending,
            "in_progress": in_progress,
            "waiting_review": waiting_review,
            "completed": completed,
            "cancelled": cancelled,
        },
    }, ensure_ascii=False)


def check_todo_requirements() -> bool:
    """Todo tool has no external requirements -- always available."""
    return True


# =============================================================================
# OpenAI Function-Calling Schema
# =============================================================================
# Behavioral guidance is baked into the description so it's part of the
# static tool schema (cached, never changes mid-conversation).

TODO_SCHEMA = {
    "name": "todo",
    "description": (
        "Manage your task list for the current session. MUST use for any "
        "multi-step execution task (2+ real actions), multiple deliverables, "
        "or multiple user requests; simple one-step questions need no list. "
        "Split the work before acting instead of merely describing a plan. "
        "Call with no parameters to read the current list.\n\n"
        "Writing:\n"
        "- Provide 'todos' array to create/update items\n"
        "- merge=false (default): replace the entire list with a fresh plan\n"
        "- merge=true: update existing items by id, add any new ones\n\n"
        "Each item: {id: string, content: string, "
        "status: pending|in_progress|waiting_review|completed|cancelled, "
        "estimated_minutes?: positive finite number}. Scientific execution "
        "items may additionally bind run_id, tool_call_ids, "
        "expected_artifacts and validator_report.\n"
        "List order is priority. Only ONE item in_progress at a time. "
        "Mark items completed immediately after each item's real output is "
        "verified, then move the next pending item to in_progress; do not "
        "batch all completion updates at the end. Use waiting_review when "
        "work is ready for review. If something fails, keep it unfinished "
        "and report the error, or cancel it only when the scope changes and "
        "add a revised item.\n\n"
        "Always returns the full current list."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "description": "Task items to write. Omit to read current list.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "Unique item identifier"
                        },
                        "content": {
                            "type": "string",
                            "description": "Task description"
                        },
                        "status": {
                            "type": "string",
                            "enum": [
                                "pending",
                                "in_progress",
                                "waiting_review",
                                "completed",
                                "cancelled",
                            ],
                            "description": "Current status"
                        },
                        "estimated_minutes": {
                            "type": "number",
                            "description": (
                                "Optional estimated effort in minutes; "
                                "must be a positive, finite number"
                            ),
                            "exclusiveMinimum": 0
                        },
                        "run_id": {
                            "type": "string",
                            "maxLength": MAX_TODO_RUN_ID_CHARS,
                            "description": "Optional real execution receipt ID bound to this item"
                        },
                        "tool_call_ids": {
                            "type": "array",
                            "maxItems": MAX_TODO_TOOL_CALL_IDS,
                            "items": {"type": "string", "maxLength": MAX_TODO_TOOL_CALL_ID_CHARS},
                            "description": "Actual tool calls that must be cross-checked against the execution receipt"
                        },
                        "expected_artifacts": {
                            "type": "array",
                            "maxItems": MAX_TODO_EXPECTED_ARTIFACTS,
                            "items": {"type": "string", "maxLength": MAX_TODO_ARTIFACT_PATH_CHARS},
                            "description": "Required non-empty files, relative to the session results directory"
                        },
                        "validator_report": {
                            "type": "string",
                            "maxLength": MAX_TODO_VALIDATOR_REPORT_CHARS,
                            "description": "Optional results-relative memomics.validator_report.v1 path"
                        },
                        "validation_report": {
                            "type": "string",
                            "maxLength": MAX_TODO_VALIDATOR_REPORT_CHARS,
                            "description": "Alias of validator_report for older callers"
                        }
                    },
                    "required": ["id", "content", "status"]
                }
            },
            "merge": {
                "type": "boolean",
                "description": (
                    "true: update existing items by id, add new ones. "
                    "false (default): replace the entire list."
                ),
                "default": False
            }
        },
        "required": []
    }
}


# --- Registry ---
from tools.registry import registry, tool_error

registry.register(
    name="todo",
    toolset="todo",
    schema=TODO_SCHEMA,
    handler=lambda args, **kw: todo_tool(
        todos=args.get("todos"), merge=args.get("merge", False), store=kw.get("store")),
    check_fn=check_todo_requirements,
    emoji="📋",
)
