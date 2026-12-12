"""The public showcase: real run data in, nothing private out."""
import json
import re
import subprocess
import sys

import pytest
from PIL import Image

from scripts.build_site import NotPublishable, build, page_json, public_statement, run_data

from .conftest import ROOT


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("runs") / "offline"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "live_run.py"), "--offline", "--game-id", "2026-12-11_NYK@BOS",
                    "--out", str(out)], check=True, capture_output=True)
    return out


@pytest.fixture
def site(run_dir, tmp_path):
    build(run_dir, tmp_path / "site", allow_offline=True)
    return tmp_path / "site"


def embedded(site):
    html = (site / "index.html").read_text()
    return json.loads(re.search(r'<script id="run" type="application/json">(.*?)</script>', html, re.S).group(1))


def test_site_shows_the_three_posts_with_the_winner_first(site):
    data = embedded(site)
    assert [p["winner"] for p in data["posts"]] == [True, False, False]
    assert data["posts"][0]["score"] == max(p["score"] for p in data["posts"])
    assert data["game"]["away"]["score"] == 118 and data["game"]["home"]["score"] == 115
    assert all(p["caption"] and p["hashtags"] and p["facts"] for p in data["posts"])


def test_scores_are_marked_as_simulated(site):
    assert embedded(site)["simulated"] is True
    assert "simulated" in (site / "index.html").read_text().lower()


def test_every_image_is_there_and_light_enough_for_the_web(site):
    for post in embedded(site)["posts"]:
        assert set(post["images"]) == {"1x1", "4x5", "9x16"}
        for image in post["images"].values():
            f = site / image["src"]
            assert Image.open(f).size == (image["width"], image["height"]) and f.stat().st_size < 600_000


def test_nothing_private_is_published(site):
    text = "".join(f.read_text() for f in site.rglob("*") if f.suffix in (".html", ".json"))
    for secret in ("/Users/", "brox.ai", "@darkhorse", "cost_usd", "call_id", "toolu_", "API_KEY", "session", "fal_request_id"):
        assert secret not in text, secret
    assert {f.name for f in site.iterdir()} == {"index.html", "vercel.json", "img"}


def test_search_engines_are_asked_to_stay_away(site):
    headers = json.loads((site / "vercel.json").read_text())["headers"][0]["headers"]
    assert {"key": "X-Robots-Tag", "value": "noindex, nofollow"} in headers
    assert '<meta name="robots" content="noindex, nofollow">' in (site / "index.html").read_text()


def test_copy_cannot_break_out_of_the_page():
    raw = page_json({"hook": "</script><script>alert(1)</script>"})
    assert "<" not in raw and json.loads(raw)["hook"].startswith("</script>")


def test_rebuild_replaces_the_old_run_but_keeps_the_vercel_link(run_dir, site):
    (site / ".vercel").mkdir()
    (site / "img" / "old.jpg").write_bytes(b"x")
    build(run_dir, site, allow_offline=True)
    assert (site / ".vercel").exists() and not (site / "img" / "old.jpg").exists()


def test_example_data_is_not_published_by_accident(run_dir, tmp_path):
    with pytest.raises(NotPublishable, match="offline"):
        build(run_dir, tmp_path / "site")


def test_unfinished_run_is_refused(run_dir, tmp_path):
    copy = tmp_path / "run"
    copy.mkdir()
    summary = json.loads((run_dir / "summary.json").read_text())
    (copy / "summary.json").write_text(json.dumps(dict(summary, final_state="FAILED")))
    (copy / "run_meta.json").write_text((run_dir / "run_meta.json").read_text())
    with pytest.raises(NotPublishable, match="FAILED"):
        run_data(copy, allow_offline=True)


@pytest.mark.parametrize("stored,shown", [
    ("Final: BOS 94, SAS 84 (Dec 11, 2026). Neutral site, so do NOT call it a home win.",
     "Final: BOS 94, SAS 84 (Dec 11, 2026). Neutral site."),
    ("Tatum had 18 REB. Do not call it a triple-double.", "Tatum had 18 REB."),
    ("George scored 22, 15 of them in the 4th.", "George scored 22, 15 of them in the 4th."),
])
def test_notes_to_the_copywriter_are_not_shown_to_visitors(stored, shown):
    assert public_statement(stored) == shown
