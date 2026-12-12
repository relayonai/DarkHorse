"""Integrity rules enforced in code, beyond the JSON Schemas (docs/04-data-contracts.md).

Each function returns a list of human-readable problems; an empty list means the payload passes.
The messages are written so they can be sent back to the agent as correction instructions.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")


def page_key(url: str) -> str:
    """The same page written differently (http, www, trailing slash, #fragment) gives the same key."""
    u = urlsplit(url.strip())
    return (u.hostname or "").removeprefix("www.") + u.path.rstrip("/") + (f"?{u.query}" if u.query else "")


def scrape_times(tool_calls: list[dict[str, Any]]) -> dict[str, str | None]:
    """Pages the agent really scraped (from the tool-call audit, not from its answer) and when."""
    return {page_key(c["url"]): c.get("at") for c in tool_calls
            if c.get("completed") and c.get("url") and c["tool"].endswith("scrape")}


def scraped_sources(p: dict[str, Any], tool_calls: list[dict[str, Any]]) -> list[str]:
    scraped = scrape_times(tool_calls)
    errs = [f"sources lists {s['url']}, which was not scraped successfully in this run. Scrape it or remove it and every "
            "number that only came from it." for s in p["sources"] if page_key(s["url"]) not in scraped]
    if len({page_key(s["url"]).split("/")[0] for s in p["sources"] if page_key(s["url"]) in scraped}) < 2:
        errs.append("the game data needs at least two scraped sources from two different sites.")
    return errs


def scraped_facts(brief: dict[str, Any], urls: set[str]) -> list[str]:
    """`urls`: every page scraped by Agents 01 and 02 in this run."""
    scraped, errs = {page_key(u) for u in urls}, []
    for f in brief["verified_facts"]:
        if not f["verified"]:
            continue
        cited = f.get("source_urls") or []
        if missing := [u for u in cited if page_key(u) not in scraped]:
            errs.append(f"{f['fact_id']}: cites pages that were never scraped: {missing}. A search result is not a source: "
                        "scrape the page and check the fact on it, cite a scraped page, or set verified to false.")
        elif not cited:
            errs.append(f"{f['fact_id']}: a verified fact needs source_urls.")
    return errs


def game_data(p: dict[str, Any]) -> list[str]:
    errs = []
    for row in p["box_score"]:
        if all(k in row for k in ("fgm", "tpm", "ftm")):
            expected = 2 * row["fgm"] + row["tpm"] + row["ftm"]
            if expected != row["pts"]:
                errs.append(f"{row['name']}: pts {row['pts']} != 2*fgm+tpm+ftm = {expected}. Re-scrape this row.")
        for made, att in (("fgm", "fga"), ("tpm", "tpa"), ("ftm", "fta")):
            if made in row and att in row and row[made] > row[att]:
                errs.append(f"{row['name']}: {made} {row[made]} > {att} {row[att]}.")
        if "tpm" in row and "fgm" in row and row["tpm"] > row["fgm"]:
            errs.append(f"{row['name']}: tpm {row['tpm']} > fgm {row['fgm']}.")
    g = p["game"]
    for side in ("home", "away"):
        line = (g.get("line_score") or {}).get(side)
        if line and sum(line) != g[side]["score"]:
            errs.append(f"{side} line score sums to {sum(line)}, final score is {g[side]['score']}.")
    if g["game_state"] == "final" and g["home"]["score"] == g["away"]["score"]:
        errs.append("a final game cannot be tied.")
    return errs


def copy_brief(p: dict[str, Any]) -> list[str]:
    facts = {f["fact_id"]: f for f in p["verified_facts"]}
    errs = []
    for fid in p.get("must_include", []):
        if fid not in facts:
            errs.append(f"must_include lists unknown fact {fid}.")
        elif not facts[fid]["verified"]:
            errs.append(f"must_include fact {fid} is not verified; only verified facts may be required.")
    ids = [a["angle_id"] for a in p["angles"]]
    if len(set(ids)) != len(ids):
        errs.append("angle_ids must be unique.")
    return errs


def visual_brief(p: dict[str, Any], angle_ids: list[str]) -> list[str]:
    ids = [c["concept_id"] for c in p["concepts"]]
    errs = ["concept_ids must be unique."] if len(set(ids)) != len(ids) else []
    served = set()
    for c in p["concepts"]:
        served |= set(c["angle_ids"])
        unknown = sorted(set(c["angle_ids"]) - set(angle_ids))
        if unknown:
            errs.append(f"{c['concept_id']}: angle_ids lists unknown angles {unknown}.")
    if missing := sorted(set(angle_ids) - served):
        errs.append(f"angles {missing} have no visual concept: add them to the angle_ids of a concept that fits their message.")
    return errs


def _numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text or ""))


def copy_variants(p: dict[str, Any], brief: dict[str, Any]) -> list[str]:
    facts = {f["fact_id"]: f for f in brief["verified_facts"] if f["verified"]}
    angles = {a["angle_id"] for a in brief["angles"]}
    c = brief["constraints"]
    allowed_numbers: set[str] = set()
    for f in facts.values():
        allowed_numbers |= _numbers(f["statement"]) | _numbers(str(f.get("value", "")))
    errs = []
    for v in p["copy_variants"]:
        cid = v["copy_id"]
        if v["angle_id"] not in angles or cid != v["angle_id"]:
            errs.append(f"{cid}: copy_id must equal an angle_id from the brief.")
        unknown = [f for f in v["facts_used"] if f not in facts]
        if unknown:
            errs.append(f"{cid}: facts_used has unknown or unverified ids {unknown}.")
        missing = [f for f in brief.get("must_include", []) if f not in v["facts_used"]]
        if missing:
            errs.append(f"{cid}: must use must_include facts {missing}.")
        if not v["caption"].lstrip().startswith(v["hook"].strip()):
            errs.append(f"{cid}: the caption's first line must be the hook, word for word.")
        words = len(re.findall(r"\S+", v["caption"]))
        if words > c["caption_max_words"]:
            errs.append(f"{cid}: caption has {words} words (max {c['caption_max_words']}).")
        if not c["hashtags_min"] <= len(v["hashtags"]) <= c["hashtags_max"]:
            errs.append(f"{cid}: needs {c['hashtags_min']}-{c['hashtags_max']} hashtags.")
        hw = len(v["overlay"]["headline"].split())
        if hw > c["overlay_headline_max_words"]:
            errs.append(f"{cid}: overlay headline has {hw} words (max {c['overlay_headline_max_words']}).")
        text = " ".join([v["hook"], v["caption"], v["overlay"]["headline"], v["overlay"].get("stat_line", "")])
        stray = sorted(_numbers(text) - allowed_numbers, key=float)
        if stray:
            errs.append(f"{cid}: numbers {stray} do not appear in any verified fact (fact_lock). Remove or correct them.")
    ids = [v["copy_id"] for v in p["copy_variants"]]
    if sorted(ids) != sorted(angles):
        errs.append(f"need exactly one copy variant per angle {sorted(angles)}, got {ids}.")
    return errs


# Image models draw what the prompt names, even after "no": these words may only appear in the negative prompt.
_DRAWS_LETTERING = re.compile(r"\b(text|letter(?:s|ing)?|words?|numbers?|numerals?|digits?|typography|logos?|watermarks?|"
                              r"signatures?|captions?|headlines?|stat line|score ?line|scoreboards?)\b", re.I)


def render_plan(p: dict[str, Any], visual: dict[str, Any]) -> list[str]:
    want = {c["concept_id"] for c in visual["concepts"]}
    got = [c["concept_id"] for c in p["concepts"]]
    errs = []
    if sorted(got) != sorted(want):
        errs.append(f"render plan must cover exactly the concepts {sorted(want)}, got {got}.")
    for c in p["concepts"]:
        banned = [w for w in ("text", "letters", "numbers", "logo", "watermark") if w not in c["negative_prompt"].lower()]
        if banned:
            errs.append(f"{c['concept_id']}: negative_prompt must exclude {banned}.")
        named = sorted({m.lower() for t in (c["style_block"], *c["compositions"].values()) for m in _DRAWS_LETTERING.findall(t)})
        if named:
            errs.append(f"{c['concept_id']}: style_block and compositions must not mention {named}, not even to exclude them; "
                        "describe what is there instead (\"plain unmarked uniform\", \"upper third is empty dark haze\").")
    return errs
