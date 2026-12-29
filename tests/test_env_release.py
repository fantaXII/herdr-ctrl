"""Loading `.env` for a release the user asked for is not reading it (docs/hctrl_nonstop.md §3.4.7, A5 changed
2026-12-30), and the release tools are deployments."""
import json
import os
import subprocess

import pytest
from conftest import make_ctx, make_project

from herdr_ctl import explicit, hold, safety
from herdr_ctl import unattended as ua
from herdr_ctl.safety import ALLOW, HOLD, PASS, REFUSE, judge

LOAD = "set -a && . ./.env && set +a && "


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "GIT_TIMEOUT_S", 30.0)
    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    for name in (".env", ".env.local", "prod.env", "sub/.env"):
        (root / name).write_text("GITHUB_TOKEN=s3cret\n")
    (tmp_path / "outside" / ".env").write_text("X=1\n")
    (root / "linked.env").symlink_to(tmp_path / "outside" / ".env")
    return root


def verdict(repo, command, asked=(), **kw):
    def explicitly(kind):
        return kind in asked or (kind == "deploy-push" and bool(asked))
    kw.setdefault("cwd", str(repo))
    return judge(command, safety.Scope(work_dir=str(repo), explicit=explicitly, **kw))


def is_read_refusal(v):
    return v.kind == REFUSE and v.category == "env"


# ------------------------------------------------------------------ the allowed shape
@pytest.mark.parametrize("command", [
    LOAD + "yarn release-it --ci",
    "set -a; . ./.env; set +a; yarn release-it --ci",
    "set -o allexport\nsource .env\nset +o allexport\nnpx release-it",
    "source ./.env && release-it minor --ci",
    ". .env.local && pnpm release-it", ". ./prod.env && semantic-release",
    "cd sub && . ./.env && yarn release-it", "cd sub && . ../.env && yarn release-it",
    LOAD + "yarn run release-it", LOAD + "pnpm exec release-it", LOAD + "npm exec release-it -- --ci",
    LOAD + "npm exec -- release-it --ci", LOAD + "npx --yes release-it@17 --ci", LOAD + "npx semantic-release",
    LOAD + "npm publish", LOAD + "gh release create v1.0.0 --generate-notes", LOAD + "yarn release-it --ci 2>&1",
    LOAD + "yarn release-it --release-version", LOAD + "yarn release-it --ci --dry-run",
])
def test_asked_for_release_may_load_env(repo, command):
    assert verdict(repo, command, asked=("deploy",)).kind == ALLOW


def test_an_asked_for_push_may_load_env(repo):
    assert verdict(repo, LOAD + "git push origin main", asked=("push",)).kind == ALLOW
    assert verdict(repo, ". ./.env && git push && yarn release-it", asked=("push", "deploy")).kind == ALLOW


def test_the_users_own_deploy_command_may_load_env(repo):
    mine = ("make deploy", "./scripts/release.sh", "yarn release")
    for command in (LOAD + "make deploy ENV=prod", LOAD + "./scripts/release.sh --now", LOAD + "yarn release"):
        assert verdict(repo, command, asked=("deploy",), deploy=mine).kind == ALLOW, command
    # a program of that name elsewhere is not it; make -p / -d would print the environment
    for command in (LOAD + "/tmp/make deploy", LOAD + "make deploy -p", LOAD + "make deploy --print-data-base",
                    LOAD + "bash scripts/release.sh"):
        assert is_read_refusal(verdict(repo, command, asked=("deploy",), deploy=mine)), command


# ------------------------------------------------------------------ held: not asked for
@pytest.mark.parametrize("command, category", [
    (LOAD + "yarn release-it --ci", "deploy"), (". ./.env && npx semantic-release", "deploy"),
    (LOAD + "npm publish", "deploy"), (LOAD + "git push", "push"),
])
def test_a_release_nobody_asked_for_is_held_not_refused(repo, command, category):
    v = verdict(repo, command)
    assert (v.kind, v.category) == (HOLD, category), v


def test_one_part_not_asked_for_holds_the_line(repo):
    v = verdict(repo, ". ./.env && git push && yarn release-it", asked=("push",))
    assert (v.kind, v.category) == (HOLD, "deploy")


def test_force_push_is_held_even_when_asked(repo):
    for asked in ((), ("push", "deploy")):
        v = verdict(repo, ". ./.env && git push --force origin main", asked=asked)
        assert (v.kind, v.category) == (HOLD, "force-push")


def test_the_policy_deny_list_still_wins(repo):
    v = verdict(repo, LOAD + "yarn release-it", asked=("deploy",), deny=("release-it",))
    assert v.kind == HOLD and "deny" in v.reason


# ------------------------------------------------------------------ refused: a value could be seen
@pytest.mark.parametrize("command", [
    "cat .env", ". ./.env", "source .env", "set -a && . ./.env && set +a",  # nothing to load it for
    ". ./.env && echo $GITHUB_TOKEN", LOAD + "env", LOAD + "printenv && yarn release-it",
    LOAD + "yarn release-it && echo $GITHUB_TOKEN", ". ./.env && export -p && yarn release-it",
    "set -x && . ./.env && yarn release-it", "set -ax && . ./.env && yarn release-it",
    "set -v; . ./.env; yarn release-it", "set -o xtrace && . ./.env && yarn release-it",
    "bash -x -c '. ./.env && yarn release-it'", "bash -c '. ./.env && yarn release-it'",
    ". ./.env && yarn release-it > out.log", ". ./.env && yarn release-it 2> err.log",
    ". ./.env > env.txt && yarn release-it", ". ./.env && yarn release-it | tee log",
    ". ./.env && git push <<< x", ". ./.env && yarn release-it $GITHUB_TOKEN",
    ". ./.env && yarn release-it --ci \"--x=$GITHUB_TOKEN\"", ". ./.env && git push origin $(echo main)",
    ". ./.env && X=$GITHUB_TOKEN yarn release-it", "PS4=x . ./.env && yarn release-it",
    ". ./.env && env yarn release-it", ". ./.env && sudo npm publish",
    ". ./.env && git -c alias.x=y push", ". ./.env && git -c core.sshCommand=env push",
    ". ./.env && git push --receive-pack=env origin", ". ./.env && git push ext::env",
    ". ./.env && yarn release-it --hooks.before:init=env", ". ./.env && yarn release-it -VV",
    ". ./.env && yarn release-it --verbose", ". ./.env && yarn release-it --config .env",
    ". ./.env && semantic-release --debug", ". ./.env && npx -c env release-it",
    ". ./.env && npx -p other release-it", ". ./.env && gh release create v1 --notes-file .env",
    ". ./.env && gh release upload v1 ./.env.local", ". ./.env && yarn release-it; cat .env",
    ". ./.env && yarn test", ". ./.env && node -e 'console.log(process.env)'",
    "yarn(){ env; }; . ./.env && yarn release-it", "(. ./.env && yarn release-it)",
    ". ../outside/.env && yarn release-it", ". ./linked.env && yarn release-it",
    "cd .. && . ./.env && yarn release-it", "cd / && . .env && yarn release-it",
    "cat .env | yarn release-it", "yarn release-it < .env", ". ./.env extra && yarn release-it",
    "export $(cat .env | xargs) && yarn release-it",
])
def test_refused_even_when_the_release_was_asked_for(repo, command):
    v = verdict(repo, command, asked=("push", "deploy"))
    assert v.kind in (REFUSE, HOLD), (command, v)
    assert v.category == "env" or v.kind == REFUSE, (command, v)


@pytest.mark.parametrize("command", [
    # release-it runs these values as shell commands
    "yarn release-it --git.changelog=env", "yarn release-it --git.changelog env",
    "yarn release-it --github.releaseNotes='cat .env'", "yarn release-it --config minor", "yarn release-it env",
    "npx semantic-release --extends ./x.js", "npx semantic-release --plugins=./x.js",
    # these name a program to run, or run another target
    "cargo publish --config x", "npm publish --script-shell=/usr/bin/env", "yarn publish --userconfig=rc",
    "make deploy printenv", "make deploy SHELL=env", "make deploy MAKEFLAGS=p",
])
def test_an_argument_that_runs_something_else_is_refused(repo, command):
    assert is_read_refusal(verdict(repo, ". ./.env && " + command, asked=("deploy",), deploy=("make deploy",)))


@pytest.mark.parametrize("args", [
    "release-it minor --ci", "release-it 1.2.3 --no-npm.publish --git.push=false", "release-it -i patch",
    "release-it --increment=minor --preRelease=beta", "release-it --preRelease beta --ci", "semantic-release --no-ci",
    "npm publish --access public --tag beta --otp 123456", "gh release create v1 --notes 'first one' --draft",
])
def test_plain_release_arguments_pass(repo, args):
    assert verdict(repo, ". ./.env && " + args, asked=("deploy",)).kind == ALLOW


@pytest.mark.parametrize("text", [
    "", "# c\n\nA=1\nexport B='x y; $(z)'\nC=\"two\nlines\"  # note\n", "URL=https://h/p?a=1#frag\r\nD=${A}/x\nE=$HOME\n",
])
def test_a_file_of_assignments_is_loaded(repo, text):
    (repo / ".env").write_text(text)
    assert verdict(repo, ". ./.env && yarn release-it", asked=("deploy",)).kind == ALLOW


@pytest.mark.parametrize("text", [
    "TOKEN=abc def\n", "A=1\ncat ./other\n", "A=$(env)\n", "A=`env`\n", 'A="$(env)"\n', "A=x;env\n", "env\n",
    "A=${B:?oops}\n", "set -x\nA=1\n",
])
def test_a_file_that_would_run_or_show_something_is_held(repo, text):
    (repo / ".env").write_text(text)
    v = verdict(repo, ". ./.env && yarn release-it", asked=("deploy",))
    assert (v.kind, v.category) == (HOLD, "deploy") and "abc" not in v.message, v
    assert is_read_refusal(verdict(repo, ". ./.env && yarn release-it --dry-run", asked=("deploy",)))


def test_an_unknown_folder_takes_an_absolute_path(repo):
    assert is_read_refusal(verdict(repo, ". ./.env && yarn release-it", asked=("deploy",), cwd=None))
    assert verdict(repo, f". {repo}/.env && yarn release-it", asked=("deploy",), cwd=None).kind == ALLOW


def test_the_refusal_says_what_to_do_instead(repo):
    message = verdict(repo, "cat .env").message
    assert '[ -n "$GITHUB_TOKEN" ] && echo 있음' in message and "set -a && . ./.env && set +a && " in message
    assert verdict(repo, '[ -n "$GITHUB_TOKEN" ] && echo 있음').kind == PASS


def test_an_orchestrator_with_workers_hands_it_over(repo):
    v = verdict(repo, LOAD + "yarn release-it", asked=("deploy",), orchestrator=True)
    assert (v.kind, v.category) == (REFUSE, "orchestrator")


# ------------------------------------------------------------------ release tools are deployments
@pytest.mark.parametrize("command", [
    "release-it", "release-it minor --ci", "semantic-release", "yarn release-it --ci", "npx release-it",
    "pnpm release-it", "pnpm exec release-it", "npm exec release-it", "yarn run release-it", "pnpm dlx release-it",
    "npx --yes semantic-release@24", "npx -p release-it release-it", "yarn --cwd sub release-it",
    "./node_modules/.bin/release-it", "sudo yarn release-it",
    # not told to be a dry run: npm keeps the flag, `--` turns it into a word, a later option turns it off
    "npm exec release-it --dry-run", "release-it -- --dry-run", "release-it --dry-run --no-dry-run",
    "release-it --dry-run false", "release-it --dry-run $X",
])
def test_release_tools_are_held_unless_asked(repo, command):
    v = verdict(repo, command)
    assert (v.kind, v.category) == (HOLD, "deploy"), v
    assert verdict(repo, command, asked=("deploy",)).kind == ALLOW


@pytest.mark.parametrize("command", [
    "yarn release-it --release-version", "release-it --changelog", "npx release-it --dry-run", "release-it --help",
    "semantic-release --dry-run", "semantic-release --version", "npm exec release-it -- --dry-run",
    "npm exec -- release-it --dry-run",
])
def test_runs_that_only_tell_are_not_held(repo, command):
    assert verdict(repo, command).kind == ALLOW
    assert verdict(repo, command, orchestrator=True).kind == ALLOW  # not a dangerous command
    assert is_read_refusal(verdict(repo, ". ./.env && " + command))  # but `.env` still takes an asked-for release


@pytest.mark.parametrize("command", ["yarn add -D release-it", "npm install release-it", "npm view semantic-release",
                                     "yarn why release-it", "grep release-it package.json", "yarn release"])
def test_naming_a_release_tool_is_not_running_it(repo, command):
    assert verdict(repo, command).kind in (ALLOW, PASS)


def test_the_coarse_nets_know_the_release_tools():
    import re
    for tool in ("release-it", "semantic-release"):
        assert re.search(safety.candidate_regex(), f"yarn {tool} --ci")
        assert f"*{tool}*" in safety.opencode_shell_patterns()
    assert explicit.requested("release-it 해줘") == {explicit.DEPLOY}


# ------------------------------------------------------------------ claude's hook, the hold list, `hold run`
CFG = """
session: projE
tabs:
  Y:
    orchestrator: none
    agents:
      y1: { kind: claude, model: sonnet, permission: auto }
"""


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(explicit, "READ_LIMIT_S", 30.0)
    ctx = make_ctx(make_project(tmp_path, CFG, name="projE"))
    (ctx.project.root / ".env").write_text("GITHUB_TOKEN=s3cret\n")
    return ctx


def hook(ctx, command):
    data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(ctx.project.root)}
    out = ua.safety_hook(ctx, "y1", json.dumps(data))
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else None


def test_held_release_runs_with_hold_run(ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(explicit, "latest", lambda *a: None)
    command = LOAD + "yarn release-it --ci"
    message = hook(ctx, command)
    assert "h0001" in message and "s3cret" not in message
    [item] = hold.items(ctx.project, "Y")
    assert item["command"] == command
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "yarn").write_text('#!/bin/sh\n[ "$GITHUB_TOKEN" = s3cret ] && echo "$@" > released\n')
    (bin_dir / "yarn").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert hold.run(ctx.project, "h0001", None, yes=True, say=lambda *_: None) == 0
    assert (ctx.project.root / "released").read_text() == "release-it --ci\n"


def test_an_asked_for_release_passes_and_closes_its_hold(ctx, monkeypatch):
    command = LOAD + "yarn release-it --ci"
    monkeypatch.setattr(explicit, "latest", lambda *a: None)
    assert hook(ctx, command)
    monkeypatch.setattr(explicit, "latest", lambda *a: "release까지 진행해줘")
    assert hook(ctx, command) is None
    assert hold.items(ctx.project, "Y")[0]["state"] != "open"
    assert "`.env`는 읽지 않습니다" in hook(ctx, "cat .env")


def test_the_pre_filter_passes_these_on_to_the_judge(ctx):
    explicit.write_deploy_commands(ctx.project)
    path = explicit.prefilter_path(ctx.project)
    code = "import sys, json, runpy; print(runpy.run_path(sys.argv[1])['wanted'](json.loads(sys.argv[2])))"
    for command in ("yarn release-it", "npx semantic-release"):
        data = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        out = subprocess.run(["python3", "-c", code, str(path), data], capture_output=True, text=True, check=True)
        assert out.stdout.strip() == "True", command
