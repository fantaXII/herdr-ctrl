"""Did the user ask for this push / deployment in their latest request (docs/hctrl_nonstop.md §3.6)?

What the user typed is read from hctrl's own record of `hctrl ask` / `hctrl send` (``<secure_dir>/human-<tab>.jsonl``)
and from the conversation (``ctxlimit.human_messages``). Only the last text that speaks of a push or deployment counts
(``granting``: for two hours, until a word to stop or an interrupted turn), and only when the word is used as a request. Anything that cannot be read, or is unsure, is "not asked": the command then
goes on the hold list.

The records hold what the user typed, so they stay in secure_dir: never log, quote or notify them.
"""
from __future__ import annotations

import json
import os
import pkgutil
import re
import sys
import threading
import time
from pathlib import Path

from . import safety
from .config import orch_name
from .project import Project, state_home
from .state import _atomic_write, digest, file_lock, read_json, write_json

PUSH, DEPLOY = "push", "deploy"
KEEP = 20  # records per tab
SENT_KEEP = 100  # slash prompts hctrl sent
TEXT_MAX = 100_000  # a longer request is not read (cutting it could drop the "don't")
READ_LIMIT_S = 10.0
GRANT_S = 2 * 3600.0  # how long what the user said keeps allowing (no success is counted: a release pushes more than once)
SAME_MESSAGE_S = (120.0, 10.0)  # a conversation row this long before / after its ask/send record is that message


# =================================================================== judgement
_STRIP = [re.compile(p, re.DOTALL | re.IGNORECASE) for p in (
    r"<pasted_content\b[^>]*>.*?(?:</pasted_content\b[^>]*>|\Z)",
    r"(```|~~~).*?(?:\1|\Z)",
    r"`[^`\n]*(?:`|$)",
    r"\"[^\"\n]*\"|“[^”]*”|‘[^’]*’|「[^」]*」|(?<![A-Za-z])'[^'\n]*'(?![A-Za-z])",
)] + [re.compile(r"^\s*>.*$", re.MULTILINE)]
_CLAUSE_RE = re.compile(r"(?<=[.?!;？！])(?=\s|$)|(?<=。)|[,，\n]")
# a Korean "don't" follows its word; "안 되던", "안 돼서", "되지 않아서" tell how things are and forbid nothing
_STATE = r"(?:되던|되는|돼서|되서|됐|되었|되길|되면|했|하던|해서)"
_KO_NO = (r"지\s*(?:는|도)?\s*(?:마(?![가-힣])|마(?=[세라요시])|말|않(?!아서|던|는|으면|았))|말고|말아|마라|마세요|빼|제외|금지|없이|"
          rf"아직|나중|보류|미뤄|(?<![가-힣])(?:안|못)(?!\s*{_STATE})(?=\s|돼|해|함)")
_EN_NO = r"\b(?:don'?t|do\s+not|never|without|not|no|won'?t|skip|hold\s+off)\b"  # an English "don't" comes first
_EN_DEFER = r"\b(?:later|not\s+yet|not\s+now)\b"  # on either side
_JOINED = r"(?:\s|랑|이랑|와|과|하고|및|·|/|&|\bor\b|\band\b|\bnor\b)*"  # "release랑 push 하지 마": one "no" for both
_EN_QUESTION_RE = re.compile(r"^\W*(?:did|do|does|should|can|could|would|is|are|may|shall|have|has|how|what|why)\b", re.I)
_PAST_RE = re.compile(r"지난|저번|아까|어제|그제|예전|그때")

_DEPLOY_MARK = "⟨d⟩"  # stands for a deploy command (`docker push` is a deployment, not a push)
_LATIN = r"(?<![A-Za-z0-9_./-])(?:{})(?![A-Za-z0-9_./-])"
_TARGETS = {PUSH: rf"(?:{_LATIN.format('push')}|푸시|푸쉬)",
            DEPLOY: rf"(?:{_DEPLOY_MARK}|배포|릴리스|릴리즈|{_LATIN.format('deploy|publish|release')})"}

_PARTICLE = r"(?:\s*(?:까지만|까지도|까지|도|를|을|은|는|만|좀))?"
_FILLER = (r"(?:\s*(?:같이|함께|바로|꼭|좀|다시|한\s*번|마저|먼저|쭉|쭈욱|계속|계속해서|끝까지|전부|모두|이어서|차례로|차근차근|알아서|"
           r"자동으로)(?=\s))*")  # "release 까지 쭉 진행해줘": an adverb between the word and the verb
_REMOTE = r"(?:\s+(?:to\s+)?(?:origin|upstream)(?![A-Za-z0-9_-])(?:\s+[A-Za-z0-9_./-]+)?)?"
_VERB = (r"(?:(?:해\s?(?:줘요|줘|주세요|주라|주고|라|둬요|둬|두세요|놔)|하고|하자|하세요|할\s?것|바랍니다|바람|"
         r"해서\s?올려\s?(?:줘요|줘|주세요|둬|놔)|해야\s?(?:해요|해|돼요|돼|함|한다)|"
         r"마무리\s?(?:해\s?(?:줘요|줘|주세요|둬)|해|하고|하자|하세요|부탁해|부탁)|"
         r"진행\s?(?:해\s?(?:줘요|줘|주세요|둬)|해|하고|하자|하세요)|부탁\s?(?:해요|해|드려요|드려|드립니다|합니다))"
         r"(?![가-힣])(?!\s*(?:있|싶|보|본|봤|볼|버|놨|놓|둔|뒀|야\s))"
         r"|(?:해|해요|진행|부탁)[~ㅎㅋ^\s]*$)")
_PERMIT = r"해도\s?(?:돼요|돼|된다|됨|좋아|좋다)(?![가-힣])"  # "you may", not asked as a question
_ASKING = r"해\s?(?:줄래|주겠|주시겠|줄\s?수\s?있|주실\s?수\s?있)"  # a request in the form of a question
_UNTIL_END = r"\s*까지(?:만|도)?(?:요)?[~ㅎㅋ^\s]*$"

_EN_LEAD = (r"(?:^[\W\d]*(?:(?:ok|okay|now)\s+)?|\b(?:and|but|then|also|please|finally|done|pass|passes|passed)\s+)"
            r"(?:(?:then|also|please|finally)\s+)*")
_EN_ASK = r"\b(?:can|could|would|will)\s+you\s+(?:(?:please|also|then)\s+)*"
_EN_END = r"(?:\s*$|\s+(?:it|them|this|now|too|please|as\s+well)\b"
_EN_VERB = {PUSH: r"push" + _EN_END + r"|\s+to\s+\S|\s+the\s+\S)",
            DEPLOY: rf"(?:(?:deploy{_EN_END}|\s+to\s+\S))|(?:release|publish){_EN_END}))"}


def _clauses(text: str, deploy=()) -> list[str]:
    for pattern in _STRIP:
        text = pattern.sub(" § ", text)
    text = text.replace("’", "'")
    for command in sorted(safety.deploy_commands(deploy), key=len, reverse=True):
        words = r"\s+".join(re.escape(w) for w in command.split())
        text = re.sub(rf"(?<![A-Za-z0-9_-]){words}(?![A-Za-z0-9_-])", _DEPLOY_MARK, text, flags=re.I)
    return [c.strip() for c in _CLAUSE_RE.split(text) if c and c.strip()]


def _forbidden(body: str) -> set[str]:
    """The kinds a clause says no to. Each mention is judged on its own: the Korean words after it (and a "아직" just
    before), the English ones before it, up to the neighbouring mention."""
    found = [(m.start(), m.end(), kind) for kind, target in _TARGETS.items() for m in re.finditer(target, body, re.I)]
    found.sort()
    out: set[str] = set()
    for i, (start, end, kind) in enumerate(found):
        first, last = i, i
        while first and re.fullmatch(_JOINED, body[found[first - 1][1]:found[first][0]], re.I):
            first -= 1
        while last + 1 < len(found) and re.fullmatch(_JOINED, body[found[last][1]:found[last + 1][0]], re.I):
            last += 1
        before = body[found[first - 1][1] if first else 0:found[first][0]]
        after = body[found[last][1]:found[last + 1][0] if last + 1 < len(found) else len(body)]
        if re.search(_KO_NO, after) or re.search(r"아직\s*$", before) or re.search(_EN_NO, before, re.I) \
                or re.search(_EN_DEFER, before + " | " + after, re.I):
            out.add(kind)
    return out


def _asks(body: str, kind: str, question: bool) -> bool:
    target = _TARGETS[kind]
    korean = rf"{target}{_PARTICLE}{_FILLER}{_REMOTE}\s*"
    if re.search(korean + _ASKING, body, re.I) or re.search(_EN_ASK + _EN_VERB[kind], body, re.I):
        return True
    if question:
        return False
    if re.search(korean + rf"(?:{_VERB}|{_PERMIT})", body, re.I) or re.search(_EN_LEAD + _EN_VERB[kind], body, re.I):
        return True
    if kind == DEPLOY and re.search(rf"{_EN_LEAD}{_DEPLOY_MARK}\s*$", body, re.I):
        return True
    return bool(re.search(rf"{target}{_UNTIL_END}", body, re.I)) and not _PAST_RE.search(body)


def requested(text: str, deploy=()) -> set[str]:
    """What `text` asks for in so many words: PUSH and/or DEPLOY. A clause that says no to one takes it away."""
    asked: set[str] = set()
    refused: set[str] = set()
    for clause in _clauses(text, deploy):
        question = clause.endswith(("?", "？")) or bool(_EN_QUESTION_RE.match(clause))
        body = re.sub(r"[.!;。?？\s]+$", "", clause)
        refused |= _forbidden(body)
        asked |= {kind for kind, target in _TARGETS.items()
                  if re.search(target, body, re.I) and _asks(body, kind, question)}
    return (asked - refused) | ({"no-" + DEPLOY} if DEPLOY in refused else set())


def allows(kinds: set, kind: str) -> bool:
    """`git push` takes a push word, a deploy command a deployment word; one that pushes (`docker push`, safety's
    "deploy-push") takes either (§3.6)."""
    if kind == PUSH:
        return PUSH in kinds
    words = {DEPLOY: {DEPLOY}, "deploy-push": {PUSH, DEPLOY}}.get(kind, set())
    return "no-" + DEPLOY not in kinds and bool(kinds & words)


# ====================================================================== store
def records_path(project: Project, tab: str) -> Path:
    return project.secure_dir / f"human-{tab}.jsonl"


def _lock(project: Project):
    return file_lock(project.secure_dir / "human.lock")


def _hash(text: str) -> str:
    return digest(" ".join(text.split()))


def records(project: Project, tab: str) -> list[dict]:
    try:
        lines = records_path(project, tab).read_text().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("ts"), (int, float)) and isinstance(r.get("text"), str):
            out.append(r)
    return out


def _write(project: Project, tab: str, rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda r: r["ts"])[-KEEP:]
    _atomic_write(records_path(project, tab), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def since(project: Project) -> float | None:
    """When this judgement began here: older conversation text may hold hctrl prompts without the "[hctrl]" mark."""
    path = project.secure_dir / "human-since.json"
    try:
        at = read_json(path)
        if not isinstance(at, (int, float)):
            with _lock(project):
                at = read_json(path)
                if not isinstance(at, (int, float)):
                    at = time.time()
                    write_json(path, at)
        return float(at)
    except OSError:
        return None


def session_id(ctx, name: str) -> str | None:
    """The id of the conversation `name` is in now."""
    try:
        sess = ctx.h.agent_get(name).get("agent_session")
        return str(sess.get("value") or "") or None
    except Exception:  # noqa: BLE001 - unknown is an answer
        return None


def record_user(ctx, actor, tab, source: str, text: str, target: str | None = None) -> bool:
    """Keep what the user just said with `hctrl ask` (the whole tab) or `hctrl send` (the receiving agent only).
    Nothing is kept for any other caller. Never raises: without the record the push is only held."""
    if actor.kind != "user":
        return False
    try:
        since(ctx.project)
        anchor = orch_name(tab.name) if tab.orchestrator else target
        row = {"ts": time.time(), "source": source, "target": target, "hash": _hash(text),
               "text": text if len(text) <= TEXT_MAX else "", "session": session_id(ctx, anchor) if anchor else None}
        with _lock(ctx.project):
            _write(ctx.project, tab.name, [*records(ctx.project, tab.name), row])
        return True
    except OSError:
        return False


def _sent_path(project: Project) -> Path:
    return project.secure_dir / "human-sent.json"


def record_sent(project: Project, agent: str, text: str) -> None:
    """A prompt hctrl sent without the "[hctrl]" mark (a slash command): not the user's typing."""
    try:
        since(project)
        with _lock(project):
            rows = read_json(_sent_path(project), [])
            rows.append({"agent": agent, "ts": time.time(), "hash": _hash(text)})
            write_json(_sent_path(project), rows[-SENT_KEEP:])
    except OSError:
        pass


def sent_hashes(project: Project, agent: str) -> set[str]:
    rows = read_json(_sent_path(project), [])
    return {r.get("hash") for r in rows if isinstance(r, dict) and r.get("agent") == agent}


def not_sent(project: Project, agent: str, messages: list) -> list:
    """`messages` [(ts, text)] without the slash prompts hctrl sent to `agent`."""
    from .orchestrator import unwrap_pasted
    try:
        sent = sent_hashes(project, agent)
    except OSError:
        return messages
    return [(at, t) for at, t in messages if _hash(unwrap_pasted(t)) not in sent]


def _grants_path(project: Project) -> Path:
    return project.secure_dir / "human-grants.json"


def grant(project: Project, tab: str, kind: str, now: float | None = None) -> None:
    """The user let a held push (PUSH) or deployment (DEPLOY) run: for GRANT_S, that kind is allowed in `tab` without a
    word of request (a deployment allows a push too). hctrl's own state: an agent cannot write it. Never raises."""
    if kind not in (PUSH, DEPLOY):
        return
    try:
        with _lock(project):
            rows = read_json(_grants_path(project), {})
            rows.setdefault(tab, {})[kind] = time.time() if now is None else now
            write_json(_grants_path(project), rows)
    except (OSError, AttributeError):
        pass


def granted(project: Project, tab: str, kind: str, now: float | None = None) -> bool:
    """Did the user let `kind` ("push" | "deploy" | "deploy-push", as `allows` takes them) run in `tab` within GRANT_S?"""
    now = time.time() if now is None else now
    try:
        row = (read_json(_grants_path(project), {}) or {}).get(tab) or {}
        needed = {PUSH: (PUSH, DEPLOY), DEPLOY: (DEPLOY,), "deploy-push": (PUSH, DEPLOY)}.get(kind, ())
        return any(0 <= now - float(row.get(k, -GRANT_S * 2)) <= GRANT_S for k in needed)
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def remove_tab(project: Project, tab: str) -> None:
    with _lock(project):
        records_path(project, tab).unlink(missing_ok=True)
        rows = read_json(_grants_path(project), {}) or {}
        if rows.pop(tab, None) is not None:
            write_json(_grants_path(project), rows)


def rename_tab(project: Project, old: str, new: str, agents: dict) -> None:
    with _lock(project):
        rows = records(project, old)
        records_path(project, old).unlink(missing_ok=True)
        records_path(project, new).unlink(missing_ok=True)  # one left by a deleted tab of that name
        grants = read_json(_grants_path(project), {}) or {}
        moved = grants.pop(old, None)
        grants.pop(new, None)
        if moved is not None:
            grants[new] = moved
        if moved is not None or old != new:
            write_json(_grants_path(project), grants)
        if rows:
            _write(project, new, [{**r, "target": agents.get(r["target"], r["target"])} for r in rows])


def write_deploy_commands(project: Project, user=()) -> None:
    """What claude's pre-filter needs (§3.4.3), rewritten only when it differs: the deploy commands (built-in and the
    user's), the candidate regex made from them, and a copy of the filter itself (an installed zipapp has no file)."""
    d = project.secure_dir / "safety"
    for name, value in (("deploy_commands.json", safety.deploy_commands(user)),
                        ("candidates.json", safety.candidate_regex(user))):
        if read_json(d / name) != value:
            write_json(d / name, value)
    source = pkgutil.get_data("herdr_ctl", "prefilter.py")
    path = prefilter_path(project)
    if not path.is_file() or path.read_bytes() != source:
        part = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # replaced at once: a running hook never reads half
        part.write_bytes(source)
        os.replace(part, path)


def prefilter_path(project: Project):
    return project.secure_dir / "safety" / "prefilter.py"


# ================================================================ the latest text
def _valid(ctx, tab, anchor: str) -> list[dict]:
    """The records that belong to the conversation `anchor` is in (a restart or reset opens a new one)."""
    now = session_id(ctx, anchor) if tab.orchestrator else None
    out = []
    for r in records(ctx.project, tab.name):
        current = now if tab.orchestrator else session_id(ctx, r.get("target") or anchor)
        if r.get("session") is None or r["session"] == current:
            out.append(r)
    return out


_CANCEL_RE = re.compile(r"멈춰|멈추|중단|취소|그만|하지\s*(?:는|도)?\s*(?:마|말)|\b(?:stop|cancel|abort|don'?t|do\s+not|"
                        r"hold\s+off)\b", re.IGNORECASE)
_KEEP_GOING_RE = re.compile(r"(?:멈추|중단하)지\s*(?:말고|마(?:세요|라)?|않게)|\b(?:don'?t|do\s+not)\s+stop\b", re.IGNORECASE)
INTERRUPTED = "[Request interrupted by user"


def _mentions(text: str, deploy) -> bool:
    return any(re.search(target, c, re.IGNORECASE) for c in _clauses(text, deploy) for target in _TARGETS.values())


def granting(found: list, deploy=(), now: float | None = None) -> str | None:
    """Of the user's texts [(time, text)], the one that may still allow a push / deployment: the last that speaks of
    one, unless something after it takes it back (a word to stop, an interrupted turn) or it is too old. Texts that
    speak of neither are passed over, answers to the window's requests and holds included."""
    from . import relay
    from .orchestrator import unwrap_pasted
    now = time.time() if now is None else now
    for at, text in sorted(found, key=lambda x: x[0], reverse=True):
        typed = unwrap_pasted(text).strip()
        if typed.startswith(INTERRUPTED):
            return None
        if typed == "보류" or relay.is_answer(typed):
            continue
        if not typed:  # too long to be read: it may hold the "don't"
            return None
        if _mentions(text, deploy):
            return text if now - at <= GRANT_S else None
        if _CANCEL_RE.search(_KEEP_GOING_RE.sub(" ", " ".join(_clauses(text, deploy)))):
            return None
    return None


def _typed_talk(ctx, tab, anchor: str, talk: list, unverified: list | None = None) -> list:
    """opencode 2.x with the window plugin, agy with the window hooks: only what was typed into the window counts as the user's words. An
    unverified text can still cancel; one that would have allowed something is noted in `unverified`."""
    from . import agywin, octui
    from .orchestrator import unwrap_pasted
    mod = {"opencode": octui, "agy": agywin}.get(tab.orchestrator.kind) if tab.orchestrator else None
    typed = mod.typed_only(ctx.project, anchor) if mod else None
    if typed is None:
        return talk
    out = []
    for at, text in talk:
        if _hash(unwrap_pasted(text)) in typed:
            out.append((at, text))
        elif _CANCEL_RE.search(text):
            out.append((at, "멈춰"))
        elif unverified is not None and requested(text, ctx.cfg.deploy_commands):
            unverified.append(at)
    return out


def latest(ctx, tab, member, unverified: list | None = None) -> str | None:
    """The text the user typed that may allow `member` to push / deploy (`granting`), None when there is none or it
    cannot be told."""
    from . import ctxlimit
    from .orchestrator import unwrap_pasted
    start = since(ctx.project)
    anchor = orch_name(tab.name) if tab.orchestrator else member.name  # work agents' own talk is not the user's
    talk = ctxlimit.human_messages(ctx, anchor, whole=True)
    if start is None or talk is None or (talk and talk[-1][0] is None):
        return None
    talk = _typed_talk(ctx, tab, anchor, talk, unverified)
    rows = _valid(ctx, tab, anchor)
    found = [(r["ts"], r["text"]) for r in rows if r["ts"] >= start and r.get("target") in (None, member.name)]
    before, after = SAME_MESSAGE_S
    for at, text in talk:
        if at is None or at < start:
            continue
        h = _hash(unwrap_pasted(text))
        if not any(r.get("hash") == h and -after <= r["ts"] - at <= before for r in rows):
            found.append((at, text))
    return granting(found, ctx.cfg.deploy_commands)


class Explicit:
    """``Scope.explicit``: may this agent push / deploy without the hold list? Yes when its permission is `bypass`
    (it is the user's choice to skip every check), when the user let one run in this tab within the last GRANT_S
    (`grant`: a held push / deployment run with `h… 실행`), or when the user's latest request asks for it in so many
    words (`latest`, read only then, once, within a time limit)."""

    def __init__(self, ctx, tab, member):
        self.ctx, self.tab, self.member = ctx, tab, member
        self.granted = False
        self.unverified: list = []
        self._kinds: set | None = None

    def _read(self) -> set:
        out: list = []

        def work():
            try:
                text = latest(self.ctx, self.tab, self.member, self.unverified)
                out.append(requested(text, self.ctx.cfg.deploy_commands) if text else set())
            except Exception:  # noqa: BLE001 - unreadable is "not asked"
                out.append(set())
        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(READ_LIMIT_S)
        return out[0] if out else set()

    def __call__(self, kind: str) -> bool:
        ok = self.member.permission == "bypass" or granted(self.ctx.project, self.tab.name, kind)
        if not ok:
            if self._kinds is None:
                self._kinds = self._read()
            ok = allows(self._kinds, kind)
        self.granted = self.granted or ok
        return ok


def scope_for(ctx, tab, member, cwd: str | None, cwd_exact: bool = True) -> safety.Scope:
    """The judging scope of one request of `member`: claude's hook and opencode's bridge both build it here."""
    from .unattended import runtime_policy
    from .up import member_cwd
    try:
        deny = tuple(runtime_policy(ctx, tab).get("deny") or ())
    except Exception:  # noqa: BLE001
        deny = tuple(tab.policy.get("deny") or ())
    return safety.Scope(work_dir=member_cwd(ctx, tab, member), cwd=cwd if cwd_exact else None,
                        secure_dir=str(ctx.project.secure_dir), state_home=str(state_home()),
                        orchestrator=member.type == "orch", has_workers=bool(tab.agents),
                        deploy=tuple(ctx.cfg.deploy_commands), deny=deny, explicit=Explicit(ctx, tab, member))


def settle(ctx, tab, member, cwd: str, command: str, scope: safety.Scope, verdict: safety.Verdict) -> list[str]:
    """After a verdict: a push/deploy allowed because the user asked closes its open hold. Returns the ids."""
    if verdict.kind != safety.ALLOW or not getattr(scope.explicit, "granted", False):
        return []
    from . import hold
    return hold.close_explicit(ctx.project, tab.name, member.name, cwd, command)


def conclude(ctx, tab, member, verdict: safety.Verdict, what: str, cwd: str, scope: safety.Scope, cwd_exact: bool = True,
             shell: bool = True) -> str | None:
    """What a verdict leads to, the same for claude's hook and opencode's bridge: a held command goes to the hold list, a
    refusal is audited, a permitted push/deploy closes its hold. Returns what to refuse with, or None to let it run."""
    from . import hold, unattended
    message = None
    if verdict.kind in (safety.REFUSE, safety.HOLD):
        message = verdict.message
        if verdict.kind == safety.HOLD:
            rec = hold.record(ctx.project, ctx.h, tab=tab.name, agent=member.name, command=what, cwd=cwd,
                              reason=verdict.reason, cwd_exact=cwd_exact, category=verdict.category)
            message = hold.refusal(message, rec)
            if getattr(scope.explicit, "unverified", None) and not scope.explicit.granted:
                message += ("\n사용자 글 가운데 창에서 직접 친 것으로 확인되지 않은 글(긴 붙여넣기 등)은 허락의 근거가 아닙니다. "
                            "허락이라면 창에 짧게 다시 써 달라고 알리세요.")
        try:
            unattended.audit(ctx.project, f"safety_{verdict.kind}", agent=member.name, tab=tab.name,
                             reason=verdict.reason, command=what[:500])
        except OSError as e:
            print(f"[hctrl] {member.name} audit: {e}", file=sys.stderr)
    if shell:
        try:
            settle(ctx, tab, member, cwd, what, scope, verdict)
        except Exception as e:  # noqa: BLE001 - the hold stays open for the user; the answer stands
            print(f"[hctrl] {member.name}: 보류 항목 정리 실패 {e}", file=sys.stderr)
    return message


# ================================================================ carry over
def carry_out(ctx, tab, name: str) -> list[dict]:
    """Before orchestrator `name` gets a new conversation: its standing records and the last thing typed into it."""
    from . import ctxlimit
    from .orchestrator import unwrap_pasted
    try:
        rows = _valid(ctx, tab, name)
        talk = ctxlimit.human_messages(ctx, name, whole=True)
        if talk:
            talk = _typed_talk(ctx, tab, name, talk)
        if talk and talk[-1][0] is not None:
            at, text = talk[-1]
            h = _hash(unwrap_pasted(text))
            before, after = SAME_MESSAGE_S
            if not any(r.get("hash") == h and -after <= r["ts"] - at <= before for r in rows):
                rows.append({"ts": at, "source": "carry", "target": None, "hash": h,
                             "text": text if len(text) <= TEXT_MAX else ""})
        return rows if talk is not None else []  # unread: a newer request may be in there
    except Exception:  # noqa: BLE001 - not carried means held
        return []


def carry_in(ctx, tab, name: str, rows: list[dict]) -> None:
    """Bind what `carry_out` took to the new conversation, at the times it was said."""
    if not rows:
        return
    try:
        sid = session_id(ctx, name)
        moved = [{**r, "session": sid} for r in rows]

        def same(r):
            return r["ts"], r.get("hash"), r.get("target")
        taken = {same(r) for r in moved}
        with _lock(ctx.project):
            _write(ctx.project, tab.name, [*(r for r in records(ctx.project, tab.name) if same(r) not in taken), *moved])
    except OSError:
        pass
