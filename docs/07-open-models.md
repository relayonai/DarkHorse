# 07 · Running the agents on open-source models (Modal)

## Why the pipeline needs an AI model at all
The five agents are the parts of the pipeline that **think**: read a box score, pick the story, write meme captions,
design the visual concept, and read Brox AI's report. Everything else (scraping, rendering, compositing, email,
checks, storage) is ordinary code.

By default those five "brains" are Claude, reached with an **Anthropic API key**. Without a key (or another model),
the code has nobody to ask, and only the offline demo runs.

## The alternative: your own open-source model on Modal
[Modal](https://modal.com) rents GPUs by the second. `deploy/modal_llm.py` starts **vLLM** (an open-source model server)
on a Modal GPU with an open model (default **Qwen3-32B**, Apache 2.0). vLLM speaks the same API format as OpenAI, so the
pipeline talks to it through `pipeline/agents/openai_runner.py`. You choose with one line in `config/pipeline.yaml`:

```yaml
agents:
  provider: open_model      # instead of: claude
```

Nothing else changes: the same system prompts, JSON schemas, checks, re-prompts, rendering, email and library.

| | Claude (`provider: claude`) | Open model on Modal (`provider: open_model`) |
|---|---|---|
| Needs | `ANTHROPIC_API_KEY` | Modal account, `LLM_BASE_URL`, `LLM_API_KEY` |
| Web research (Agents 01/02) | Firecrawl MCP server (needs Node.js) | `web_search` / `web_scrape` tools, Firecrawl REST, no Node.js |
| Structured JSON | Agent SDK `output_format` | vLLM `response_format: json_schema` (guided decoding) |
| Quality | Strongest at multi-step research and writing | Good; expect more re-prompts and weaker meme copy. Test on past games first |
| Cost | Per token | Per GPU-second while the server is up; scales to zero when idle |
| Speed | No warm-up | First call after idle waits for a cold start (minutes) |

## Set it up (about 20 minutes)
On your computer:

```bash
pip install modal
```

```bash
modal setup
```

Make up a long random string to protect your endpoint, and store it as a Modal secret:

```bash
modal secret create darkhorse-llm-key VLLM_API_KEY=your-long-random-string
```

```bash
modal deploy deploy/modal_llm.py
```

The deploy prints a URL such as `https://your-workspace--darkhorse-llm-serve.modal.run`. Then, wherever the pipeline runs,
set these in `.env`, and switch `agents.provider` to `open_model` in `config/pipeline.yaml`:

```
LLM_BASE_URL=https://your-workspace--darkhorse-llm-serve.modal.run/v1
LLM_API_KEY=your-long-random-string
```

Check that it answers (the first call can take a few minutes while the model loads):

```bash
curl $LLM_BASE_URL/models -H "Authorization: Bearer $LLM_API_KEY"
```

To use the model from a Claude Code cloud session instead, add the endpoint's host to the session's environment and
save `LLM_API_KEY` as a network secret for that host (Bearer).

## Tuning
- **Model:** change `MODEL_ID` in `deploy/modal_llm.py`. Bigger models write better but need bigger GPUs; check each
  model's licence and its vLLM tool-call parser (`TOOL_PARSER`).
- **Cold starts:** raise `SCALEDOWN_MINUTES` on game nights to keep the GPU warm, or lower it to save money.
- **Thinking mode:** Qwen3 is told to answer directly (`open_model.extra_body` in `config/pipeline.yaml`). Any `<think>`
  text that slips through is stripped before the JSON is parsed.
- **Mix and match:** you can keep Claude for the writing-heavy agents and use the open model for the rest by adding a
  per-agent provider later. The runner interface already supports it.
