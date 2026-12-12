import json
import subprocess
import sys
from datetime import timedelta

import pytest

from pipeline.brox.ids import find_refs, make_ref, ref_from_game_id
from pipeline.config import load_brox_config, parse_duration
from pipeline.contracts import ContractError, errors_for, validate

from .conftest import EXAMPLES, ROOT

PAIRS = {
    "01_game_data": "01_game_data", "02_copy_brief": "02_copy_brief", "02_visual_brief": "02_visual_brief",
    "03_copy_variants": "03_copy_variants", "04_content_variants": "04_content_variants",
    "05_brox_request": "05_brox_request", "05_brox_report": "05_brox_report", "05_judgment": "05_judgment",
}


@pytest.mark.parametrize("example,schema", PAIRS.items())
def test_examples_validate(example, schema):
    assert errors_for(schema, json.loads((EXAMPLES / f"{example}.json").read_text())) == []


def test_contract_error_lists_problems():
    payload = json.loads((EXAMPLES / "05_brox_request.json").read_text())
    payload["variations"] = payload["variations"][:2]
    with pytest.raises(ContractError) as exc:
        validate("05_brox_request", payload)
    assert "variations" in str(exc.value)


def test_reference_ids():
    assert make_ref("2026-12-11", "NYK", "BOS", 0) == "DH-BROX-20261211-NYKBOS-C0"
    assert ref_from_game_id("2026-12-11_NYK@BOS", 1) == "DH-BROX-20261211-NYKBOS-C1"
    text = "Re: [DH-BROX-20261211-NYKBOS-C0] ... see DH-BROX-20261211-NYKBOS-C0 and DH-BROX-20261212-LALGSW-C2"
    assert find_refs(text) == ["DH-BROX-20261211-NYKBOS-C0", "DH-BROX-20261212-LALGSW-C2"]
    with pytest.raises(ValueError):
        make_ref("2026-1-1", "NYK", "BOS", 0)


def test_durations_and_example_config():
    assert parse_duration("6h") == timedelta(hours=6)
    assert parse_duration("15m") == timedelta(minutes=15)
    assert parse_duration(90) == timedelta(seconds=90)
    cfg = load_brox_config(ROOT / "config" / "brox.example.yaml")
    assert cfg.channel == "email"
    assert cfg.email.to == "efe@brox.ai"
    assert cfg.email.response_timeout == timedelta(hours=24)
    assert cfg.email.on_timeout == "hold"
    assert cfg.email.send_retry.backoff_seconds == (60, 300, 900, 1800, 3600)


def test_migration_is_up_to_date():
    res = subprocess.run([sys.executable, str(ROOT / "scripts" / "generate_schema_sql.py"), "--check"])
    assert res.returncode == 0, "run scripts/generate_schema_sql.py to regenerate the migration"


def test_env_file_loader(tmp_path, monkeypatch):
    from pipeline.config import load_env_file
    env = tmp_path / ".env"
    env.write_text("# comment\nDH_TEST_A=one\nexport DH_TEST_B='two'\nDH_TEST_EMPTY=\nDH_TEST_SET=fromfile\n")
    monkeypatch.setenv("DH_TEST_SET", "real")
    monkeypatch.delenv("DH_TEST_A", raising=False)
    monkeypatch.delenv("DH_TEST_B", raising=False)
    assert sorted(load_env_file(env)) == ["DH_TEST_A", "DH_TEST_B"]
    import os
    assert (os.environ["DH_TEST_A"], os.environ["DH_TEST_B"], os.environ["DH_TEST_SET"]) == ("one", "two", "real")
    monkeypatch.delenv("DH_TEST_A")
    monkeypatch.delenv("DH_TEST_B")


def test_host_session_env_is_hidden_from_agent_cli(monkeypatch):
    import os

    from pipeline.agents.runtime import without_host_session_env

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    with without_host_session_env() as removed:
        assert "CLAUDECODE" not in os.environ and "CLAUDE_CODE_SESSION_ID" not in os.environ
        assert os.environ["CLAUDE_CODE_USE_BEDROCK"] == "1" and os.environ["ANTHROPIC_API_KEY"] == "k"
        assert {"CLAUDECODE", "CLAUDE_CODE_SESSION_ID"} <= set(removed)
    assert os.environ["CLAUDECODE"] == "1" and os.environ["CLAUDE_CODE_SESSION_ID"] == "s"
