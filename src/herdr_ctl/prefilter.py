"""claude PreToolUse pre-filter (docs/hctrl_nonstop.md §3.4.3). Standard library only, and it imports nothing of hctrl:
hctrl copies this file into its state folder and claude runs it from there.

    python3 prefilter.py <limit seconds> <command that judges…>

The hook input comes on stdin. A call without a candidate word passes at once (exit 0, no output). Otherwise the judging
command (`hctrl _safety-hook <agent>`) gets the input and what it prints (a deny, or nothing) is passed on. When it
fails or takes longer than the limit, the call is blocked: exit 3, which the shell line around this turns into claude's
"block" (2). Not 2 itself: python exits with 2 when this file is missing.
"""
import json
import os
import re
import subprocess
import sys

BLOCKED = 3
PATH_KEYS = ("file_path", "notebook_path", "path", "glob")
# a file tool's path is judged only for what is protected (a project may well have "rm" or "herdr" in its path)
PATH_RE = r"\.env|\.claude|\.herdr-flow|herdr_ctl"
FAILED = ("[hctrl 거절] 위험할 수 있는 명령인데 {why}. 실행하지 않았습니다. {hint}"
          "그래도 안 되면 결과 파일에 명령과 이유를 적고 다른 일을 계속하세요.")


def candidates() -> str:
    """The regex hctrl wrote next to this file (built-in words and the user's deploy commands)."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "candidates.json"), encoding="utf-8") as f:
        return json.load(f)


def wanted(data: dict) -> bool:
    given = data.get("tool_input")
    if not isinstance(given, dict):
        return True
    if data.get("tool_name") in ("Bash", "Monitor"):
        return bool(re.search(candidates(), str(given.get("command") or "")))
    return any(re.search(PATH_RE, str(given[k])) for k in PATH_KEYS if given.get(k))


def block(why: str, hint: str = "") -> int:
    print(FAILED.format(why=why, hint=hint), file=sys.stderr)
    return BLOCKED


def main(argv: list) -> int:
    every = argv[:1] == ["--shell-all"]  # an orchestrator: any spelling of `hctrl auto on` must reach the judge
    limit, command = float(argv[every]), argv[every + 1:]
    text = sys.stdin.buffer.read()
    data = json.loads(text)
    if not (every and data.get("tool_name") in ("Bash", "Monitor")) and not wanted(data):  # unreadable input or no candidate file: an error, the shell line decides
        return 0
    try:
        done = subprocess.run(command, input=text, capture_output=True, timeout=limit)
    except subprocess.TimeoutExpired:
        return block("제한 시간 안에 판정하지 못했습니다", "대상이 많으면 몇 개씩 나눠 다시 실행하세요. ")
    except OSError:
        return block("판정기를 실행하지 못했습니다")
    if done.returncode != 0:
        sys.stderr.buffer.write(done.stderr[-2000:])
        return block("판정에 실패했습니다")
    sys.stdout.buffer.write(done.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
