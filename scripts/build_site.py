"""Build the public showcase (a static site for Vercel) from one finished live run.

    python scripts/build_site.py var/live-demo-20261212-2            # writes var/site
    npx vercel deploy var/site --prod                                # publish (needs `npx vercel login` once)

The page is docs/pipeline-ui.html with the run's posts, facts and sources filled in. Only the fields listed in
`run_data` are published: no keys, costs, call IDs, e-mail addresses or local paths. Deploy the output folder, never the
repository.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "docs" / "pipeline-ui.html"
FORMATS = ("1x1", "4x5", "9x16")
MARKER = '<script id="run" type="application/json">null</script>'
VERCEL = {"headers": [{"source": "/(.*)", "headers": [
    {"key": "X-Robots-Tag", "value": "noindex, nofollow"},
    {"key": "X-Content-Type-Options", "value": "nosniff"},
    {"key": "Referrer-Policy", "value": "no-referrer"},
    {"key": "Content-Security-Policy", "value": "default-src 'none'; img-src 'self'; script-src 'unsafe-inline'; "
     "style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; base-uri 'none'; "
     "form-action 'none'; frame-ancestors 'none'"}]}]}


class NotPublishable(Exception):
    pass


def site_name(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def links(urls: list[str] | None) -> list[dict]:
    return [{"url": u, "site": site_name(u)} for u in urls or [] if urlsplit(u).scheme in ("http", "https")]


_NOTE = re.compile(r"(?:[,;]\s*(?:so\s+)?|(?<=[.!?])\s+|^)(?:so )?do(?: not|n't)\b[^.!?]*(?=[.!?]|$)", re.I)


def public_statement(text: str) -> str:
    """A fact without the Strategist's notes to the copywriter ("so do NOT call it a home win")."""
    return re.sub(r"([.!?])[.!?]+", r"\1", _NOTE.sub("", text)).strip()


def _payloads(run: Path) -> dict[str, dict]:
    """Latest cycle of every stored stage, read-only."""
    db = sqlite3.connect(f"file:{run / 'darkhorse.db'}?mode=ro", uri=True)
    try:
        return {stage: json.loads(body) for stage, body in
                db.execute("select stage, body from payloads order by revision_cycle")}
    finally:
        db.close()


def run_data(run: Path, allow_offline: bool = False) -> tuple[dict, dict[str, Path]]:
    """What the page shows, and the image files it needs ({site path: source PNG})."""
    summary = json.loads((run / "summary.json").read_text())
    meta = json.loads((run / "run_meta.json").read_text())
    if summary["final_state"] != "SAVED":
        raise NotPublishable(f"the run ended in state {summary['final_state']}, not SAVED")
    if meta.get("offline") and not allow_offline:
        raise NotPublishable("this is an offline run: example data and stand-in images, not a real game")
    stored = _payloads(run)
    game, brief = stored["01"]["game"], stored["02_copy"]
    facts = {f["fact_id"]: f for f in brief["verified_facts"]}
    cards = {c["variant_id"]: c for c in summary["scorecards"]}
    winner = summary["library_record"]["variant_id"]
    posts, images = [], {}
    for v in sorted(summary["variations"], key=lambda v: (v["variant_id"] != winner, cards[v["variant_id"]]["rank"])):
        shots = {}
        for name in v["files"]:
            src = ROOT / name
            fmt = src.stem.rsplit("_", 1)[1]
            path = f"img/{v['label'].split()[-1].lower()}_{fmt}.jpg"
            images[path] = src
            with Image.open(src) as img:
                shots[fmt] = {"src": path, "width": img.width, "height": img.height}
        posts.append({
            "label": v["label"], "winner": v["variant_id"] == winner, "score": cards[v["variant_id"]]["weighted_score"],
            "hook": v["hook"], "caption": v["caption"], "hashtags": v["hashtags"],
            "alt": " – ".join(t for t in (v["overlay"]["headline"], v["overlay"].get("stat_line")) if t), "images": shots,
            "facts": [{"statement": public_statement(facts[i]["statement"]), "sources": links(facts[i].get("source_urls"))}
                      for i in v["facts_used"]]})
    backgrounds = summary.get("backgrounds", [])
    team = lambda t: {k: t[k] for k in ("abbr", "name", "score")}  # noqa: E731
    return {
        "game": {"date": game["date"], "venue": game.get("venue"), "type": game.get("game_type"),
                 "overtime": game.get("overtime_periods") or 0, "home": team(game["home"]), "away": team(game["away"])},
        "simulated": summary["replies_simulated"] > 0,
        "finished": datetime.fromtimestamp(meta["started"] + summary["minutes"] * 60, timezone.utc).strftime("%Y-%m-%d"),
        "posts": posts,
        "sources": [{**link, "fetched_at": s["fetched_at"]} for s in stored["01"]["sources"] for link in links([s["url"]])],
        "checks": {"players": len(stored["01"]["box_score"]), "facts": sum(f["verified"] for f in facts.values()),
                   "facts_dropped": sum(not f["verified"] for f in facts.values()), "backgrounds": len(backgrounds),
                   "rerendered": sum(b.get("rerenders", 0) > 0 for b in backgrounds), "minutes": summary["minutes"]},
    }, images


def page_json(data: dict) -> str:
    """JSON that is safe inside a <script> element."""
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def build(run: Path, out: Path, allow_offline: bool = False) -> dict:
    data, images = run_data(Path(run), allow_offline)
    template = TEMPLATE.read_text()
    if template.count(MARKER) != 1:
        raise RuntimeError(f"{TEMPLATE} needs exactly one {MARKER}")
    shutil.rmtree(out / "img", ignore_errors=True)
    (out / "img").mkdir(parents=True)
    for path, src in images.items():
        with Image.open(src) as img:
            img.convert("RGB").save(out / path, "JPEG", quality=84, optimize=True, progressive=True)
    (out / "index.html").write_text(template.replace(MARKER, MARKER.replace("null", page_json(data))))
    (out / "vercel.json").write_text(json.dumps(VERCEL, indent=2))
    return data


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path, help="output folder of scripts/live_run.py")
    ap.add_argument("--out", type=Path, default=ROOT / "var" / "site")
    ap.add_argument("--allow-offline", action="store_true", help="for testing the page with example data")
    args = ap.parse_args()
    try:
        data = build(args.run, args.out, args.allow_offline)
    except NotPublishable as exc:
        print(f"Not built: {exc}")
        return 1
    size = sum(f.stat().st_size for f in args.out.rglob("*") if f.is_file()) / 1e6
    print(f"Built {args.out} ({len(data['posts'])} posts, {size:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
