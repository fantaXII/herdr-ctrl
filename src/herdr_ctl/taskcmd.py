"""`hctrl task`: write / extend the tab's task.md (spec loop v0.2 §6)."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from .config import TabCfg
from .up import Ctx

TASK_MAX_BYTES = 16_000
STDIN_ORCH_KINDS = {"claude", "opencode"}  # kinds whose heredoc ran without an approval dialog (spec §10, step 0)
SECTIONS = (("goal", "목표"), ("scope", "범위"), ("done", "완료 기준"), ("ref", "참고"), ("decision", "결정"),
            ("rejected", "버린 안"), ("note", "메모"))
_HEADING_RE = re.compile(r" {0,3}(#{1,6})(?:\s+(.*))?$")
_FENCE_RE = re.compile(r"\s*(`{3,}|~{3,})")


def clean(value: str, option: str) -> str:
    """One list item: no line breaks or tabs (a value cannot start a heading or a code block), no HTML comment."""
    value = " ".join(value.splitlines()).replace("\t", " ").replace("<!--", "<! --").strip()
    if not value:
        raise ValueError(f"{option}의 값이 비어 있습니다")
    return value


def render(goal: str, scope=(), done=(), ref=(), decision=(), rejected=(), note=()) -> str:
    values = {"goal": [goal], "scope": scope, "done": done, "ref": ref, "decision": decision, "rejected": rejected,
              "note": note}
    return "\n".join(f"## {title}\n" + "".join(f"- {v}\n" for v in values[key]) for key, title in SECTIONS if values[key])


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, title) of the real headings: none inside a code block or an HTML comment."""
    out, fence, comment = [], "", False
    for i, line in enumerate(lines):
        s = line.lstrip("\ufeff").rstrip("\r\n")
        if fence:
            end = s.strip()
            if end.startswith(fence) and set(end) == {fence[0]}:
                fence = ""
            continue
        if comment:
            if "-->" not in s:
                continue
            s, comment = s.split("-->", 1)[1], False
        elif m := _FENCE_RE.match(s):
            fence = m[1]
            continue
        elif m := _HEADING_RE.match(s):
            out.append((i, len(m[1]), (m[2] or "").strip()))
        start = s.rfind("<!--")
        comment = start >= 0 and "-->" not in s[start:]
    if fence or comment:
        raise ValueError("task.md에 닫히지 않은 코드 블록이나 주석이 있어 덧붙일 수 없습니다. 먼저 닫으세요")
    return out


def append(text: str, sections: dict[str, list[str]]) -> str:
    """Add list items at the end of each `## <title>` section (a missing one is made at the end of the file). Everything
    else stays byte for byte, the file's line endings too."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    for title, values in sections.items():
        if not values:
            continue
        items = [f"- {v}{nl}" for v in values]
        heads = _headings(lines)
        at = next((i for i, level, t in heads if level == 2 and re.match(rf"{title}(?![가-힣\w])", t)), None)
        if at is None:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += nl
            if lines and lines[-1].strip():
                lines.append(nl)
            lines += [f"## {title}{nl}", *items]
            continue
        pos = next((i for i, level, _ in heads if i > at and level <= 2), len(lines))
        while pos - 1 > at and not lines[pos - 1].strip():
            pos -= 1
        if not lines[pos - 1].endswith(("\n", "\r")):
            lines[pos - 1] += nl
        lines[pos:pos] = items
    return "".join(lines)


def resolve_path(ctx: Ctx, tab: TabCfg, flow: str | None = None) -> Path:
    """The same task.md a loop of this tab reads (loopcmd.task_path)."""
    from . import loopcmd
    if flow:
        if flow not in ctx.cfg.flows:
            raise ValueError(f"flow '{flow}'이 없습니다")
        targets = [s.target for s in ctx.cfg.flows[flow].steps]
        if any((m := ctx.cfg.member(t)) is None or m.tab != tab.name for t in targets):
            raise ValueError(f"flow '{flow}'은 탭 '{tab.name}'의 flow가 아닙니다")
        return loopcmd.task_path(ctx, tab, targets)
    paths = {name: loopcmd.task_path(ctx, tab, [s.target for s in ctx.cfg.flows[name].steps])
             for name in loopcmd.loop_flows(ctx.cfg, tab)}
    if len(set(paths.values())) > 1:
        listed = ", ".join(f"{n} → {p}" for n, p in paths.items())
        raise ValueError(f"탭 '{tab.name}'의 flow마다 task.md 경로가 다릅니다. --flow를 지정하세요: {listed}")
    return next(iter(paths.values()), None) or loopcmd.task_path(ctx, tab, [m.name for m in tab.agents])


def read_raw(path: Path) -> str | None:
    """The file as it is (line endings and odd bytes kept), for `--add`."""
    try:
        return path.read_bytes().decode("utf-8", "surrogateescape")
    except FileNotFoundError:
        return None


def save(path: Path, text: str) -> None:
    data = text.encode("utf-8", "surrogateescape")
    if len(data) > TASK_MAX_BYTES:
        raise ValueError(f"task.md가 {TASK_MAX_BYTES}바이트를 넘습니다. 긴 내용은 문서로 쓰고 --ref로 연결하세요")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".task-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
