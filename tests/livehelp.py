"""Helpers for the opt-in live tests (real herdr + claude)."""
import time

TRUST_MARKS = ("Quick safety check", "Trust this folder?")  # claude changes the wording


def wait_ready(h, names, timeout=120.0, stable_s=8.0):
    """Wait until every agent has been idle/done for `stable_s` (claude keeps initialising for a
    few seconds after its folder-trust dialog). The first-run trust dialog (cursor starts on
    "No, exit", so a bare Enter would quit) is accepted with down+enter for these throwaway dirs."""
    deadline = time.time() + timeout
    since: dict[str, float] = {}
    accepted: set[str] = set()  # the dialog text lingers in scrollback: answer it only once
    pending = set(names)
    while pending and time.time() < deadline:
        live = {a.get("name"): a for a in h.agent_list()}
        for n in list(pending):
            st = (live.get(n) or {}).get("agent_status")
            if st in ("idle", "done"):
                since.setdefault(n, time.time())
                if time.time() - since[n] >= stable_s:
                    pending.discard(n)
                continue
            since.pop(n, None)
            if st == "blocked" and n not in accepted and any(m in h.agent_read(n, lines=20) for m in TRUST_MARKS):
                h.agent_send_keys(n, "down", "enter")
                accepted.add(n)
        time.sleep(1)
    return pending


# A child hctrl started by pytest inside a herdr pane sees that pane through its ancestors' environment
# (the product walks /proc parents on purpose: `env -u HERDR_PANE_ID hctrl` must not turn an agent into the
# user) and would be refused as a "foreign" agent window. The registry location is deliberately fixed, and
# the agent's hook subprocess uses the real one, so the state home cannot be redirected either. Instead the
# child is started double-forked: its parents die at once, it is adopted by init, and its ancestry holds no pane.
_LAUNCHER = r"""
import os, subprocess, sys, json
argv, env, cwd, d = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], sys.argv[4]
if os.fork():
    os._exit(0)
os.setsid()
if os.fork():
    os._exit(0)
try:
    with open(d + "/out", "w") as o, open(d + "/err", "w") as e:
        rc = subprocess.run(argv, stdout=o, stderr=e, env=env, cwd=cwd, stdin=subprocess.DEVNULL).returncode
except BaseException as ex:  # noqa: BLE001
    rc = 127
    open(d + "/err", "a").write(repr(ex))
open(d + "/rc.tmp", "w").write(str(rc))
os.replace(d + "/rc.tmp", d + "/rc")
"""


def run_detached(argv, env, cwd, timeout):
    """subprocess.run(...) for a child with no herdr pane in its ancestry: (returncode, stdout, stderr)."""
    import json
    import subprocess
    import sys
    import tempfile
    from pathlib import Path
    env = {k: v for k, v in env.items() if not k.startswith("HERDR_")}
    d = Path(tempfile.mkdtemp(prefix="hc-detached-"))
    try:
        subprocess.run([sys.executable, "-c", _LAUNCHER, json.dumps(list(argv)), json.dumps(env), str(cwd), str(d)],
                       env={"PATH": env.get("PATH", "/usr/bin:/bin")}, timeout=30, check=True)
        end = time.time() + timeout
        while not (d / "rc").exists():
            if time.time() > end:
                raise subprocess.TimeoutExpired(argv, timeout)
            time.sleep(0.2)
        return int((d / "rc").read_text()), (d / "out").read_text(), (d / "err").read_text()
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
