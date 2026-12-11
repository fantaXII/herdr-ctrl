"""Loop flows (a step with `fail_to`, docs/hctrl_loop.md): what hctrl reads from an agent's result file and the lines it
adds to the instructions. The rounds themselves are run by runner.py."""
from __future__ import annotations

import re

VERDICT_NOTE = ("[hctrl] 이 단계는 판정 단계입니다. 결과 파일의 맨 마지막 줄에 `판정: PASS` 또는 `판정: FAIL` 한 줄을 쓰세요. "
                "`역할 조정 제안:` 같은 다른 항목은 판정 줄보다 앞에 쓰세요.")

DECISION_NOTE = ("[hctrl] 설계·방향·범위처럼 스스로 정하면 안 되는 결정이 필요할 때만, 결과 파일에 `결정 필요:` 항목으로 선택지와 함께 "
                 "적으세요 (hctrl이 답을 받아 줍니다). 사소한 것은 스스로 정하고 진행하세요.")

_B = r"(?:\*\*|__)?\s*"  # bold marks around the label or the word
_VERDICT_RE = re.compile(rf"^{_B}판정\s*{_B}[:：]\s*{_B}(PASS|FAIL)\s*{_B}$", re.IGNORECASE)
_DECISION_RE = re.compile(r"^\s*(?P<mark>(?:[#*\-]+\s*)*)(?:\*\*|__)?\s*결정\s*필요\s*(?:\*\*|__)?\s*[:：](?P<rest>.*)$")
# "없음", also with punctuation and a reason after it; not "없음으로 둘지 …" (the word goes on)
_NONE_RE = re.compile(r"^(?:-?$|\(?\s*(?:없음|없다|없습니다|none|n/a)(?:\s*$|\s*[^\w\s]))", re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_LIST_RE = re.compile(r"^(\s+\S|\s*([-*+]|\d+[.)])\s)")
_LABEL_RE = re.compile(r"^\s*(?:[#*\-]+\s*)*(?:\*\*|__)?\s*(?:역할 조정 제안|판정)\s*(?:\*\*|__)?\s*[:：]")


def reask_text(out) -> str:
    return (f"[hctrl] 결과 파일에 판정 줄이 없습니다. {out} 의 기존 내용은 그대로 두고, 파일 맨 끝에 `판정: PASS` 또는 `판정: FAIL` "
            "한 줄을 추가하세요. 판정할 수 없으면 `판정: FAIL`입니다.")


def parse_verdict(text: str) -> str | None:
    """'PASS' / 'FAIL' from the last non-empty line, else None. Anything else on that line is no verdict."""
    last = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip()), "")
    m = _VERDICT_RE.match(last)
    return m.group(1).upper() if m else None


def _none(text: str) -> bool:
    """Nothing to decide: empty, or "없음" (as a list item / bold too), possibly followed by why."""
    plain = " ".join(ln.strip().lstrip("-*+ ").replace("**", "").replace("__", "") for ln in text.splitlines()).strip()
    return _NONE_RE.match(plain) is not None


def decision_request(text: str) -> str | None:
    """What the result's `결정 필요:` item(s) ask, else None. Only lines that start with it (after `#`, `-`, `*`, bold)
    count; code blocks, mentions inside a sentence and "없음" do not."""
    lines = text.splitlines()
    fenced, fence = [], None
    for ln in lines:
        m = _FENCE_RE.match(ln)
        if fence is None and m:
            fence = m.group(1)
            fenced.append(True)
            continue
        fenced.append(fence is not None)
        if m and fence is not None and m.group(1).startswith(fence):
            fence = None
    found = []
    for i, ln in enumerate(lines):
        m = None if fenced[i] else _DECISION_RE.match(ln)
        if not m:
            continue
        rest = m.group("rest").strip()
        while rest.startswith(("**", "__")):
            rest = rest[2:].strip()
        body = _continuation(lines, i, fenced, len(m.group("mark")) - len(m.group("mark").lstrip("#")))
        item = "\n".join([rest, *body] if rest else body).strip()
        if not _none(item):
            found.append(item)
    return "\n\n".join(found) or None


def _continuation(lines: list[str], i: int, fenced: list[bool], level: int) -> list[str]:
    """The lines that belong to the item started at line `i`: up to the next heading (of `level` or higher when the item
    is a heading itself), another labelled item, or a blank line followed by plain text."""
    body: list[str] = []
    for j in range(i + 1, len(lines)):
        ln = lines[j]
        if not fenced[j]:
            h = re.match(r"^\s*(#+)\s", ln)
            if (h and (not level or len(h.group(1)) <= level)) or _LABEL_RE.match(ln) or _DECISION_RE.match(ln):
                break
            if not ln.strip():
                after = next((x for x in lines[j + 1:] if x.strip()), "")
                if body and not (_LIST_RE.match(after) or level):
                    break
        body.append(ln)
    while body and not body[-1].strip():
        body.pop()
    return body
