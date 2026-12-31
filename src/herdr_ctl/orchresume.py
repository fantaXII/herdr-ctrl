"""Auto-resume of a tab's ORCHESTRATOR after an LLM error (the work agents are the runner's job: runner._llm_recover).

The hc tab's watcher calls `OrchResumer.tick` about every HC_ORCH_LLM_S (5s) seconds. One tick never sleeps: a detected
error becomes a pending resume that fires once llm_retry_interval has passed with the orchestrator still idle/done and,
for claude, its screen unchanged (a change = the user is at it, or it started working: cancel). opencode errors are told
apart by their record, so its screen is not compared (nor is herdr's state_change_seq: the record's ts decides). For claude the screen, the
input box and state_change_seq are compared; a single done<->idle step of that counter is no new turn. Every place that
decides not to resume leaves an `llm_skip` line in answers.jsonl, once per reason. An authentication error is only
announced, once.

The screen is read with herdr.read_screen (never more rows than the pane's viewport: more makes herdr scroll the user's
window). While the user has scrolled up in claude (claude_scrolled_back) nothing is judged and a wait stays as it is.

The consecutive count (llm_retry_max) starts over when a turn has ENDED NORMALLY since the last resume: opencode = a
`done` record (plugin / 2.x bridge), claude = its transcript (claude_turn_ended). Seeing it `working` is no proof (Claude
Code's own retries are `working` too), so that alone also needs llm_streak_reset_s to have passed, as for the runner.

What counts as an error on a claude orchestrator's screen: its answers may quote 'too many requests', '429' or 'rate limit',
so unlike the runner's classify_llm_error (a work agent has no reason to print those) only what Claude Code itself prints is
read. Measured form (docs/unattended-probe.md, 529): the last block of the screen above the input box is
`● API Error: 529 Overloaded. ...` (older: `⎿  API Error ...`) followed by `✻ Worked for …`. So the LAST block-start line
(`●`/`⎿`/`∷`) above the input box must itself *begin* with `API Error` (after the marker), or with one of the tab's own
llm_error_patterns; a quote inside an answer paragraph never begins a block with those words, and a later answer
paragraph means the agent went on."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime

from . import fallback, llmwait
from .herdr import HerdrError, read_screen

ORCH_CHECK_S = 5.0
ORCH_RESUME_TEXT = "[hctrl] LLM 오류로 중단됐습니다. 하던 일을 이어서 진행하세요."
THINK_RESUME_TEXT = "[hctrl] 응답이 생각 도중 끊겼습니다. 하던 일을 이어서 진행하세요."
THINK_MAX = 2  # in a row; a turn that only thought is not an error, so it gets fewer tries than llm_retry_max
READY = ("idle", "done")
_MARKERS = "●⎿∷"  # ∷: Claude Code 2.1.337 prints `∷ API Error: …` (measured)
HOLD = ("hold", "", "", None)  # the user has scrolled up in claude: nothing is judged until they are back
STATUS_LAG_S = 15.0  # herdr may still say `working` after the error was recorded
LOOKBACK_S = 600.0  # a restarted watcher still sees the recent error of an orchestrator that is stopped on it


def check_interval_s() -> float:
    return float(os.environ.get("HC_ORCH_LLM_S", ORCH_CHECK_S))


def _last_block(screen: str) -> str | None:
    """The first line (marker stripped) of the last block Claude Code printed above the input box."""
    got = _last_block_marked(screen)
    return None if got is None else got[1]


def _last_block_marked(screen: str) -> tuple[str, str] | None:
    """(marker, first line with the marker stripped) of the last block Claude Code printed above the input box."""
    from .progress import BORDER_RE
    lines = screen.splitlines()
    border = max((i for i, ln in enumerate(lines) if BORDER_RE.match(ln)), default=None)
    if border is not None:
        lines = lines[:border]
    tail = [ln.strip() for ln in lines if ln.strip()][-12:]
    starts = [ln for ln in tail if ln[0] in _MARKERS]
    return (starts[-1][0], starts[-1].lstrip(_MARKERS + " \t")) if starts else None


def claude_interrupted(screen: str) -> bool:
    """The last turn was stopped by the user (`⎿  Interrupted · What should Claude do instead?`)."""
    return (_last_block(screen) or "").startswith("Interrupted")


def opencode_interrupted(screen: str) -> bool:
    """The line right above the input box (the last run of `┃` lines) is the footer of a stopped turn. Measured:
    1.19.6 `▣  Build · m · interrupted`, 2.3.2 `Build · m · 10.5s · interrupted`. Needed besides the LLM record: a 1.x
    work agent in a tab without an orchestrator has no plugin that writes one."""
    lines = screen.splitlines()
    i = max((n for n, ln in enumerate(lines) if ln.lstrip().startswith("┃")), default=None)
    if i is None:
        return False
    while i >= 0 and lines[i].lstrip().startswith("┃"):
        i -= 1
    above = next((ln.strip() for ln in reversed(lines[:i + 1]) if ln.strip()), "")
    return " · " in above and above.endswith("· interrupted")


def claude_screen_error(screen: str, extra: list[str] | None = None) -> tuple[str, str] | None:
    """('limit'|'auth'|'retry', line) when the last block Claude Code printed above the input box is an API error, or
    the `⎿ Credit balance too low` kind of limit message (told, never resumed), else None."""
    from .runner import claude_limit, is_auth_line
    got = _last_block_marked(screen)
    if got is None or "Retrying in" in got[1]:
        return None  # Claude Code's own retry: the agent is (about to be) working again
    marker, body = got
    if claude_limit(marker, body):
        return "limit", body
    low = body.lower()
    if body.startswith("API Error") or any(p.strip() and low.startswith(p.strip().lower()) for p in (extra or [])):
        return ("auth" if is_auth_line(body) else "retry"), body
    return None


ESCAPE_RE = re.compile(r"\x1b\[([0-9;]*)m|\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.")


def _dim_after(params: str, dim: bool) -> bool:
    codes = iter([int(c or 0) for c in params.split(";")])
    for c in codes:
        if c in (38, 48, 58):  # a colour: its arguments (`2;r;g;b`, `5;n`) are not attributes
            for _ in range({2: 3, 5: 1}.get(next(codes, None), 0)):
                next(codes, None)
        elif c == 2:
            dim = True
        elif c in (0, 22):
            dim = False
    return dim


# the cursor drawn over the first letter of a dim text (2.1.337: `❯ \x1b[7mR\x1b[0m\x1b[2mesend your message to try again`)
CURSOR_ON_DIM_RE = re.compile(r"\x1b\[(?:0;)?7m.\x1b\[(?:0|27)?m(?=\x1b\[(?:0;)?2m)")


def without_dim(screen: str) -> str:
    """The text of an ANSI screen without what is drawn dim (SGR 2). Claude Code (2.1.339, measured) draws its placeholder
    and its suggestion for the next instruction that way inside an empty input box; what the user typed is not dim."""
    screen = CURSOR_ON_DIM_RE.sub("", screen)
    out, dim, pos = [], False, 0
    for m in [*ESCAPE_RE.finditer(screen), None]:
        part = screen[pos:m.start() if m else len(screen)]
        out.append("\n" * part.count("\n") if dim else part)
        if m is None:
            break
        pos = m.end()
        if m.group(1) is not None:
            dim = _dim_after(m.group(1), dim)
    return "".join(out).replace("\r", "")


_OC_BOTTOM_RE = re.compile(r"^\s*╹▀+")
_OC_STATUS_RE = re.compile(r"^\s*┃\s+\S.*·\s*\S")
_OC_DEFAULT_MUTED_RGB = (128, 128, 128)


def _oc_dot_rgb(status_raw_lines: list[str]) -> set[tuple[int, int, int]]:
    """Extract the 24-bit RGB foreground colour used to draw `·` in opencode's status block (custom theme textMuted)."""
    found: set[tuple[int, int, int]] = set()
    for line in status_raw_lines:
        fg: tuple[int, int, int] | None = None
        pos = 0
        for m in [*ESCAPE_RE.finditer(line), None]:
            part = line[pos:m.start() if m else len(line)]
            if "·" in part and fg is not None and fg not in ((255, 255, 255), (238, 238, 238)):
                found.add(fg)
            if m is None:
                break
            pos = m.end()
            if m.group(1) is not None:
                codes = [int(c) if c else 0 for c in m.group(1).split(";")]
                i = 0
                while i < len(codes):
                    c = codes[i]
                    if c in (0, 39) or 30 <= c <= 37 or 90 <= c <= 97:
                        fg = None
                        i += 1
                    elif c == 38:
                        if i + 4 < len(codes) and codes[i + 1] == 2:
                            fg = (codes[i + 2], codes[i + 3], codes[i + 4])
                            i += 5
                        elif i + 2 < len(codes) and codes[i + 1] == 5:
                            fg = None
                            i += 3
                        else:
                            i += 1
                    elif c in (48, 58):
                        if i + 4 < len(codes) and codes[i + 1] == 2:
                            i += 5
                        elif i + 2 < len(codes) and codes[i + 1] == 5:
                            i += 3
                        else:
                            i += 1
                    else:
                        i += 1
    return found


def _oc_strip_muted(raw_after_bar: str, muted_rgbs: set[tuple[int, int, int]]) -> str:
    """Strip muted (placeholder) spans and all ANSI/control escapes from the part of an opencode box line after `┃`."""
    out: list[str] = []
    muted = False
    pos = 0
    for m in [*ESCAPE_RE.finditer(raw_after_bar), None]:
        part = raw_after_bar[pos:m.start() if m else len(raw_after_bar)]
        if not muted:
            out.append(part)
        if m is None:
            break
        pos = m.end()
        if m.group(1) is not None:
            codes = [int(c) if c else 0 for c in m.group(1).split(";")]
            i = 0
            while i < len(codes):
                c = codes[i]
                if c == 0:
                    muted = False
                    i += 1
                elif c in (2, 90):
                    muted = True
                    i += 1
                elif c in (22, 39) or 30 <= c <= 37 or 91 <= c <= 97:
                    muted = False
                    i += 1
                elif c == 38:
                    if i + 2 < len(codes) and codes[i + 1] == 5:
                        muted = codes[i + 2] == 8
                        i += 3
                    elif i + 4 < len(codes) and codes[i + 1] == 2:
                        muted = (codes[i + 2], codes[i + 3], codes[i + 4]) in muted_rgbs
                        i += 5
                    else:
                        i += 1
                elif c in (48, 58):
                    if i + 2 < len(codes) and codes[i + 1] == 5:
                        i += 3
                    elif i + 4 < len(codes) and codes[i + 1] == 2:
                        i += 5
                    else:
                        i += 1
                else:
                    i += 1
    return "".join(out).replace("\r", "")


def _oc_is_placeholder(joined: str) -> bool:
    if joined.startswith("Ask anything"):
        return True
    if joined.endswith("...") or joined.endswith("…"):
        head = joined[:-3] if joined.endswith("...") else joined[:-1]
        if len(head) >= 3 and "ask anything…".startswith(head.lower()):
            return True
    return False


def opencode_box(screen: str) -> str:
    """The text in opencode's input box above its status block (`<agent> · <model>` or model-only in narrow panes).
    "" when empty or not found (placeholder is muted gray in ANSI or `Ask anything…` in plain text)."""
    raw_lines = screen.splitlines()
    has_ansi = "\x1b" in screen
    plain_lines = [ESCAPE_RE.sub("", ln).replace("\r", "") for ln in raw_lines] if has_ansi else raw_lines

    def cell_plain(ln: str) -> str:
        return re.sub(r"^\s*┃\s*", "", ln).strip()

    bottoms = [i for i, ln in enumerate(plain_lines) if _OC_BOTTOM_RE.match(ln)]
    if bottoms:
        b = bottoms[-1]
        top = b - 1
        while top >= 0 and re.match(r"^\s*┃", plain_lines[top]):
            top -= 1
        box_idx = list(range(top + 1, b))
        j = len(box_idx) - 1
        while j >= 0 and not cell_plain(plain_lines[box_idx[j]]):
            j -= 1
        status_idx: list[int] = []
        while j >= 0 and cell_plain(plain_lines[box_idx[j]]):
            status_idx.append(box_idx[j])
            j -= 1
        if j <= 0:
            return ""
        input_idx = box_idx[:j]
    else:
        ends = [i for i, ln in enumerate(plain_lines) if _OC_STATUS_RE.match(ln)]
        if not ends:
            return ""
        status_idx = [ends[-1]]
        i = ends[-1] - 1
        input_idx = []
        while i >= 0 and re.match(r"^\s*┃", plain_lines[i]):
            input_idx.append(i)
            i -= 1
        input_idx.reverse()

    muted_rgbs = {_OC_DEFAULT_MUTED_RGB} | (_oc_dot_rgb([raw_lines[k] for k in status_idx]) if has_ansi else set())
    parts: list[str] = []
    for idx in input_idx:
        if has_ansi:
            raw = raw_lines[idx]
            bar = raw.find("┃")
            after = raw[bar + 1:] if bar >= 0 else raw
            t = _oc_strip_muted(after, muted_rgbs).strip()
        else:
            t = cell_plain(plain_lines[idx])
        if t:
            parts.append(t)
    joined = " ".join(parts)
    return "" if not joined or _oc_is_placeholder(joined) else joined


def opencode_box_shown(screen: str) -> bool:
    """opencode's input box is drawn on this screen (empty or not): no dialog or loading screen is in its place."""
    lines = [ESCAPE_RE.sub("", ln).replace("\r", "") for ln in screen.splitlines()]
    return any(_OC_BOTTOM_RE.match(ln) or _OC_STATUS_RE.match(ln) for ln in lines)


def input_has_text(kind: str, screen: str) -> bool:
    """True when the TUI's input box holds text the user typed and did not send (a resume typed now would be appended to
    it and sent along). False for an empty box and whenever the box cannot be found: then nothing is assumed."""
    from .progress import BORDER_RE
    if kind == "agy":
        from . import agy
        return agy.input_has_text(screen)
    if kind == "opencode":
        return bool(opencode_box(screen))
    lines = screen.splitlines()
    if "\x1b" in screen:
        lines = without_dim(screen).splitlines()
    borders = [i for i, ln in enumerate(lines) if BORDER_RE.match(ln) and not ln[0].isspace()]  # a typed rule is indented
    if len(borders) < 2:
        return False
    box = " ".join(ln.strip() for ln in lines[borders[-2] + 1:borders[-1]]).lstrip("❯>").strip()  # `❯ Try "fix lint errors"` is the placeholder
    return bool(box) and not box.startswith('Try "')


def draft_in_pane(h, pane_id: str | None, kind: str | None) -> bool:
    """input_has_text of a pane's screen now: text sent to it would be appended to what is there and sent along (opencode
    2.x puts an instruction the user stopped with Esc back in its box). False when the screen cannot be read."""
    if not pane_id:
        return False
    kind = kind or "claude"
    extra = {"ansi": True} if kind in ("claude", "agy", "opencode") else {}  # dim/gray text in claude/agy/opencode's box is a suggestion/placeholder, not a draft
    try:
        screen = h.pane_read(pane_id, lines=80, source="visible", **extra)
    except HerdrError:
        return False
    return input_has_text(kind, screen)


def claude_turn_ended(session_id: str, since: float) -> bool:
    """The transcript has an answer after `since` that ended its turn: `stop_reason: end_turn` with text. Measured on 2.1.3xx:
    an API error is a `<synthetic>` row (isApiErrorMessage, stop_sequence), and an answer's thinking and text are separate
    rows with the same stop_reason, so a turn that only thought has no text row. Any such row counts, not only the last:
    the next error comes after it."""
    from .orchestrator import TAIL_BYTES, claude_transcript
    path = claude_transcript(session_id)
    if path is None:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return False
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
            at = datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError, KeyError):
            continue
        if at < since:
            return False
        m = row.get("message")
        if row.get("type") != "assistant" or row.get("isSidechain") or row.get("isApiErrorMessage") or not isinstance(m, dict):
            continue
        if m.get("stop_reason") == "end_turn" and m.get("model") != "<synthetic>" and any(
                isinstance(c, dict) and c.get("type") == "text" and str(c.get("text") or "").strip()
                for c in m.get("content") or []):
            return True
    return False


class OrchResumer:
    def __init__(self, project, h):
        self.project, self.h = project, h
        self.t0 = time.time()
        self.st: dict[str, dict] = {}
        from .orchctx import CtxGuard  # a conversation the context limit broke is restarted, not resumed
        self.ctxg = CtxGuard(project, h, self.t0, on_restart=lambda name: self.st.pop(name, None))
        from .orchfallback import OrchFallback  # `fallback_model`: another model instead of "continue" (fallback.py)
        self.fb = OrchFallback(project, h, self)

    def _skip(self, s: dict, who: dict, reason: str, ts: float | None = None, status: str | None = None, **extra) -> None:
        """Audit why nothing is resumed; the same reason again is silent until the agent's state changes."""
        from . import unattended as ua
        key = (reason, ts, status)
        if s.get("skip") != key:
            s["skip"] = key
            ua.audit(self.project, "llm_skip", who, role="orchestrator", reason=reason, status=status, error_ts=ts, **extra)

    def _handled_ts(self, name: str) -> float:
        """The newest error record an earlier watcher resumed or gave up on (from the audit log): not to be taken up again."""
        from . import unattended as ua
        newest = 0.0
        try:
            lines = ua.audit_path(self.project).read_text().splitlines()
        except OSError:
            return newest
        for line in lines:
            if '"consumed_ts"' not in line:
                continue
            try:
                e = json.loads(line)
                if e.get("agent") == name and e.get("role") == "orchestrator":
                    newest = max(newest, float(e["consumed_ts"]))
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
        return newest

    def tick(self, ctx, now: float | None = None) -> list[str]:
        """Look at every open tab's orchestrator once. Returns the lines to show (also audited/notified)."""
        now = time.time() if now is None else now
        said: list[str] = []
        try:
            live = {a["name"]: a for a in self.h.agent_list() if a.get("name")}
        except HerdrError:
            return said
        for tab in ctx.cfg.open_tabs:
            o = tab.orchestrator
            if o is None:
                continue
            a = live.get(o.name)
            if a is None:
                s = self.st.get(o.name) or {}
                if s.get("pending") or s.get("settle"):
                    self._skip(s, {"agent": o.name, "tab": tab.name}, "agent_missing")
                self.st.pop(o.name, None)
                llmwait.clear(self.project, o.name, llmwait.HCTRL)
                continue
            try:
                if self.ctxg.one(ctx, tab, o, a, now, said):
                    continue  # (the finally below still runs)
                self.fb.revert_if_new(ctx, tab, o, a, said)
                self._one(ctx, tab, o, a, now, said)
            except HerdrError as e:
                if o.name in self.st:
                    self._skip(self.st[o.name], {"agent": o.name, "tab": tab.name}, "herdr_error",
                               status=a.get("agent_status"), detail=str(e)[:200])
                continue
            finally:  # display only: the shared wait entry lives exactly as long as a pending resume does
                if (self.st.get(o.name) or {}).get("pending") is None:
                    llmwait.clear(self.project, o.name, llmwait.HCTRL, keep_recovered=True)
        return said

    # ------------------------------------------------------------------ one orchestrator
    def _hit(self, ctx, tab, o, a, status, s):
        """(kind, reason, screen, record ts or None) for an LLM error at the end of this idle/done/blocked orchestrator, else None."""
        pane = (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")
        if not pane:
            return None
        if o.kind == "opencode":
            from .ocadapter import adapter_for, llm_blocked_now
            ad = adapter_for(ctx.project)
            if ad is None:
                return None
            if status == "blocked":  # an approval/question wait is never touched: llm_blocked answers only when nothing is open
                hit = llm_blocked_now(ctx, o.name, s["since"])
            elif status in READY:
                hit = ad.llm_status(ctx.project, o.name, s["since"])
                ts = ad.think_stall(ctx.project, o.name, s["since"]) if hit is None and hasattr(ad, "think_stall") else None
                if ts is not None:
                    return "think", "생각만 하고 답 없이 끝남", self.h.pane_read(pane, lines=80, source="visible"), ts
            else:
                hit = None
            if hit is None:
                return None
            ts = ad.last_error_ts(ctx.project, o.name, s["since"]) if hasattr(ad, "last_error_ts") else None
            return hit[0], hit[1], self.h.pane_read(pane, lines=80, source="visible"), ts
        if status not in READY:
            return None
        screen = read_screen(self.h, pane)
        if o.kind == "agy":  # agy retries by itself; only an answer no retry changes (quota / usage limit) is told to the user
            from .agy import screen_limit
            from . import statusline
            line = screen_limit(screen) or statusline.limit(ctx.project, o.name, "agy")  # the screen, else the statusLine record
            return None if line is None else ("limit", line, screen, None)
        from .runner import claude_auto_continue, claude_scrolled_back
        if claude_scrolled_back(screen):
            return HOLD
        hit = claude_screen_error(screen, tab.policy.get("llm_error_patterns"))
        from . import statusline
        if hit is None:
            wait = claude_auto_continue(screen)
            if wait is not None:  # claude waits for the reset and continues by itself: told once, never resumed
                return "wait", wait, screen, None
        if hit is None or hit[0] == "retry":
            used_up = statusline.limit(ctx.project, o.name, "claude")
            if used_up:
                return "limit", used_up, screen, None
        if hit is not None and hit[0] == "retry" and (o.kind or "claude") == "claude":
            from .runner import claude_limit_after_retries
            seen = claude_limit_after_retries(ctx.project, o.name, hit[1], s["since"])  # `5-hour limit reached · Retrying` ended as a plain 429
            if seen:
                hit = ("limit", f"{seen} → {hit[1]}")
        return None if hit is None else (hit[0], hit[1], screen, None)

    def _why_none(self, ctx, o, a, status, s) -> tuple[str, float | None, dict] | None:
        """(reason, record ts, extra) when `_hit` found nothing although there is something it declined, else None
        (no error at all is not a skip)."""
        if not ((ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")):
            return "no_pane", None, {}
        if o.kind != "opencode":
            return None
        from .ocadapter import adapter_for, read_json
        ad = adapter_for(ctx.project)
        if ad is None:
            return "no_adapter", None, {}
        since = s["since"]
        hit = ad.llm_status(ctx.project, o.name, since)
        if hit is not None:  # a resumable error, but this state is not touched
            ts = ad.last_error_ts(ctx.project, o.name, since) if hasattr(ad, "last_error_ts") else None
            if ts is not None and ts <= s["consumed_ts"]:
                return None
            return ("approval_wait" if status == "blocked" else "status"), ts, {"error": hit[1][:200]}
        if not hasattr(ad, "llm_path"):
            return None
        rec = read_json(ad.llm_path(ctx.project, o.name))
        events = [e for e in (rec.get("events") if isinstance(rec, dict) else None) or [] if isinstance(e, dict)]
        errors = [i for i, e in enumerate(events) if e.get("type") == "error" and e.get("ts", 0) >= since]
        if events and events[-1].get("type") == "stall":
            return None  # what failed before it is over, and the stall itself was taken up (or this state is not touched)

        def text(e):
            return f"{e.get('name') or 'error'} {e.get('statusCode') or ''} {e.get('message') or ''}".strip()[:200]
        if events and events[-1].get("type") == "interrupted" and events[-1].get("ts", 0) > max(since, s["consumed_ts"]):
            ts = events[-1]["ts"]  # the user stopped it while something was failing: written down once, never resumed
            before = [e for e in events[:-1] if e.get("type") in ("error", "retry")
                      and "abort" not in str(e.get("name") or "").lower() and ts - e.get("ts", 0) <= LOOKBACK_S]
            return ("aborted", ts, {"previous": text(before[-1])}) if before else None
        if not errors or events[errors[-1]].get("ts", 0) <= s["consumed_ts"]:
            return None
        if any(e.get("type") == "done" for e in events[errors[-1] + 1:]):
            return None  # a turn ended normally after it
        last = events[errors[-1]]
        ts = last.get("ts", 0)
        if "abort" not in str(last.get("name") or "").lower():
            return "not_retryable", ts, {"error": text(last)}
        # not resumed: it cannot be told from the user's own Esc. What came before it is only written down.
        before = [e for e in events[:errors[-1]] if e.get("type") in ("error", "retry")
                  and "abort" not in str(e.get("name") or "").lower() and ts - e.get("ts", 0) <= LOOKBACK_S]
        return "aborted", ts, {"error": text(last), **({"previous": text(before[-1])} if before else {})}

    @staticmethod
    def _own_abort(ctx, o, s) -> bool:
        from .ocadapter import adapter_for
        ad = adapter_for(ctx.project)
        return ad is not None and hasattr(ad, "own_abort") and ad.own_abort(ctx.project, o.name, s["since"])

    def _tell_too_old(self, ctx, o, who: dict, status, s: dict, said: list[str]) -> None:
        """An error from longer than LOOKBACK_S before this watcher started (a night between reboot and `hctrl`) is not
        resumed; say so once, when the orchestrator still stands on it. The audit line keeps later watchers quiet."""
        from . import unattended as ua
        from .ocadapter import adapter_for, llm_blocked_now
        ad = adapter_for(ctx.project)
        if ad is None or not hasattr(ad, "last_error_ts"):
            return
        ts = ad.last_error_ts(ctx.project, o.name, 0.0)
        if ts is None or ts >= self.t0 - LOOKBACK_S or ts <= s["consumed_ts"]:
            return
        if status == "blocked":
            hit = llm_blocked_now(ctx, o.name, 0.0)
        else:
            hit = ad.llm_status(ctx.project, o.name, 0.0) if status in READY else None
        if hit is None:
            return
        s["consumed_ts"] = ts
        ua.audit(self.project, "llm_skip", who, role="orchestrator", reason="too_old", status=status, error_ts=ts, consumed_ts=ts)
        why = (f"orchestrator '{o.name}': {int((self.t0 - ts) // 60)}분 전 LLM 오류로 멈춰 있습니다. {int(LOOKBACK_S // 60)}분이 "
               "지난 오류는 자동 재개하지 않으니 창에서 이어 가세요")
        self.h.notify("hctrl: 오래된 LLM 오류", f"{why} ({hit[1][:100]})")
        said.append(f"[hctrl watch] {why}")

    def _turn_succeeded(self, ctx, o, since: float) -> bool:
        """Is there proof that a turn of this orchestrator ended normally at or after `since`? False when it cannot be told."""
        if o.kind == "opencode":
            from .ocadapter import adapter_for
            ad = adapter_for(ctx.project)
            return ad is not None and hasattr(ad, "done_ts") and ad.done_ts(ctx.project, o.name, since) is not None
        if (o.kind or "claude") != "claude":
            return False
        try:
            sess = self.h.agent_get(o.name).get("agent_session")
        except (HerdrError, KeyError):
            return False
        return isinstance(sess, dict) and claude_turn_ended(str(sess.get("value") or ""), since)

    def _one(self, ctx, tab, o, a, now, said):
        from .progress import screen_digest
        from . import unattended as ua
        from .runner import llm_interval, llm_streak_reset_s
        status = a.get("agent_status")
        s = self.st.get(o.name)
        if s is None:  # opencode may stay `blocked` after an LLM error (llm_blocked answers only when nothing is open)
            back = status in READY or (status == "blocked" and o.kind == "opencode")
            s = self.st[o.name] = {"since": self.t0 - (LOOKBACK_S if back else 0), "streak": 0, "think_streak": 0, "last": None,
                                   "worked": False, "pending": None, "gave_up": False, "auth_told": False, "wait_told": False,
                                   "consumed_ts": self._handled_ts(o.name), "consumed_flag": False}
        who = {"agent": o.name, "tab": tab.name}
        if status == "working":  # it is going: the error (if any) is over, a pending resume is moot
            if o.kind == "opencode":
                self._quota_stuck(ctx, o, s, who, now, said)
            w = s["pending"] or s.get("settle")
            self._consume(s)  # someone else got it going
            if s.get("status") != "working":
                s["skip"] = None
            s["status"] = status
            if w:
                self._skip(s, who, "working", w["ts"], status, **self._consumed(w))
            s["consumed_flag"] = False  # a turn ran after that error: whatever claude's screen shows next is a NEW error (consumed_ts stays: opencode tells errors apart by ts)
            s["settle"] = None  # (our own resume cleared `pending` when it was sent)
            s["pending"], s["gave_up"], s["auth_told"] = None, False, False
            if s["last"] is not None:
                s["worked"] = True
            s["since"] = now - STATUS_LAG_S
            return
        s["status"] = status
        hit = self._hit(ctx, tab, o, a, status, s)
        if hit is HOLD:
            return  # a wait in progress stays as it is: neither "the error is gone" nor "the user did something"
        rec = fallback.record(self.project, o.name)
        if hit is not None and rec is not None and o.kind == "claude" \
                and fallback.claude_turn_failed(ctx, o.name, float(rec.get("at") or 0)) is False:
            hit = None  # restarted on the fallback model: the screen replays the old error
        if hit is None:
            s["wait_told"] = False  # the wait (if any) is over: a later one is told again
            if o.kind == "opencode":
                self._tell_too_old(ctx, o, who, status, s, said)
            why = self._why_none(ctx, o, a, status, s)
            w = s["pending"] or s.get("settle")
            if why:
                self._skip(s, who, why[0], why[1], status, **why[2])
            elif w:
                self._skip(s, who, "error_gone", w["ts"], status)
            s["pending"], s["settle"], s["consumed_flag"] = None, None, False  # nothing (any more) to resume; the next error is a new one
            if s["last"] is not None and (s["streak"] or s["think_streak"]) and self._turn_succeeded(ctx, o, s["last"]):
                self._got_going(o, s, now)  # no error on its screen and a turn ended normally: no need to wait for the next error to know
            return
        kind, reason, screen, ts = hit
        if kind == "wait":  # claude's auto-continue after a usage limit: nothing to resume, one notice per wait
            if (o.fallback_model or rec) and self.fb.handle(ctx, tab, o, a, status, s, kind, reason, screen, ts, now, said):
                return
            s["pending"], s["settle"] = None, None
            if not s.get("wait_told"):
                s["wait_told"] = True
                ua.audit(self.project, "llm_limit_wait", who, role="orchestrator", reason=reason[:200])
                self.h.notify("LLM 사용 한도", f"orchestrator '{o.name}': {reason[:160]} — 한도가 풀리면 claude가 스스로 이어 갑니다")
                said.append(f"[hctrl watch] orchestrator '{o.name}': 사용 한도 — 자동으로 이어집니다 ({reason[:100]})")
            return
        if o.kind == "opencode" and opencode_interrupted(screen) and not self._own_abort(ctx, o, s):  # stopped by the user: never resumed
            s["pending"], s["settle"] = None, None
            self._skip(s, who, "aborted", ts, status, error=reason[:200])
            return
        # opencode: the record says which error this is, and its screen moves on its own, so it is not compared
        dig = None if o.kind == "opencode" else screen_digest(screen, o.kind or "claude")
        if (ts is not None and ts <= s["consumed_ts"]) or (ts is None and s["consumed_flag"]):
            s["pending"], s["settle"] = None, None  # this very error was already given up on because of user activity: only a NEW one counts
            return
        if kind in ("limit", "retry", "auth") and (o.fallback_model or rec) \
                and self.fb.handle(ctx, tab, o, a, status, s, kind, reason, screen, ts, now, said):
            return
        if kind == "limit":
            if not s["auth_told"]:
                s["auth_told"] = True
                from .runner import LLM_LIMIT_MSG
                ua.audit(self.project, "llm_limit", who, role="orchestrator", reason=reason[:200])
                self.h.notify("LLM 사용 한도", f"orchestrator '{o.name}': {reason[:160]} — 사용자 확인이 필요합니다")
                said.append(f"[hctrl watch] orchestrator '{o.name}': {LLM_LIMIT_MSG} ({reason[:100]})")
            return
        if kind == "auth":
            if not s["auth_told"]:
                s["auth_told"] = True
                from .runner import LLM_AUTH_MSG
                ua.audit(self.project, "llm_auth", who, role="orchestrator", reason=reason[:200])
                self.h.notify("LLM 인증 오류", f"orchestrator '{o.name}': {reason[:160]} — 사용자 확인이 필요합니다")
                said.append(f"[hctrl watch] orchestrator '{o.name}': {LLM_AUTH_MSG} ({reason[:100]})")
            return
        if s["gave_up"]:
            return
        interval = llm_interval(tab.policy)
        p = s["pending"]
        # herdr counts every status change; claude has no record telling turns apart, so another turn since we saw the error
        # (it may have been too short for a tick to catch as `working`) makes this error old news. A single done <-> idle step
        # (+1, resting before and after) is no turn: only the stored seq/status move on. opencode skips the guard: its record's ts,
        # `done` and `interrupted` tell a new turn from this error, and a failed turn's own transitions must not eat the error.
        seq = None if o.kind == "opencode" else a.get("state_change_seq")
        for w in (p, s.get("settle")):
            if w is not None and seq is not None and w.get("seq") is not None and w["seq"] != seq:
                if seq == w["seq"] + 1 and w.get("status") in READY and status in READY:
                    w["seq"], w["status"] = seq, status
                    continue
                self._consume(s, w)
                s["pending"], s["settle"] = None, None
                self._skip(s, who, "state_changed", w["ts"], status, **self._consumed(w))
                return
        think = kind == "think"
        if think and s["streak"]:  # it answered (only thought): the API error is over, so the error count starts again; no "recovered"
            s["streak"] = 0
        count = "think_streak" if think else "streak"
        limit = min(THINK_MAX, tab.policy["llm_retry_max"]) if think else tab.policy["llm_retry_max"]
        what = "응답 끊김" if think else "LLM 오류"
        if p is None or (ts is not None and p["ts"] is not None and ts > p["ts"]):
            # A new error. The screen of an agent that has just stopped still settles for a few seconds (measured: it
            # changed once between two ticks), which is no user activity: the wait starts from the first sighting of a
            # screen that then stayed the same for one more tick.
            sg = s.get("settle")
            if sg is None or sg["digest"] != dig or sg["ts"] != ts or sg["reason"] != reason:
                s["settle"], s["pending"] = {"at": now, "digest": dig, "reason": reason, "ts": ts, "seq": seq, "status": status}, None
                return
            s["pending"] = p = {"at": sg["at"], "digest": dig, "reason": reason, "ts": ts, "seq": seq, "status": status}
            s["settle"] = None
        if p["digest"] != dig or p["reason"] != reason:  # the screen moved while we waited: the user is at it
            self._consume(s)
            s["pending"] = None
            self._skip(s, who, "screen_changed", p["ts"], status, **self._consumed(p))
            return
        if s["last"] is not None and (s["streak"] or s["think_streak"]) and (
                (s["worked"] and p["at"] > s["last"] + llm_streak_reset_s(interval)) or self._turn_succeeded(ctx, o, s["last"])):
            self._got_going(o, s, now)  # it got going after the last resume: this is a new error, count from 0
        if now - p["at"] < interval:
            self._show_wait(o, s, p, interval, limit, count, what)
            return
        pane = (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")
        if draft_in_pane(self.h, pane, o.kind):  # a draft the user did not send: our text would be appended to it
            self._consume(s)
            s["pending"] = None
            self._skip(s, who, "input_draft", p["ts"], status, **self._consumed(p))
            why = f"orchestrator '{o.name}': 입력창에 보내지 않은 글이 있어 이어서 하라고 지시하지 않았습니다. 창을 확인하세요"
            self.h.notify(f"hctrl: {what} 자동 재개 보류", f"{why} ({reason[:100]})")
            said.append(f"[hctrl watch] {why}")
            return
        if s[count] >= limit:
            self._consume(s)  # `since` reaches back a little: this record must not be taken up again
            s["gave_up"], s["pending"] = True, None
            s.pop("first_at", None)
            ua.audit(self.project, "llm_giveup", who, role="orchestrator", reason=reason[:200], n=s[count], **self._consumed(p))
            self.h.notify(f"{what} 반복", f"orchestrator '{o.name}': 자동 재개 {s[count]}회 연속 후에도 {reason[:160]}")
            said.append(f"[hctrl watch] orchestrator '{o.name}': {what} 반복 — 자동 재개 {s[count]}회 연속 후에도 그대로라 멈춥니다 ({reason[:100]})")
            return
        self._send(ctx, o, a, status, THINK_RESUME_TEXT if think else ORCH_RESUME_TEXT)
        if p["ts"] is not None:  # handled: `since` reaches back a little, the same record must not be resumed twice
            s["consumed_ts"] = max(s["consumed_ts"], p["ts"])
        s["skip"] = None
        s[count] += 1
        s["last"], s["worked"], s["pending"], s["since"] = now, False, None, now
        ua.audit(self.project, "llm_retry", who, role="orchestrator", n=s[count], streak=s[count], reason=reason[:200], wait_s=interval, **self._consumed(p))
        said.append(f"[hctrl watch] orchestrator '{o.name}': {what}{'으로' if think else '로'} 멈춰 이어서 하라고 지시했습니다 "
                    f"({s[count]}/{limit}회, {interval:g}초 대기): {reason[:100]}")

    def _quota_stuck(self, ctx, o, s: dict, who: dict, now: float, said: list[str]) -> None:
        """An opencode 1.x orchestrator that retries a quota 429 without end stays `working` (docs/cli-gap-probe.md 5.B): tell the
        user once per such stretch. No Esc: the orchestrator is the user's conversation."""
        from . import unattended as ua
        from .ocadapter import adapter_for
        from .runner import LLM_LIMIT_MSG
        ad = adapter_for(ctx.project)
        msg = ad.quota_retry(ctx.project, o.name, now - LOOKBACK_S) if ad is not None and hasattr(ad, "quota_retry") else None
        if msg is None:
            s["quota_told"] = False  # the retries ended: the next stretch is told again
        elif not s.get("quota_told"):
            s["quota_told"] = True
            ua.audit(self.project, "llm_limit", who, role="orchestrator", reason=msg[:200])
            self.h.notify("LLM 사용 한도", f"orchestrator '{o.name}': {msg[:160]} — 사용자 확인이 필요합니다 (끝없이 재시도 중)")
            said.append(f"[hctrl watch] orchestrator '{o.name}': {LLM_LIMIT_MSG} ({msg[:100]})")

    def _got_going(self, o, s: dict, now: float) -> None:
        """A turn ended normally after our last resume: both counts start again. Display only: an LLM error run is shown as
        "recovered" (a run of think turns is not: those were no errors); once, as first_at goes with it."""
        first = s.pop("first_at", None)
        if first and s["streak"]:
            llmwait.safe_recovered(self.project, o.name, llmwait.HCTRL, s["streak"], first, now)
        s["streak"] = s["think_streak"] = 0

    def _show_wait(self, o, s: dict, p: dict, interval: float, limit: int, count: str, what: str) -> None:
        """Publish the pending wait (until / n of max) for the hc tab to show; the first wait of a run of errors also notifies once."""
        streak = s[count]
        if streak >= limit:
            return  # the send path gives up instead of resuming: nothing is being waited for
        if not s.get("first_at"):  # (a think turn after errors goes on from their start)
            s["first_at"] = p["at"]
        llmwait.safe_set(self.project, o.name, llmwait.HCTRL, p["at"] + interval, streak + 1, limit, p["reason"],
                         first_at=s["first_at"])
        if streak == 0 and not p.get("told"):
            p["told"] = True
            self.h.notify(f"hctrl: {o.name} {what} — {interval:g}초 후 재시도", p["reason"][:200])

    @staticmethod
    def _consumed(p: dict) -> dict:
        """The audit field a later watcher reads back (_handled_ts)."""
        return {} if p.get("ts") is None else {"consumed_ts": p["ts"]}

    @staticmethod
    def _consume(s: dict, p: dict | None = None) -> None:
        """The error being waited on (the `pending` wait, or the `settle` look before it) was overtaken by user activity
        (screen change, another turn, the agent working): never resume it. Only a newer error re-arms: opencode = a record
        with a later ts; claude = the error line was gone once, then back."""
        p = p or s.get("pending") or s.get("settle")
        if not p:
            return
        if p.get("ts") is not None:
            s["consumed_ts"] = max(s["consumed_ts"], p["ts"])
        else:
            s["consumed_flag"] = True

    def _send(self, ctx, o, a, status, text: str) -> None:
        if status == "blocked":  # opencode `blocked` by the error only: `herdr agent prompt` refuses it, typed input is taken
            pane = (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")
            self.h.pane_send_text(pane, text)
            self.h.pane_send_keys(pane, "Enter")
        else:
            self.h.agent_prompt(o.name, text, wait=False)
