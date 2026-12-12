import asyncio
import json

from pipeline.agents.runtime import AgentCall, ClaudeAgentRunner
from pipeline.agents.web_tools import FirecrawlWebTools
from pipeline.config import AgentSettings


def test_mcp_scrapes_force_fresh_markdown_and_record_completion(tmp_path, monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "test-secret-not-for-logs")
    calls = []
    runner = ClaudeAgentRunner(AgentSettings(), runtime_dir=tmp_path)
    options = runner._options(AgentCall("scout", "collect", {}, {"type": "object"}), calls)
    original = {"url": "https://www.nba.com/game/example", "maxAge": 86400,
                "formats": [{"type": "json", "schema": {"type": "object"}}]}
    event = {"hook_event_name": "PreToolUse", "tool_name": "mcp__firecrawl__firecrawl_scrape",
             "tool_input": original}
    result = asyncio.run(options.hooks["PreToolUse"][0].hooks[0](event, "call-1", {}))
    updated = result["hookSpecificOutput"]["updatedInput"]
    assert updated["maxAge"] == 0 and "markdown" in updated["formats"]
    assert updated["formats"][0] == original["formats"][0]
    assert original["maxAge"] == 86400 and len(original["formats"]) == 1
    event["hook_event_name"] = "PostToolUse"
    asyncio.run(options.hooks["PostToolUse"][0].hooks[0](event, "call-1", {}))
    assert calls[0]["completed"] is True and calls[0]["maxAge"] == 0
    audit = (tmp_path / "scout" / "web_calls.jsonl").read_text()
    assert "test-secret-not-for-logs" not in audit
    assert len([json.loads(line) for line in audit.splitlines()]) == 2


def test_rest_scrape_also_bypasses_cache(monkeypatch):
    web = FirecrawlWebTools(api_key="test-key")
    seen = []

    def post(endpoint, body):
        seen.append((endpoint, body))
        return {"success": True, "data": {"markdown": "FINAL: BOS 94, SAS 84"}}

    monkeypatch.setattr(web, "_post", post)
    assert web.scrape("https://www.nba.com/game/example").startswith("FINAL")
    assert seen[0][0] == "/scrape"
    assert seen[0][1]["maxAge"] == 0
