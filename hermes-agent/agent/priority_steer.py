"""Per-turn WebUI steering. System nudges stay on the original Hermes channel."""

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock


_binding = ContextVar("priority_steer", default=None)


class PrioritySteer:
    """Serialize acceptance against final-answer closure, including retries."""

    def __init__(self, sid, request_id=None):
        self.request_id = request_id
        self.sid = sid
        self._lock = Lock()
        self._closed = False
        self._pending = []
        self._seen = {}

    @contextmanager
    def bind(self, agent):
        # Only this turn's worker may drain the queue, even on agent reuse.
        token = _binding.set((agent, self))
        agent._priority_steer = self
        try:
            yield
        finally:
            self.close()
            _binding.reset(token)

    def submit(self, key, text, record):
        """Record before accepting. A repeated client ID cannot repeat a write."""
        with self._lock:
            if key in self._seen:
                return self._seen[key] == text
            if self._closed or len(self._seen) >= 128 or sum(map(len, self._pending)) + len(text) > 16000:
                return False
            record()
            self._seen[key] = text
            self._pending.append(text)
            return True

    def close(self):
        with self._lock:
            self._closed = True
            return "\n".join(self._pending)

    def pending(self):
        with self._lock:
            return bool(self._pending)

    def take(self, *, exiting=False):
        with self._lock:
            if not self._pending or self._closed:
                if exiting:
                    self._closed = True
                return ""
            batch, self._pending = self._pending, []
        return "\n".join(batch)


def current(agent):
    binding = _binding.get()
    return binding[1] if binding and binding[0] is agent else None


def inject_before_request(agent, messages):
    """Attach to the current tail only. Never edit a previous turn's tool result."""
    queue = current(agent)
    if not queue or not messages or messages[-1].get("role") not in ("tool", "user"):
        return
    text = queue.take()
    if not text:
        return
    from agent.prompt_builder import format_steer_marker

    marker = format_steer_marker(text)
    tail = messages[-1]
    content = tail.get("content")
    if tail.get("role") == "user" and isinstance(tail.get("api_content"), str) and tail["api_content"]:
        # The wire copy prefers this prefetch sidecar to the persisted raw user text.
        tail["api_content"] += marker
    elif isinstance(content, list):
        tail["content"] = [*content, {"type": "text", "text": marker.lstrip()}]
    else:
        tail["content"] = (content or "") + marker
    agent._emit_status("已将插话交给模型，优先处理后接续原任务。")
