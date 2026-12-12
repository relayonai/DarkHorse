# DarkHorse
Building the future in Investor Exchange tap by tap!

## NBA Fan Content Engine: design package

An autonomous five-agent pipeline that turns live NBA games into Instagram content. Every variation is judged
by **Brox.AI digital twins of NBA fans**, and only the winner is saved to the content library.

```
01 Scout ──► 02 Strategist ──► 03 Voice ──► 04 Designer ──► 05 Judge ──► Content library
Firecrawl    storyline +       3 copy       Fal.ai +        Brox.AI         (Supabase)
             briefs            variants     composited      digital twins
                ▲              (meme voice)  text, 6 vars   (browser automation)
                └──────── revision notes + learnings ◄───────┘
```

**Decisions:** Python + Claude Agent SDK · all agents on `claude-opus-5-5` (effort tuned per agent) · winner goes to
a content library (no auto-posting) · Brox.AI driven by a Playwright browser adapter until MCP/API access exists ·
meme/culture-heavy brand voice.

| # | Deliverable | File |
|---|---|---|
| 0 | Master prompt (v3) | [`docs/00-master-prompt.md`](docs/00-master-prompt.md) |
| 1 | Architecture diagram & tech stack | [`docs/01-architecture.md`](docs/01-architecture.md) |
| 2 | System prompts for all 5 agents | [`agents/`](agents/) |
| 3 | Custom skill specs | [`docs/02-skills.md`](docs/02-skills.md) |
| 4 | Tool integration guides (Firecrawl, Fal.ai, Brox.AI, Supabase, Agent SDK) | [`docs/03-tool-guides.md`](docs/03-tool-guides.md) |
| 5 | JSON schemas for every handoff | [`docs/04-data-contracts.md`](docs/04-data-contracts.md) · [`schemas/`](schemas/) |
| 6 | Worked example (raw data → 6 variants → Brox verdict → library) | [`docs/05-worked-example.md`](docs/05-worked-example.md) · [`examples/`](examples/) |
| 7 | Roadmap, risks, open questions | [`docs/06-roadmap.md`](docs/06-roadmap.md) |

Validate the example payloads against the schemas:

```bash
pip install jsonschema referencing && python scripts/validate_examples.py
```
