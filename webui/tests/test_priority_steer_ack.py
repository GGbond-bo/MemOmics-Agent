"""Check the current WebSocket handler against an in-memory, isolated user turn."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import WebSocketDisconnect

import server
from agent.priority_steer import PrioritySteer


def test_priority_steer_ack_scoped_and_idempotent():
    sid = "memomics-aaaabbbb"
    agent = SimpleNamespace()
    session = {"id": sid, "running_agent": agent, "messages": [], "_running_request_id": "turn-1"}
    db = Mock()
    queue = PrioritySteer(sid, "turn-1")
    base = {"type": "steer", "sid": sid, "steer_id": "id1", "target_request_id": "turn-1", "content": "new"}
    sent = []
    incoming = iter([base, base, {**base, "content": "changed"}, {**base, "sid": "other"},
                     {**base, "session_id": "other"}, {**base, "images": ["x"]}])

    class WS:
        async def accept(self):
            pass

        async def receive_text(self):
            msg = next(incoming, None)
            if msg is None:
                raise WebSocketDisconnect()
            return json.dumps(msg)

        async def send_text(self, data):
            sent.append(json.loads(data))

    with patch.object(server, "_sessions", {sid: session}), \
            patch.object(server, "_get_session_db", return_value=db), \
            patch.object(server, "_get_or_create_session", side_effect=AssertionError("new session")), \
            patch.object(server, "_detach_ws"), queue.bind(agent):
        asyncio.run(server.ws_endpoint(WS()))
        assert [m["success"] for m in sent] == [True, True, False, False, False, False]
        assert all(m["type"] == "steer_ack" and m["steer_id"] == "id1" for m in sent)
        assert sent[0]["sid"] == sent[0]["session_id"] == sid
        assert sent[0]["target_request_id"] == "turn-1"
        assert queue.take() == "new"
        assert not server._priority_steer_ack({**base, "target_request_id": ""})["success"]
        session["_running_request_id"] = "turn-2"
        assert not server._priority_steer_ack(base)["success"]
        assert not server._priority_steer_ack({**base, "target_request_id": "turn-2"})["success"]
        session["_running_request_id"] = "turn-1"
        server._remember_late_steer(session, "【系统强制提示】旧消息\n旧问题", legacy=True)
        server._remember_late_steer(session, "新问题\n1. 【系统强制提示】是什么意思？")
        assert session["_late_steer"] == "旧问题\n新问题\n1. 【系统强制提示】是什么意思？"
        assert [m["content"] for m in session["messages"]] == ["new"]
        db.append_message.assert_called_once_with(sid, "user", "new")
        db.append_message.side_effect = RuntimeError("private database details")
        failed = server._priority_steer_ack({**base, "steer_id": "id2"})
        assert not failed["success"] and "private" not in failed["error"]
        assert not queue.pending()
        queue.close()
        assert not server._priority_steer_ack({**base, "steer_id": "id3"})["success"]
        assert db.append_message.call_count == 2
