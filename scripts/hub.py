"""Agent Hub helper: shared state for the Router and the agent sessions (see .claude/ROUTER.md).

Cloud sessions don't share a disk, so hub state lives on the git branch `claude/hub-state`, checked out at var/hub:
    tasks.json      task board (Router writes it)
    IDEAS.md        ideas inbox
    calls/<id>.json agent calls written by the pipeline (HubRunner)
    answers/<id>.json the agent sessions' answers

    python scripts/hub.py init                       # check out (or create) the state branch at var/hub
    python scripts/hub.py sync -m "message"          # commit local changes, pull, push
    python scripts/hub.py pending [--agent scout]    # calls without an answer
    python scripts/hub.py show CALL_ID               # what a worker needs: role file, task, context, schema
    python scripts/hub.py check CALL_ID answer.json [--write]   # schema check; --write files it as the answer
    python scripts/hub.py scrape URL [--json-prompt "..."] [--out f.json]   # Firecrawl, always maxAge 0
    python scripts/hub.py search "query" [--limit 8]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "claude/hub-state"


def git(*args: str, cwd: Path = ROOT, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=check)


def hub_dir(args) -> Path:
    return (ROOT / args.hub).resolve()


def cmd_init(args) -> int:
    hub = hub_dir(args)
    if (hub / ".git").exists():
        print(f"hub already at {hub}")
        return 0
    exists = git("fetch", "origin", BRANCH, check=False).returncode == 0
    if exists:
        git("worktree", "add", "-B", BRANCH, str(hub), f"origin/{BRANCH}")
        print(f"checked out {BRANCH} at {hub}")
        return 0
    git("worktree", "add", "--orphan", "-b", BRANCH, str(hub))
    for sub in ("calls", "answers"):
        (hub / sub).mkdir(parents=True, exist_ok=True)
        (hub / sub / ".gitkeep").write_text("")
    (hub / "tasks.json").write_text(json.dumps({"tasks": []}, indent=2) + "\n")
    (hub / "IDEAS.md").write_text("# Ideas inbox\n\nNewest first. Filed by the DH · Ideas session.\n")
    (hub / "README.md").write_text("Agent Hub state for DarkHorse. Written by sessions through scripts/hub.py; "
                                   "see .claude/ROUTER.md on the main branches.\n")
    git("add", "-A", cwd=hub)
    git("commit", "-q", "-m", "Start the Agent Hub state branch", cwd=hub)
    return push(hub)


def push(hub: Path) -> int:
    for attempt, wait in enumerate((0, 2, 4, 8, 16)):
        time.sleep(wait)
        r = git("push", "-u", "origin", f"HEAD:{BRANCH}", cwd=hub, check=False)
        if r.returncode == 0:
            print(f"pushed {BRANCH}")
            return 0
        if "rejected" in r.stderr or "fetch first" in r.stderr:
            git("pull", "-q", "--rebase", "origin", BRANCH, cwd=hub, check=False)
        print(f"push attempt {attempt + 1} failed: {r.stderr.strip()[:200]}", file=sys.stderr)
    return 1


def cmd_sync(args) -> int:
    hub = hub_dir(args)
    git("add", "-A", cwd=hub)
    if git("diff", "--cached", "--quiet", cwd=hub, check=False).returncode != 0:
        git("commit", "-q", "-m", args.message or "Hub update", cwd=hub)
    r = git("pull", "-q", "--rebase", "origin", BRANCH, cwd=hub, check=False)
    if r.returncode != 0:
        print(r.stderr.strip(), file=sys.stderr)
        return 1
    ahead = git("rev-list", "--count", f"origin/{BRANCH}..HEAD", cwd=hub, check=False).stdout.strip()
    return push(hub) if ahead not in ("", "0") else 0


def calls(hub: Path) -> list[dict]:
    out = []
    for p in sorted((hub / "calls").glob("*.json"), key=lambda p: p.stat().st_mtime):
        c = json.loads(p.read_text())
        c["answered"] = (hub / "answers" / f"{c['call_id']}.json").exists()
        out.append(c)
    return out


def cmd_pending(args) -> int:
    rows = [c for c in calls(hub_dir(args)) if not c["answered"] and (not args.agent or c["agent"] == args.agent)]
    for c in rows:
        print(f"{c['call_id']}\t{c['agent']}\t{c['task'].splitlines()[0][:100]}")
    if not rows:
        print("no pending calls")
    return 0


def load_call(args) -> dict:
    p = hub_dir(args) / "calls" / f"{args.call_id}.json"
    if not p.exists():
        sys.exit(f"no call {args.call_id} in {p.parent} (run sync first?)")
    return json.loads(p.read_text())


def cmd_show(args) -> int:
    c = load_call(args)
    print(f"call {c['call_id']} for agent {c['agent']}\nrole: {c['role_file']} (read it and act as that agent)")
    print(f"tools allowed: {', '.join(c['allowed_tools']) or 'none'}\n\n{c['prompt']}\n")
    print("OUTPUT SCHEMA:\n" + json.dumps(c["output_schema"], indent=2))
    print(f"\nWrite the answer as one JSON object, check it with: python scripts/hub.py check {c['call_id']} FILE --write")
    return 0


def cmd_check(args) -> int:
    from jsonschema import Draft202012Validator

    c = load_call(args)
    try:
        data = json.loads(Path(args.answer).read_text())
    except json.JSONDecodeError as exc:
        print(f"not valid JSON: {exc}")
        return 1
    errs = sorted(Draft202012Validator(c["output_schema"]).iter_errors(data), key=lambda e: list(e.path))
    for e in errs[:30]:
        print(f"- {'/'.join(map(str, e.path)) or '(root)'}: {e.message[:300]}")
    if errs:
        print(f"{len(errs)} schema error(s); fix them before filing the answer")
        return 1
    print("schema OK (the pipeline still runs its integrity checks and may send a re-prompt call)")
    if args.write:
        dest = hub_dir(args) / "answers" / f"{c['call_id']}.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        print(f"filed as {dest.relative_to(ROOT)}; now run: python scripts/hub.py sync -m 'answer {c['call_id']}'")
    return 0


def firecrawl(path: str, body: dict) -> dict:
    key = os.environ.get("FIRECRAWL_API_KEY")
    if not key:
        sys.exit("FIRECRAWL_API_KEY is not set (in the cloud environment use FIRECRAWL_API_KEY=proxy-injected)")
    req = urllib.request.Request(f"https://api.firecrawl.dev/v2/{path}", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"success": False, "status": e.code, "error": e.read(500).decode(errors="replace")}


def emit(data: dict, out: str | None) -> int:
    text = json.dumps(data, indent=2, ensure_ascii=False)
    if out:
        Path(out).write_text(text)
        print(f"saved to {out} ({len(text)} chars)")
    else:
        print(text)
    return 0 if data.get("success", True) else 1


def cmd_scrape(args) -> int:
    formats: list = ["markdown"]
    if args.json_prompt:
        formats.append({"type": "json", "prompt": args.json_prompt})
    return emit(firecrawl("scrape", {"url": args.url, "formats": formats, "onlyMainContent": True,
                                     "waitFor": args.wait, "maxAge": 0}), args.out)


def cmd_search(args) -> int:
    return emit(firecrawl("search", {"query": args.query, "limit": args.limit}), args.out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hub", default="var/hub")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    s = sub.add_parser("sync")
    s.add_argument("-m", "--message")
    s = sub.add_parser("pending")
    s.add_argument("--agent")
    sub.add_parser("show").add_argument("call_id")
    s = sub.add_parser("check")
    s.add_argument("call_id")
    s.add_argument("answer")
    s.add_argument("--write", action="store_true")
    s = sub.add_parser("scrape")
    s.add_argument("url")
    s.add_argument("--json-prompt")
    s.add_argument("--wait", type=int, default=3000)
    s.add_argument("--out")
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=8)
    s.add_argument("--out")
    args = ap.parse_args()
    return {"init": cmd_init, "sync": cmd_sync, "pending": cmd_pending, "show": cmd_show, "check": cmd_check,
            "scrape": cmd_scrape, "search": cmd_search}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
