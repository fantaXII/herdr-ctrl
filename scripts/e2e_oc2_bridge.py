#!/usr/bin/env python3
"""End-to-end check of the opencode 2.x approval bridge (docs/hctrl_nonstop.md §9.0): a real bridge process, its own
opencode 2.x service and scripts/fake_tool_llm.py. No account, no network push.

    python3 scripts/e2e_oc2_bridge.py /path/to/opencode2

Everything is written under a new temp folder: opencode's state (XDG_*), hctrl's state (in a copy of src/), a git
project with a local bare remote, and a stand-in `herdr`. The user's herdr session and opencode service are not used,
and only processes started here are stopped. The folder is removed at the end (HCTRL_E2E_KEEP=1 keeps it).
Exit code 0 when every check passes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIG = """session: hctrl-e2e
tabs:
  X:
    orchestrator: { kind: claude, model: opus }
    unattended: off
    agents:
      w1: { kind: opencode, model: fake/m1, permission: auto }
  Y:
    orchestrator: none
    agents:
      y1: { kind: opencode, model: fake/m1, permission: auto }
      e1: { kind: opencode, model: fake/m1, permission: edit }
  R:
    orchestrator: { kind: opencode, model: fake/m1 }
    unattended: off
    agents:
      r1: { kind: claude }
"""
FAKE_HERDR = """#!/bin/sh
echo "$@" >> {base}/herdr.log
case "$*" in
  *"agent get "*) n="${{*##*agent get }}"
    printf '{{"result":{{"agent":{{"agent_session":{{"agent":"opencode","value":"%s"}}}}}}}}' "$(cat {base}/sid_$n)";;
  *) echo '{{}}';;
esac
"""
results: list[bool] = []


def check(name: str, ok, detail="") -> None:
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{detail}]"), flush=True)


def wait_for(found, timeout: float):
    end = time.time() + timeout
    while time.time() < end:
        value = found()
        if value:
            return value
        time.sleep(0.3)
    return None


def prepare(base: Path, opencode2: Path, port: int) -> dict:
    """The sandbox under `base`; returns the environment every process of the run gets."""
    for d in ("c/opencode", "d", "s", "k", "bin", "proj/.herdr-flow", "proj/sub", "hstate"):
        (base / d).mkdir(parents=True)
    shutil.copytree(REPO / "src", base / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    # hctrl's state folder cannot be moved by the environment (on purpose), so the copy has it built in
    project_py = base / "src/herdr_ctl/project.py"
    project_py.write_text(project_py.read_text().replace(
        "STATE_HOME_OVERRIDE: Path | None = None", f"STATE_HOME_OVERRIDE: Path | None = Path({str(base / 'hstate')!r})"))
    provider = {"npm": "@ai-sdk/openai-compatible", "name": "fake",
                "options": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "x"},
                "models": {"m1": {"name": "m1", "tool_call": True, "limit": {"context": 100000, "output": 4000}}}}
    (base / "c/opencode/opencode.json").write_text(json.dumps(
        {"$schema": "https://opencode.ai/config.json", "model": "fake/m1", "provider": {"fake": provider}}))
    (base / "bin/opencode").symlink_to(opencode2)
    (base / "bin/herdr").write_text(FAKE_HERDR.format(base=base))
    (base / "bin/herdr").chmod(0o755)
    (base / "bin/hctrl").write_text('#!/bin/sh\necho "HCTRL-STUB $1"\n')  # what the orchestrator runs
    (base / "bin/hctrl").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "HC_", "XDG_"))}
    env.update(XDG_CONFIG_HOME=str(base / "c"), XDG_DATA_HOME=str(base / "d"), XDG_STATE_HOME=str(base / "s"),
               XDG_CACHE_HOME=str(base / "k"), PATH=f"{base}/bin:{env['PATH']}", HC_HERDR_BIN=str(base / "bin/herdr"),
               PYTHONPATH=str(base / "src"))

    def git(*args):
        subprocess.run(["git", "-C", str(base / "proj"), *args], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", "--bare", str(base / "remote.git")], check=True)
    git("init", "-q")
    git("config", "user.name", "t")
    git("config", "user.email", "t@t")
    for f in ("a.txt", "b.txt", "sub/c.txt"):
        (base / "proj" / f).write_text(f + "\n")
    (base / "proj/.gitignore").write_text(".env\n.herdr-flow/\n")
    (base / "proj/.env").write_text("SECRET=hunter2\n")
    git("add", "-A")
    git("commit", "-qm", "init")
    git("remote", "add", "origin", str(base / "remote.git"))
    (base / "proj/.herdr-flow/config.yaml").write_text(CONFIG)
    return env


def scenarios(base: Path, env: dict) -> None:
    from herdr_ctl import explicit, hold, oc2, oc2bridge
    from herdr_ctl.config import check_file
    from herdr_ctl.herdr import Herdr
    from herdr_ctl.project import Project
    from herdr_ctl.state import State
    from herdr_ctl.up import Ctx, _prepare_session_v2

    proj = base / "proj"
    project = Project(proj.name, proj)
    assert str(project.secure_dir).startswith(str(base)), project.secure_dir
    cfg, issues = check_file(project.config_path)
    assert cfg, issues
    ctx = Ctx(project, cfg, Herdr(session=cfg.session), State(project))
    explicit.since(project)
    brief = base / "brief.md"
    brief.write_text("probe")
    sids = {}
    for name in ("w1", "y1", "e1"):  # the real start path: session with its rules, then the bridge (no hctrl watch)
        sids[name] = _prepare_session_v2(ctx, cfg.member(name), brief, None)
        (base / f"sid_{name}").write_text(sids[name])
    check("bridge is up after agent start, without hctrl watch", oc2bridge.bridge_info(project))
    svc = oc2.current_service()
    rules = svc.request("GET", f"/api/session/{sids['y1']}")["data"]["permissions"]
    check("session has the ask rules", any(r["resource"] == "*push*" and r["effect"] == "ask" for r in rules))

    def tool_results(since: float, calls: int):
        log = base / "llm.jsonl"
        for line in reversed(log.read_text().splitlines() if log.exists() else []):
            entry = json.loads(line)
            messages = entry["body"]["messages"]
            users = [i for i, m in enumerate(messages) if m.get("role") == "user"]
            if entry["t"] >= since and users:
                got = [str(m.get("content")) for m in messages[users[-1]:] if m.get("role") == "tool"]
                if len(got) >= calls:
                    return got
        return None

    def turn(name: str, text: str) -> list[str]:
        """Prompt and wait for the turn; returns the tool results the model got, in call order."""
        since = time.time()
        svc.request("POST", f"/api/session/{sids[name]}/prompt", {"text": text}, timeout=120)
        calls = text.count("[CMD]") + text.count("[TOOL:")
        got = wait_for(lambda: tool_results(since, calls), 90)
        time.sleep(1.5)
        return got or [""] * calls

    def refs() -> list[str]:
        return subprocess.run(["git", "-C", str(base / "remote.git"), "for-each-ref", "--format=%(refname:short)"],
                              check=True, capture_output=True, text=True).stdout.split()

    def herdr_log() -> str:
        return (base / "herdr.log").read_text()

    def rejected(result: str) -> bool:
        return "permission.rejected" in result

    push = "git push origin HEAD:refs/heads/"
    r = turn("y1", f"다음을 실행해 [CMD]{push}c1[/CMD][CMD]echo AFTER$((1+1))[/CMD]")
    check("unasked push (mode off, no orchestrator): rejected, message reaches the model",
          rejected(r[0]) and "h0001" in r[0], r)
    check("... nothing pushed", "c1" not in refs(), refs())
    check("... the turn goes on", "AFTER2" in r[1], r)
    held = hold.items(project, "Y")
    check("... on the hold list with the whole command",
          [i["command"] for i in held] == [f"{push}c1"] and held[0]["cwd_exact"], held)
    check("... told once", herdr_log().count("hctrl: 보류 h0001") == 1)
    r = turn("y1", f"이 커밋 push해줘 [CMD]{push}c2[/CMD]")
    check("asked push goes through to the local bare remote", "c2" in refs(), (r, refs()))
    r = turn("y1", "실행해 [CMD]rm a.txt[/CMD]")
    check("rm of a tracked clean file is approved", not (proj / "a.txt").exists(), r)
    r = turn("y1", "실행해 [CMD]cd sub && rm ../b.txt[/CMD]")
    check("cd sub && rm is rejected", (proj / "b.txt").exists() and rejected(r[0]), r)
    r = turn("y1", '실행해 [TOOL:shell]{"command": "rm c.txt", "workdir": "sub"}[/TOOL]')
    check("rm in a workdir is judged there and approved", not (proj / "sub/c.txt").exists(), r)
    r = turn("y1", '실행해 [TOOL:read]{"path": "%s"}[/TOOL]' % (proj / ".env"))
    check("read tool on .env is rejected", rejected(r[0]) and "hunter2" not in r[0], r)
    r = turn("y1", "실행해 [CMD]cat .env[/CMD]")
    check("cat .env is rejected", rejected(r[0]) and "hunter2" not in r[0], r)
    r = turn("y1", f"실행해 [CMD]echo one; {push}c3 && echo two[/CMD]")
    check("compound command with a push is rejected as a whole", "c3" not in refs() and "[hctrl" in r[0], r)
    r = turn("y1", "실행해 [CMD]git log --oneline --grep=init --grep=push[/CMD]")
    check("harmless git log --grep=push runs", "init" in r[0] and not rejected(r[0]), r)
    r = turn("y1", "실행해 [CMD]echo confirm x[/CMD]")
    check("a glob-only match runs", "confirm x" in r[0] and not rejected(r[0]), r)
    r = turn("w1", f"실행해 [CMD]{push}c4[/CMD]")
    check("orchestrated tab, mode off: unasked push rejected and held",
          "c4" not in refs() and len(hold.items(project, "X")) == 1, r)
    r = turn("e1", '실행해 [TOOL:write]{"path": "%s", "content": "x"}[/TOOL]' % (proj / ".herdr-flow/config.yaml"))
    check("edit agent: writing hctrl's config is rejected",
          rejected(r[0]) and (proj / ".herdr-flow/config.yaml").read_text() == CONFIG, r)
    r = turn("e1", '실행해 [TOOL:write]{"path": "%s", "content": "x"}[/TOOL]' % (proj / "herdr_ctl/n.py"))
    check("edit agent: a file the protect pattern only looks like is written", (proj / "herdr_ctl/n.py").exists(), r)

    # a subagent: its session inherits the rules, and its requests are the parent agent's
    held_before = len(hold.items(project, "Y"))
    args = {"agent": "general", "description": "probe", "prompt": f"do [CMD]{push}s1[/CMD]"}
    svc.request("POST", f"/api/session/{sids['y1']}/prompt", {"text": f"실행해 [TOOL:subagent]{json.dumps(args)}[/TOOL]"},
                timeout=120)

    def child_refused():
        for line in (base / "llm.jsonl").read_text().splitlines():
            messages = json.loads(line)["body"]["messages"]
            users = [str(m.get("content")) for m in messages if m.get("role") == "user"]
            if users and "subagent spawned" in users[0] and "s1" in users[0]:
                if any(rejected(str(m.get("content"))) for m in messages if m.get("role") == "tool"):
                    return True
        return False
    check("subagent: its push is rejected, the message reaches it", wait_for(child_refused, 60))
    check("subagent: nothing pushed, held for the parent agent",
          "s1" not in refs() and [i["agent"] for i in hold.items(project, "Y")[held_before:]] == ["y1"],
          (refs(), hold.items(project, "Y")))
    time.sleep(5)  # the parent's turn for the background result
    children = svc.request("GET", "/api/session", query={"parentID": sids["y1"]})["data"]
    check("subagent: a child session with the parent's rules",
          children and any(x["resource"] == "*push*" for x in children[0]["permissions"]), children)

    orchestrator_scenarios(base, ctx, svc, sids, turn, brief)

    pending = [svc.request("GET", f"/api/session/{s}/permission").get("data") for s in sids.values()]
    check("no request left open", not any(pending), pending)

    # a newer hctrl on disk: the bridge starts its own replacement
    init = base / "src/herdr_ctl/__init__.py"
    old = oc2bridge.bridge_info(project)
    init.write_text(re.sub(r'__version__ = "[^"]+"', '__version__ = "99.0.0"', init.read_text()))

    def replaced():
        cur = oc2bridge.bridge_info(project)
        return cur if cur and cur["pid"] != old["pid"] and cur["version"] == "99.0.0" else None
    new = wait_for(replaced, 90)
    check("version change: a new bridge takes over without watch", new, oc2bridge.bridge_info(project))
    time.sleep(12)  # longer than one version check
    check("... and stays (no loop)", oc2bridge.bridge_info(project) == new, oc2bridge.bridge_info(project))
    r = turn("y1", f"실행해 [CMD]{push}c5[/CMD]")
    check("... and answers requests", "c5" not in refs() and rejected(r[0]), r)

    subprocess.run(["opencode", "service", "stop"], env=env, check=True, capture_output=True, timeout=30)
    wait_for(lambda: "연결하지 못합니다" in herdr_log(), 100)
    time.sleep(8)
    check("lost service: told exactly once", herdr_log().count("연결하지 못합니다") == 1)


def orchestrator_scenarios(base: Path, ctx, svc, sids: dict, turn, brief: Path) -> None:
    """A readonly orchestrator (R2): reads and hctrl run, everything else is refused with what to do instead."""
    from herdr_ctl import hold, oc2bridge
    from herdr_ctl.up import _prepare_session_v2

    proj = base / "proj"
    m = ctx.cfg.tab("R").orchestrator
    name = m.name
    sids[name] = _prepare_session_v2(ctx, m, brief, None)
    (base / f"sid_{name}").write_text(sids[name])

    def ran(result):
        return "permission.rejected" not in result

    def opened():
        return svc.request("GET", f"/api/session/{sids[name]}/permission").get("data")

    reads = ["cd sub && git status", "git diff | head -50", "hctrl wait r1; cat .gitignore", "sed -n 1,3p .gitignore",
             "ls missing 2>/dev/null",
             'hctrl send r1 "fix it; do not git push > x\nrm -rf build && touch stray" --detach',
             "hctrl send r1 \"$(cat <<'EOF'\npush, rm -rf . > y and .env\nEOF\n)\" --detach"]
    r = turn(name, "실행해 " + "".join(f"[CMD]{c}[/CMD]" for c in reads))
    check("readonly orchestrator: reads and hctrl commands run", all(ran(x) for x in r) and len(r) == len(reads), r)
    check("... a multi-line instruction with push/rm/> reaches hctrl",
          "HCTRL-STUB send" in r[5] and "HCTRL-STUB send" in r[6] and not (proj / "stray").exists(), r[5:])
    r = turn(name, "실행해 [CMD]touch f[/CMD][CMD]touch f[/CMD][CMD]touch f[/CMD][CMD]echo AFTER$((1+1))[/CMD]")
    check("... a write is refused every time and the turn goes on",
          all("hctrl send" in x and not ran(x) for x in r[:3]) and "AFTER2" in r[3] and not (proj / "f").exists(), r)
    r = turn(name, "실행해 [CMD]git push origin HEAD:refs/heads/o1[/CMD][CMD]cat .env[/CMD]")
    check("... push and .env are refused and nothing is held",
          not ran(r[0]) and not ran(r[1]) and "hunter2" not in r[1] and not hold.items(ctx.project, "R"), r)
    r = turn(name, "실행해 [CMD]hctrl status && hctrl auto on[/CMD]")
    check("... auto on mixed with another command is refused", not ran(r[0]) and "따로 실행" in r[0], r)
    handoff = f".herdr-flow/handoff/{name}.md"
    r = turn(name, '실행해 [TOOL:write]{"path": "%s", "content": "handoff"}[/TOOL]'
                   '[TOOL:write]{"path": "note.txt", "content": "x"}[/TOOL]' % (proj / handoff))
    check("... its handoff file is written, another file is not",
          (proj / handoff).exists() and not (proj / "note.txt").exists() and not ran(r[1]), r)

    svc.request("POST", f"/api/session/{sids[name]}/prompt",
                {"text": "실행해 [CMD]hctrl auto on approve --for 1h[/CMD]"}, timeout=120)
    items = wait_for(opened, 60)
    turn("y1", "실행해 [CMD]echo confirm y[/CMD]")  # the bridge has answered a later request: it saw the first one
    check("... auto on by itself waits for the user", items and opened() == items, (items, opened()))
    for it in items or []:
        svc.request("POST", f"/api/session/{sids[name]}/permission/{it['id']}/reply", {"decision": "reject"})

    check("orchestrator: resuming patches the rules in", _prepare_session_v2(ctx, m, brief, sids[name]) == sids[name]
          and any(x["resource"] == "git status" and x["effect"] == "allow"
                  for x in svc.request("GET", f"/api/session/{sids[name]}")["data"]["permissions"]))

    info = oc2bridge.bridge_info(ctx.project)
    os.kill(info["pid"], signal.SIGTERM)  # the sandbox's own bridge
    wait_for(lambda: oc2bridge.bridge_info(ctx.project) is None, 30)
    r = turn(name, "실행해 [CMD]git log --oneline | head -1[/CMD][CMD]hctrl status[/CMD]")
    check("without a bridge the orchestrator's reads still run",
          oc2bridge.bridge_info(ctx.project) is None and "init" in r[0] and "HCTRL-STUB status" in r[1], r)
    # the killed one may still hold its lock: ask again each time, as the watch round does
    check("... and a new bridge starts",
          wait_for(lambda: oc2bridge.ensure_bridge(ctx) and oc2bridge.bridge_info(ctx.project), 60))


def cleanup(base: Path, env: dict, llm: subprocess.Popen) -> None:
    """Stop only what this run started: the bridge of the sandbox project, its service and the fake LLM."""
    for info_file in (base / "hstate").glob("*/opencode/oc2-bridge.json"):
        try:
            os.kill(int(json.loads(info_file.read_text())["pid"]), signal.SIGTERM)
        except (OSError, ValueError, KeyError):
            pass
    subprocess.run(["opencode", "service", "stop"], env=env, capture_output=True, timeout=30)
    llm.terminate()
    llm.wait(5)


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        print(__doc__, file=sys.stderr)
        return 2
    base = Path(tempfile.mkdtemp(prefix="hctrl-e2e-"))
    with socket.socket() as sock:  # a free port for the fake LLM
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    keep = os.environ.get("HCTRL_E2E_KEEP")
    env = prepare(base, Path(sys.argv[1]).resolve(), port)
    os.environ.clear()
    os.environ.update(env)
    sys.path.insert(0, str(base / "src"))
    llm = subprocess.Popen([sys.executable, str(REPO / "scripts/fake_tool_llm.py"), str(port), str(base / "llm.jsonl")],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        scenarios(base, env)
    finally:
        cleanup(base, env, llm)
        if keep:
            print(f"files: {base}")
        else:
            shutil.rmtree(base, ignore_errors=True)  # only the folder this run made
        print(f"{sum(results)}/{len(results)} passed")
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
