"""Exercise actual conversation planning with scripted (offline) provider responses."""
from types import SimpleNamespace
from unittest.mock import patch

from agent.priority_steer import PrioritySteer
from agent.tool_executor import execute_tool_calls_concurrent, execute_tool_calls_sequential
from tests.run_agent.test_steer_exit_continuation import agent, _response


def _call(i):
    return SimpleNamespace(id=str(i), type="function",
                           function=SimpleNamespace(name="read_file", arguments='{"path":"sample"}'))


def test_priority_replans_before_old_tool_and_preserves_task(agent):
    queue = PrioritySteer("s")
    stored, seen = [], []
    agent.valid_tool_names = {"read_file"}

    def reply(kwargs):
        seen.append(str(kwargs["messages"]))
        if len(seen) == 1:
            assert queue.submit("1", "new question", lambda: stored.append(1))
            assert queue.submit("1", "new question", lambda: stored.append(1))
            assert not queue.submit("1", "wrong", lambda: stored.append(9))
            assert queue.submit("2", "correction", lambda: stored.append(2))
            result = _response("planning")
            result.choices[0].message.tool_calls = [_call(1)]
            result.choices[0].finish_reason = "tool_calls"
            return result
        return _response("answer and resume")

    agent._interruptible_api_call = reply
    with queue.bind(agent), patch("hermes_cli.plugins.invoke_hook", return_value=[]), \
            patch("run_agent.handle_function_call") as tool:
        result = agent.run_conversation("original task")
        tool.assert_not_called()
    assert stored == [1, 2]
    assert len(seen) == 2
    assert "original task" in seen[-1] and "Not executed" in seen[-1]
    assert seen[-1].index("new question") < seen[-1].index("correction")
    assert result["final_response"] == "answer and resume"
    assert not queue.submit("3", "too late", lambda: stored.append(3))


def test_arrival_during_text_and_last_iteration(agent):
    queue = PrioritySteer("s")
    calls = []
    agent.max_iterations = agent.iteration_budget.max_total = 2

    def reply(kwargs):
        calls.append(str(kwargs["messages"]))
        assert queue.submit(str(len(calls)), "first" if len(calls) == 1 else "budget", lambda: None)
        return _response("answer")

    agent._interruptible_api_call = reply
    with queue.bind(agent), patch("hermes_cli.plugins.invoke_hook", return_value=[]):
        result = agent.run_conversation("original task")
    assert "first" in calls[-1] and "original task" in calls[-1]
    assert result["messages"][2]["_db_persisted"]
    assert queue.close() == "budget"


def test_distinct_from_internal_steer_and_all_calls_paired(agent):
    queue = PrioritySteer("s")
    agent.steer("internal")
    batch = SimpleNamespace(tool_calls=[_call(1), _call(2)])
    with queue.bind(agent):
        assert not queue.pending()
        assert queue.submit("1", "new", lambda: None)
        for execute in (execute_tool_calls_concurrent, execute_tool_calls_sequential):
            messages = []
            execute(agent, batch, messages, "task")
            assert [m["tool_call_id"] for m in messages] == ["1", "2"]
            assert all("Not executed" in m["content"] for m in messages)
            assert queue.pending()


def test_steer_between_sequential_operations_keeps_first_result(agent):
    queue = PrioritySteer("s")
    batch = SimpleNamespace(tool_calls=[_call(1), _call(2)])
    batch.tool_calls[0].function.arguments = "not-json"
    messages = []

    def on_flush(*args):
        if len(messages) == 1:
            assert queue.submit("1", "update", lambda: None)

    with queue.bind(agent), patch.object(agent, "_flush_messages_to_session_db", side_effect=on_flush):
        execute_tool_calls_sequential(agent, batch, messages, "task")
        assert [m["tool_call_id"] for m in messages] == ["1", "2"]
        assert "Not executed" not in messages[0]["content"]
        assert "Not executed" in messages[1]["content"]


def test_early_question_survives_prefetch_and_does_not_rewrite_past(agent):
    from agent.priority_steer import inject_before_request

    queue = PrioritySteer("s")
    history = [{"role": "tool", "content": "unrelated"},
               {"role": "user", "content": "original", "api_content": "prefetch + original"}]
    with queue.bind(agent):
        assert queue.submit("1", "additional", lambda: None)
        inject_before_request(agent, history)
        assert history[0]["content"] == "unrelated"
        assert history[-1]["content"] == "original"
        assert "additional" in history[-1]["api_content"]
        assert not queue.pending()
