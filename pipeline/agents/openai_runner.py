"""Run agents on any OpenAI-compatible server, e.g. an open-source model served by vLLM on Modal.

Same contract as ClaudeAgentRunner: system prompt from agents/, context as JSON, structured JSON out.
Agents that need the web (01 Scout, 02 Strategist) get two function tools (web_search, web_scrape) backed
by Firecrawl; the final answer is requested with `response_format = json_schema` (vLLM enforces it with
guided decoding). Code still validates and re-prompts, exactly as with Claude.
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

from .runtime import AGENTS_DIR, PROMPT_FILES, AgentCall, AgentError, AgentResult, parse_json, user_prompt, utc_stamp
from .web_tools import TOOL_SPECS, WebTools, run_tool

_THINK = re.compile(r"<think>.*?</think>", re.S)


class OpenAICompatRunner:
    def __init__(self, base_url: str, api_key: str, model: str, web: WebTools | None = None,
                 max_tool_rounds: int = 8, temperature: float = 0.4, max_tokens: int = 8192,
                 extra_body: dict[str, Any] | None = None, timeout: float = 600, http_client=None,
                 agents_dir: Path = AGENTS_DIR):
        from openai import OpenAI

        self.client = OpenAI(base_url=base_url.rstrip("/"), api_key=api_key or "proxy-injected",
                             timeout=timeout, max_retries=3, http_client=http_client)
        self.model, self.web, self.max_tool_rounds = model, web, max_tool_rounds
        self.temperature, self.max_tokens, self.extra_body = temperature, max_tokens, extra_body or {}
        self.agents_dir = agents_dir

    def _create(self, messages: list[dict], **kw):
        try:
            return self.client.chat.completions.create(
                model=self.model, messages=messages, temperature=self.temperature,
                max_tokens=self.max_tokens, extra_body=self.extra_body or None, **kw)
        except Exception as exc:  # noqa: BLE001 - surfaced as an agent failure the orchestrator records
            raise AgentError(f"LLM server error: {type(exc).__name__}: {str(exc)[:300]}") from exc

    def run(self, call: AgentCall) -> AgentResult:
        system = (self.agents_dir / PROMPT_FILES[call.agent]).read_text()
        messages: list[dict[str, Any]] = [{"role": "system", "content": system},
                                          {"role": "user", "content": user_prompt(call)}]
        if call.images:
            messages[1]["content"] = [{"type": "text", "text": user_prompt(call)}] + [
                part for name, jpeg in call.images for part in (
                    {"type": "text", "text": f"Image {name}:"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}})]
        rounds, audit = 0, []
        if "firecrawl" in call.mcp_servers and self.web is not None:
            messages[0]["content"] += ("\n\n## Runtime note\nYour web tools here are `web_search` and `web_scrape` "
                                       "(Firecrawl). Gather what you need, then stop calling tools.")
            for rounds in range(1, self.max_tool_rounds + 1):
                msg = self._create(messages, tools=TOOL_SPECS, tool_choice="auto").choices[0].message
                if not msg.tool_calls:
                    break
                messages.append({"role": "assistant", "content": msg.content or "",
                                 "tool_calls": [{"id": tc.id, "type": "function",
                                                 "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                                for tc in msg.tool_calls]})
                for tc in msg.tool_calls:
                    try:
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    out = run_tool(self.web, tc.function.name, args)
                    audit.append({"tool": tc.function.name, **{k: args[k] for k in ("url", "query") if k in args},
                                  "completed": not out.startswith("ERROR"), "at": utc_stamp()})
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": out})
            messages.append({"role": "user", "content": "Research is done. Now return the final answer as JSON "
                                                        "matching the output schema exactly."})
        resp = self._create(messages, response_format={"type": "json_schema", "json_schema": {
            "name": f"{call.agent}_output", "schema": call.output_schema}})
        text = _THINK.sub("", resp.choices[0].message.content or "").strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = parse_json(text)
        if not isinstance(data, dict):
            raise AgentError(f"{call.agent}: model returned non-object JSON")
        return AgentResult(data, cost_usd=None, turns=rounds + 1, tool_calls=audit)
