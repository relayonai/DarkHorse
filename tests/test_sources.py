"""Every number must come from a page that was really scraped, and code (not the agent) says when."""
import asyncio
import json
import re

import pytest

from pipeline import checks, state
from pipeline.agents.openai_runner import OpenAICompatRunner  # noqa: F401 - import check
from pipeline.agents.runtime import AgentCall, AgentResult, ClaudeAgentRunner, run_validated
from pipeline.agents.stages import firecrawl_mcp
from pipeline.config import AgentSettings
from pipeline.payload_store import load_payload

from .test_open_model_runner import FakeWeb, completion, make_runner
from .test_pipeline import GAME, RUN, content, world  # noqa: F401 - fixture

A = "https://stats-source-a.example/games/2026-12-11/nyk-bos"
B = "https://stats-source-b.example/boxscore/NYK-BOS-20261211"
AT = "2026-12-12T03:41:00Z"


def scrape(url, completed=True, at=AT):
    return {"tool": "mcp__firecrawl__firecrawl_scrape", "url": url, "completed": completed, "at": at}


class AuditedRunner:
    """Scripted answers plus the list of web calls each agent made."""

    def __init__(self, inner, tool_calls):
        self.inner, self.tool_calls = inner, tool_calls

    def run(self, call):
        res = self.inner.run(call)
        res.tool_calls = self.tool_calls.get(call.agent, [])
        return res


def run_with(world, tool_calls):  # noqa: F811
    world["stages"].runner = AuditedRunner(world["runner"], tool_calls)
    rid = world["orch"].start_run(GAME, run_id=RUN)
    return rid, world["orch"].advance(rid)


def test_scout_times_come_from_the_scrape_not_the_agent(world):  # noqa: F811
    rid, result = run_with(world, {"scout": [scrape(A), scrape(B, at="2026-12-12T03:42:30Z")]})
    assert result == state.AWAITING_BROX_RESPONSE
    sources = load_payload(world["engine"], rid, "01", 0)["sources"]
    assert {s["url"]: s["fetched_at"] for s in sources} == {A: AT, B: "2026-12-12T03:42:30Z"}


@pytest.mark.parametrize("calls", [[scrape(A)], [scrape(A), scrape(B, completed=False)]])
def test_scout_source_that_was_not_scraped_is_rejected(world, calls):  # noqa: F811
    rid, result = run_with(world, {"scout": calls})
    assert result == state.FAILED and B in world["orch"].run(rid)["errors"]["error"]
    assert B in [c for c in world["runner"].calls if c.agent == "scout"][1].task      # told exactly what is wrong


def test_scout_needs_two_different_sites():
    game = content("01_game_data")
    game["sources"] = [{"url": A, "fetched_at": AT}, {"url": A + "?tab=box", "fetched_at": AT}]
    assert any("two" in e for e in checks.scraped_sources(game, [scrape(A), scrape(A + "?tab=box")]))


def test_verified_fact_citing_an_unscraped_page_is_rejected():
    brief = content("02_copy_brief")
    brief["verified_facts"][0]["source_urls"] = [A, "https://www.espn.com/nba/game/_/gameId/1"]
    brief["verified_facts"].append({"fact_id": "F98", "statement": "no source", "verified": True})
    brief["verified_facts"].append({"fact_id": "F99", "statement": "rumour", "verified": False})
    errs = checks.scraped_facts(brief, {A, B})
    assert len(errs) == 2 and "espn.com" in errs[0] and "F98" in errs[1]


def test_same_page_matches_despite_www_slash_and_fragment():
    brief = content("02_copy_brief")
    brief["verified_facts"] = [{"fact_id": "F1", "statement": "x", "verified": True,
                                "source_urls": ["http://www.stats-source-a.example/games/2026-12-11/nyk-bos/#box"]}]
    assert checks.scraped_facts(brief, {A}) == []


def test_strategist_may_cite_the_scouts_pages_and_its_own(world):  # noqa: F811
    rid, result = run_with(world, {"scout": [scrape(A), scrape(B)], "strategist": []})
    assert result == state.AWAITING_BROX_RESPONSE


def test_copy_may_not_use_unverified_facts():
    brief, copy = content("02_copy_brief"), content("03_copy_variants")
    brief["verified_facts"].append({"fact_id": "F99", "statement": "the 77th win", "verified": False})
    copy["copy_variants"][0]["facts_used"].append("F99")
    copy["copy_variants"][0]["caption"] += " Win 77"
    errs = " ".join(checks.copy_variants(copy, brief))
    assert "F99" in errs and "'77'" in errs


def test_scrapes_from_a_rejected_attempt_still_count():
    results = [AgentResult({"n": 1}, tool_calls=[scrape(A)]), AgentResult({"n": 2}, tool_calls=[])]

    class Runner:
        def run(self, call):
            return results.pop(0)
    seen = []

    def validate(data, tool_calls):
        seen.append([c["url"] for c in tool_calls])
        return ["wrong"] if data["n"] == 1 else []
    assert run_validated(Runner(), AgentCall("scout", "t", {}, {}), validate, 1).data == {"n": 2}
    assert seen == [[A], [A]]


def test_audit_records_when_a_scrape_finished(tmp_path):
    calls = []
    options = ClaudeAgentRunner(AgentSettings(), runtime_dir=tmp_path)._options(AgentCall("scout", "c", {}, {}), calls)
    event = {"hook_event_name": "PreToolUse", "tool_name": "mcp__firecrawl__firecrawl_scrape", "tool_input": {"url": A}}
    asyncio.run(options.hooks["PreToolUse"][0].hooks[0](event, "1", {}))
    asyncio.run(options.hooks["PostToolUse"][0].hooks[0]({**event, "hook_event_name": "PostToolUse"}, "1", {}))
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", calls[0]["at"])


def test_open_model_runner_audits_its_scrapes():
    tool = {"id": "t1", "type": "function", "function": {"name": "web_scrape", "arguments": json.dumps({"url": A})}}
    runner = make_runner([completion(tool_calls=[tool]), completion("done"), completion('{"ok": true}')], [], FakeWeb())
    res = runner.run(AgentCall("scout", "collect", {}, {"type": "object"}, mcp_servers={"firecrawl": {}}))
    assert res.tool_calls[0]["url"] == A and res.tool_calls[0]["completed"] is True and res.tool_calls[0]["at"]


def test_firecrawl_server_version_is_pinned():
    assert re.fullmatch(r"firecrawl-mcp@\d+\.\d+\.\d+", firecrawl_mcp()["firecrawl"]["args"][-1])
