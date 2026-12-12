# 04 · Data Contracts

Every handoff is a JSON object validated against a JSON Schema (draft 2020-12) in `schemas/`.
The orchestrator validates **every** payload before passing it on, and agents call `validate_payload` themselves
before returning.

| Handoff | From → To | Schema | Example |
|---|---|---|---|
| Game data | 01 Scout → 02 Strategist | `schemas/01_game_data.schema.json` | `examples/01_game_data.json` |
| Copy brief | 02 Strategist → 03 Voice | `schemas/02_copy_brief.schema.json` | `examples/02_copy_brief.json` |
| Visual brief | 02 Strategist → 04 Designer | `schemas/02_visual_brief.schema.json` | `examples/02_visual_brief.json` |
| Copy variants | 03 Voice → 04 Designer (and 05 for captions) | `schemas/03_copy_variants.schema.json` | `examples/03_copy_variants.json` |
| Content variants | 04 Designer → 05 Judge | `schemas/04_content_variants.schema.json` | `examples/04_content_variants.json` |
| Brox AI request | 05 Judge (Phase A) → Brox AI email + `brox_requests` | `schemas/05_brox_request.schema.json` | `examples/05_brox_request.json` |
| Brox AI report | Brox AI reply → 05 Judge (Phase B) → `brox_reports` | `schemas/05_brox_report.schema.json` | `examples/05_brox_report.json` |
| Judgment | 05 Judge → 02 Strategist (revise) / library (winner) | `schemas/05_judgment.schema.json` | `examples/05_judgment.json` |

## Shared envelope (`schemas/common.schema.json#/$defs/envelope`)
Every payload carries:

| Field | Meaning |
|---|---|
| `schema_version` | `"1.0"`. Bump it on any breaking schema change |
| `run_id` | `run_YYYYMMDD_<slug>`, one per triggered game moment |
| `game_id` | `YYYY-MM-DD_AWAY@HOME` |
| `timestamp` | UTC ISO 8601 time the payload was produced |
| `status` | `ok` · `partial` (usable with gaps, see `errors`) · `failed` |
| `producer` | which agent produced it |
| `revision_cycle` | 0 on the first pass, +1 for each judge-requested revision |
| `variant_ids` | empty until variants exist (03 onward) |
| `errors[]` | `{code, message, recoverable}` |

## ID conventions
- Angles / copy variants: `A1…An` (`copy_id == angle_id`)
- Visual concepts: `C1…Cn`
- Variants: `V{n}-{copy_id}-{concept_id}`, e.g. `V5-A3-C1`
- Facts: `F1…Fn`. Copy must cite them in `facts_used`
- Brox AI workflow reference: `DH-BROX-{YYYYMMDD}-{AWAYHOME}-C{cycle}`, e.g. `DH-BROX-20261211-NYKBOS-C0`. It is the idempotency key for the request email
- Brox AI variation labels: `Variation A/B/C`, mapped to `variant_id` in `brox_session.submitted_labels`

## Integrity rules enforced in code (beyond the schema)
1. 01: `pts == 2*fgm + tpm + ftm` for every row, and line-score sums equal final scores.
2. 02: every `must_include` fact ID exists in `verified_facts` with `verified: true`.
3. 03: every `facts_used` ID exists in the brief, and every `must_include` fact is used.
4. 04: overlay text in each asset equals the copy variant's `overlay` text, and asset sizes are exact.
5. 05 request: exactly 3 variations, each copy/asset identical to stage 03/04, all `must_include` facts present, `workflow_ref_id` unique.
6. 05 report: matched to an existing request, sender verified, every attachment hashed, and `complete: true` before a judgment is produced
   (or the follow-up limit reached with a ranking present).
7. 05 judgment: scorecard `variant_id`s are the 3 submitted variations. `winner_variant_id` is null unless `mode` ∈ {winner, fallback}.

## Validate locally

```bash
pip install jsonschema referencing
```

```bash
python scripts/validate_examples.py
```
