"""The Voice agent's caption bank: house rules for every example, prompt in sync, and fact_lock as the guard."""
import copy
import json
import re
import subprocess
import sys
from collections import Counter

import pytest

from pipeline import checks
from pipeline.agents.runtime import PROMPT_FILES

from .conftest import EXAMPLES, ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import build_voice_bank  # noqa: E402

BANK = build_voice_bank.load_bank()
BRIEF = json.loads((EXAMPLES / "02_copy_brief.json").read_text())
LIMITS = BRIEF["constraints"]
SEGMENTS = {"winning_fanbase", "losing_fanbase", "both_fanbases", "rival_fanbases",
            "casual_fans", "stats_fantasy", "meme_culture"}
GOALS = {"stop_scroll", "share_intent", "comment_intent", "save_intent"}


def words(text: str) -> list[str]:
    """Words as a reader counts them: emoji and lone signs ("/", "…") are not words."""
    return [t for t in text.split() if re.search(r"[A-Za-z0-9]", t)]


def test_bank_shape():
    assert [ex["id"] for ex in BANK] == list(range(1, 101))
    per_scenario = Counter(ex["scenario"] for ex in BANK)
    assert len(per_scenario) == 20 and set(per_scenario.values()) == {5}
    assert len({ex["hook"] for ex in BANK}) == 100, "hooks must be unique"


@pytest.mark.parametrize("ex", BANK, ids=lambda ex: f"#{ex['id']}")
def test_example_follows_voice_rules(ex):
    assert ex["target_segment"] in SEGMENTS and ex["goal"] in GOALS
    assert len(words(ex["hook"])) < 10, "hooks are under 10 words"
    assert ex["caption"].split("\n")[0] == ex["hook"], "the caption's first line is the hook"
    assert len(re.findall(r"\S+", ex["caption"])) <= LIMITS["caption_max_words"]
    assert len(words(ex["overlay"]["headline"])) <= LIMITS["overlay_headline_max_words"]
    parts = ex["caption"].split("\n\n")
    assert len(parts) == 3 and all(p.strip() for p in parts), "hook, payoff and call to action, split by blank lines"
    assert "\n" not in ex["hook"], "two-line formats go on one line (rule 8)"


def test_prompt_section_is_generated_from_bank():
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_voice_bank.py"), "--check"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_prompt_loads_with_bank_and_rules():
    prompt = (ROOT / "agents" / PROMPT_FILES["voice"]).read_text()
    assert "## 8. Caption bank" in prompt and "Everything in them is invented" in prompt
    assert all(ex["hook"] in prompt for ex in BANK)
    assert len(prompt.encode()) < 60_000, "keep the Voice prompt small enough to send on every call"


@pytest.mark.parametrize("ex", BANK, ids=lambda ex: f"#{ex['id']}")
def test_copied_example_is_caught_by_fact_lock(ex):
    """If the Voice copies a bank caption into a real game, its invented numbers are rejected."""
    payload = copy.deepcopy(json.loads((EXAMPLES / "03_copy_variants.json").read_text()))
    variant = payload["copy_variants"][0]
    variant.update(hook=ex["hook"], caption=ex["caption"], overlay=dict(ex["overlay"]))
    errors = checks.copy_variants(payload, BRIEF)
    assert any(e.startswith(f"{variant['copy_id']}:") and "fact_lock" in e for e in errors)
