"""OpenAICompatRunner against a mocked OpenAI-compatible server (what vLLM on Modal exposes)."""
import json

import httpx
import pytest

from pipeline.agents.openai_runner import OpenAICompatRunner
from pipeline.agents.runtime import AgentCall, AgentError
from pipeline.contracts import output_schema


class FakeWeb:
    def __init__(self):
        self.calls = []

    def search(self, query, limit=5):
        self.calls.append(("search", query))
        return [{"url": "https://stats.example/nyk-bos", "title": "NYK 118 BOS 115", "description": "box score"}]

    def scrape(self, url):
        self.calls.append(("scrape", url))
        return "| Player | PTS |\n| Hale | 44 |"


def completion(content=None, tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"id": "c1", "object": "chat.completion", "created": 0, "model": "darkhorse",
            "choices": [{"index": 0, "finish_reason": "tool_calls" if tool_calls else "stop", "message": msg}]}


def make_runner(responses, seen, web=None):
    def handler(request: httpx.Request):
        body = json.loads(request.content)
        seen.append({"auth": request.headers.get("authorization"), "body": body})
        return httpx.Response(200, json=responses.pop(0))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenAICompatRunner("https://ws--darkhorse-llm-serve.modal.run/v1", "secret-key", "darkhorse", web=web,
                              extra_body={"chat_template_kwargs": {"enable_thinking": False}}, http_client=client)


PLAN = {"concepts": [{"concept_id": "C1", "route": "cinematic_scene", "seed": 1, "style_block": "s",
                      "negative_prompt": "text, letters, numbers, logos, watermark",
                      "compositions": {"1x1": "a", "4x5": "b", "9x16": "c"},
                      "typography": {"text_color": "#FFFFFF", "accent_color": "#F58426", "placement": "bottom"}}]}


def test_structured_output_without_tools():
    seen = []
    runner = make_runner([completion("<think>hmm</think>" + json.dumps(PLAN))], seen)
    res = runner.run(AgentCall("designer", "plan", {"visual_brief": {}}, output_schema("04_render_plan")))
    assert res.data == PLAN
    req = seen[0]
    assert req["auth"] == "Bearer secret-key"
    assert req["body"]["model"] == "darkhorse"
    assert req["body"]["response_format"]["type"] == "json_schema"
    assert req["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "Designer" in req["body"]["messages"][0]["content"] and "tools" not in req["body"]


def test_tool_loop_then_final_json():
    seen, web = [], FakeWeb()
    responses = [
        completion(tool_calls=[{"id": "t1", "type": "function",
                                "function": {"name": "web_search", "arguments": '{"query": "NYK BOS box score"}'}}]),
        completion(tool_calls=[{"id": "t2", "type": "function",
                                "function": {"name": "web_scrape", "arguments": '{"url": "https://stats.example/nyk-bos"}'}}]),
        completion("Done researching."),
        completion(json.dumps({"ok": True})),
    ]
    runner = make_runner(responses, seen, web)
    res = runner.run(AgentCall("scout", "collect", {"game_id": "2026-12-11_NYK@BOS"}, {"type": "object"},
                               mcp_servers={"firecrawl": {}}))
    assert res.data == {"ok": True} and res.turns == 4
    assert web.calls == [("search", "NYK BOS box score"), ("scrape", "https://stats.example/nyk-bos")]
    assert seen[0]["body"]["tools"][0]["function"]["name"] == "web_search"
    final = seen[-1]["body"]
    assert "response_format" in final and "tools" not in final
    tool_msgs = [m for m in final["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["t1", "t2"] and "Hale | 44" in tool_msgs[1]["content"]


def test_server_error_becomes_agent_error():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "bad key"}})
    runner = OpenAICompatRunner("https://x.modal.run/v1", "k", "darkhorse",
                                http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    runner.client = runner.client.with_options(max_retries=0)
    with pytest.raises(AgentError, match="LLM server error"):
        runner.run(AgentCall("voice", "write", {}, {"type": "object"}))
