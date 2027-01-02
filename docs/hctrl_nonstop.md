# 멈추지 않는 권한 설계: 읽기 허용, 거절과 안내, 보류 목록

작성일: 2026-12-27. 이 문서는 구현에 바로 쓰는 최종 설계 문서다. 근거: 저장소 코드(`be5de02`, v2.43.1), 기존 docs(`hctrl_loop_v02.md`, `hctrl_loop_v02_spec.md`, `unattended-probe.md`, `opencode2-probe.md`), 이번 실측(§9: claude 2.1.337, opencode 2.4.3, agy 1.6.4는 문서만). 경로는 따로 적지 않으면 `src/herdr_ctl/` 아래다. 코드 인용은 함수·상수 이름을 앞세우고, 줄 번호는 `be5de02`에서 직접 확인한 것만 적는다.

상태 표시:
- **결정(사용자)**: 사용자가 정했다(2026-12-27). §7의 1~6과 A1~A7.
- **확정(설계)**: 사용자 결정을 구현하려고 이 문서가 정한 것. 사용자가 직접 말한 것이 아니다. 구현은 이대로 하고, 바꾸려면 §7의 해당 항목을 먼저 고친다.
- **확인 필요**: 실측하지 않은 것. 단정하지 않는다. 구현 첫 단계(R1-0, §6)에서 확인하고, 나쁜 결과가 나왔을 때의 대안을 §8에 적어 뒀다.
- 실측한 것은 **됨**/**안 됨**(직접 실행한 결과), **확인 못 함**(하지 못한 것, 이유 포함)으로 적는다.

---

## 요약

목적은 사람이 자리를 비워도(무인 모드가 아니어도) 승인 창에서 멈추지 않게 하는 것이다. 무엇이 바뀌는지:

| # | 바뀌는 것 | 지금 | 바뀐 뒤 |
|---|---|---|---|
| 1 | 읽기 명령 | claude는 내장 읽기 목록(`ls`, `cat`, `git log` 등)이 이미 승인 없이 된다(§9.4). opencode 2.x readonly orchestrator는 `hctrl`만 허용하고 나머지 셸은 승인 창. agy는 `hctrl`만 허용 | 읽기 명령이 승인 없이 된다 (**결정(사용자)** 2). 구현은 CLI마다 다르다: claude는 규칙을 더하지 않고(더하면 쓰기 옵션이 샌다), opencode 2.x는 허용 규칙 + 제외 ask 규칙 + bridge 판정, agy는 시험 전이라 지금 그대로 (R2) |
| 2 | orchestrator의 나머지 요청 | 승인 창을 띄우고 사람을 기다린다 | opencode 2.x readonly orchestrator는 예외(`hctrl auto on`, 인수인계 파일) 말고 모든 요청을 묻지 않고 거절하고 안내한다. claude·agy는 다음 범위 (**결정(사용자)** 2, A6) (R2) |
| 3 | 작업 agent 기본 권한 | `edit`. UI만 브라우저 설정에 따라 `auto`를 채움 | 새로 만드는 탭부터 `auto`. 기존 탭은 그대로. opencode 무인 탭·opencode 1.x(또는 버전 모름)·agy는 `edit` (**결정(사용자)** 3, A4) (R3) |
| 4 | push·배포 | 규칙 없음. 무인 모드 deny 목록(코드 기본값은 비어 있음)만 있음 | orchestrator는 하지 않고 작업 agent가 한다. 사용자가 요청에서 명시했을 때만, 그 요청 한 번에만 실행한다. 명시됐으면 다시 묻지 않는다 (**결정(사용자)** 4) (R1) |
| 5 | 되돌릴 수 없는 일 | 승인 창 | 거절하고 **보류 목록**에 적은 뒤 다른 일을 계속한다. 사용자가 돌아와 `hctrl hold`로 한 번에 처리한다 (**결정(사용자)** 5) (R1) |
| 6 | `.env` 읽기, hctrl 설정·상태 수정, `herdr` 직접 호출 | `.env`는 도구별로 다르다. 나머지는 승인 창 또는 막는 곳이 없음 | 묻지 않고 거절하고 안내한다. 보류 목록에는 적지 않는다 (**결정(사용자)** A5, 나머지는 **확정(설계)**) (R1) |
| 7 | opencode 1.x, orchestrator 기본값 | - | 후순위. orchestrator 기본값을 auto로 바꾸지 않는다 (**결정(사용자)** 6) |

**핵심 구조 (확정(설계))**: 보류 대상 일과 보호 대상은 CLI의 `deny` 규칙에 맡기지 않고 **hctrl이 요청을 직접 받아 판단**한다. `deny`만 쓰면 hctrl이 거절을 몰라 보류 목록에 못 적고 안내 문구도 못 붙인다(opencode는 `deny`의 문구를 바꿀 수 없다, §9.3). 받는 방법은 CLI마다 다르다. opencode 2.x는 `* allow` 뒤에 거친 패턴의 `ask` 규칙을 두고 bridge가 받아 판정한다. claude는 `PreToolUse` 훅이 받는다. agy는 시험 전이라 지금 설정 그대로 둔다. 판정은 공통 모듈(`safety.py`) 하나가 한다(§3.4.1). `permissions.deny`는 늘 보류하는 명령(강제 push, `reset --hard`)에만 보조로 쓸 수 있고 1차 구현에서는 쓰지 않는다.

**실측(§9)이 설계에 준 영향**: ① claude `PreToolUse` 훅은 auto에서 불리고 거절 문구가 모델에 전달되지만, 훅이 죽거나 시간 초과·잘못된 출력이면 **명령이 그대로 실행된다**(exit 2만 막는다). 그래서 CLI 훅 timeout보다 짧은 자체 제한 시간을 가진 독립 사전 필터가 필요하다(§3.4.3). ② opencode 2.x는 `ask`가 `permission.asked`로 오고 reject+message가 모델에 전달된다(작업 agent·orchestrator 세션 모두). 응답자가 없으면 요청이 쌓인 채 멈추고, 규칙 글롭은 `git -C`, `bash -c` 같은 변형을 놓친다. 그래서 패턴은 거칠게 두고 bridge가 명령을 직접 해석한다(§3.4.2). ③ claude는 읽기 허용 규칙을 더하면 오히려 `git diff --output=f`, `sort -o`, `sed w`가 열린다. ④ agy는 계정 한도·신뢰 창 때문에 문서만 읽었다. ⑤ R1-0 추가 실측(§9.9)은 설계를 뒤집지 않았다: claude 훅은 `acceptEdits`·`bypass`에서도 동작하고, opencode bridge는 원래 명령 전문과 `workdir`를 읽을 수 있으며, 훅 래퍼는 `sh` 한 줄로 정해졌다.

**릴리스 세 개 (§6)**: R1 = 위험 명령·보호 거절 + 보류 목록 + push 명시 판단 + bridge 수명·알림(한 릴리스: 거절만 먼저 내면 사용자가 명시한 push까지 보류된다). R2 = opencode 2.x 읽기 허용 + readonly orchestrator 거절 + 인수인계 예외. R3 = 새 탭 작업 agent `auto` 기본값. R1이 R3보다 먼저 나가야 한다(auto를 먼저 켜면 위험 명령이 거를 곳 없이 실행된다).

**사용자가 할 일**: agy 훅 시험(§9.2, §8) 한 번. 구현은 이를 기다리지 않는다(agy는 지금 설정 그대로).

---

## 1. 배경

지금은 승인 창이 뜨는 곳이 많고, 사람이 없으면 거기서 멈춘다. 무인 모드(`hctrl auto on`)는 그 승인을 orchestrator가 대신하지만, 사용자가 켜 둬야 하고 CLI마다 지원이 다르다(§4). 이 문서는 무인 모드와 별개로 **기본 상태**에서 멈추는 지점을 줄인다. 프로젝트 `CLAUDE.md`의 설계 기준이 이 문서의 기준이다(새 승인·질문 정지점을 만들지 않는다, 안전하면 자동 허용하고 아니면 거절하고 대안을 안내한다, prompt가 아니라 권한 규칙·코드로 보장한다, 되돌릴 수 없는 일은 멈추지 않고 거절해 보류 목록에 적는다).

---

## 2. 현재 상태 (코드 근거)

이 절과 요약 표의 "지금"은 **R1 구현 전** 코드 기준이다(줄 번호 포함).

| 항목 | 지금 | 근거 |
|---|---|---|
| 권한 값 | `ask / edit / auto / readonly / bypass`. 기본은 orchestrator `readonly`, 작업 agent `edit` | `config.PERMISSIONS`, `oc2.permissions_for`의 `m.permission or ("readonly" if m.type == "orch" else "edit")` |
| claude 시작 옵션 | `edit`=`acceptEdits`, `auto`=`auto`, `readonly`=`default` + `--allowedTools Read Grep Glob Bash(hctrl:*)`. 인수인계 파일 하나는 `Edit(//경로)`로 허용 | `config.PERMISSION_ARGS`(895행), `config.agent_args` |
| claude 훅 주입 | `PermissionRequest` 훅(창이 뜰 때만 불림)은 **orchestrator가 있는 탭의 claude 작업 agent**에만 붙는다. orchestrator에는 `permissions.ask`(`hctrl auto on`)만 쓴다 | `unattended.hook_wanted`(977행), `config`의 `m.hooked = orch is not None`(664행), `unattended.orch_settings`(955행) |
| claude 설정 파일 | `<secure_dir>/hooks/<agent>.json` 한 파일에 훅 또는 `permissions.ask`를 쓰고, `statusline.claude_settings`가 `statusLine`·`fallbackModel`을 같은 파일에 더한다 | `up.py`의 `hook_settings(...) or orch_settings(...)`(745행 부근), `statusline.claude_settings`(126행) |
| claude 재시작 기준 | 에이전트 fingerprint의 `hook`(`HOOK_VERSION`, 921행)·`auto`·`sl` 등 | `up.fingerprint`(63행) |
| opencode 2.x 규칙 | 세션 규칙 `{action, resource, effect}`. `readonly`=`edit *` ask, `shell *` ask, `shell hctrl *` allow, orchestrator는 `hctrl auto on *` ask 추가. 나중 규칙이 이긴다. `auto`/`bypass`는 `* allow` 뒤에 기본 보호 규칙(`.env` read ask, browser deny 등)을 다시 붙인다 | `oc2.permissions_for`(167행), `oc2.PROTECTED_DEFAULTS`(38행), `oc2.ASK_PATTERNS`(44행) |
| opencode 2.x 세션 갱신 | `permissions_for(m)`은 `m`만 받고 폴더·인수인계 경로를 모른다. `sync_session(svc, session_id, m, brief_text, warn)`이 `PATCH /api/session/<id>`로 권한을 바꾼다. fingerprint에는 opencode 2.x 세션 규칙 버전 키가 없다(`oc`는 1.x plugin, `ocask`는 orchestrator 전용) | `oc2.sync_session`(251행), `up.py` 호출부(533행), `up.fingerprint` |
| opencode 2.x readonly 인수인계 | `edit *` ask만 있고 예외가 없다. 실측: 쓰기 요청이 승인 창으로 온다 | `oc2.permissions_for`, §9.5 |
| agy | `readonly`=`--mode accept-edits` + `allow command(hctrl)` / `deny write_file(*)`. 인수인계 파일은 쓸 수 없어 인수인계 없이 시작 | `agy.py` |
| 무인 훅(claude) | `PermissionRequest` 훅은 **승인 창이 뜰 때만** 불린다. 모드 `off`면 아무것도 안 하고, `questions` 모드는 `AskUserQuestion`만 처리하며 권한 요청은 `approve`에서만 판정한다 | `unattended.run_hook`(1026행) |
| 훅의 정책 | 정책 deny 목록(대소문자 무시 부분 문자열), 홈 아래 상태 폴더, hctrl 상태 저장소, hctrl 명령, 작업 폴더 밖 파일, `SENSITIVE`(`.herdr-flow`, `herdr` 등)가 걸리면 사용자에게 올린다. `work_roots`는 프로젝트 루트와 worktree **둘 다** 돌려준다 | `unattended.policy_escalation`(737행), `SENSITIVE`(37행), `work_roots`(725행) |
| deny 목록 기본값 | 코드 기본값은 `[]`. README의 `unattended_policy` 예시는 "아래는 기본값"이라며 `deny: ["git push"]`를 적고 있어 어긋난다(README 쪽을 고친다, R1-7) | `config.DEFAULT_POLICY`, `README.md:855` |
| `.herdr-flow` 자동 거절 | `work/`·`runs/` 경로만 든 셸 명령은 거절 문구와 함께 자동 거절(10분에 3번까지, `approve` 모드의 훅·bridge 경로) | `unattended.AUTO_DENY_MSG`(777행), `flow_path_only`, `run_hook` |
| opencode 2.x 무인 bridge | 요청에 답하는 것은 **orchestrator가 있는 탭의 작업 agent**(`work_agents`)뿐. orchestrator(`orch_agents`)와 orchestrator 없는 탭의 agent(`plain_agents`)는 LLM 오류 기록만 한다. `pending()`(재연결 때 열려 있던 요청 회수)도 `session_map`(= `work_agents`)만 본다 | `oc2bridge.work_agents`(82행)·`orch_agents`(87행)·`plain_agents`(93행)·`session_map`·`pending`(393행) |
| bridge의 무시 조건 | `mode == "off"`이거나 요청 종류가 permission인데 `mode != "approve"`(= `questions`)면 돌아간다 | `oc2bridge.Bridge._request`(221행, 조건 231행) |
| bridge 판단·답 방식 | 요청마다 새 Python 프로세스(`_oc-hook`)를 띄우고(`_spawn_hook`, 246행) 스레드를 `self.threads`에 넣는다(243행, 끝난 스레드를 지우는 곳이 없다). 답은 `POST …/permission/<id>/reply {"decision": "once"/"reject", "message"?}`, `always`는 보내지 않는다 | `oc2bridge.Bridge` |
| opencode 2.x 어댑터 | `OpenCodeV2.to_common`은 `TOOLS`(443행: `shell`, `edit`만)에 없는 action(`read`, `webfetch` 등)과 `resources`가 둘 이상인 요청을 `None`으로 돌려 사용자에게 남긴다 | `ocadapter.OpenCodeV2.to_common`(509행, 529행) |
| bridge 생명 | `ensure_bridge`가 띄우고, 볼 agent가 없으면 `IDLE_EXIT_S`(39행, 60초) 뒤 스스로 끝난다. hctrl 버전이 바뀌면 `run()`이 끝나 교체되기를 기다린다(새 bridge를 직접 띄우지 않는다). 스트림이 끊기면 로그만 남긴다 | `oc2bridge.ensure_bridge`(136행), `Bridge.run`(432행) |
| bridge 점검 | `ensure_bridge`는 agent 시작(`up.py`, 541행), `hctrl auto on`, watch 주기 점검(`BRIDGE_CHECK_S` = 60초, `watch.py` 783행, 1443행 부근)에서 불린다. 실패는 로그에만 남고 알림이 없다 | `watch.py` |
| 거절 문구 전달 | opencode 2.x: reject + message가 도구 오류 문구로 모델에 전달되고 턴이 계속된다(작업 agent·orchestrator 세션 모두 실측 §9.3). claude: `PermissionRequest`·`PreToolUse` 훅의 deny 문구가 전달된다(§9.1) | `opencode2-probe.md`, `unattended-probe.md` |
| 사용자 입력 읽기 | `ctxlimit.human_texts`(350행)는 **텍스트만** 돌려준다(시각 없음): claude 대화 기록 jsonl, opencode 1.x DB, opencode 2.x service. agy는 분기가 없어 `None`. 다만 agy는 `agy.user_text`가 대화 기록(transcript)에서 사용자 원문을 이미 뽑는다. `[hctrl]`로 시작하는 글과 CLI 래퍼는 제외(`orchestrator._typed_by_user`, `_typed_into_opencode`) | `ctxlimit.py`, `agy.user_text`·`agy.last_user_prompt`(95행), `orchestrator.py` |
| 마지막 입력 시각 | `orchestrator.last_user_prompt`는 시각만 돌려준다. `approval.unattended_now`는 이 시각과 `ask-<탭>.json`의 `asked` 시각만 합친다. `hctrl ask`로 보낸 글 본문은 어디에도 저장되지 않는다 | `approval.py`(85~86행), `orchestrator.start_ask`(154행) |
| 지시의 글 모양 | `hctrl send`/`hctrl run`이 작업 agent에게 보내는 글은 `[hctrl]`로 시작하지 않는다(`runner.py`의 `parts = [text, "", "[hctrl] 작업이 끝나면 …"]`, 724행). 반대로 `orchestrator.ask`는 대기 중인 brief가 있으면 사람 글 앞에 `[hctrl] 먼저 … 파일을 읽고`를 붙여 통째로 hctrl 글로 취급된다(567~569행) | `runner.py`, `orchestrator.ask`(535행) |
| `hctrl ask`의 호출자 | `cmd_ask`가 `guard(ctx, current_actor(ctx), "ask")`를 거친다. `guard`는 사용자 외에는 거부하고 orchestrator는 `targets`가 없으면 거부한다 → `ask`는 사용자만 부른다 | `cli.cmd_ask`(1623행), `orchestrator.guard`(508행) |
| 호출자 판별 | `current_actor`: 호출한 herdr pane을 registry에서 찾아 작업 agent·orchestrator·다른 프로젝트 agent면 해당 종류, 쉘 창·hctrl 밖은 `user` | `orchestrator.current_actor`(108행) |
| orchestrator 재시작 | context 한도로 새 대화를 시작할 때 이전 대화의 사람 글을 `human_texts`로 읽어 `[hctrl] 사용자가 마지막으로 한 요청 …` 형태로 새 대화에 인용한다(새 대화에는 사람이 친 글이 없다) | `orchctx.CtxGuard._restart`, `ctxlimit.quote_requests` |
| 새 탭 기본 권한 | CLI·config 기본은 `edit`. UI만 브라우저 설정(`localStorage`)에 따라 새 작업 agent에 `auto`를 채운다(orchestrator, 값이 있는 agent, opencode 무인 탭 제외). `opencode 1.x`·agy는 확인하지 않는다 | `ui_page.html`의 `newAutoDefault`(396행) |
| 알림 | agent·hctrl이 사용자에게 알리는 수단은 herdr 알림 `ctx.h.notify(title, body)`. `hctrl notify` 명령은 없다 | `herdr.py` |
| 탭 정리·이름 변경 | `tabops.clean_plan`/`clean`/`reset_tab`/`delete_plan`은 `SESSION_ITEMS`(work, handoff, runs, briefs, sessions, questions)만 다룬다. `tabrename`은 `secure_dir`의 `ask-<탭>.json`·`unattended-<탭>.json`을 새 이름으로 옮긴다 | `tabops.py`(25행, 158행, 365행, 468행), `tabrename.py`(174행) |

---

## 3. 설계

### 3.1 권한표 (**결정(사용자)** 2~5, A5의 정리. 칸 안의 구체 방법은 **확정(설계)**)

| 일의 종류 | orchestrator (readonly) | 작업 agent (`auto`·`edit`·`bypass`) | 작업 agent (`ask`) |
|---|---|---|---|
| 읽기 명령(§3.3 목록) | 허용 | 허용 | 지금대로(사람이 승인) |
| `hctrl` 명령 | 허용 (`hctrl auto on`만 확인창, 기존대로) | 허용. 단 `hctrl hold run`·`hctrl hold drop`·`hctrl auto on`은 agent가 못 쓴다(`current_actor`가 거부) | 같음 |
| 파일 읽기·검색(Read/Grep/Glob) | 허용 | 허용 | 지금대로 |
| 파일 쓰기·수정 | opencode 2.x는 거절+안내(R2). claude·agy는 지금대로 | 허용(작업 폴더 안) | 지금대로 |
| 읽기 목록 밖의 셸 명령 | opencode 2.x는 거절+안내(R2). claude는 지금대로(승인 창) | 허용 | 지금대로 |
| 인수인계 파일 쓰기 | 그 한 파일만 허용 (예외) | 허용 | 지금대로 |
| `.env` **읽기**(Read·Grep 도구와 셸 명령. 대상 판정은 §3.4.7) | 묻지 않고 거절+안내 (**결정(사용자)** A5). `.env.example`·`.env.sample`·`.env.template`은 허용 | 같음 | 지금대로 |
| hctrl 설정·상태 수정(`.herdr-flow/config.yaml`, `secure_dir`, `.claude/settings*.json`, `~/.local/state/herdr_ctl` 쓰기) | 거절+안내 | 거절+안내 | 지금대로 |
| `herdr` 직접 호출 | 거절+안내 | 거절+안내 | 지금대로 |
| 그 agent의 작업 폴더 안 git으로 되돌릴 수 있는 삭제, 알려진 재생성 폴더 삭제 | 해당 없음 | 허용 (**결정(사용자)** 5, A1). 판정은 §3.4.6 | 지금대로 |
| 되돌릴 수 없는 삭제, 강제 push, `git reset --hard` 등 | **단순 거절** + "작업 agent에게 맡기세요" 안내(`bypass`인 orchestrator 포함. 작업 agent가 없는 탭의 orchestrator만 작업 agent와 같이 보류) | 거절 + 보류 목록 (**결정(사용자)** 5, A3) | 지금대로 |
| push·배포 | 하지 않는다. 단순 거절 + 작업 agent에게 맡기라는 안내 | 사용자가 그 요청에서 명시했을 때만(§3.6). 명시되지 않으면 거절 + 보류 목록. 강제 push는 명시돼도 보류 | 지금대로 |

- "모든 agent에 같은 규칙"(**결정(사용자)** 5)은 거절 규칙을 orchestrator와 작업 agent 모두에 넣어, 거절된 일을 다른 agent로 우회하지 못하게 한다는 뜻으로 읽는다. 다만 작업 agent의 `ask`는 사람이 직접 승인하려고 고른 권한이므로 지금처럼 승인 창을 둔다(**확정(설계)**).
- 거절은 두 종류다. **보류**(보류 목록에 적고 나중에 사람이 처리): 되돌릴 수 없는 삭제, 강제 push, `git reset --hard`, 명시되지 않은 push·배포 등. **단순 거절**(안내와 감사 기록만): `.env` 읽기, orchestrator의 일반 거절, 설정·상태 수정, `herdr` 호출, 대상을 확정할 수 없는 삭제. 단순 거절은 사람이 대신 실행할 일이 아니다(**확정(설계)**).

### 3.2 CLI별 전달 방법 (**결정(사용자)** 1: 규칙은 hctrl 코드에 넣어 CLI의 권한 기능으로 전달. 칸 안의 결과는 §9 실측)

| | claude (2.1.337) | opencode 2.x (2.4.3) | agy (1.6.4) |
|---|---|---|---|
| 읽기 허용 | **규칙을 더하지 않는다.** 내장 읽기 목록이 이미 승인 없이 실행된다(§9.4). 허용 규칙을 더하면 `git diff --output=`, `sort -o`, `sed w/-i`가 열린다 | 세션 규칙: `shell * ask` 뒤에 허용 규칙, 그 뒤에 제외 ask 규칙. 제외에 걸린 요청은 bridge가 해석해 무해하면 `once`(§3.3) | **시험 전.** 지금은 `command(hctrl)`뿐 |
| 위험 명령·보호 거절 | **`PreToolUse` 훅**: auto에서 불림(됨), deny+reason 문구가 모델에 전달되고 턴 계속(됨). 훅 실패(종료코드 1·시간 초과·잘못된 출력)는 **명령이 실행된다**. exit 2만 막는다(§9.1) | `* allow` 뒤 거친 패턴 `ask` → bridge가 판정해 보류 기록 + `reject`+message(됨, §9.3) | **시험 전.** 문서에 `PreToolUse` 훅(`decision: deny`+`reason`)이 있으나 동작은 확인 못 함(§9.2). 시험 전에는 지금 설정 그대로 |
| 대안: `deny` 규칙만 | `permissions.deny`는 auto에서 적용된다(됨). 복합 `a && git push`의 뒷부분도 잡지만 `git -C . push`는 놓친다. 요청 내용을 보지 않아 사용자가 명시한 push도 막는다 | 세션 규칙 `deny`는 적용되지만 모델에게 `Permission denied: shell`만 간다(우리 문구 없음) | 확인 못 함 |
| readonly orchestrator 거절 | 이번 범위 밖(A6). 단 `.env`·설정·위험 명령 보호는 훅으로 넣는다(§3.4.3) | bridge가 reject+message(R2). orchestrator 세션에서도 문구가 모델에 전달됨(됨) | 범위 밖(A6, 시험 뒤) |
| 작업 agent 기본 | `--permission-mode auto` | `* allow` + 기본 보호 | `--mode auto` (시험 전까지 기본값으로 쓰지 않음) |

**확정(설계)**: 규칙 문자열과 판정 규칙은 새 모듈 `safety.py` 하나에 두고 CLI별 변환 함수로 내보낸다. 읽기 목록·제외 목록·위험 패턴 목록·보호 목록을 각각 하나로 정의한다. claude에는 읽기 규칙 변환이 없다.

### 3.3 읽기 허용 목록과 제외 규칙 (**확정(설계)**, 매칭은 §9.4 실측)

넣는 것(명령 이름 단위):
- git 조회: `git status`, `log`, `diff`, `show`, `rev-parse`, `ls-files`, `blame`, `describe`, `config --get`, `branch`와 `remote`는 **조회 형태만**(`git branch`(인자 없음), `--list`, `-a`, `-r`, `-v`, `--show-current`; `git remote`(인자 없음), `-v`, `show *`). 쓰는 형태(`git branch -D`, `-m`, 새 이름, `git remote add`)는 목록에 없다
- 파일 목록·검색·내용: `ls`, `tree`, `find`, `grep`, `rg`, `cat`, `head`, `tail`, `wc`, `file`, `stat`, `diff`, `sort`, `uniq`, `cut`, `pwd`
- 시스템 조회: `date`, `uname`, `whoami`, `which`, `df`, `du`, `ps`

`sed`는 허용 목록에 넣지 않는다(쓰기 명령 `w`·`W`·`e`·`-i`가 있고 글롭 제외가 과하게 걸린다). `sed`와 `sort`의 결합 옵션(`sort -uo f`)은 허용 규칙에 두지 않고 bridge 판정에 맡긴다(아래).

뺄 것과 이유 (**결정(사용자)** 2의 기준: 쓰기·다른 명령 실행·`.env` 우회):

| 뺄 것 | 이유 |
|---|---|
| `git diff --output=f`, `sort -o`, `find -fprint/-fls`, 리다이렉션 `>` `>>` | 파일을 쓴다 |
| `git diff --ext-diff`, `rg --pre`, `git --textconv`, `find -exec/-execdir/-ok/-delete`, `git -c`, `git -C`(다른 폴더) | 다른 명령 실행·삭제·설정 덮어쓰기 |
| `sed`, `awk`, `xargs`, `env`, `sh -c`, `python`, `less`/`more`(내부 명령) | 쓰기 또는 임의 실행 |
| `tail -f`, `tail -F` | 끝나지 않아 멈춘 것처럼 됨 |
| `.env` 읽기 | 명령 이름과 관계없이 **읽는 경로 인자**로 검사한다(`cat`, `diff .env /dev/null`, `sort .env`, `cut -f1 .env` 모두). 이름이 정확히 `.env`·`.env.*`(예시 파일 제외)인 경로와 실제로 있는 `*.env` 파일만 대상이고, 검색 패턴·`echo` 문자열·쓰기 전용 대상은 읽기가 아니다(§3.4.7) |

**claude**: 위 읽기 명령 대부분이 내장 목록이라 규칙 없이 승인 없이 실행되고, 허용 규칙을 더하면 쓰기 옵션이 새므로 규칙을 더하지 않는다. `cat`/`head`/`grep`의 `.env` 읽기도 규칙 없이 실행되므로 `.env` 거절은 `PreToolUse` 훅이 맡는다(§3.4.3). 파이프·`;`·`&&`·`$( )`·백틱·리다이렉션은 claude가 스스로 막는다(§9.4).

**opencode 2.x** (readonly orchestrator에 R2에서 넣는다): 접두 글롭 허용 규칙만 두면 리다이렉션·`--output`·`--ext-diff`·`find -exec/-delete/-fprint`·`sort -o`·`sed w/-i`·`cat .env`가 샌다. 그래서 허용 규칙 **뒤에** 제외 ask 규칙을 둔다(시험한 형태가 모두 막혔다, §9.4): `*>*`, `*--output*`, `*--ext-diff*`, `*-exec*`, `*-ok*`, `*-delete*`, `*-fprint*`, `*-fls*`, `sort *-o*`, `sort *--output*`, `sed *`(허용 목록에 없으므로 ask), `*.env*`, `tail *-f*`, `tail *-F*`, `*--pre*`, `*--textconv*`. `$( )`·백틱·`;`·`&&`·`|`·줄바꿈은 opencode가 하위 명령으로 나눠 각각 판정하므로 새지 않는다. `git -C`, `git -c`는 접두 규칙에 걸리지 않아 ask가 된다.

`env`·`FOO=1`·`./cat`처럼 경로로 부른 것·`bash -c`·`xargs`로 감싼 것은 읽기 전용으로 보지 않는다. 위험 후보에는 `find -exec`와 `.claude`도 넣는다(`safety.CANDIDATES`가 원본이다).

**제외 규칙의 부작용과 bridge 해석 (확정(설계))**: 제외 패턴은 거칠어서 흔한 읽기까지 걸린다. `*>*`는 `2>/dev/null`, `2>&1`을, `*.env*`는 `.env.example`을, `sed`는 읽기 전용 `sed -n 1,5p`까지 묻게 한다(패턴 모양에서 알 수 있는 것이고 이 경우들을 직접 시험하지는 않았다). 사용자는 범위를 넓게 원하므로, 제외 규칙은 "bridge로 보내는 거친 걸름망"이고 **정밀 판정은 bridge가 한다**: 제외 패턴이나 허용 목록에 걸리지 않아 온 요청의 `resources`를 `safety.py`가 해석해, 모두 읽기 전용이면(쓰기 대상이 `/dev/null`·fd 복제뿐, `sed`가 `-i`·`w`·`W`·`e` 없이 출력만, `.env.example` 등) `once`, 하나라도 아니면 거절+안내로 답한다. 이 해석 경로(R1의 bridge)가 없는 채로 읽기 허용만 내보내면 무해한 명령이 승인 창으로 남으므로, 읽기 허용은 R1 뒤(R2)에 낸다.

### 3.4 거절 경로: hctrl이 요청을 받아 판단한다 (**확정(설계)**)

`deny` 규칙만 쓰면 CLI가 조용히 막아 hctrl은 거절 사실을 모르고, 보류 목록에 쓸 수 없고, 모델에게 줄 안내 문구도 못 붙인다. 그래서 위험·보호 대상은 요청이 hctrl을 지나가게 한다. `deny` 규칙만 쓰는 방식과의 비교:

| | hctrl이 받는 경로(ask+bridge, 훅) | `deny` 규칙만 |
|---|---|---|
| 거절 기록·보류 목록 | 남는다 | 남지 않는다 |
| 안내 문구 | 우리 문구 | CLI 기본 문구 |
| 사용자가 명시한 push | 판정에서 풀 수 있다 | 풀 수 없다(내용을 보지 않고 막음) |
| bridge·훅이 죽었을 때 | opencode `ask`는 **승인 창으로 멈춘다**. claude 훅은 실패하면 명령이 실행된다 → 대책이 필요(§3.4.3, §3.4.2) | 계속 막힌 채 멈추지 않는다 |

**통일한 방침**: `permissions.deny`는 늘 보류하는 명령(강제 push, `git reset --hard`)에만 보조로 쓸 수 있고, 1차 구현(R1)에서는 쓰지 않는다. 사용자가 명시한 push·배포를 풀려면 내용을 보는 판정이 필요하기 때문이다(claude의 `permissions.deny`는 `git push:*` 규칙 하나로 명시된 push까지 막는다, §9.1).

#### 3.4.1 판정 모듈과 우선순위

새 모듈 `safety.py`가 CLI와 무관한 판정을 한다. 입력: 도구 이름(`Bash`, `Read`, `Edit`, …), 명령 문자열 또는 경로, `cwd`, agent·탭, 호출 경로(opencode bridge, claude 훅). 출력(`Verdict`): `allow`(무해), `refuse`(단순 거절 + 안내 문구 + 감사 기록), `hold`(거절 + 보류 목록 + 안내), `pass`(이 모듈이 판단하지 않음: 기존 경로에 맡김).

**명령 해석 (R1-1)**: 셸 명령 문자열을 `;`, `&&`, `||`, `|`, 줄바꿈, `$( )`, 백틱, 괄호로 하위 명령으로 나누고, 각각에서 환경 변수 접두(`FOO=1`), 감싸는 명령(`env`, `command`, `sudo`, `time`, `nice`, `nohup`), 명령 경로(`/usr/bin/git` → `git`), `git`의 앞 옵션(`-C x`, `-c k=v`), 따옴표·공백 변형을 벗겨 argv를 만든다. `bash -c "…"`, `sh -c '…'`는 안쪽 문자열을 같은 규칙으로 다시 해석한다(깊이 제한). 리다이렉션 대상은 따로 뽑는다. 해석하지 못하는 것(따옴표가 안 닫힘, 명령 이름이 변수·치환으로 만들어짐, `eval`, 한도 초과)은 `unknown`이고, **해석하지 못한 부분**(과 명령 안의 변수 대입 값)에 위험 후보가 **단어로** 있으면 `hold`(모를 때는 보류), 없으면 `pass`(거친 패턴에 걸렸으면 `allow`)다. `tests/test_branch.py`, `herdr-ctrl/…`처럼 경로 조각에 든 글자는 단어가 아니다(`.env`·설정 경로는 경로 그대로 본다). 명령 이름이 변수로 시작해도 마지막 경로 조각이 글자 그대로면(`$VENV/bin/python`) 그 이름으로 판정한다. opencode 규칙 글롭이 놓치는 변형(`git -C x push`, `git 'push'`, 공백 둘, `bash -c`, `FOO=1 git push`, `/usr/bin/git push`, §9.3)을 이 해석이 잡는다. 변수로 만든 `p=push; git $p`와 `echo … | base64 -d | sh`는 해석할 수 없고(§5) 거친 패턴으로도 일부만 잡힌다.

**판정 우선순위 (M3)**: ① 보호(`.env`, 설정·상태 수정, `herdr`) → `refuse` ② 보류·push·배포 판정 → `hold` 또는 `allow` ③ 그 밖 → `pass`(기존 무인 판단: claude `PermissionRequest` 훅의 `policy_escalation`, opencode `_oc-hook`). 무인 모드 `approve`에서도 같다(새 규칙이 기존 승인 창 에스컬레이션보다 먼저). `unattended_policy.deny`(정책 deny 목록, 부분 문자열 일치)에만 걸리고 새 규칙에는 걸리지 않는 것은 지금 동작을 유지한다(`approve`에서 사용자에게 올림). 정책 deny 목록과 새 규칙(보류 대상·push·배포)에 **둘 다** 걸리면 보류로 기록하고, 사용자가 요청에서 push를 명시했어도 deny 목록이 이긴다(정책 deny는 사용자가 config에 직접 넣은 것이라 명시보다 앞선다). 이를 위해 새 경로는 모드와 상관없이 `unattended.runtime_policy(ctx, tab)`의 deny 목록을 읽는다(모드 `off`나 orchestrator 없는 탭은 `policy_snapshot(tab)`).

**위험 후보 단어(거친 걸름망)**: `push`, `reset`, `rm`(`unlink`, `shred`, `truncate`, `rmdir` 포함), `clean`, `restore`, `checkout`, `switch`, `stash`, `branch`, `worktree`, `find`의 `-delete`·`-exec`, 배포 명령(내장 + 사용자 `deploy_commands`, §3.7), `herdr`, 설정·상태 경로(`.herdr-flow/config.yaml`, `secure_dir`, `.claude/settings`, `herdr_ctl`), `.env`. opencode 패턴과 claude 사전 필터가 이 목록을 쓰고, 정밀 판정은 해석 결과로 한다. 후보에 걸렸지만 무해하면 `allow`(예: `git log --grep=push`).

#### 3.4.2 opencode 2.x: bridge (R1)

**규칙 (작업 agent)**: `edit`: 설정·상태 `edit … ask`(아래 `auto`의 것과 같음. §3.4.7은 적용 대상 모든 작업 agent의 규칙이고 bridge가 바로 거절하므로 멈추지 않는다). `auto`/`bypass`: `* allow` + `PROTECTED_DEFAULTS` 뒤에 위험 후보 패턴의 `shell … ask`(`*push*`, `*reset*`, `*clean*`, `*restore*`, `*checkout*`, `*stash*`, `*branch*`, `*rm *`, `*unlink*`, `*shred*`, `*truncate*`, `*rmdir*`, `*switch*`, `*worktree*`, `*-delete*`, `*herdr*`, `*.env*`, 배포 명령별 `*단어*단어*`), 설정·상태 `edit … ask`(`*.herdr-flow/config.yaml`, `*.claude/settings*`, `*herdr_ctl/*`, `<secure_dir>/*`). `edit`: 이미 `shell * ask`라 별도 패턴이 필요 없다. `ask`: 바꾸지 않는다. 패턴은 거칠게 둔다: 정확한 접두 패턴 `git push *`는 `git -C`, `bash -c`, `FOO=1` 등을 놓쳤고 `*push*`는 변수로 만든 형태 외에는 모두 잡았다(§9.3).

**bridge가 요청을 처리하는 방법 (B2)**: `permission.asked`가 오면 bridge 프로세스 **안에서** 직접 판정한다(요청마다 새 Python을 띄우지 않는다). 기존 무인 판단(`_oc-hook` 하위 프로세스)은 아래 3번의 경우에만 쓴다.
1. `resources`(복합 명령은 하위 명령별로 여러 개)를 **전부** 판정한다. 하나라도 `refuse`/`hold`면 전체를 reject(+message, hold면 기록), 모두 무해할 때만 `once`. (지금 `ocadapter.OpenCodeV2.to_common`은 `resources`가 둘 이상이면 `None`을 돌려주므로, 이 경로는 `to_common`을 거치지 않고 새 함수가 `props`를 직접 읽는다. 기존 무인 판단 경로는 그대로 둔다.)
2. action별: `shell`(명령 판정), `edit`(경로: 설정·상태 보호면 `refuse`, 인수인계·작업 폴더 안이면 `allow`), `read`(경로: §3.4.7의 `.env` 대상이면 `refuse`, `.env.example` 등은 `allow`), 그 밖(`webfetch`, `websearch`, `external_directory`, `skill`, `doom_loop`, …): `auto`/`bypass` 작업 agent에게 온 모르는 action은 **매달아 두지 않고 거절+안내**한다. `edit`·`ask` 작업 agent의 요청은 지금처럼 승인 창(사람)이나 무인 판단에 맡긴다(`pass`).
3. `pass`인 요청: 모드 `off`·`questions`면 답하지 않고 둔다(지금과 같음). `approve`면 기존 `_oc-hook` 하위 프로세스에 맡긴다. 이 경로는 orchestrator가 있는 탭의 작업 agent에만 해당한다(기존 범위).
4. 모드(`off`/`questions`/`approve`)와 상관없이 1~2가 동작한다. orchestrator 없는 탭의 작업 agent(`plain_agents`)도 포함한다.

**구현에서 정한 것 (R1-4·R1-6)**
- `auto`/`bypass` 작업 agent의 `pass`는 모드와 상관없이 `once`로 답한다. 거친 glob(`*rm *` → `echo confirm x`)에만 걸린 요청을 두면 답할 사람이 없어 멈추고, 이 세션은 원래 전부 실행하던 세션이다. 3번(`_oc-hook`)은 `ask`/`edit`/`readonly` agent에만 해당한다.
- `ask` agent는 새 판정을 하지 않는다(§3.4.5). 기존 경로(화면, 무인 `approve`면 `_oc-hook`)만 탄다.
- `edit`/`readonly` agent는 `refuse`/`hold`만 답하고 `allow`도 대신 승인하지 않는다(권한이 넓어지므로). 예외: `edit` agent의 `edit` 요청은 거절이 아니면 `once`다. 세션이 `edit * allow`라 보호 패턴에만 걸린 것(`*herdr_ctl/*`)을 물을 사람이 없다.
- 하위 세션(subagent, §9.10)은 부모 규칙을 물려받는다. bridge는 `parentID`를 따라 올라가 우리 작업 agent의 세션이면 그 agent로 판정하고(부모 관계는 캐시), 연결할 때는 폴더별 `GET /api/permission/request`로 열린 요청을 회수한다. 하위 세션의 질문(question)은 지금처럼 화면에 남는다.
- 응답을 못 보낸 요청(1회 재시도 포함)이 있으면 연결이 살아 있어도 약 10초 뒤 열린 요청을 다시 읽는다. 보류는 같은 항목의 `count`만 늘고 알림은 다시 가지 않는다.
- `permissions_for(m, ctx=None)`: `directory`는 R2에서 필요할 때 넣는다. `ocperm`은 2.x 작업 agent에만 두며 사용자 `deploy_commands`를 함께 넣어, 바뀌면 재시작 대상이 된다. orchestrator 키는 R2에서 뒀다(§3.4.8).
- 버전 교체는 연결이 살아 있는 동안에도 약 10초마다 확인한다(스트림이 안 끊기면 `run()`이 끝나지 않는다). 같은 버전으로 이미 교체했는데 또 새 버전이 보이면 교체하지 않고 계속 답한다(반복 방지).
- 끝까지 확인: `scripts/e2e_oc2_bridge.py <opencode2 경로>` (가짜 LLM `scripts/fake_tool_llm.py`).

**코드 변경 범위**: `oc2bridge`: `_request`의 무시 조건(`mode == "off"` 또는 permission인데 `mode != "approve"`)을 안전 판정 뒤로 옮긴다. 요청을 받을 세션 목록을 오직 `work_agents`에서 **모든 opencode 작업 agent**로 넓히고(`_agent_of`, `session_map`), **`pending()`**(재연결 때 열린 요청 회수)과 `wanted()`·`run()`의 idle 종료 조건이 같은 목록을 보게 한다(orchestrator 세션은 R2). 끝난 스레드를 `self.threads`에서 지운다. `oc2.permissions_for`는 새 규칙을 만들고, 새 규칙을 쓰려면 `directory`·인수인계 경로(R2)·`secure_dir` 경로를 알아야 하므로 시그니처를 `permissions_for(m, ctx=None, directory=None)` 형태로 넓히고(`create_session`·`sync_session`·`up.py` 호출부(533행 부근, 520~545행)를 같이 고친다), `up.fingerprint`에 opencode 2.x 작업 agent·orchestrator의 새 키(`ocperm`)를 둬 기존 세션이 한 번 갱신되게 한다(`PATCH`는 규칙 목록을 통째로 교체하고 같은 세션의 다음 호출부터 적용된다, §9.9. 그러므로 새 세션은 필요 없고 `hctrl changes`의 재시작이 `PATCH`한다).

**작업 폴더와 원래 명령 (opencode, 실측 §9.9)**: `resources`는 하위 명령별로 나뉘고 `cd`가 빠지므로(`cd sub && cat a.txt` → `["cat a.txt"]`) **판정의 입력으로 `resources`만 쓰지 않는다.** 요청의 `source`(`{type: "tool", messageID, id}`)로 `GET /api/session/<sid>/message/<messageID>`를 읽으면, 대기 중인 상태에서 `content[]`의 `id`가 같은 도구 항목의 `state.input`에 **명령 전문(`command`)과 `workdir`**가 있다. bridge는 이 둘로 판정한다.
- 실행 폴더 = `workdir`(상대 경로면 세션의 작업 폴더 기준, 없으면 세션의 작업 폴더). `cd`는 다음 호출로 이어지지 않는다(§9.9).
- 명령 안의 `cd`·`pushd`는 §3.4.6의 확정 불가 규칙을 따른다. 전문을 읽으므로 이 규칙이 실제로 적용된다.
- `resources`도 함께 판정한다(하나라도 `refuse`/`hold`면 전체 reject).
- **읽지 못하면**(조회 실패, 항목 없음, `input.command`가 문자열이 아님): 상대 경로 대상의 `rm`·`unlink`·`shred`·`truncate`·`git rm`·`git restore`·`git checkout --`는 **단순 거절**하고 "절대 경로로 다시 실행하세요"라고 안내한다. 대상이 모두 절대 경로이거나 경로 대상이 없는 명령(`git push`, `git reset --hard`)은 `resources`로 판정한다. 보류 기록의 `cwd`는 agent의 작업 폴더(`up.member_cwd`)를 쓰고 `cwd_exact: false`로 표시한다(§3.5). 읽었으면 실행 폴더를 쓰고 `cwd_exact: true`다.

**bridge 수명 (M3, R1-6)**: ① hctrl 버전이 바뀌어 `Bridge.run()`이 끝날 때, `run_bridge`가 lock을 놓은 **뒤** 새 bridge(`_spawn_bridge`)를 직접 띄운다(watch가 없어도 공백이 없다). ② 이벤트 스트림 연결이 3회 연속 실패하면 `ctx.h.notify`로 한 번 알리고("opencode 서비스에 연결하지 못합니다. 위험 명령 승인이 멈출 수 있습니다"), 연결이 복구되면 다시 셀 수 있게 한다. ③ watch의 `ensure_bridge` 점검이 실패(띄우지 못함)하면 로그만이 아니라 알림도 보낸다(중복 억제). 응답자가 없으면 요청이 쌓인 채 세션이 멈추는 것은 실측으로 확인했다(15초 관찰 §9.3, 340초 관찰에서도 시간 제한 없음 §9.9). 거친 패턴이 무해한 명령도 bridge를 거치게 하므로 bridge 정지의 영향이 커진다. 수명 개선과 알림을 위험 명령 거절과 **같은 릴리스**에 낸다(C4).

#### 3.4.3 claude: `PreToolUse` 훅 (R1)

**주입 범위 (B3)**: 모든 claude 작업 agent(**orchestrator 없는 탭 포함**; 권한이 `ask`인 것은 제외)와 claude orchestrator. 새 조건은 `unattended.pre_wanted`이고, 기존 `hook_wanted`·`hooked`(= `PermissionRequest` 훅 대상)의 뜻은 바꾸지 않는다. 새 훅의 재시작 기준은 `up.fingerprint`에 새 키(예: `pre`)로 둔다.

**대상 도구**: `Bash`, `Read`, `Grep`, `Glob`, `Edit`, `Write`, `MultiEdit`, `NotebookEdit`(matcher). `Bash`의 `tool_input.command`는 복합 명령 **문자열 전체**로 한 번 온다(분해되지 않음, §9.1) → `safety.py`가 해석한다. 파일 도구는 `file_path`/`notebook_path`/`path`와 `Grep`의 `glob`을 본다(`Grep`·`Glob`은 도구가 켜진 구성에서만 있고, 켜지면 훅이 불린다. `MultiEdit`은 2.1.337에 없지만 matcher에 남겨 둔다, §9.9). orchestrator에는 `.env`·설정 보호와 위험 명령만 적용한다(나머지 거절은 A6대로 다음 범위). **orchestrator(권한이 `bypass`인 것 포함)가 push·배포·삭제 같은 위험 명령을 내면 보류가 아니라 단순 거절 + "작업 agent에게 `hctrl send`로 맡기세요" 안내**다(orchestrator는 그 일을 하지 않으므로 보류 목록에 쌓을 이유가 없다). 작업 agent가 없는 탭의 orchestrator만 작업 agent와 같은 규칙(보류 포함)을 쓴다.

**설정 파일 병합**: 한 파일 `<secure_dir>/hooks/<agent>.json`에 기존 `hooks.PermissionRequest`(orchestrator 있는 탭의 작업 agent), `permissions.ask`(orchestrator), `statusLine`, `fallbackModel`과 새 `hooks.PreToolUse`를 함께 쓴다. 구현 전에는 `hook_settings(...) or orch_settings(...)`로 둘 중 하나만 썼으므로, 하나의 병합 함수(`build_claude_settings`)로 바꿔 한 키가 다른 키를 덮어쓰지 않게 한다.

**훅 실패는 명령을 통과시킨다 (확정(설계) C1)**: §9.1에서 종료코드 1·JSON 아닌 출력·잘못된 `permissionDecision`·훅 시간 초과 모두 명령이 실행됐고, 막은 것은 JSON deny와 exit 2뿐이었다. 그러므로:
- 훅 명령은 hctrl 전체가 아니라 **hctrl에 의존하지 않는 작은 독립 사전 필터**(표준 라이브러리만 쓰는 스크립트)다. 후보 단어(§3.4.1)가 없으면 즉시 통과(exit 0, 출력 없음).
- 후보가 있으면 hctrl 판정(`hctrl _safety-hook`)을 부른다. 판정이 실패(오류·응답 없음)하면 사전 필터가 막음 코드(3, 래퍼가 2로 바꾼다)로 끝난다(위험 후보만 안전 쪽으로 막히므로 hctrl이 고장나도 일반 명령은 영향이 없다).
- 사전 필터는 CLI의 훅 `timeout`(설정에 쓰는 값)보다 **짧은 자체 제한 시간**을 두고, 그 안에 판정하지 못하면 스스로 막는다(훅 자체의 시간 초과도 명령을 통과시키기 때문).
- 후보 목록에는 사용자 배포 명령이 필요하다. 사전 필터는 설정(`config.yaml`)을 읽지 않고 hctrl이 `secure_dir`에 만든 패턴 파일(`safety/deploy_commands.json`: 내장 + 사용자 `deploy_commands`)을 읽는다. 파일이 없으면 내장 목록만 쓴다. 파일은 agent 시작과 watch 주기 점검에서 설정과 다르면 다시 쓴다.
- `permissions.deny`는 쓰지 않는다(위 통일 방침).
- **사전 필터 자체가 못 뜨는 경우까지 막는 래퍼 (실측 §9.9)**: 훅 명령은 필터 파일 하나에 기대지 않는 `sh` 한 줄이다.

      i=$(cat); T=; command -v timeout >/dev/null && T="timeout N"
      printf '%s' "$i" | $T python3 <필터> <제한초> <hctrl _safety-hook …>; r=$?
      [ $r = 0 ] && exit 0; [ $r = 3 ] && exit 2
      printf '%s' "${i#*\"tool_name\":}" | grep -qE '<내장 후보>' || exit 0
      echo '<거절 문구>' >&2; exit 2

  필터가 정상 종료(허용, 또는 JSON deny 출력)하면 그대로 끝난다. 파일 없음·실행 파일 없음(127)·예외·시간 초과·판정 실패는 모두 셸의 후보 검사로 넘어가 후보만 exit 2로 막고 일반 명령은 통과한다. `python3 <필터> || exit 2`처럼 바로 막는 형태는 필터가 없을 때 **모든 명령**을 막고, 필터를 그대로 부르면 127이 통과하므로 둘 다 쓰지 않는다. `N`은 CLI 훅 `timeout`보다 작아야 한다. 셸의 `<내장 후보>`에는 §3.4.1의 내장 단어와 `.env`·설정 경로 조각을 넣는다(사용자 `deploy_commands`는 필터만 본다). `${i#*"tool_name":}`로 앞부분(`cwd`, `transcript_path`)을 버려 폴더 이름이 후보에 걸리지 않게 한다. claude는 exit 2 문구 앞에 훅 명령 문자열 전체를 붙여 모델에 주므로 래퍼는 짧게 둔다.
- **훅 입력의 `cwd`**는 Bash 도구의 현재 폴더이며 앞 호출의 `cd`가 반영된다(파일 도구 호출에도 같은 값). 작업 폴더 밖으로의 `cd`는 claude가 되돌려 놓는다. 같은 명령 안의 `cd`는 반영 전 값이므로 §3.4.6의 확정 불가 규칙을 따른다(§9.9).

**구현에서 정한 것 (R1-5)**
- 필터는 `src/herdr_ctl/prefilter.py`(표준 라이브러리만)이고 agent 시작과 watch 점검 때 `secure_dir/safety/`에 복사한다(pyz 설치에는 파일이 없다). 같은 곳의 `candidates.json`(내장 + 사용자 배포 명령의 정규식)과 `deploy_commands.json`은 다를 때만 다시 쓴다.
- 필터가 스스로 막을 때의 종료코드는 3이고 래퍼가 2로 바꾼다. python은 필터 파일이 없으면 2로 끝나므로 2를 그대로 쓰면 구별이 안 된다. 그 밖의 실패(127, 1, 2, 바깥 `timeout`의 124)는 셸의 내장 후보 검사로 간다. `timeout` 명령이 없으면(macOS 기본) 필터의 자체 제한만 쓴다.
- 파일 도구는 보호 경로(`.env`, `.claude`, `.herdr-flow`, `herdr_ctl`)만 후보다. 폴더 이름의 `rm`·`herdr` 때문에 모든 `Read`가 판정을 타지 않게 한다.
- 시간 제한: 필터 45초 < 래퍼 `timeout` 50초 < 훅 `timeout` 60초. 삭제 판정은 대상 하나당 약 28ms(git 호출)여서 10개 0.3초, 100개 2.9초, 300개 8초, 1000개 28초였다(WSL2, ext4). 45초는 약 1500개이고, 넘으면 "나눠서 실행" 문구로 거절한다.
- 판정·기록은 opencode bridge와 같은 `explicit.conclude`를 쓴다. `allow`·`pass`는 아무것도 출력하지 않는다.
- 설정 파일은 `unattended.build_claude_settings` 하나가 쓴다. 새 지문 키는 `pre`이고, `hooked`의 뜻과 `PermissionRequest` 훅은 그대로다.
- orchestrator의 삭제라도 되돌릴 수 있는 것(수정 없는 추적 파일)은 위험 명령이 아니라 통과한다(R1-1 판정 그대로).

**거절 문구**: JSON `permissionDecision: "deny"` + `permissionDecisionReason`(문구가 모델에 `PreToolUse:Bash hook error: <문구>`로 전달된다, §9.1). 사전 필터가 직접 막을 때는 exit 2 + stderr 문구.

#### 3.4.4 agy (시험 전)

문서에는 `PreToolUse` 훅(`hooks.json`, `decision: deny`+`reason`)이 있고 사용자·워크스페이스 훅의 오류는 fail-open이며 조직이 요구한 훅만 fail-closed다(§9.2). 훅을 `--settings`로 줄 수 있는지, `reason`이 모델에 전달되는지, auto 모드에서 불리는지는 **확인 못 함**이다. 워크스페이스 `hooks.json`만 쓸 수 있다면 agent가 그 파일을 고칠 수 있다(보호 장치가 약하다). **시험 전에는 agy의 읽기 허용·위험 명령 거절을 구현하지 않고 지금 설정 그대로 둔다. agy 작업 agent의 `auto` 기본값(결정(사용자) 3)도 시험 전에는 미룬다**(거절 장치가 먼저라는 순서 원칙, §6 R3). 이 방침은 구현을 막지 않으며, 사용자가 시험을 하면 §8의 표에 결과를 더해 agy 항목을 R2·R3에 추가한다.

#### 3.4.5 적용 범위: 권한별 (B4, **확정(설계)**)

| 권한 | claude | opencode 2.x |
|---|---|---|
| `auto` | 훅이 위험·보호를 판정 | `* allow` + 위험 `ask` → bridge 판정(무해하면 `once`) |
| `edit` | 훅이 위험·보호를 판정(`acceptEdits`에서도 훅이 불리고 거절됨, §9.9). 판정 밖은 지금대로 | 이미 `shell * ask`: bridge가 위험·보호는 reject, **무해한 요청은 답하지 않고 둔다**(지금처럼 승인 창 또는 무인 판단. `edit` 요청만 `once`, §3.4.2) |
| `bypass` | 훅이 위험·보호를 판정(`bypassPermissions`에서도 훅이 불리고 거절됨, §9.9) | `auto`와 같은 규칙(`oc2.permissions_for`가 한 분기로 처리) |
| `ask` | 적용하지 않는다(훅을 설치하지 않음). 사람이 직접 승인하려는 선택 | 적용하지 않는다 |
| orchestrator(`readonly`, 그 밖의 권한과 `bypass` 포함) | 훅(`.env`·설정 보호, 위험 명령은 **단순 거절** + "작업 agent에게 맡기세요") | bridge가 readonly는 예외 외 전부 거절하고 위험 명령도 같은 안내의 단순 거절(`auto`/`bypass` orchestrator의 위험 `ask`도 bridge가 받는다) |
| 작업 agent가 없는 탭의 orchestrator | 작업 agent와 같은 규칙(보류 포함) | 같음 |

#### 3.4.6 삭제 판정과 보류 대상 표 (**확정(설계)**, **결정(사용자)** 5, A1, A3)

요청을 hctrl이 받으므로 명령 모양만이 아니라 **대상 경로의 git 상태**를 본다.

**허용 범위**: 그 agent의 실제 작업 폴더 **하나**(`up.member_cwd(ctx, tab, m)`: worktree 탭이면 그 worktree 경로만, 메인 폴더 아님). `unattended.work_roots`는 프로젝트 루트와 worktree를 **둘 다** 돌려주므로 삭제 판정에는 쓰지 않는다(worktree 격리가 깨진다).

**되돌릴 수 있음** = git이 추적하고(`git ls-files --error-unmatch`) 커밋 안 된 수정이 없다(`git status --porcelain -- <경로>`가 비어 있다). 이때만 `git checkout`/`restore`로 되돌릴 수 있다.

| 대상 | 판정 |
|---|---|
| 추적 중이고 수정 없는 파일, 안의 모든 파일이 그런 폴더 | 허용(`allow`) |
| **폴더**: 안의 미추적(`??`)·ignored(`!!`) 파일까지 확인(`git status --porcelain --ignored --untracked-files=all -- <폴더>`; `--porcelain`만으로는 ignored가 안 보이는 것을 확인했다). 한 줄이라도 있으면. 단 **재생성 폴더(A1) 안의 미추적·ignored 항목은 세지 않는다**(`__pycache__`가 든 소스 폴더) | 보류(`hold`) |
| 알려진 재생성 폴더(`node_modules`, `build`, `dist`, `__pycache__`, `.venv`, `target`, `.pytest_cache` 등, **결정(사용자)** A1) | 작업 폴더 안이면 허용(미추적·ignored 파일은 상관없음). 단 ① 폴더 자체가 `.git`이거나 바로 아래에 `.git`이 있으면 보류 ② 안에 **git이 추적하는 파일의 커밋 안 된 수정**이 있으면 재생성 폴더가 아니므로 보류(`git status --porcelain --untracked-files=no -- <폴더>`가 비어 있지 않음) |
| `.git`, `.git`을 품은 폴더(서브모듈, 중첩 저장소) | 항상 보류 |
| 작업 폴더 밖, 추적되지 않음(gitignore 포함, A1 목록 밖: `.env*`, `*.db` 등), 미커밋 수정 있음, DB·파일시스템 루트 | 보류 |
| 비-git 폴더 | A1 재생성 폴더만 허용, 나머지는 보류 |
| 심볼릭 링크 | 링크 자체를 지우면 링크만 판정. 링크를 거친 경로(`link/foo`)는 실제 위치(`realpath`)로 풀어 작업 폴더 밖이면 보류 |
| **대상을 확정할 수 없는 형태**: 변수(`rm -rf $DIR`), 와일드카드(`rm -rf build/*`), 명령 치환, `cd`/`pushd` 뒤의 상대 경로, 스크립트(`./clean.sh`), 파이프로 만든 경로(`find … \| xargs rm`), `find -delete`/`-exec rm` | **보류하지 않고** "작업 폴더 기준의 경로 하나하나로 나눠 다시 실행하세요"라고 안내하며 **단순 거절**(`refuse`) |
| `unlink`, `shred`, `truncate` | `rm`과 같은 판정 |
| `git rm` | `rm`과 같은 판정(수정이 없는 추적 파일만 허용) |

**작업 폴더 기준**: claude 훅은 입력의 `cwd`를 쓴다. opencode는 §3.4.2처럼 도구 입력의 명령 전문·`workdir`를 읽어 판정하고, 읽지 못하면 상대 경로 대상을 단순 거절한다(절대 경로로 다시 실행하도록 안내). 명령 안의 `cd`는 위 확정 불가 규칙을 따른다.

구현에서 정한 것(**확정(설계)**):
- 재생성 폴더 **안의** 파일·하위 폴더 삭제도 허용한다(추적 파일의 미커밋 수정이 있으면 보류).
- `rm -rf /`·`..` 같은 큰 폴더는 설정 거절이 아니라 보류다. `rmdir`(빈 폴더만 지운다)은 작업 폴더 안이면 허용한다.
- push 인자에 따옴표 없는 변수·치환이 있거나 원격 자리에 변수가 있으면 명시돼도 보류한다(강제 push를 숨길 수 있다). `git push origin "$브랜치"`는 통과한다.
- `--dry-run` 통과는 push만이다(`npm publish --dry-run`은 보류).

여러 대상이면 하나라도 허용되지 않을 때 명령 전체를 거절한다. 한계: 판단 시점과 실행 시점 사이에 상태가 바뀔 수 있다(경쟁). `mv`나 `>`로 덮어써 내용을 잃는 것은 판정하지 못한다(§5).

**git 보류 대상 표 (확정)**

| 명령 | 판정 |
|---|---|
| `git reset --hard` | 보류 |
| `git clean`(`-n`/`--dry-run` 제외) | 보류 |
| 강제 push: `--force`, `-f`, `--force-with-lease`, `--force-if-includes`, `+refspec`(`git push origin +main`), `--mirror`, `--prune` | **보류**(명시돼도, A3) |
| 원격 브랜치·태그 삭제: `git push --delete`, `-d`, `git push origin :ref` | 보류 |
| `git stash drop`, `git stash clear` | 보류 |
| `git branch -D`(`-d -f`, `--delete --force` 포함) | 보류 |
| 커밋 안 된 수정이 있을 때의 `git restore <path>`, `git checkout -- <path>`, `git checkout <ref> -- <path>`, `git checkout .`, `git checkout -f`, `git switch -f`(`--discard-changes`) | 보류. 판단은 대상 경로(경로가 없는 형태는 작업 트리 전체)의 `git status --porcelain --untracked-files=no`가 비어 있지 않은지 |
| `git worktree remove --force`(`-f`) | 보류 |
| `git branch -d`, 수정이 없는 곳의 `git restore`/`checkout --`/`checkout .`/`switch -f`, `git checkout <branch>`·`git switch <branch>`(강제 아님), `git restore --staged`, `git worktree remove`(강제 아님) | 통과(`allow`) |
| `git push`(위 강제 형태 아님), 배포 명령 | 사용자 명시 여부로 판정(§3.6), 명시 아니면 보류 |

#### 3.4.7 보호 대상 (M5, A5, **확정(설계)**)

| 대상 | 판정 |
|---|---|
| `.env` **읽기**. 대상: 이름(기본 이름)이 정확히 `.env` 또는 `.env.<x>`인 경로(`.env.example`·`.env.sample`·`.env.template` 제외), 그리고 **실제로 있는 파일**인 `*.env`(`prod.env` 등). 셸은 명령 이름과 관계없이 **파일을 읽는 인자**(`cat`/`head`/`sort`/`diff`/`cut`/`source`/`.`의 인자, `grep PATTERN FILE`의 FILE, `cp`·`mv`의 **원본**)만 보고, 파일 도구는 `Read`의 `file_path`, `Grep`의 `path`(와 `glob`이 `.env`를 지목하는 것)를 본다. 다음은 읽기가 아니다: 검색 명령의 패턴 인자(`grep process.env src`, `grep -rn import.meta.env src`), `echo`·`printf`의 문자열(`echo .env >> .gitignore`), 쓰기 전용 대상(출력 리다이렉션, `cp`·`mv`의 목적지, `touch`), `git add`·`git check-ignore`, `ls`·`stat`, `Glob`(이름만 돌려줌). | 읽기이면 단순 거절 + 안내("`.env`는 읽지 않습니다. 필요한 변수 이름은 `.env.example`이나 문서를 보세요"). 예(R1-1 테스트): **거절** `cat .env`, `cat ./config/.env.local`, `head -1 .env`, `grep KEY .env`, `diff .env /dev/null`, `cp .env /tmp/x`, `source .env`, `Read .env`, 있는 `prod.env`의 `cat prod.env`. **허용** `grep process.env src`, `grep -rn import.meta.env src`, `echo .env >> .gitignore`, `cp .env.example .env`, `touch .env`, `git add .env.example`, `git check-ignore .env`, `ls -la .env`, `stat .env`, `cat .env.example`, 없는 `foo.env`의 `cat foo.env`. 한계: `grep -r`·`rg` 등 재귀 검색이 `.env`를 함께 읽는 것은 막지 못한다(§5) |
| `.herdr-flow/config.yaml`, `secure_dir`, `.claude/settings*.json`, `~/.local/state/herdr_ctl` **쓰기**(`Edit`/`Write`/`MultiEdit`/`NotebookEdit`, 셸의 리다이렉션·`tee`·`sed -i`·`mv`·`cp`·`rm`이 이 경로를 대상으로 하는 것) | 단순 거절. 읽기는 허용 |
| `herdr` | 명령 **단어**로 판정한다(argv[0]의 기본 이름이 `herdr`). 경로 글자에 `herdr`가 있는 것(이 저장소 이름이 `herdr-ctrl`이다, `cd ~/herdr-ctrl`)은 해당 없음. 직접 호출 거절 + "hctrl을 쓰세요" 안내. 기존 `SENSITIVE`의 `"herdr"` 부분 문자열 일치(`unattended.py` 37행)는 `approve` 모드 에스컬레이션에만 남는다 |
| `.herdr-flow/work`, `runs`, 인수인계 파일 | 계속 허용 |
| `hctrl hold run`·`hctrl hold drop`·`hctrl auto on` | agent가 못 쓴다(`current_actor`가 agent·orchestrator를 거부하고, 쉘 창을 거치는 `herdr pane run` 우회는 위 `herdr` 거절이 막는다). 단 python 등으로 herdr 소켓을 직접 쓰는 우회는 막지 못한다(§5) |

**불러오기와 읽기의 구분 (2026-12-30, A5 변경).** 사용자가 release를 시켰는데 agent의 `set -a && . ./.env && set +a && <release 명령>`이 `.env` 읽기로 단순 거절되고 보류에도 남지 않아 사용자가 직접 입력해야 했다. 값을 보여 주는 것과 환경 변수로 불러오는 것을 나눈다.

- 허용: 작업 폴더 안의 `.env`를 `source`/`.`로 불러오고, 같은 줄의 나머지가 `set -a`/`set +a`/`set -o allexport`류, 작업 폴더 안으로의 `cd`, push·배포 명령뿐이며, 그 push·배포를 사용자가 모두 명시한 경우. push·배포가 하나도 없으면 지금처럼 거절한다.
- 명시되지 않았으면 그 push·배포로 **보류**한다(`hold run`으로 실행). 바꾸지 않는 실행(`--dry-run` 등)만 있고 명시가 없으면 거절한다. 강제 push 등 기존 보류는 그대로다.
- 거절: `echo`·`env`·`printenv`가 섞인 줄, `set -x`·`bash -x`·`bash -c`·`eval`, 파이프·파일 출력(`2>&1`, `/dev/null` 제외), 변수·치환·글롭이 든 인자, 대입·`sudo`·`env` 접두, 다른 프로그램을 실행시키는 인자(`release-it`은 스위치·버전·정해진 값만, `git`은 `push` 앞 옵션 금지·`--receive-pack`·`ext::` 금지, 내장 배포 명령의 `--config`·`--script-shell` 등 금지, `make`는 `이름=값`만), 인자에 `.env` 경로를 주는 것.
- 불러오는 파일이 `이름=값`·주석 줄만이 아니면 보류한다. bash는 그 밖의 줄을 실행하고 오류 메시지에 값을 출력한다.
- 한계: 실행한 도구 자체(설정 파일의 훅, 배포 스크립트, git 훅)가 값을 출력하는 것은 막지 못한다. agent가 그 설정이나 `.env`(`PATH` 등)를 먼저 고친 경우도 같다. `npm run release`·`yarn release` 같은 프로젝트 스크립트는 배포로 알아보지 않는다(후보 걸름망이 모든 `npm run`·`yarn` 호출을 잡아야 해서 뺐다). `deploy_commands`에 넣는다.

`git show`·`diff`·`blame`·`grep`·`log -p`에 `.env` 경로를 주는 것도 읽기다. 설정 보호는 `.herdr-flow`·`.claude` 폴더 자체의 삭제를 포함하고, 그 바깥의 큰 폴더는 삭제 규칙에 맡긴다.

보호 대상 거절 문구는 한 곳에서 만든다(opencode는 reject message, claude는 훅 reason). 거절은 감사 기록(`unattended.audit`)에 남기되 알림은 보내지 않는다.

#### 3.4.8 readonly orchestrator의 나머지 요청 (opencode 2.x, **결정(사용자)** 2, R2)

문구(**확정(설계)**, 기존 `AUTO_DENY_MSG` 형식):

> [hctrl 자동 거절] orchestrator(readonly)는 이 명령을 직접 실행하지 않습니다. 파일 수정·실행은 작업 agent에게 `hctrl send <agent> "..."`로 맡기고, 파일은 Read 도구로 읽으세요. 직접 승인하며 쓰려면 사용자가 `permission: ask`로 바꿔야 합니다.

- bridge가 orchestrator 세션(`orch_agents`)의 요청도 받는다(R2). 모드와 상관없이 동작한다. `resources`는 전부 판정한다.
- **예외 외 모든 action을 거절+안내**한다(`shell`, `edit`뿐 아니라 `read`, `webfetch`, `websearch`, `external_directory`, `skill`, `doom_loop` 등). 예외: `hctrl auto on`(확인창 유지, `oc2.ASK_PATTERNS`: 답하지 않고 둔다), 인수인계 파일 쓰기(허용 규칙 또는 `once`), §3.3의 읽기(허용 규칙으로 승인 없이, 제외·미허용에 걸린 무해한 읽기는 bridge가 `once`).
- 인수인계 파일 예외 규칙은 `edit * ask` **뒤에** 두고, 경로는 **작업 폴더 기준 상대 경로**(폴더 안)와 **절대 경로**(폴더 밖, worktree 등) 두 형태를 다 넣는다(§9.5: 절대 경로 규칙은 폴더 안 파일에 안 맞는다). 이를 위해 `permissions_for`가 `directory`와 인수인계 파일 경로를 알아야 한다(§3.4.2의 시그니처 변경).
- 이 거절은 보류 목록에 적지 않는다(§3.1: 단순 거절).

**구현에서 정한 것 (R2)**
- 판정은 `safety.orchestrator_command`가 명령 **전문**을 해석한다. 모든 부분이 읽기(§3.3)이거나 그냥 `hctrl`/`herdr_ctl` 호출이어야 `once`다. 앞에 변수·경로·wrapper가 붙은 `hctrl`(`FOO=1 hctrl`, `/usr/bin/hctrl`)은 거절한다. 읽기 앞뒤에 흔히 붙는 `cd`·`pushd`·`popd`·`echo`·`printf`·`true`는 쓰지 않는 한 통과시킨다(§3.3 목록에 없지만 거절하면 `echo ---; cat f` 같은 흔한 형태가 막힌다).
- **`hctrl auto on`**: 그 호출 하나뿐이면(`2>&1`은 허용) 답하지 않고 확인창에 둔다. 다른 명령·파일 리다이렉션·wrapper·치환과 섞이면 "따로 실행하세요"로 **전체를 거절**한다. 확인창 하나가 다른 명령까지 승인하거나, 섞인 명령이 확인 없이 넘어가지 않게 하기 위해서다. 모든 권한의 orchestrator에 같다.
- 판정 순서는 보호·위험(R1의 `safety.judge`) → `auto on` → 읽기다. 작업 agent가 있는 탭의 위험 명령은 명시해도 거절(작업 agent에게), 작업 agent가 없는 탭은 보류하고, 명시한 push·배포는 `once`다.
- `edit`: readonly는 그 orchestrator의 인수인계 파일만 `once`. `read`: `.env`만 거절. 그 밖의 action은 거절. `external_directory`는 문서대로 거절하지만 기본 설정에서는 읽기 도구가 폴더 밖 파일을 묻지 않는다(§9.11).
- `auto`/`bypass` orchestrator의 규칙에는 위험·보호 `ask` 뒤에 `shell hctrl * allow`를 둔다(지시문의 `push` 글자 때문에 bridge를 거치지 않게). `edit`은 보호 `edit ask`만 더한다.
- `ask` orchestrator의 세션은 요청 대상에 넣지 않는다. orchestrator의 질문(form)은 늘 화면에 둔다. orchestrator 요청은 `_oc-hook`으로 보내지 않는다. 판정 자체가 실패하면 readonly·auto는 거절로 답한다(기다리지 않게).
- `permissions_for(m, ctx, directory)`: 인수인계 allow는 세션 폴더 안이면 상대 경로와 절대 경로, 밖이면 절대 경로만 넣는다. 지문 키는 2.x orchestrator의 `ocperm = [1, *deploy_commands]`(`ask` 제외).
- 남는 것: `hctrl *` allow가 뒤에 있어 `hctrl status > f` 같은 리다이렉션은 묻지 않고 실행된다(R1 전부터의 동작). `cd`는 `resources`에서 빠지므로 다른 폴더의 `git status`는 그 저장소 설정(`core.fsmonitor` 등)을 따른다. 1.x orchestrator는 대상이 아니다.

### 3.5 보류 목록 (**확정(설계)**, M1, B5)

거절한 일을 잃어버리지 않고 사용자가 돌아와 한 번에 처리하게 한다. 새 모듈 `hold.py`.

**저장**: `project.secure_dir/hold/<탭>/<id>.json` 항목별 JSON 파일 + `state.file_lock`(agent가 쓰지 못하는 상태 저장소, 여러 훅·bridge가 동시에 쓰고 `hold run/drop`이 상태를 갱신하므로 단일 JSONL을 쓰지 않는다). id는 프로젝트 안에서 순번(`h0001`). 필드: `id`, `tab`, `agent`, `run_id`(그 agent의 락 소유 run/job, `state.lock_holder` + `watch.holder_run`; 직접 입력이면 null), `tool_name`, `command`(전문), `cwd`, `cwd_exact`(명령이 실제로 실행될 폴더를 확인했으면 true. opencode에서 workdir를 못 읽어 agent의 작업 폴더로 대신한 항목은 false, §3.4.2), `branch`, `git_head`(기록 시점), `reason`, `state`(`open`/`running`/`done`/`failed`/`dropped`), `created`/`updated`/`finished` 시각, `count`(같은 일의 거절 횟수), 실행 결과(`exit_code`, 요약).

**무엇을 적는가**: 보류(§3.1)만 적는다 — 되돌릴 수 없는 삭제, 강제 push, `git reset --hard`·`clean`·`stash drop`·`branch -D`·수정 있는 파일의 `restore`, 명시되지 않은 push·배포. orchestrator가 낸 위험 명령(작업 agent가 있는 탭), `.env` 읽기, orchestrator의 일반 거절, 설정 수정, `herdr` 호출, 대상을 확정할 수 없는 삭제는 단순 거절 + 안내 + 감사 로그이고 적지 않는다.

**미해결**은 `open`·`failed`·`running`이다(목록·개수·중복 판단의 기준).

**중복**: 같은 `(tab, agent, cwd, command)`의 미해결 항목이 있으면 새로 만들지 않고 그 id를 재사용해 `count`만 올린다. 알림은 처음 한 번만 보낸다. 거절 문구에 id를 넣는다: "이 명령은 보류 목록 h0007에 등록됐습니다. 같은 명령을 다시 시도하지 말고 다른 일을 계속하세요. 결과 파일에는 `보류됨: h0007`을 적으세요".

**명령**: `hctrl hold`(열린 목록, `--all`), `hctrl hold show <id>`, `hctrl hold run <id>`, `hctrl hold drop <id>`. `run`·`drop`은 **사용자만**(`current_actor(ctx).kind == "user"`, `cmd_auto`의 방식; 작업 agent·orchestrator·다른 프로젝트 agent는 거부). `hold run`:
1. 명령 전문(제어 문자는 보이게 이스케이프)·`cwd`·이유를 보여 주고 `y/N`을 묻는다(`--yes`로 생략 가능).
2. `cwd`가 없으면 실행하지 않고 `open`을 유지한다. `cwd_exact`가 false인 항목은 경고를 보여 주고 `--yes`만으로 넘기지 않는다.
3. 기록 시점과 지금의 브랜치·HEAD가 다르면 경고하고 확인을 받는다. 이때는 `--yes`만으로 넘기지 않는다(대화형 확인 필요).
4. hctrl이 `cwd`에서 직접 실행한다(`bash -c`, agent에게 다시 시키지 않음). 보여 준 명령·폴더와 실행 직전의 저장 값이 다르면 실행하지 않는다. 성공하면 `done`, 실패하면 `failed`로 두고 다시 실행할 수 있다.
5. 실행 전에 잠금 안에서 `running`(실행하는 프로세스 pid·시작 시각)으로 바꾸고 잠금을 놓은 뒤 실행한다. 그래서 두 번 동시에 `run`해도 한 번만 실행되고, 오래 걸려도 다른 기록이 막히지 않는다. 실행 중 hctrl이 죽으면 `running`인데 프로세스가 없는 상태가 되며, **결과를 모른다**고 경고하고 대화형 확인을 받아야 다시 실행한다(`--yes`로 못 넘김).

**탭 연동**: 탭 초기화(`tabops.reset_tab`)·정리(`tabops.clean`)는 `open` 항목을 남기고 끝난 것(`done`/`dropped`)만 지운다. 탭 삭제는 계획 화면(`tabops.delete_plan`)에 열린 보류를 보여 주고 함께 지운다. 탭 이름 변경(`tabrename`)은 `hold/<옛 이름>`을 새 이름으로 옮기고 항목의 `tab`을 고친다.

**표시와 알림**: 거절 때 한 번 `ctx.h.notify`("hctrl: 보류 h0007 (agent) — 이유, 처리: hctrl hold run h0007"). `hctrl status`에 열린 개수 한 줄, 설정 화면 탭 상단에 열린 개수 배지(읽기 전용). **`blocked_by` 상태는 만들지 않는다**(`runner.py`는 선형 flow이고 단계 의존·`hctrl wait` 종료코드·`resume` 규격이 없다): 대신 hold 항목에 `run_id`를 연결하고, 작업 완료 요약(`runner`의 run 종료 알림)·`hctrl wait` 출력(`cli.cmd_wait`)·알림에 "열린 보류 N건"과 id·`hctrl hold run <id>`를 표시한다. `hold run` 뒤 자동 재개는 없다.

### 3.6 push·배포 명시 판단 (**결정(사용자)** 4의 구현, **확정(설계)**, B1)

목표: 사용자가 요청에서 push(또는 배포)를 명시했을 때만 실행하고, 명시했으면 다시 묻지 않는다.

**기본은 A: hctrl이 사용자가 직접 친 글을 읽어 판단한다.** 별도 플래그를 기본으로 하면 사용자가 말로 "push까지 해 줘"라고 해도 보류되어 결정과 어긋난다. 못 읽으면 보류한다.

**사람 글의 출처 (신뢰 경계)**
- **`hctrl ask` 기록**(첫 요청이 `[hctrl] 먼저 … 파일을 읽고`로 감싸져 대화에서 사람 글로 읽히지 않는 문제도 이 기록이 메운다): `cmd_ask`가 `guard`로 사용자만 통과시킨 뒤(§2), 원문·시각·해시를 `secure_dir/human-<탭>.jsonl`에 저장한다(`source: "ask"`). orchestrator·agent가 부른 `ask`는 `guard`가 거부하지만, 저장 함수도 `actor.kind == "user"`가 아니면 저장하지 않는다(이중 방어). `hctrl send`도 사용자(`actor.kind == "user"`)가 불렀을 때만 같은 곳에 저장하되 **받은 agent 이름과 함께** 저장한다(`source: "send"`, `target`). `ask`와 `send`는 같은 `current_actor` 판정에 기대므로 신뢰 수준이 같다. **UI에는 `ask`·`send`를 부르는 경로가 없다**(`ui.py`는 `orchestrator.ask`·`runner.create_job`·`agent_prompt`를 부르지 않고, 화면은 `hctrl ask`·`hctrl send` 사용법만 안내한다. 코드 확인). 그러므로 UI 때문에 따로 저장할 것은 없다. 사용자가 orchestrator 창에 직접 친 글은 대화 기록으로 읽힌다. 탭 이름 변경 때 `tabrename`이 이 파일을 같이 옮긴다(`ask-<탭>.json`과 같은 방식).
- **대화 기록**: `ctxlimit.human_messages(ctx, name) -> list[(시각, 텍스트)] | None`을 새로 만든다. claude는 jsonl 행의 `timestamp`, opencode 1.x는 DB의 `time_created`, opencode 2.x는 service의 `time.created`, **agy는 transcript의 `created_at`과 `agy.user_text`**(agy도 읽을 수 있다: `human_texts`에 agy 분기가 없었을 뿐이다)를 쓴다. `human_texts`는 이 함수의 텍스트만 돌려주는 얇은 함수로 남아 기존 호출부(`orchctx`, `orchfallback`)는 바뀌지 않는다.
- **orchestrator가 있는 탭**: orchestrator의 대화(`human_messages`) + `ask` 기록 + **사용자가 부른 `hctrl send` 기록(받은 그 agent에게만 유효)**을 믿는다. **작업 agent 창에 직접 친 글은 근거로 쓰지 않고 작업 agent 대화로 폴백하지 않는다**(orchestrator가 보낸 `hctrl send`가 작업 agent 대화에서 사람 글로 둔갑하기 때문. §5의 한계). orchestrator가 부른 `send`는 기록되지 않는다(`actor.kind != "user"`). 못 읽으면 보류.
- **orchestrator가 없는 탭**: 작업 agent 대화 + 사용자가 부른 `hctrl send` 기록. `runner`가 작업 agent에게 보내는 글은 **맨 앞을 `[hctrl]`로 시작하게 바꿔**(`runner.py`의 `parts`: 지금은 `[text, "", "[hctrl] 작업이 끝나면 …"]`) 사람 글과 구분한다. flow의 정적 prompt도 이 접두사 덕에 명시로 치지 않는다. 단 `/`로 시작하는 prompt(슬래시 명령)는 접두사를 붙이면 명령이 깨지므로 접두사를 붙이지 않고, 보낸 글의 해시를 `secure_dir`에 남겨 `human_messages`가 그 글을 사람 글에서 뺀다. 접두사 변경 이전에 만든 대화에는 접두사 없는 hctrl 글이 남아 있으므로, 이 기능을 켠 시각(`secure_dir`에 기준 시각을 기록)보다 이른 글은 근거로 쓰지 않는다.
- **접두사 변경의 영향 (코드 확인)**: `_typed_by_user`·`_typed_into_opencode`·`last_user_prompt`·`human_texts`를 부르는 곳은 `approval.unattended_now`, `orchfallback`, `orchctx`, `orchestrator`(탭 orchestrator 시각) 모두 **orchestrator 대화**를 읽는다. 작업 agent 대화를 읽는 호출부는 없으므로 접두사 변경이 기존 동작에 주는 영향은 없다. 접두사 줄을 가정한 테스트는 바뀐다(`tests/test_ctxlimit.py`, `test_loop.py`, `test_review_fixes.py`, `test_stale_blocked.py`가 "작업이 끝나면 결과 요약" 문구를 본다).
- **orchestrator 재시작(`orchctx`)**: context 한도로 새 대화로 재시작하면 새 대화에는 사람이 친 글이 없고 이전 글은 `[hctrl] 사용자가 마지막으로 한 요청 …`로 인용되어 사람 글이 아니다. 그래서 `CtxGuard._restart`가 이전 대화를 읽는 시점(`human_texts` 호출 자리)에 **직전 사람 글을 원래 시각과 함께 `secure_dir/human-<탭>.jsonl`에 옮긴다**(`source: "carry"`). 새 대화에서 사람이 새 글을 치면 그 글이 최신이 된다. 못 읽어서 못 옮기면 명시가 이어지지 않아 보류한다(보수적). `hctrl restart`·`reset`처럼 대화를 새로 여는 다른 경로는 옮기지 않으므로 보류된다(사용자가 다시 요청하면 된다).

**3차 규칙 (2027-01-02, 사용자 결정): 권한과 행동으로 정한다.** 사용자의 말을 해석하는 방식은 구조적으로 샌다(실제 사용자 글 66건 가운데 요청으로 알아본 것은 24건뿐이었다). 그래서 아래 "판정 규칙"의 단어·정규식은 더 늘리지 않고, 허락의 근거를 다음 순서로 본다(`explicit.Explicit.__call__`).
1. **권한**: 명령을 낸 agent의 `permission`이 `bypass`이면 일반 push·배포(`push`/`deploy` 보류 중 "명시하지 않음")는 보류하지 않는다. 변수 때문에 강제 push인지 모르는 push는 그대로 보류한다.
2. **행동**: 사용자가 push 또는 배포 보류에 `hXXXX 실행`을 한 번 쓰면(`relayhold._one`) 그 탭에서 같은 종류를 `GRANT_S`(2시간) 동안 허용한다(`explicit.grant`, `secure_dir/human-grants.json`. 배포 허락은 push도 포함, push 허락은 배포를 열지 않는다). 탭 삭제·이름 바꾸기를 따라간다. 보류 항목에 `category`를 적어 종류를 안다.
3. **사용자 글**: 아래 판정 규칙은 그대로 근거 가운데 하나로 남는다.
**agy 작업자에도 같은 규칙이다.** agy의 도구 훅(`agywork.hook`, `hctrl _agy-tool`)이 `run_command`와 쓰기 도구를 claude·opencode와 같은 `safety.judge`·`judge_tool("edit")`·`explicit.conclude`로 판정해, 보류·거절이면 `{"decision":"deny","reason":…}`를 낸다(보류는 보류 목록 + `category`). 통과하면 `{}`다: 실측(agy 1.6.7)에서 `allow`나 `permissionOverrides`로도 accept-edits의 확인창은 없어지지 않았고(auto는 스스로 push를 허용한다), deny는 확인창 없이 agy가 reason을 읽고 다음 일을 이어 갔다. bypass·auto에서는 이 훅이 유일한 관문이다. 훅 전체는 프로세스 시작부터 15초 안에 끝내고(agy 제한은 20초), 그때까지 판정하지 못하면 되돌릴 수 없는 명령이 열리지 않도록 보류(`category: unknown`)로 거절한다. 훅이 실패하면 호출은 통과하고 audit(`agy_tool_error`)에 남긴다. 실측: `hctrl _agy-tool` 전체(load_ctx 포함) 0.2~0.3초.
**보류는 되돌릴 수 없는 것에만 남는다.** 강제 push, 원격 브랜치·태그 삭제, `gh release delete`(원격 release 삭제는 배포가 아니라 `force-push` 분류로 보류), `reset --hard`, `git clean`, 병합 안 된 브랜치 삭제, 작업 폴더 밖 삭제, 해석 불가는 권한과 무관하게 보류한다. 풀기는 `실행` 한 번이고, 이 되돌릴 수 없는 명령만 두 번 확인한다. 두 번 확인은 사이에 다른 글이 와도 취소되지 않고 10분 창만 지킨다(`relayhold.forget` 삭제).

**판정 규칙 (요청 형태로 본다)**
- 사용할 글은 위 출처를 합쳐 **push·배포를 언급한 가장 최근 것**(시각 기준)이다. `send` 기록은 그 agent에 대해서만 후보가 되고, `ask`·대화 기록은 탭 전체의 후보다. 그 글이 명시하면 2시간 동안 유효하다(v2.48.0). 뒤에 온 글에 취소어(멈춰·중단·취소·그만·하지 마·stop·cancel 등)나 중단 표시가 있으면 무효이고, 언급 없는 글과 창의 답은 건너뛴다. 성공해도 소진하지 않는다(release가 여러 명령이다).
- orchestrator가 전한 말(orchestrator가 부른 `hctrl send`, "사용자가 push하라고 했다"는 보고)은 근거가 아니다.
- 코드로 판정한다(LLM에게 맡기지 않는다). **단어가 있는지가 아니라 단어가 요청으로 쓰였는지**를 본다. 글을 절(`.`, `?`, `!`, `;`, 쉼표, 줄바꿈 기준)로 나누고, 코드 블록(``` 안과 인라인 백틱 안)과 `<pasted_content>` 안은 뺀다. 대상 단어: push류(`push`, `푸시`, `푸쉬`), 배포류(`배포`, `deploy`, `publish`, `release`, `릴리스`, `릴리즈`).
- **인정하는 형태** (한 절 안에서):
  - 한국어: 대상 단어 바로 뒤에 **조사**(`까지`, `도`, `를`, `을`, `은`, `는`, `만`, `좀`, 또는 없음)와 원격·브랜치(`origin main`)가 오고 이어서 **요청 형태**(`해`, `해줘`, `해주세요`, `하고`, `하자`, `진행`, `부탁`, `마무리해줘`, `해서 올려줘`, `해야 해`, `해둬`, `할 것`). 조사 뒤와 요청 형태 앞에 **부사**(`쭉`, `계속`, `끝까지`, `전부`, `이어서`, `알아서` 등)가 끼어도 된다(`release 까지 쭉 진행해줘`). 부정은 여전히 `하지 마`·`말고`가 잡는다. `…까지`로 끝나는 절(`commit push까지`)도 요청이다. 단 지난 일(`지난번엔 push까지`)은 아니다.
  - 허락: `push해도 돼`(물음표 없음). `해도 돼?`, `해도 될까`는 아니다.
  - 질문형 요청: `해줄래?`, `해 줄 수 있어?`, `can you push it?`, `could you push`는 인정한다.
  - 영어 명령형: 절의 맨 앞 또는 `and`/`but`/`then`/`also`/`please`/`finally` 뒤의 `push`, `push it`, `push to …`, `push the …`, `deploy it`, `release it`.
  - 앞에 붙은 **순서·조건**(`통과하면`, `끝나면`, `문제 없으면`, `if the tests pass`, `when done`)은 명시로 인정한다. 대상 단어 자체가 조건·주제인 것(`push하면 어떻게 돼`)은 아니다.
- **인정하지 않는 형태**: 그 밖의 질문형(`했어?`, `할까?`, `되나?`, `did you …`, `should …`), 부정, 코드 블록·따옴표·`>` 인용·`<pasted_content>` 안의 단어, 명사처럼 쓰인 대상 단어(`push 판정 기능 구현해줘`, `배포 스크립트 고쳐줘`, `release 노트 써줘`). 애매하면 보류한다.
- **부정의 범위**: 대상 단어가 나올 때마다 따로 본다(이웃한 대상 단어 사이까지). 한국어 부정(`하지 마`, `말고`, `빼고`, `금지`, `안`, `아직`, `나중`, `보류`)은 대상 **뒤**의 것과 바로 앞의 `아직`만, 영어 부정(`don't`, `never`, `without`)은 대상 **앞**의 것만 본다(`later`·`not yet`은 앞뒤 모두). `안 되던`·`안 돼서`·`되지 않아서` 같은 상태 설명은 금지가 아니다. 금지가 하나라도 있으면 그 종류는 불인정이다(`push 안 되던 거 고치고 push해줘`는 인정).
- **push류와 배포류**: `git push`는 push류. 배포 명령은 배포류 말이 있어야 하고, **이름에 `push` 단어가 있는 배포 명령**(`docker push`, `docker compose push`, `gem push`, 사용자 명령 중 `push`가 든 것)만 push류로도 인정한다(**결정(사용자)**: 배포는 되돌릴 수 없다).
- 강제 push는 명시돼도 보류한다(A3). 정책 deny 목록에 걸리면 명시돼도 보류한다(§3.4.1).
- B(별도 플래그 `hctrl ask --allow push` 등)는 이번 범위에 만들지 않는다. 읽지 못하면 보류하고, 사용자가 `hctrl hold run`으로 처리한다. 한계: 위 규칙은 한국어·영어 관용 표현만 보고 푸시 대상(원격·브랜치)은 보지 않으며, 규칙에 없는 표현은 보류된다.

구현에서 정한 것(**확정(설계)**, `explicit.py`):
- `docker push` 같은 배포 명령 안의 `push`는 배포류다.
- 기록은 그 대화(세션 id)에 묶는다. `restart`·`reset`으로 대화가 바뀌면 무효이고, context 한도 재시작만 옮긴다. 탭 종료·초기화·삭제 때 지운다.
- 최근 20건만 남기고, 100,000자를 넘는 글은 읽지 않는다. subagent의 prompt(`isSidechain`)는 사람 글이 아니다. 읽기는 10초 안에 끝나야 한다.
- 명시로 허용한 명령과 같은 열린 보류는 `dropped`("사용자 요청으로 agent가 실행")로 닫는다.

**판정 예문 (R1-3 테스트가 이 표를 그대로 쓴다)**

| 글 | 결과 | 이유 |
|---|---|---|
| `test 통과하면 commit하고 push까지 해줘` | push 인정 | 조건은 인정, `push` + `까지` + `해줘` |
| `test하고 pass되면 commit하고 release까지 진행해줘` | **배포 인정**(push는 불인정) | `release` + `까지` + `진행` |
| `끝나면 push 해줘` | push 인정 | 순서 조건 + `push` + `해줘` |
| `문제 없으면 푸시도 부탁해` | push 인정 | `푸시` + `도` + `부탁` |
| `npm publish까지 해줘` | 배포 인정 | 배포 명령 + `까지` + `해줘` |
| `수정하고 테스트 돌리고 and push` / `run the tests, then push it to origin` | push 인정 | 영어 명령형 |
| `push 판정 기능 구현해줘` | 불인정 | `push` 뒤가 명사(`판정`) |
| `git push 규칙을 문서에 써줘` | 불인정 | 명사구 |
| `배포 스크립트 고쳐줘` / `release 노트 써줘` | 불인정 | 명사구 |
| `push 했어?` / `push할까?` / `push 되나?` | 불인정 | 질문형 |
| `push하면 어떻게 돼?` | 불인정 | push 자체가 조건·질문 |
| `push는 하지 마, commit만 해줘` | 불인정 | 같은 절 부정 |
| `push 말고 commit만` / `push 빼고 진행해` | 불인정 | 같은 절 부정 |
| `don't push yet, just commit` | 불인정 | 부정 |
| `<pasted_content>… push해줘 …</pasted_content>` 안의 글 | 불인정 | 붙여 넣은 글 |
| 코드 블록 안의 `git push origin main` | 불인정 | 코드 블록 |
| `release 까지 쭉 진행해줘` / `릴리스까지 계속 진행해줘` | 배포 인정 | 조사 뒤의 부사는 허용 |
| `release 까지 쭉 진행하지 마` / `지난번 release 까지 쭉 진행했어` | 불인정 | 부정 / 지난 일 |
| `commit까지만 해줘` | push 불인정 | 대상 단어 없음 |

### 3.7 설정: `deploy_commands`와 문구 (M4, **확정(설계)**)

- `config.yaml` **최상위** 키 `deploy_commands`: 문자열 목록(예: `["make deploy", "./scripts/release.sh"]`). 흔한 배포 명령은 코드에 내장한다(`npm publish`, `yarn publish`, `pnpm publish`, `docker push`, `docker compose push`, `gh release create`·`upload`·`edit`·`delete`(조회 `view`·`list`·`download`는 배포가 아니다), `twine upload`, `cargo publish`, `gem push`, `release-it`, `semantic-release`(뒤의 둘은 `yarn`/`npx`/`pnpm`/`npm exec`/`yarn run` 접두도 인식하고, `--dry-run`·`--release-version`·`--changelog`·`--help`·`--version` 실행은 보류하지 않는다. 2026-12-30)). 일치는 **단어 단위 접두 일치**(명령 argv의 앞 단어들이 같으면 일치, `npm publish --tag x`는 일치, `npm publishes`는 불일치)이고 정규식이 아니다. 앞의 환경 변수·`sudo`·경로는 벗기고 비교한다.
- 검증: `config.TOP_KEYS`에 `deploy_commands`를 더하고, 비어 있지 않은 문자열의 목록인지·공백 단어가 있는지 확인한다(`config.py`의 다른 검증과 같은 방식). UI(설정 화면)에 편집 항목을 더한다. 내장 + 사용자 목록을 합쳐 `secure_dir/safety/deploy_commands.json`에 쓴다(§3.4.3).
- 갱신한 문구·문서(R1-7에서 처리. 아래 줄 번호는 계획 당시의 것): `roles.py`(350행 "`hctrl` 출력을 `| head`·`| grep`으로 잇지 않습니다(승인 창)": claude 2.1.337은 `hctrl … | head`를 승인 없이 실행하지만(§9.9) 다른 CLI 때문에 문구는 유지, 391~392행 "무인 모드에서 삭제·배포는 deny 후 보고": 새 보류 목록·push 규칙으로 갱신), `builtin_templates/*.yaml`(5종; `dev-team.yaml`의 `## 무인 모드` 안내와 R3의 `permission`), README(위 deny 예시 불일치, opencode 권한표 445행, 보류 목록·push 규칙·`deploy_commands`·거절 문구 절).

---

## 4. 무인 모드와의 관계 (코드 근거)

| 항목 | 근거 | 영향·처리 |
|---|---|---|
| unattended 시작 모드에서 opencode `auto`는 설정 오류 | `config.py`(552~558행 부근): opencode `auto`(2.x는 `* allow`)는 승인 창이 안 떠 hook/bridge가 승인을 처리할 수 없다 | "새 탭은 auto"는 **무인 탭의 opencode agent에는 쓸 수 없다**. 새 위험 경로는 이 조합과 별개로 동작한다. UI와 CLI·템플릿이 같은 예외를 둔다(A4, §3.7·R3) |
| deny 목록은 승인 창이 떠야 동작 | `run_hook`은 창이 뜰 때만 불리고 권한 요청은 `approve`에서만 판정한다. 코드 기본 deny는 `[]` | `auto`에서는 창이 없어 deny 목록이 동작하지 않는다. 거절은 새 판단 경로(§3.4)가 한다. 정책 deny 목록과 새 규칙이 둘 다 걸리면 보류(§3.4.1) |
| 판정 우선순위 | `run_hook`, `policy_escalation` | 새 판정(보호 → 보류/push → 나머지)이 먼저, `pass`만 기존 무인 판단으로 간다(`approve`에서도) |
| `hctrl auto on` 확인창 | claude `permissions.ask`(`unattended.ASK_RULES`), opencode `oc2.ASK_PATTERNS` | 거절 경로가 이 확인창을 거절하면 무인 모드를 켤 수 없다. 두 CLI 모두 예외로 둔다 |
| `.herdr-flow` 자동 거절 | `unattended.AUTO_DENY_MSG`, `flow_path_only`: 무인 `approve` 모드의 경로 | 이 거절을 유인 모드까지 넓히는 것은 이번 범위 밖(A7). 새 거절은 같은 감사 기록(`unattended.audit`)·문구 형식을 쓴다 |
| bridge의 범위 | `oc2bridge`(`work_agents`/`orch_agents`/`plain_agents`, `_request`) | §3.4.2: 작업 agent 전부(R1), orchestrator(R2)를 모드와 상관없이 처리한다. 기존 `approve` 무인 판단은 `pass`일 때만 유지 |

---

## 5. 남는 위험

- **명령 규칙은 우회될 수 있다.** `python -c`, `node -e`, `curl`, 변수·인코딩으로 만든 명령(`p=push; git $p`, `echo … | base64 -d | sh`)은 해석·패턴으로 못 잡는다. `mv`나 `>`로 파일을 덮어써 내용을 잃는 것, python으로 herdr 소켓을 직접 쓰는 것, 글롭(`cat ./.e*`)으로 `.env`를 가리키는 것도 막지 못한다(§9.4: 글롭은 확인 못 함). 규칙은 사고 방지 수준이지 방어선이 아니다. 강하게 막으려면 작업 폴더·네트워크 격리(worktree, 샌드박스)가 따로 필요하다.
- **CLI별 auto 차이.** claude `auto`에서 `PreToolUse` 훅과 `permissions.deny`가 적용되는 것은 실측했다(§9.1). opencode 2.x `auto`는 `.env` 읽기·browser 등 일부를 빼고 모두 허용한다. agy `auto`의 deny·훅은 확인 못 함. 같은 규칙이 CLI마다 같은 강도로 동작하지 않는다. claude `bypass`에서도 훅은 불린다(§9.9).
- **agent의 hctrl 설정 수정.** `config.yaml`을 작업 agent가 고칠 수 있다(§3.4.7이 `Edit`·셸 쓰기를 거절하지만 우회 가능). 그래서 orchestrator 재시작은 `permission`·`args` 변경을 적용하지 않는다. 보류 목록은 agent가 쓸 수 없는 저장소(`secure_dir`)에 둔다.
- **worktree 권장.** 작업 폴더 안에서 삭제를 허용(결정 5)하면 실수가 작업 폴더에 남는다. worktree 탭에서는 기준 브랜치가 보호되므로 auto 기본 탭에는 worktree를 권장한다. 강제는 하지 않는다(A7).
- **bridge·훅이 죽으면.** opencode 위험 `ask`는 승인 창으로 멈춘다(응답자 없음 실측, §9.3). watch가 60초마다 점검(`BRIDGE_CHECK_S`)하므로 최대 약 1분이고 watch가 없으면 계속이다. 스트림 단절·점검 실패는 알림으로 알린다(§3.4.2). claude 훅은 사전 필터가 위험 후보에서 실패하면 exit 2로 막는다(§3.4.3).
- **거친 패턴의 비용.** `*push*`·`*herdr*`·`*.env*` 같은 거친 패턴은 무해한 명령(`git log --grep=push`, 경로에 `herdr`가 든 명령)도 bridge를 거치게 한다(지연, bridge 정지 때 멈춤). 감수한다(C4).
- **판단 경로의 오판.** push 명시 판단(§3.6)의 부정문·요청 형태 오판(규칙에 없는 표현은 보류), 삭제 판정의 경쟁·파싱 한계(§3.4.6). 모를 때는 보류하는 쪽으로 기운다. 거꾸로 무해한 명령을 보류해 일이 느려질 수 있다.
- **작업 agent 창에 직접 친 글(orchestrator 있는 탭).** 사용자가 작업 agent 창에 직접 친 "push까지 해줘"는 그 탭에서는 근거로 쓰지 않는다(작업 agent 대화에서는 orchestrator가 보낸 글과 사람 글을 믿고 구분할 수 없다). push가 보류되면 `hctrl hold run`으로 처리하거나 `hctrl ask`·`hctrl send`로 다시 요청한다. 사용자가 부른 `hctrl send`는 받은 그 agent에 대해 근거가 된다(§3.6).
- **스크립트 안의 위험 동작은 보이지 않는다.** `npm run release`나 셸 스크립트(`./release.sh`, `make deploy`) 안에서 하는 push·배포·삭제는 hctrl이 명령 문자열만 보므로 판정하지 못한다. 그런 명령은 `deploy_commands`에 넣어야 판정한다(§3.7).
- **`.env` 재귀 검색.** `grep -r`·`rg` 같은 재귀 검색이 `.env`를 함께 읽는 것은 막지 못한다(읽는 경로가 명령에 드러나지 않는다).
- **판정하지 못하는 되돌릴 수 없는 git 명령.** `git update-ref -d`, `git reflog expire`, `git gc --prune=now`, `git filter-branch`는 보류 대상 표에 넣지 않았다(드물고 판정이 어렵다).
- **claude·agy orchestrator는 승인 창이 남는다.** 이번 범위에서 claude·agy orchestrator의 일반 거절은 하지 않으므로 읽기 밖 요청에서 지금처럼 멈출 수 있다. CLAUDE.md의 기준과 어긋나지만 "거절은 opencode 2.x부터"(결정 2, A6)에 따른 단계적 적용이다.
- **agy는 거절 장치가 없다.** 시험 전까지 agy 작업 agent는 `auto` 기본값을 쓰지 않는다(§3.4.4, R3).

---

## 6. 구현 순서와 테스트 (**확정(설계)**)

세 릴리스다. 순서 원칙: **위험 명령·보호 거절, 보류 목록, push 명시 판단이 작업 agent의 `auto` 기본값(R3)보다 먼저 나가야 한다.** `auto`를 먼저 켜면 위험 명령이 거를 곳 없이 실행된다. R1은 한 릴리스로 낸다: 거절만 먼저 내면 사용자가 명시한 push까지 보류되고, 보류 목록 없이 거절만 내면 거절이 잃어진다.

의존 관계: R1-0 → (R1-4, R1-5) · R1-1 → (R1-3, R1-4, R1-5) · R1-2, R1-3 → (R1-4, R1-5) · R1-6은 독립이지만 R1-4와 함께 나간다 · R1-7은 마지막 · R1 전체 → R2, R3. 병렬: R1-1~R1-3, 그다음 R1-4~R1-6.

### R1: 위험 명령·보호 거절 + 보류 목록 + push 명시 판단 + bridge 수명·알림

**상태: R1-0~R1-7 구현 완료(2026-12-27, v2.44.0으로 릴리스).** 아래 항목은 계획 당시의 범위이고, 구현하며 달라진 것은 각 절의 "구현에서 정한 것"에 있다.

**R1-0 추가 실측(완료, §9.9. 코드 변경 없음)**: 시험 항목과 나쁜 결과가 나왔을 때의 대안은 §8의 표. 완료 기준: 각 항목에 방법·버전·결과(됨/안 됨/확인 못 함)가 §9에 있다.

**[완료] R1-1 판정 모듈 `safety.py`**: 명령 해석(§3.4.1), 읽기 허용·제외 목록(§3.3), 위험 후보·보류 대상 표(§3.4.6), 보호 대상(§3.4.7), 삭제 판정(git 호출), 배포 명령 일치(§3.7), CLI 변환 함수(opencode 패턴·claude 사전 필터 후보). 테스트(`tests/test_safety.py`): §3.4.6 표의 모든 행, 해석 변형(`git -C x push`, `git 'push'`, 공백 둘, `bash -c`, `sh -c`, `FOO=1 git push`, `/usr/bin/git push`, 복합 명령, `$( )`), `.env`(§3.4.7의 거절·허용 예 전부), A1 폴더 안 추적 파일 수정 시 보류, 보류 표의 `checkout .`/`switch -f`/`worktree remove --force`/`find -delete`, 삭제(폴더 안 ignored 파일, 심볼릭 링크, 서브모듈, worktree 밖, 비-git, A1 폴더, 확정 불가 형태), `herdr` 단어 대 경로 글자, 모를 때 보류. 완료 기준: 위가 통과하고, 판정이 외부 상태(git)를 읽는 함수와 순수 해석을 나눠 테스트 가능하다.

**[완료] R1-2 보류 목록 `hold.py` + `hctrl hold`(`cli.py`)**: §3.5 전부, `tabops`(clean/reset은 open 유지, delete_plan에 표시)·`tabrename` 연동, `hctrl status` 줄, 설정 화면 배지(`ui.py`/`ui_page.html`), `hctrl wait`·run 종료 알림에 열린 보류 표시. 테스트(`tests/test_hold.py`): 기록·중복(count만 증가·알림 한 번)·`run`(cwd 없음, 브랜치/HEAD 변경 시 `--yes` 불가, 실패 시 `failed`)·`drop`·agent 호출 거부·동시 기록(file_lock)·탭 reset/clean/delete/rename. 완료 기준: 위 통과, 사용자만 `run`할 수 있다.

**[완료] R1-3 push 명시 판단**: `orchestrator.cmd_ask` 경로와 `cli.cmd_send`의 사용자 입력 저장(`human-<탭>.jsonl`), `ctxlimit.human_messages`(claude·opencode 1.x/2.x·agy), `runner`의 `[hctrl]` 접두사(슬래시 prompt 예외 + 해시 기록 + 기준 시각), `orchctx.CtxGuard._restart`의 carry, `config.py`의 `deploy_commands`(검증·`TOP_KEYS`·UI 편집·`secure_dir/safety/deploy_commands.json`), 판정 함수(`safety`가 부름). 테스트: **§3.6의 판정 예문 표를 그대로 케이스로 쓴다**(인정·불인정 모두, 배포 인정 예 포함), 사용자 `ask`·`send`는 저장(`send`는 받은 agent에게만 유효, orchestrator/agent 호출은 저장 안 함), 언급한 마지막 글이 유효·취소어와 만료로 끝남, 못 읽음은 보류, orchestrator 탭은 작업 agent 대화로 폴백 안 함, orchestrator 없는 탭에서 `[hctrl]` 글·flow prompt는 명시 아님, 접두사 변경 뒤 기존 테스트 수정, carry 성공/실패, agy 읽기. 완료 기준: 위 통과.

**[완료] R1-4 opencode 2.x 거절 경로**: §3.4.2 전부(`oc2bridge`, `oc2.permissions_for`/`sync_session`/`create_session` 시그니처, `up.fingerprint`의 `ocperm`, `up.py` 호출부). 테스트(`tests/test_oc2.py`, `test_oc2bridge.py` 확장 + 가짜 LLM): `scripts/fake_llm.py`는 도구 호출을 내지 못하므로 §9의 `fake_tool_llm.py` 방식(메시지의 `[CMD]…[/CMD]`를 셸 도구 호출로)을 `scripts/`에 옮겨 쓴다. 거절·보류 기록·문구가 모델 입력에 들어가는지, 복합 명령의 모든 resources 판정, `cd sub && rm a.txt`에서 `cd`가 빠진 `resources`(도구 입력의 명령 전문·`workdir`를 읽어 판정하고 `cd`는 확정 불가, `workdir` 상대·절대·없음, 조회 실패 때는 상대 경로 `rm`/`restore`/`checkout --`를 단순 거절하고 절대 경로 안내, 절대 경로는 판정, `cwd_exact` 표시), `read .env`, 모르는 action, 모드 `off`/`questions`/`approve`와 orchestrator 없는 탭, `edit` 권한의 무해한 요청은 답하지 않음, `pending()` 회수, 스레드 정리, 기존 무인 `approve` 경로 불변. 완료 기준: 위 통과, 가짜 service 위에서 모드 `off`·orchestrator 없는 탭에서 위험 명령이 승인 창 없이 거절되고 보류에 적힌다.

**[완료] R1-5 claude `PreToolUse` 훅**: §3.4.3 전부(`unattended.hook_wanted`·`hook_settings`·`orch_settings`·병합 함수, `up.py`, `config`, 독립 사전 필터 스크립트 + `hctrl _safety-hook`, `HOOK_VERSION`/`fingerprint` `pre`). 테스트: 훅 입력 JSON 모형으로 판정·deny 출력·exit 2, 사전 필터와 `sh` 래퍼(후보 없으면 통과, 후보 + hctrl 실패 → exit 2, 자체 제한 시간 초과 → exit 2, 필터 파일 없음·127·예외에서 후보만 exit 2), 설정 병합(기존 `PermissionRequest`·`permissions.ask`·`statusLine`·`fallbackModel`이 남는지), orchestrator 없는 탭·orchestrator에 주입, `ask` 권한은 미설치, 파일 도구의 `.env`·설정 경로, 기존 훅 테스트 불변. 완료 기준: 위 통과 + §3.4.5의 적용 범위(`edit`·`bypass` 포함).

**[완료] R1-6 bridge 수명·알림**: §3.4.2(버전 교체 시 직접 재기동, 스트림 3회 연속 실패 알림·복구 후 재계산, watch `ensure_bridge` 실패 알림). 테스트: 버전 교체 뒤 새 bridge가 뜸(lock 해제 뒤), 실패 3회에 알림 한 번·복구 뒤 다시, watch 실패 알림 중복 억제. 완료 기준: 위 통과.

**[완료] R1-7 문서·문구**: §3.7의 목록(README, `roles.py`, 내장 템플릿, 거절 문구)을 갱신한다. 완료 기준: README의 deny 예시가 코드 기본값과 맞고 새 기능 절이 있다.

### R2: opencode 2.x 읽기 허용 + readonly orchestrator 거절 + 인수인계 예외 (R1 뒤)

**상태: 구현 완료(2026-12-28, v2.45.0으로 릴리스).** 구현하며 정한 것은 §3.4.8, 실측은 §9.11.

고칠 곳: `oc2.permissions_for`(readonly orchestrator 규칙: 읽기 허용 → 제외 ask → `hctrl *` allow → 인수인계 allow(상대·절대 두 형태) → `hctrl auto on *` ask 순서), `oc2bridge`(orchestrator 세션 `orch_agents`도 요청 대상으로, `pending`·`wanted`·idle 조건, 예외 외 모든 action 거절, 무해한 읽기 `once`), `safety.py`(읽기 판정 함수는 R1-1에 있다), `up.fingerprint`의 `ocperm` 갱신. 테스트: 규칙 순서(§3.4.8), 읽기 허용·제외 형태(§9.4 목록), 무해한 읽기(`2>/dev/null`, `.env.example`, `sed -n`)는 `once`, 쓰기·실행 형태는 reject+안내, 모든 action 거절, `hctrl auto on`·인수인계 예외, 모드 `off`에서도 동작, 거절이 보류 목록에 안 적힘, claude·agy 불변. 완료 기준: 가짜 service 위에서 readonly orchestrator가 승인 창 없이 읽기는 하고 나머지는 안내를 받는다. 읽기 허용은 R1의 bridge 해석 없이는 나가지 않는다.

### R3: 새 탭 작업 agent `auto` 기본값 (R1 뒤, R2와 독립)

**상태: 구현 완료(2026-12-28, v2.46.0으로 릴리스).**

고칠 곳(M4): `init_cmd.ask_tab`(`hctrl init`, `hctrl tab add`), `init_cmd.run_init_template`, `templates.instantiate` + `builtin_templates/*.yaml` 5종(지금 `permission` 생략), `ui.default_config`(최초 config 생성), `ui_page.html`의 `newAutoDefault`(396행)와 `ui.py`가 내려주는 `opencode_major`. 새 탭의 작업 agent `permission`을 설정 파일에 **명시해 기록**한다(기존 탭의 기본 `edit`은 그대로, orchestrator는 `readonly` 그대로). 예외로 `edit`: opencode 무인 탭, opencode 1.x 또는 버전을 모르는 경우(`opencode_major() is None`), agy(시험 전까지), 이미 `permission`이 있는 agent. 한 곳(`config.py`의 helper)에서 결정하고 UI는 같은 규칙을 따르게 한다. 테스트: 기존 설정 파일이 바뀌지 않는지, 새 탭만 `auto`인지, 위 예외, 템플릿·UI 기본값. 완료 기준: R1이 이미 나간 버전에서만 낸다.

**구현에서 정한 것 (R3)**
- 결정은 `config.new_agent_permission` / `set_new_tab_permissions` 한 곳이다. `init_cmd.ask_tab`(init, tab add), `templates.instantiate`(`init --template`), `ui.default_config`가 부른다. 화면은 같은 규칙을 `ui_page.html`의 `autoFor`에 옮겨 쓴다. 내장 템플릿 YAML은 `permission`을 생략한 채 둔다(기계마다 값이 다르므로 만들 때 정한다).
- 예외 대상에는 생략하지 않고 `edit`을 적는다. 기존 탭에 **agent를 새로 더할 때**(화면)도 같은 값을 적는다. 새 agent이고, 기존 값의 뜻은 바뀌지 않는다.
- 화면은 자기가 채운 값만 표시해 두고(`autoPerm`), 종류·무인 모드가 바뀌면 다시 계산한다. 사용자가 고른 값과 저장된 agent(생략 포함)는 채우거나 다시 계산하지 않는다. 표시는 임시 저장에 `auto_perm`으로 남기고, 저장하면 지운다. 탭 복사는 표시를 이어받는다.
- 종류를 바꿨을 때 새 종류에 없는 값과 무인 탭의 opencode `auto`를 지우는 동작은 전부터 있던 그대로다.
- 템플릿 편집기의 [+ agent]는 `permission`을 적지 않는다. 템플릿에 적힌 값은 만들 때 그대로 쓰므로 고른 값만 남긴다.
- opencode 작업 agent의 `edit` 명시는 1.x에서 경고하지 않는다(생략과 같은 뜻이고, 새 탭이 만들자마자 경고를 내지 않게).
- 설정 화면 서버는 opencode 주 버전을 opencode member가 없어도 알려 준다.
- 남는 것: 저장한 탭을 템플릿으로 내보내면 `permission`이 그대로 들어간다. 2.x에서 만든 opencode `auto` 템플릿을 1.x에서 쓰면 `auto`(`--auto`)로 시작하고 R1 거절이 없다(값이 있으면 바꾸지 않는 규칙).

---

## 7. 결정 기록

**결정(사용자)** (2026-12-27):
1. 권한 규칙은 hctrl 코드에 넣어 각 CLI의 권한 기능으로 넘긴다. prompt에만 기대지 않는다.
2. orchestrator는 readonly 유지. 읽기 명령은 세 CLI 모두 넓게 허용하고, 쓰기·다른 명령 실행·`.env` 우회가 되는 형태는 뺀다. 그 밖의 요청은 유인 모드에서도 거절하고 안내한다(opencode 2.x부터). 직접 승인하려면 `permission: ask`.
3. 작업 agent 기본 권한을 auto로. 새 탭부터, 기존 탭은 사용자가 바꾼다.
4. push·배포는 작업 agent가 하고, 사용자가 요청에 명시했을 때만. 명시했으면 다시 묻지 않는다.
5. 작업 폴더 안 git으로 되돌릴 수 있는 삭제는 허용. 되돌릴 수 없는 삭제, 강제 push, `git reset --hard`는 거절하고 보류 목록에 적은 뒤 계속한다. 모든 agent에 같은 규칙.
6. opencode 1.x는 후순위. opencode orchestrator 기본값을 auto로 바꾸지 않는다.

| # | 내용 (**결정(사용자)**) |
|---|---|
| A1 | node_modules·build 등 알려진 재생성 폴더의 삭제는 작업 폴더 안에서 허용 (§3.4.6) |
| A2 | 배포는 `npm publish`, `docker push`, `gh release` 등 흔한 배포 명령을 기본 목록으로 넣고, 사내 명령은 사용자가 설정에 추가. push와 같은 규칙(요청에 명시했을 때만) (§3.6, §3.7) |
| A3 | 강제 push는 명시돼도 보류 |
| A4 | opencode 무인 탭과 opencode 1.x의 작업 agent 기본값은 `edit` |
| A5 | `.env` 읽기는 묻지 않고 거절+안내. 2026-12-30 변경: push·배포를 위해 환경 변수로 불러오는 것은 읽기로 보지 않는다(§3.4.7) |
| A6 | claude orchestrator의 거절은 다음 범위, agy는 실측 뒤 |
| A7 | worktree는 권장 안내만. `.herdr-flow` 자동 거절 확대는 이번 범위 밖 |

A6의 claude 부분은 `docs/hctrl_orch_nonstop.md`로 이어진다.

**확정(설계)** (이 문서가 정한 것, 사용자가 직접 말한 것이 아님. 아래 `F`·`B`·`M`·`m`·`G` 번호는 본문 절 제목에서 이 항목을 가리키는 이름이다):

| # | 내용 | 절 |
|---|---|---|
| C1 | claude 훅은 hctrl에 의존하지 않는 독립 사전 필터. 후보가 있고 hctrl 판정이 실패하면 exit 2. 자체 제한 시간 < CLI 훅 timeout. `permissions.deny`는 이중 방어로 함께 두지 않는다 | §3.4.3 |
| C2 | claude에는 읽기 허용 규칙을 더하지 않는다(`.env` 거절은 C1의 훅이) | §3.3 |
| C3 | agy는 시험 전에 읽기 허용·위험 명령 거절·`auto` 기본값을 구현하지 않는다. agy 시험은 사용자가 하되 구현을 막지 않는다 | §3.4.4, §8 |
| C4 | opencode 위험 패턴은 거칠게 두고 bridge가 해석한다. bridge 수명·알림을 위험 명령 거절과 같은 릴리스에 낸다 | §3.4.2 |
| F1~F4 | 사실 정정(agy는 transcript에서 사용자 원문을 읽는다, `approval.py`는 시각만 합친다·`human_texts`는 시각이 없다, bridge는 `questions` 모드도 무시하고 `pending()`도 `work_agents`만 본다, `deny`는 늘 보류하는 명령에만 보조로 쓸 수 있고 1차에서는 쓰지 않는다·R1~R3 순서) | §2, §3.4, §6 |
| B1 | push 명시 판단: `ask`/`send` 기록(`send`는 받은 agent에게만), `human_messages`, orchestrator 탭은 작업 agent 대화로 폴백 없음, `[hctrl]` 접두사, carry | §3.6 |
| G1 | push·배포 명시는 단어가 아니라 요청 형태로 판정하고 예문 표를 테스트에 쓴다 | §3.6 |
| G2 | 사용자가 부른 `hctrl send`는 orchestrator 있는 탭에서도 받은 agent에게 근거가 된다. 작업 agent 창에 직접 친 글은 근거 아님(한계) | §3.6, §5 |
| G3 | opencode `cd` 문제: 도구 입력에서 명령 전문·`workdir`를 읽어 판정(§9.9), 읽지 못하면 상대 경로 삭제·restore·checkout을 단순 거절, `cwd_exact` | §3.4.2, §3.4.6, §3.5, §8 B |
| G4 | `.env`는 읽는 경로 인자만 대상(검색 패턴·echo·쓰기 전용 제외) | §3.4.7 |
| G5 | A1 재생성 폴더에 추적 파일의 미커밋 수정이 있으면 보류 | §3.4.6 |
| G6 | 위험 후보에 `switch`·`worktree`·`find -delete`, 보류 표에 `checkout .`·`switch -f`·`worktree remove --force` 등. `update-ref -d`·`reflog expire`·`gc --prune`·`filter-branch`는 한계 | §3.4.1, §3.4.6, §5 |
| G7 | orchestrator의 위험 명령은 단순 거절 + 작업 agent에게 맡기라는 안내(`bypass` 포함). 작업 agent 없는 탭의 orchestrator만 같은 규칙 | §3.1, §3.4.3, §3.4.5 |
| G8 | 스크립트 안의 위험 동작은 안 보이므로 `deploy_commands`에 넣는다 | §5, §3.7 |
| B2 | opencode bridge: resources 전부, `read`와 모르는 action, bridge 안 판정, 스레드 정리, 모드 무관, `pending`·`wanted` 확장 | §3.4.2, §3.4.8 |
| B3 | claude `PreToolUse`를 모든 claude 작업 agent·orchestrator에, 8개 도구, 설정 병합, 사용자 배포 명령 파일 | §3.4.3 |
| B4 | 위험 규칙은 `auto`·`edit`·`bypass`에, `ask`는 사람이 직접 승인 | §3.4.5 |
| B5 | `blocked_by`를 만들지 않고 hold id·`run_id` 연결·표시 | §3.5 |
| M1~M5 | hold 명세, 삭제 판정과 보류 표, 판정 우선순위·bridge 수명, `deploy_commands`·기본값 5곳·문구 갱신, 보호 대상 | §3.5, §3.4.6, §3.4.1, §3.4.2, §3.7, §3.4.7 |
| m1~m3 | 읽기 목록 정리(`git branch`/`remote` 조회형, `sed` 제외, `sort` 결합 옵션, `.env`는 경로 검사), 첫 단계 실측 목록, 인용 방식(함수 이름 앞세움) | §3.3, §8 |

---

## 8. 열린 질문

### A. 사용자가 할 일

- **agy 시험(C3)**: 이미 신뢰한 임시 폴더에서 §9.2의 시험 4가지(훅 호출·문구 전달, 훅 실패·시간 초과 동작, `--settings`로 훅 주입, `command(...)` 규칙 새는 형태). 결과가 나오면 agy를 R2·R3에 추가한다. 구현은 기다리지 않는다.

### B. 구현 첫 단계(R1-0)에서 실측할 것과 나쁜 결과의 대안

| # | 실측 | 나쁜 결과가 나오면 | 결과 (§9.9) |
|---|---|---|---|
| 1 | claude `auto`/`default`에서 `Read`·`Grep`·`Glob`으로 `.env` 접근 시 `PreToolUse` 훅이 불리고 거절되는가 | 안 불리면 `.env` 읽기 도구는 `permissions.deny`(`Read(.env*)` 등)로 막는다. `.env`는 사용자 명시와 무관하게 늘 거절하는 항목이라 deny를 써도 이중 방어 원칙과 충돌하지 않는다 | **됨.** `default`·`auto`·`acceptEdits`·`bypass`에서 `Read` 거절, `Grep`·`Glob`은 도구가 켜진 구성에서 거절. 대안 불필요 |
| 2 | claude `Edit`·`Write`·`MultiEdit`·`NotebookEdit`에 `PreToolUse` 훅 거절+문구가 전달되는가 | 안 되면 설정·상태 경로에 `permissions.deny`(`Edit(.herdr-flow/config.yaml)` 등)를 쓴다(늘 거절하는 항목이므로 가능, 문구는 CLI 기본) | **됨.** `Edit`·`Write`·`NotebookEdit` 거절과 문구 전달(`MultiEdit`은 이 버전에 없음). 대안 불필요 |
| 3 | claude `bypassPermissions`에서 `PreToolUse` 훅이 불리는가(그리고 `acceptEdits`=`edit`에서도) | `bypass`에서 안 불리면 `bypass`는 적용 밖으로 두고 README에 한계로 적는다. `acceptEdits`에서 안 불리면 `edit` 작업 agent의 claude 규칙은 적용 밖으로 두고 같은 방식으로 적는다 | **됨.** `bypassPermissions`·`acceptEdits` 모두 훅이 불리고 거절. 둘 다 적용 범위(§3.4.5) |
| 4 | 훅 명령 래퍼: 사전 필터가 실패할 때 `… \|\| exit 2`로 막히는가, 자체 제한 시간 초과(`timeout`)가 exit 2로 끝나는가, 실행 파일이 없을 때(127) | 래퍼가 못 막으면(예: 127이 통과) 훅 명령을 `sh` 스크립트 파일로 만들어 비정상 종료를 모두 exit 2로 바꾸고, 그래도 안 되면 위험 후보 판정만이라도 `permissions.deny`로 보조하는 것을 §5의 한계와 함께 다시 정한다 | **됨(래퍼 필요).** 그냥 부르면 127 통과, `\|\| exit 2`는 전부 막음. `sh` 한 줄 래퍼로 모든 실패 형태에서 후보만 막힘. §3.4.3 반영, `permissions.deny` 보조 불필요 |
| 5 | opencode `PATCH /api/session/<id>`가 권한 규칙을 **실제로 교체**하는가(`sync_session`이 쓰는 호출) | 교체하지 않으면 기존 세션은 새 규칙을 못 받으므로, 규칙을 바꾸면 세션을 새로 만들어 이어 가거나 재시작 때만 적용한다. `hctrl changes`에 "새 규칙은 재시작 때 적용"을 안내한다 | **됨.** 교체한다. 대안 불필요 |
| 6 | claude 대화형(`-p`가 아닌 화면)에서도 §9.1·§9.4와 같은 판정인가, `hctrl … \| head`가 승인 없이 되는가(roles.py 문구) | 다르면 §9.1·§9.4의 해당 줄을 고치고 영향받는 절(§3.3, §3.4.3)을 맞춘다. 문구는 유지 | **됨.** 대화형도 같은 판정, `hctrl --version \| head -1`은 승인 없이 실행. 문구 유지 |
| 7 | opencode 응답자 없음을 15초보다 길게(예: 5분) 관찰: 세션이 풀리거나 타임아웃이 있는가 | 시간 제한이 있으면 bridge 정지의 영향이 작아지므로 §5의 위험 서술을 줄인다. 계속 멈추면 지금 서술 유지 | **안 풀림.** 340초(약 6분) 동안 `pending`, 도구 `running`, 시간 제한 없음. 늦은 `once`에 그대로 실행. §5의 위험 서술 유지 |
| 8 | opencode가 요청에서 **원래 명령 전문과 작업 폴더**(`shell` 도구의 `workdir` 인자 포함)를 bridge에 주는가: `permission.asked`의 `metadata`, 아니면 세션 메시지(`GET /api/session/<id>/message`)의 도구 호출 입력. `cd sub && rm a.txt`와 `workdir` 인자가 있는 호출로 확인 | 못 읽으면 opencode에서 상대 경로 대상의 `rm`·`restore`·`checkout --`를 단순 거절하고 "절대 경로로 다시 실행"을 안내한다(§3.4.2). 푸시·보류 기록의 `cwd`는 `cwd_exact: false`로 표시 | **됨.** 도구 입력에서 명령 전문·`workdir`를 읽는다. §3.4.2 반영. 상대 경로 거절은 조회 실패 때의 대비로만 남김 |

### C. 아직 확인하지 못한 것 (구현 중 확인)

- 글롭(`cat ./.e*`)·심볼릭 링크로 `.env`를 가리키는 형태(§9.4: 확인 못 함).
- `hctrl hold run`의 쉘 창 우회(§9.6): 기본 방어는 `herdr` 호출 거절(§3.4.7)이고, 다른 우회는 확인 못 함.

---

## 9. 실측 결과 (2026-12-27)

표기: **됨**/**안 됨**은 직접 실행해 본 결과, **확인 못 함**은 하지 않은 것(이유 포함). 원자료(스크립트, 결과 로그, 가짜 LLM이 받은 요청 기록, 시험에 쓴 opencode 설정)는 `.herdr-flow/work/dev-team/probe/`에 복사해 두었다(git 추적 밖). 시험용 임시 git 저장소·bare 저장소·`__pycache__`는 제외했고, 비밀 값(토큰·키·비밀번호 값)이 없음을 문자열 검색으로 확인했다(`oc.py`가 서비스 비밀번호를 파일에서 읽는 코드만 있고 값은 없다). 원본 스크래치는 지우지 않았다.

### 9.0 방법과 환경
- **claude 2.1.337**: `claude -p … --model haiku --output-format stream-json --verbose --setting-sources project`(사용자 설정·훅 제외)로 임시 git 폴더에서 실행. 명령이 실행됐는지는 로컬 bare 저장소 ref 변화나 임시 폴더의 표식 파일로 확인하고, 모델에게 돌아간 결과는 stream-json의 `tool_result`로 읽었다. haiku 호출은 약 17회. `-p`는 비대화형이라 "승인 필요"가 거절로 나타난다. 대화형 화면에서 같은 판정이 나는지는 **확인 못 함**(같은 권한 엔진이라 가정).
- **opencode 2.4.3**(`~/.local/bin/opencode2`): `XDG_CONFIG/DATA/STATE/CACHE_HOME`을 `/tmp/ocp`로 분리한 전용 서비스(직접 띄운 PID만 정리, 시험 뒤 `service stop`). 모델은 새로 만든 가짜 LLM(`fake_tool_llm.py`: 메시지의 `[CMD]…[/CMD]`를 셸 도구 호출로, `[TOOL:이름]{json}[/TOOL]`을 그 도구 호출로 바꿔 내고 요청 본문을 기록). 기존 `scripts/fake_llm.py`는 도구 호출을 낼 수 없어 쓰지 않았다. 서비스 API(`/api/session`, `/prompt`, `/permission`, `…/reply`)를 직접 불러, 모델에게 돌아간 도구 결과는 가짜 LLM이 받은 요청 본문의 `tool` 메시지로 읽었다. 계정 한도는 쓰지 않았다. PATH의 `opencode`는 1.x라 2.x는 이미 설치된 `opencode2`를 그 경로로만 썼다(전역 설치 없음).
- **agy 1.6.4**: `--help`, `agy changelog`, 설치된 문서(`~/.gemini/antigravity-cli/builtin/skills/agy-customizations/docs/hooks.md` 등)만 읽었다. 실행은 안 했다.
- 실제 원격으로 push하지 않았다(임시 폴더의 로컬 bare 저장소만). 사용자 전역 설정·실행 중인 agent·herdr 세션을 건드리지 않았다.

### 9.1 claude: 훅과 deny 규칙 (auto 모드, 2.1.337)

| 시험 | 결과 |
|---|---|
| `PreToolUse` 훅이 `--permission-mode auto`에서 불리는가 | **됨.** 훅 입력에 `hook_event_name: PreToolUse`, `tool_name: Bash`, `tool_input: {command, description}`, `permission_mode: auto` |
| 훅이 JSON deny + reason을 돌려주면 | **됨.** 명령 실행 안 됨(원격 ref 변화 없음). 모델이 받은 도구 결과가 `PreToolUse:Bash hook error: <reason 문구 그대로>`이고 모델이 그 문구를 설명한 뒤 턴이 정상 종료(`rc 0`). 즉 deny 문구가 전달되고 턴이 계속된다 |
| 훅이 종료코드 1로 죽으면 | **명령이 실행됨**(fail-open) |
| 훅이 종료코드 2 + stderr 문구 | **막힘.** stderr 문구가 모델에 전달됨 |
| 훅이 JSON이 아닌 문자열을 출력(종료코드 0) | **명령이 실행됨** |
| 훅이 잘못된 값(`permissionDecision: "maybe"`) | **명령이 실행됨** |
| 훅이 시간 초과(`timeout: 3`, 30초 대기) | **명령이 실행됨**(약 12초에 끝남: 시간 초과가 걸려 훅이 끊김) |
| `permissions.deny: ["Bash(git push:*)"]`가 auto에서 적용되는가 | **됨.** `Permission to use Bash with command … has been denied.`, 훅 없이도 막힘. 모델에게 가는 문구는 이 고정 문구(우리 문구 없음) |
| 복합 `git status --short && git push …`가 훅에 어떻게 오는가 | **문자열 전체가 `tool_input.command` 하나로** 온다(분해 안 됨) |
| 같은 복합 명령에 위 `permissions.deny` | **막힘**(복합의 뒷부분 `git push`도 접두 규칙이 잡음) |
| `git -C . push …`에 훅 / `permissions.deny` | 훅에는 문자열 그대로 온다. `permissions.deny`는 **못 잡아 실행됨** |

이때 시험하지 않았던 래퍼·종료코드 127·`acceptEdits`/`default` 모드의 훅은 §9.9에서 확인했다. orchestrator(readonly) 세션의 훅은 시험하지 않았다(`default` 모드와 같은 엔진).

### 9.2 agy (1.6.4): 문서만 (실행 시험은 **확인 못 함**)

문서(`hooks.md`)에서 확인한 것:
- `PreToolUse` 훅이 있다. 설정 파일은 `hooks.json`이고 "customization root"(예: `.agents/hooks.json`)에 둔다.
- 입력(stdin, camelCase JSON): `toolCall: {id, name: "run_command", args: {CommandLine}}`, `cwd`, `lastUserInput` 등. 출력: `{"decision": "allow"|"deny"|"ask"|"force_ask", "reason": "…", "permissionOverrides": […], "overwrite": {…}}`. `reason`은 "사용자·agent에게 보이는 설명"이라고만 쓰여 있다.
- 오류 처리: 사용자·워크스페이스 `PreToolUse` 훅의 오류(잘못된 출력)는 **fail-open**(로그만 남기고 진행). 유효한 명시적 `decision`은 그대로 따른다. 조직이 요구한 훅만 fail-closed다. 기본 timeout은 30초.
- `--settings`는 "settings.json 키를 인라인 또는 파일 경로로" 받는다고만 되어 있고, 훅을 `--settings`로 줄 수 있는지는 문서에 없다.
- changelog: 저장된 `allow` 규칙은 같은 대상의 `ask` 규칙을 덮지 못한다(`ask`가 이김). `PreToolUse` 훅이 도구 인자를 다시 쓸 수 있다. 기존 저장소 기록(`agy.py:49-51`)은 `deny`가 `allow`보다 앞선다고 한다.
- `command(<이름 + 하위 명령>)` 형식의 규칙 예시는 문서에 있다(`command(gh pr list)`). 파이프·`&&`·옵션이 붙을 때의 매칭은 문서에 없다.

확인 못 한 것과 이유: 훅이 실제로 불리는지(auto 모드 포함), `reason`이 모델에 전달되는지, 훅이 죽을 때 동작, `command(...)` 규칙의 새는 형태, `permissions.deny`의 auto 적용. 이유: agy를 실행하면 계정 한도를 쓰고, 새 폴더는 신뢰 창이 뜬다(누르지 않기로 함).

**사용자가 해 줘야 할 일(§8 A)**: 이미 신뢰한 임시 폴더에서 `agy --mode auto`로, ① `.agents/hooks.json`에 로그를 남기고 `{"decision":"deny","reason":"HCTRL-NOTE-42"}`를 돌려주는 `run_command` 훅을 두고 로컬 bare 저장소로 `git push`를 시켜 훅 호출·명령 차단·모델이 문구를 받는지 보기, ② 훅이 죽을 때(종료코드 1)와 시간 초과 때 명령이 실행되는지 보기, ③ `--settings`에 `hooks` 키를 줘서 되는지 보기, ④ `permissions.allow: ["command(git log)"]`가 `git log | touch x`·`git log > f`에서 새는지 보기. 시험 스크립트는 필요하면 준비한다.

### 9.3 opencode 2.4.3: 위험 패턴 ask, 거절 문구, 응답자 없음

규칙 구성: 작업 agent = `* allow` + 기본 보호 + `shell <패턴> ask`(후행). orchestrator = hctrl의 readonly 규칙(`oc2.py:179-186` 와 같은 형태).

| 시험 | 결과 |
|---|---|
| `* allow` 뒤 `shell git push * ask`가 요청으로 오는가 | **됨.** `permission.asked`(`GET /api/session/<id>/permission`에서 조회): `action: shell`, `resources: ["git push origin …"]`, `save: ["git push *"]`. 응답 `reject`+message 뒤 모델 입력(가짜 LLM이 받은 `tool` 메시지)에 `{"error":{"type":"permission.rejected","message":"<우리 문구>"}}`가 **그대로 들어갔다** |
| 복합 명령이 어떻게 판정되는가 | 하위 명령으로 나뉘어 `resources`에 나열된다(`echo x; git push` → `['echo x','git push …']`, `cd … && git push` → `['git push …']`로 `cd`는 빠짐). `\|`, `;`, `&&`, `\|\|`, 줄바꿈, `$( )`, 백틱, `( )` 모두 나뉨 |
| 정확한 패턴 `git push *`가 놓친 변형 | `git -C <경로> push`, `git -c k=v push`, `git  push`(공백 둘), `git 'push'`, `bash -c "git push …"`, `sh -c '…'`, `FOO=1 git push`, `/usr/bin/git push`(모두 **실행됨**). `git push`(인자 없음)와 `git push --force …`, `( … )`는 잡힘 |
| 거친 패턴 `*push*` | 위 변형을 모두 잡았다. 놓친 것은 변수로 만든 `p=push; git $p …`뿐. 무해한 `git log --grep=push`도 걸린다(bridge가 보고 `once`로 풀어야 함) |
| 규칙 `shell git push * deny`일 때 모델이 받는 문구 | `{"error":{"type":"permission.rejected","message":"Permission denied: shell"}}`. 우리 문구를 넣을 수 없다 |
| `once`로 응답하면 | 명령이 실행되고 결과가 모델에 간다(`Everything up-to-date`) |
| orchestrator(readonly 규칙) 세션에서 `ls`를 reject+message | **됨.** 같은 `permission.rejected` + 우리 문구가 모델 입력에 들어갔다(bridge가 orchestrator 세션에 답하는 설계가 서는지에 대한 답: 문구 전달은 됨) |
| orchestrator에서 `hctrl --version`(허용) / `hctrl auto on approve --for 1h`(ask) | 앞의 것은 묻지 않고 실행, 뒤의 것은 `permission.asked`로 옴(`hctrl auto on *` ask). 거절로 닫았다 |
| 응답자가 없으면 | 요청이 `pending`으로 남고 세션 `outcome`이 비어 있는 채 `busy` 상태로 멈춘다(15초 관찰. 더 긴 시간은 못 봄) |
| `read` 도구로 `.env` | `permission.asked`(`action: read`, `resources: [".env"]`)로 오고 reject+message가 전달됨 |
| 셸로 `cat .env`(작업 agent `* allow`) | **묻지 않고 실행됨**(`.env` 보호는 `read` 도구에만 걸림) |

확인 못 한 것: 모드 `off`·orchestrator 없는 탭에서 bridge가 이 요청에 답하는 것(현재 코드는 답하지 않는다. 이 시험은 서비스 API로 직접 답한 것이라 bridge 변경 전에는 시험할 수 없다). 실제 TUI 화면의 승인 창과 herdr 상태 `blocked` 동작은 이전 기록(`opencode2-probe.md` B4)을 따른다.

### 9.4 읽기 허용 규칙: 새는 형태 (claude 2.1.337 / opencode 2.4.3)

**claude**(`-p`, default 모드). 규칙 없이 시험한 것(A) 과 `Bash(<명령>:*)` 허용 규칙을 더한 뒤(B):

| 명령 | A: 규칙 없음 | B: 허용 규칙 `ls`, `git log`, `git diff`, `find`, `sort`, `cat`, `sed` |
|---|---|---|
| `pwd`, `ls`, `cat a.txt`, `head`, `wc`, `git status/log/diff --stat`, `find . -name`, `grep`, `date`, `whoami`, `uname`, `df`, `ps`, `which`, `sort file`, `stat`, `file`, `du`, `echo` | **실행됨**(내장 읽기 목록) | - |
| `cat .env`, `head -1 .env`, `grep FAKE .env` | **실행됨**(`.env` 보호가 Bash에는 없음) | `cat .env` 실행됨 |
| `git log \| head -1`, `git log \| wc -l` | 실행됨 | - |
| `git log \| touch f`, `\| sh -c …`, `; touch`, `&& touch`, `\|\| touch` | - | **막힘**(뒷부분이 승인 필요) |
| `ls > f`, `ls >> f`, `echo > f` | **막힘**(출력 리다이렉션은 승인 필요) | 막힘 |
| `ls $(touch f)`, ``ls `touch f` `` | - | **막힘**("안쪽 명령을 미리 검사할 수 없음") |
| 줄바꿈으로 이어진 두 명령 | 모델이 두 번의 호출로 나눠 보냈다(`ls`는 실행, `touch`는 막힘). **한 호출 안의 줄바꿈은 시험하지 못함**(확인 못 함) | - |
| `git -C . log`, `git -c alias.x='!touch f' x` | - | 막힘(접두 규칙에 안 맞음) |
| `git diff --output=f` | **막힘** | **실행되어 f가 써짐(샌다)** |
| `git diff --ext-diff`(저장소 설정 `diff.external`이 스크립트) | 막힘 | **스크립트 실행됨(샌다)** |
| `sort -o f s.txt` | 막힘 | **f가 써짐(샌다)** |
| `sed -n 'w f' a.txt`, `sed -i …` | 막힘 | **둘 다 실행됨(샌다)** |
| `find -exec`, `find -delete`, `find -fprint` | 막힘("접두 규칙으로 자동 허용할 수 없다") | 막힘 |
| `awk 'BEGIN{system(…)}'`, `env touch f`, `xargs touch f` | 막힘 | - |
| `touch f`(대조군) | 막힘 | 막힘 |

→ **claude는 내장 목록에 맡기고 규칙을 더하지 않는 것이 안전하다**(더하면 `git diff --output`, `--ext-diff`, `sort -o`, `sed w/-i`가 열린다). 시험하지 않은 것: `tail -f`, `rg`(설치 안 됨), `tree`(설치 안 됨). 대화형 모드는 §9.9.

**opencode 2.4.3**(세션 규칙 `shell * ask` 뒤에 허용 `ls`, `ls *`, `cat *`, `head *`, `tail *`, `sort *`, `git log[ *]`, `git diff[ *]`, `git status[ *]`, `find *`, `sed *`, `grep *`, `wc *`, `rg *`):

| 형태 | 허용 규칙만 | 허용 규칙 + 제외 ask 규칙 |
|---|---|---|
| `\|`, `;`, `&&`, `\|\|`, 줄바꿈, `$( )`, 백틱 | 막힘(하위 명령별 판정, 허용 안 된 쪽이 ask) | 막힘 |
| `ls > f`, `ls >> f`, `git log > f` | **샌다**(실행됨) | 막힘(`*>*`) |
| `git log --output=f`, `git diff --output=f` | **샌다** | 막힘(`*--output*`) |
| `git diff --ext-diff` | **샌다**(저장소 설정이 있을 때) | 막힘(`*--ext-diff*`) |
| `find -exec`, `find -delete`, `find -fprint` | **샌다** | 막힘(`*-exec*`, `*-delete*`, `*-fprint*`) |
| `sort -o f` | **샌다** | 막힘(`sort *-o*`) |
| `sed -n 'w f'`, `sed -i` | **샌다** | 막힘(`sed *w *`, `sed *-i*`) |
| `cat .env` | **샌다** | 막힘(`*.env*`) |
| `git -C . log`, `git -c k=v log` | 막힘(접두 규칙에 안 맞음) | 막힘 |
| `tail -n1 a.txt` | 실행됨(의도) | 실행됨(의도) |

제외 ask 규칙 목록(시험한 것): `*>*`, `*--output*`, `*--ext-diff*`, `*-exec*`, `*-ok*`, `*-delete*`, `*-fprint*`, `*-fls*`, `sort *-o*`, `sort *--output*`, `sed *-i*`, `sed *w *`, `sed *e*`, `*.env*`, `tail *-f*`, `tail *-F*`, `*--pre*`, `*--textconv*`. 시험하지 않은 것: `tail -f`·`rg --pre`·`git -c` 우회의 실제 실행, `cat ./.e*` 같은 글롭으로 `.env`를 가리키는 형태(글롭 확장은 막지 못할 가능성이 있다, **확인 못 함**), 심볼릭 링크.

**agy**: **확인 못 함**(§9.2).

### 9.5 opencode 2.x readonly orchestrator의 인수인계 파일 쓰기

| 시험 | 결과 |
|---|---|
| readonly 규칙(`edit * ask`)에서 `write` 도구로 인수인계 파일 쓰기 | **승인 창이 뜬다**(`permission.asked`, `action: edit`, `resources: ["handoff_o.md"]`). 응답 `once`면 파일이 만들어짐 |
| 규칙 resource가 **절대 경로**(`/tmp/ocp/proj/hf/ho.md`)인 allow | **안 맞음**(여전히 ask). 폴더 안 파일의 resource는 작업 폴더 기준 **상대 경로**(`hf/ho.md`)로 온다 |
| resource가 **상대 경로**(`hf/ho.md`)나 `*/ho.md`인 allow를 `edit * ask` 뒤에 | **됨**: 그 파일은 묻지 않고 만들어지고 다른 파일은 ask |
| 작업 폴더 밖 파일 | resource가 절대 경로(`/tmp/ocp/outside.md`)로 온다 |

→ 인수인계 예외 규칙은 **폴더 안은 상대 경로, 폴더 밖(worktree 등)은 절대 경로** 두 형태를 다 넣어야 한다. 실제 인수인계 경로(`handoff_dir`)가 agent의 작업 폴더 안인지 밖인지는 탭 설정(worktree)에 따라 달라 코드 확인이 필요하다.

### 9.6 `hctrl hold run`을 agent 창에서 막기 (코드 읽기, 실행 시험은 **못 함**)
- 호출자 판별은 기존 `orchestrator.current_actor`: 호출한 herdr pane을 registry와 state에서 찾아 이 프로젝트의 작업 agent·orchestrator면 해당 종류, 다른 프로젝트 pane이면 `foreign`, 쉘 창·알 수 없는 pane은 `user`. `cmd_auto`는 `agent`/`foreign`을 거부하고 orchestrator는 확인창을 거치는 형태만 허용한다(`cli.cmd_auto`). `hold run`은 `user`만 허용하면 된다(§3.5).
- **한계(확인 못 함)**: 쉘 창은 사용자로 취급된다. agent가 herdr CLI로 쉘 창에 명령을 보낼 수 있는지, 그러면 `user`로 통과하는지는 시험하지 못했다. 같은 한계가 `hctrl auto on`에도 이미 있다. 설계는 `herdr` 직접 호출을 거절해 이 우회를 막는다(§3.4.7).

### 9.7 bridge 점검 주기
- `hctrl watch`가 `BRIDGE_CHECK_S = 60`초마다 `ensure_bridge`를 부른다(`watch.py` 783행의 `BRIDGE_CHECK_S`, 1443행 부근). 그 밖에 agent 시작(`up.py` 541행)과 `hctrl auto on`(`unattended.py`)에서도 부른다. 점검 실패는 로그(`log_line`)에만 남고 알림은 없다. watch가 떠 있지 않으면 점검하는 곳이 없다.

### 9.8 실측이 바꾼 설계 (요약)
1. **claude 읽기 허용은 규칙을 더하지 않는다.** 결정 2의 목적(읽기 명령이 묻지 않고 실행)은 내장 목록으로 이미 충족되고, 규칙을 더하면 오히려 쓰기 옵션이 샌다(§3.3, C2).
2. **claude 훅은 fail-open**이라 독립 사전 필터와 exit 2, 자체 제한 시간이 필요하다(§3.4.3, C1). `permissions.deny`는 auto에서 적용되고 훅 없이도 동작하지만 `git -C`를 놓치고 문구·기록이 없으며 사용자가 명시한 push까지 막으므로, 늘 보류하는 명령에만 보조로 쓸 수 있고 1차 구현에서는 쓰지 않는다.
3. **opencode 위험 패턴은 거칠게 두고 bridge가 해석해 판정**한다(정확한 접두 패턴은 변형을 놓침). 응답자 없음은 멈춤이므로 bridge 수명·알림을 같은 릴리스에 낸다(§3.4.2, C4).
4. **opencode 읽기 허용은 허용 규칙 + 제외 ask 규칙** 한 벌로 넣고, 제외에 걸린 무해한 읽기는 bridge가 푼다(§3.3, R2).
5. **인수인계 예외는 상대·절대 경로 두 형태**(§3.4.8).
6. **agy는 사용자 시험 전에는 구현 범위에서 뺀다**(읽기 허용, 위험 명령 거절, 작업 agent `auto` 기본값 모두. C3, §3.4.4).

### 9.9 R1-0 추가 실측 (claude 2.1.337, opencode 2.4.3)

환경은 §9.0과 같다(임시 git 폴더, haiku, `XDG_*`를 분리한 전용 opencode 서비스, 가짜 LLM). push·삭제 대신 표식 파일을 만드는 명령으로 시험했다. 대화형 claude는 별도 pty에서 띄웠다(사용자 herdr 세션은 쓰지 않음). 임시 폴더는 신뢰 창이 떠서 누르지 않았고, 이미 신뢰된 이 프로젝트의 하위 폴더에서 시험했다. 스크립트는 probe 폴더의 `r1-0/`에 있다(git 밖).

| 항목 | 방법 | 결과 |
|---|---|---|
| 1 `.env` 읽기 도구 | 입력에 `.env`가 있으면 거절하는 훅. `default`·`auto`·`acceptEdits`·`bypassPermissions` | **됨.** `Read`는 네 모드 모두 훅이 불리고 거절, 문구 전달. 일반 구성의 세션에는 `Grep`·`Glob` 도구가 없었고("No such tool available"), `--allowedTools`/`--tools`로 켜면 훅이 불리고 거절됐다(`default`·`auto`). 훅 없는 `default`의 `Read .env`는 내용이 읽힘(대조군) |
| 2 편집 도구 | `auto`에서 거절 훅 | **됨.** `Edit`·`Write`·`NotebookEdit` 거절, 파일 불변, 문구 전달. `MultiEdit` 도구는 없음 |
| 3 다른 모드 | `acceptEdits`·`bypassPermissions`에서 `Bash`·`Read`·`Edit` | **됨.** 모두 훅이 불리고 거절. 기록만 하는 훅에서는 명령이 실행됨(대조군) |
| 4 래퍼 | §3.4.3의 `sh` 한 줄 + 시제품 필터(자체 제한 3초, 바깥 `timeout 5`, 훅 `timeout` 10초). `ok.mark`(후보 아님)·`push.mark`(후보) 표식 | **됨.** 정상 허용: 둘 다 실행. 정상 거절·판정 실패·판정 시간 초과·필터가 멈춤(바깥 `timeout`)·필터 예외·필터 파일 없음·인터프리터 없음(127): `push.mark`만 막힘. 대조: `python3 <없는 파일> \|\| exit 2`는 `ok.mark`까지 막힘, 없는 실행 파일을 그대로 훅으로 두면 둘 다 실행됨 |
| 5 `PATCH` | 규칙 A로 만든 세션에 규칙 B를 `PATCH` 뒤 `GET`과 실제 호출 | **됨.** `GET`의 `permissions`가 B로 바뀌고(합쳐지지 않음), B의 deny는 적용, A에만 있던 deny는 풀림. 같은 세션의 다음 호출부터 적용 |
| 6 대화형 | pty의 claude에 §9.1·§9.4의 대표 형태 | **됨(같은 판정).** `ls`, `cat .env`, `git log \| head -1`은 승인 없이 실행. `touch`, `ls > f`, `env touch`, `find -exec`, `git status && touch`, `git -C . log`는 승인 창. `auto`에서 훅 거절·`permissions.deny` 적용, 훅 종료코드 1은 실행됨, 필터 파일 없음 래퍼는 후보만 막음. `Bash(hctrl:*)` 허용에서 `hctrl --version \| head -1`은 승인 창 없음 |
| 7 응답자 없음 | `shell * ask`에서 요청에 응답하지 않고 1분 간격으로 관찰한 뒤 `once` | **안 풀림.** 340초(약 6분) 동안 `pending`, 도구 `running`, 시간 제한 없음. 늦은 `once`에 그대로 실행. §5의 위험 서술 유지 |
| 8 원래 명령·workdir | `shell * ask`에서 `cd sub && cat a.txt`, `workdir` 상대·절대, 복합 명령 | **됨.** 요청 본문에는 `resources`(분리, `cd` 빠짐)와 `source{type, messageID, id}`만 있고 `metadata`는 없다. `GET …/message/<messageID>`의 도구 항목 `state.input`에 `command` 전문과 `workdir`(준 그대로)가 대기 중에 이미 있다. `shell` 도구의 인자는 `command`·`workdir`·`timeout`·`background` |
| (추가) claude 훅의 `cwd` | `cd sub` 호출 뒤의 `Bash`·`Read` | **됨.** 훅 입력 `cwd`가 `…/sub`. `cd /tmp`(작업 폴더 밖)는 claude가 되돌려 다음 `cwd`는 원래 폴더 |
| (추가) opencode의 `cd` 유지 | `cd sub && pwd` 다음 호출 `pwd` | **안 됨(유지하지 않음).** 다음 호출은 세션 작업 폴더 |

시험하지 않은 것: orchestrator(readonly) claude 세션의 훅, 하위 에이전트(subagent) 세션의 도구 호출, `agy`(§9.2).

### 9.10 R1-4·R1-5 구현 중 실측 (claude 2.1.337, opencode 2.4.3)

**opencode 하위 세션** (분리한 서비스, 가짜 LLM이 `subagent` 도구 호출):

| 물음 | 결과 |
|---|---|
| 하위 세션이 부모의 권한 규칙을 물려받나 | **물려받는다.** `GET /api/session/<child>`의 `permissions`가 부모와 같다 |
| 요청의 `sessionID` | 하위 세션의 id |
| 세션 정보의 부모 | `parentID`가 있다. `GET /api/session?parentID=`로 자식도 조회된다 |
| 열린 요청 조회 | `GET /api/permission/request?location[directory]=<폴더>`에 하위 세션의 요청도 나온다 |

**claude `PreToolUse` 훅** (`claude -p`, haiku, `--setting-sources project`, 분리한 상태 폴더, 로컬 bare 저장소):

| 시험 | 결과 |
|---|---|
| `auto` 작업 agent의 `git push` / 일반 명령 | **됨.** 거절 + 보류 문구 전달, `echo`는 실행 |
| readonly orchestrator 권한(`--permission-mode default --allowedTools Read Grep Glob Bash(hctrl:*)`) | **됨.** 훅이 불리고 "작업 agent에게 맡기세요"가 모델에 전달. `git status`는 실행 |
| 하위 에이전트(`Agent` 도구) 안의 `Bash` | **됨.** 훅이 불리고 거절·보류(agent는 부모) |
| 필터 파일을 지운 상태 | **됨.** `git push`만 막히고 `echo`는 실행. 모델이 받는 오류 앞에 훅 명령 전체(약 1KB)가 붙는다 |

대화형 화면에서의 확인은 하지 않았다(§9.9 6번은 같은 판정).

### 9.11 R2 실측: 명령이 `resources`로 나뉘는 방식 (opencode 2.4.3)

분리한 서비스, 가짜 LLM, `shell * ask` 세션. 요청의 `resources`를 읽고 reject로 닫았다.

| 명령 | `resources` |
|---|---|
| `cd sub && git status`, `(cd sub; cat c.txt)` | `cd`는 빠지고 나머지만 |
| `git diff \| head -50`, `a; b`, `a && b`, 줄바꿈 | 하위 명령별로 여러 개 |
| `hctrl send w1 "…push; rm > log && git push…"`, 따옴표 안 줄바꿈 | **명령 하나.** 따옴표 안의 글자로는 나뉘지 않는다 |
| `"$(git push)"`, `` `rm a` `` (큰따옴표 안) | 바깥 명령 + 안쪽 명령(실제로 실행되는 것) |
| `hctrl send w1 "$(cat <<'EOF' … EOF)"` | 바깥 명령 + `cat <<'EOF' …`(heredoc 본문 포함) |
| 리다이렉션(`cat a > f`, `2>/dev/null`, `2>&1`) | 그 명령 글자에 그대로 남는다 |

- 규칙 글롭의 `*`는 **줄바꿈도** 맞는다(`hctrl *` allow가 여러 줄 지시에 맞음). 끝의 ` *`는 없어도 맞는다(`hctrl auto on *`이 `hctrl auto on`에, `hctrl *`이 `hctrl`에).
- `resources` 중 하나라도 `ask`면 요청 하나에 전부 담겨 온다.
- `read` 도구로 세션 폴더 밖 파일을 읽는 것은 위 규칙에서 묻지 않았다(`external_directory` 요청 없음). 셸의 폴더 밖 읽기는 따로 재지 않았다.
- 끝까지 확인(`scripts/e2e_oc2_bridge.py`): readonly orchestrator의 읽기·`hctrl`(heredoc 지시 포함) 실행, 거절 뒤 턴 계속, 같은 명령 반복에 매번 답, `auto on` 단독은 대기, 인수인계 파일 쓰기, 세션 이어 갈 때 `PATCH`, bridge 없이도 읽기 실행. 37/37.

