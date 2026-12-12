"""Workflow reference IDs: DH-BROX-{YYYYMMDD}-{AWAYHOME}-C{cycle}."""
from __future__ import annotations

import re
from datetime import date

REF_PATTERN = re.compile(r"DH-BROX-(\d{8})-([A-Z0-9]+)-C(\d+)")


def make_ref(game_date: date | str, away: str, home: str, revision_cycle: int) -> str:
    d = game_date.strftime("%Y%m%d") if isinstance(game_date, date) else str(game_date).replace("-", "")
    if not re.fullmatch(r"\d{8}", d):
        raise ValueError(f"invalid game date: {game_date!r}")
    teams = re.sub(r"[^A-Z0-9]", "", f"{away}{home}".upper())
    if not teams or revision_cycle < 0:
        raise ValueError("teams and a non-negative revision_cycle are required")
    return f"DH-BROX-{d}-{teams}-C{revision_cycle}"


def ref_from_game_id(game_id: str, revision_cycle: int) -> str:
    """'2026-12-11_NYK@BOS' -> 'DH-BROX-20261211-NYKBOS-C0'."""
    day, _, matchup = game_id.partition("_")
    away, _, home = matchup.partition("@")
    return make_ref(day, away, home, revision_cycle)


def find_refs(text: str | None) -> list[str]:
    """All reference IDs in a text, in order of appearance, without duplicates."""
    seen: list[str] = []
    for m in REF_PATTERN.finditer(text or ""):
        if m.group(0) not in seen:
            seen.append(m.group(0))
    return seen
