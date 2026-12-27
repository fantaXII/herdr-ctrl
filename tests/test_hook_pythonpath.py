"""The hook commands put hctrl's source in FRONT of the PYTHONPATH they inherit instead of replacing it: a guard (a
sitecustomize that pins the state home in an isolated measurement) lives there (j0057)."""
import json
import os
import re
import subprocess

from herdr_ctl import ocadapter as oa
from herdr_ctl import unattended as ua
from test_ocadapter import fake_opencode, live  # noqa: F401


def test_claude_hook_keeps_the_inherited_pythonpath(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path)
    m = ctx.cfg.member("c1")
    cmd = json.loads(ua.build_claude_settings(ctx, ctx.cfg.tab_of("c1"), m).read_text())["hooks"][ua.HOOK_EVENT][0]["hooks"][0]["command"]
    head = re.match(r"(PYTHONPATH=\S+) ", cmd).group(1)
    run = lambda inherited: subprocess.run(["sh", "-c", f"{head} printenv PYTHONPATH"], capture_output=True, text=True,  # noqa: E731
                                           env={**{k: v for k, v in os.environ.items() if k != "PYTHONPATH"}, **inherited}).stdout.strip()
    out = run({"PYTHONPATH": "/guard"})
    assert out.endswith(":/guard") and out.split(":")[0].endswith("src")
    assert ":" not in run({})  # nothing inherited: no stray colon (an empty entry would mean the cwd)


def test_opencode_plugin_spawns_its_hook_with_the_inherited_pythonpath(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path)
    src = oa.OpenCodeV1().plugin_source(ctx, ctx.cfg.member("o1"), ctx.cfg.tab_of("o1"))
    assert '"pypath"' in src and "process.env.PYTHONPATH" in src and "env: process.env" not in src
    assert '"env"' not in src.split("_oc-hook")[0][-400:]
