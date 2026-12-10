# context 한도 자동 재시작 실측 (①작업 agent · ②orchestrator)

측정일: 2026-12-10. 환경: Claude Code 2.1.316, opencode 1.19.4 / 2.4.3, herdr 0.9.5, hctrl 저장소 소스(작업 트리), WSL2.
표기: **확인함**(직접 실행해 본 것), **확인 못 함**, **추정**.

## 0. 방법과 격리

- `env -i` + 시나리오별 분리 `HOME`/`XDG_*`/`CLAUDE_CONFIG_DIR`(`/tmp/hcm/<c|o1|o2>/h`), 별도 herdr 세션(`hcmc`, `hcmo1`, `hcmo2`), 가짜 키, **가짜 LLM 서버**(Anthropic `/v1/messages`와 OpenAI 호환 `/v1/chat/completions`를 한 스크립트가 처리). 유료 API 호출 없음.
- 상태 폴더 격리: hctrl의 `state_home()`은 `HOME`이 아니라 passwd의 홈을 쓰므로 환경변수로는 격리되지 않는다. `PYTHONPATH`의 `sitecustomize.py`가 `HCQ_STATE`를 읽어 `STATE_HOME_OVERRIDE`를 건다(모든 hctrl·herdr 서버·pane 자식이 상속). **hook 경로는 `PYTHONPATH`를 덮어써 이 guard가 빠지던 빈틈이었고 이번에 고쳤다**(§3 수정 1).
- 가짜 서버의 규칙(실측 장치): 본 요청(도구가 있는 요청)과 compaction 요청만 대상. 본문에 `[[OVERFLOW]]`가 있고 hctrl의 재시작 안내문("이전 대화가 context 한도를 넘어")이 없으면 400(`prompt is too long` / `context_length_exceeded`), `[[OVERFLOW2]]`는 항상 400, `--limit N`이면 글자÷4 어림 토큰이 N을 넘을 때 400. compaction 요청은 `--compact fail|ok`로 거절/응답. 마지막 사용자 글에 `이 파일에 쓰세요: <경로>`가 있으면 Write 도구 호출로 그 파일을 쓴다(2.x는 `write`의 인자 이름이 `path`, 1.x는 `filePath`: 도구 스키마에서 읽음).
- 정리: 내가 띄운 PID와 `HOME=/tmp/hcm/…`가 환경에 든 프로세스(herdr 세션 종료, watcher, 가짜 서버, 2.x 서비스·bridge, 자동 생성된 dbus-daemon)만 목록을 출력해 확인한 뒤 종료했다. 명령줄 패턴 kill 없음. 시작 전후 비교: 실제 `~/.local/state/herdr_ctl`에 내 프로젝트(`proj-*`)가 만든 폴더 없음(`panes.json` md5 동일), `~/.claude/projects`·`~/.local/share/opencode/opencode.db`·`~/.local/state/opencode/service.json`·`~/.config/opencode/*`의 mtime/크기 동일. 다른 변화는 `liveproj0-*` 2개(`tests/test_live.py`의 pytest 임시 프로젝트, 다른 세션/내 pytest 실행의 부산물로 보이며 `/tmp/hcm`과 무관)뿐.
- 포트 18792는 이 PC의 다른 프로세스가 쓰고 있어(내 것 아님) 18795/18796을 썼다.

## 1. 결과 요약

| 항목 | 결과 |
|---|---|
| 1 claude 작업 agent: 넘침 → 약 20초 뒤 새 대화 → 첫 지시 → 단계 done | **확인함** (r0003: 오류 :14.5 → 재시작 :34.9 → done :52) |
| 1 새 대화에서도 넘침 → 2회째 failed + 알림 + `ctx_giveup` | **확인함** (r0005). 첫 시도는 **버그**(§3 수정 4) |
| 2 claude orchestrator: watcher가 새 대화로 재시작, 첫 지시에 `hctrl ask` 글 포함 | **확인함** (버그 2건 발견·수정, §3 수정 2·3) |
| 2 같은 요청으로 다시 넘치면 giveup 알림만 | **확인함** (새 대화는 사람 글이 없어 키 None → `orch_ctx_giveup`, 재시작 1번뿐) |
| 3 opencode 1.x: compaction 실패 표지로 즉시 재시작 | **확인함** (r0003 표지 기록 확인 → 재시작은 **버그로 거절됨**, 수정 후 r0004 성공: §3 수정 5) |
| 3 opencode 1.x: 한도 < 시스템 프롬프트 무한 반복을 plugin이 끊고 재시작 → 2회째 giveup | **확인함** (r0005: 한도 12000·`--limit 3000`·compaction ok, 연속 5번 overflow 뒤 `loop` 표지, 재시작 1회, 새 대화에서도 같은 표지 → `새 대화에서도 context 한도 초과` failed) |
| 4 opencode 2.x 작업 agent: blocked 상태에서 재시작, sessions.json 갱신, 첫 지시 전달 | **확인함** (r0004: 재시작 전후 `w1` 세션 id 변경, 첫 지시 뒤 결과 파일 작성, done) |
| 4 opencode 2.x orchestrator | **확인함** (watcher가 새 세션으로 재시작, 첫 지시에 사용자 요청 포함) |
| 4 2.x user 메시지의 실제 JSON 모양 | **기록함**(§2). `_opencode_v2_human`은 그 모양을 읽는다(위 orchestrator 재시작에서 확인) |
| 5 정책 `llm_context_restart: false` | **확인함** (claude 작업 agent: 재시작 없이 failed + 메시지 + `ctx_giveup(policy: false)`) |

## 2. opencode 2.x 메시지의 실제 모양

`GET /api/session/<id>/message` (2.4.3, 새 순서 → **최신이 앞**). 사람/hctrl이 보낸 입력은 `type: "user"`:

```json
{"id": "msg_25ea9e399001vcPs7fXE9Wi0i0", "time": {"created": 1796884522204},
 "text": "로그인 모듈 설계 [[OVERFLOW]] 시작해 줘", "files": [], "agents": [], "type": "user"}
```

hctrl 알림도 같은 `user`(`"text": "[hctrl] 'w1'가 새 설정으로 재시작됐습니다."`)이므로 `[`로 시작하는 글을 제외하는 기존 규칙이 필요하다(확인함). 그 밖의 항목: `assistant`(`content: [{type:"text",text}]`, `finish`), `idle`(`outcome: succeeded|failed`, `error`), `agent-switched`, compaction 항목(`type:"compaction"`, `status:"failed"`, `error:{type:"compaction.failed", message}`). 실패한 턴의 모양:

```json
{"type": "idle", "outcome": "failed", "time": {"created": ...},
 "error": {"type": "provider.invalid-request", "status": 400, "message": "This model's maximum context length is 12000 tokens. ..."}}
```

세션 파일(`sessions.json`)은 재시작마다 새 세션 id로 바뀌었다(`ses_da166a…` → `ses_da1610…` → …).

## 3. 실측에서 찾아 고친 버그

1. **hook의 `PYTHONPATH` 덮어쓰기**(`unattended.py` claude hook 명령, `ocadapter.py` opencode plugin의 hook 스폰): hctrl 소스 경로를 상속된 `PYTHONPATH` **앞에 붙이도록** 바꿨다(`${PYTHONPATH:+:$PYTHONPATH}`, JS는 `process.env.PYTHONPATH`). 테스트 `tests/test_hook_pythonpath.py`. 이미 떠 있는 agent는 다음 시작 때 새 hook 파일을 받는다(지문은 올리지 않아 강제 재시작은 없음).
2. **claude의 긴 입력은 transcript에 `<pasted_content id=..>…</pasted_content>`로 감싸진다**(2.1.316 실측: hctrl의 재시작 안내문도). `orchestrator._typed_by_user`는 `<pasted_content`를 사용자 글로 보므로 hctrl 자신의 첫 지시가 "사용자의 마지막 요청"이 되어 요청당 1회 판정이 깨지고(재시작 반복 위험) 인용도 틀렸다. 감싸기를 벗긴 뒤 `[hctrl]`을 판별하고, 인용에도 벗긴 글을 쓴다. (같은 함수를 쓰는 `hctrl ask` 예산 초기화도 이 오탐에서 벗어난다.) 테스트 `test_a_pasted_wrapper_does_not_make_hctrls_own_prompt_the_users`.
3. **claude의 compaction 요약**이 transcript에 user 행(`isCompactSummary: true`)으로 남아 "사용자의 마지막 요청"에 섞였다. `orchestrator._user_text`가 이 행을 제외한다. 테스트 `test_claudes_own_compaction_summary_is_not_a_request`.
4. **새 대화가 즉시 다시 넘치는 경우**(claude): 실패가 1초 미만이라 herdr가 `working`을 못 보고 `agent_prompt_stalled`로 끝나, 단계가 "agent가 지시에 반응하지 않았습니다"로 실패했다(giveup 메시지·알림·audit 없음). `_ctx_restart`가 첫 지시의 실패 뒤에 한 번 더 복구 불가를 확인해 giveup으로 처리한다. 테스트 `test_a_new_conversation_that_overflows_at_once_is_a_giveup_not_a_silent_prompt`.
5. **opencode 1.x: 재시작이 "승인 대기 중이라 재시작하지 않습니다"로 거절됨**: plugin의 최종 표지가 기록되는 순간 herdr는 아직 `blocked`(약 1초)이고 `watch.restart`는 blocked를 승인 대기로 본다. 재시작 직전에 `ctxlimit.wait_unblocked`(최대 10초)로 그 순간을 기다린다(runner·orchestrator 양쪽). 테스트 `test_restart_waits_out_the_moment_herdr_still_says_blocked`.

## 4. 관찰했지만 고치지 않은 것

- **재시작 직전에 "결과 파일이 아직 없습니다" 재개가 한 번 먼저 나가는 경우**(claude r0001, 1.x r0004): 판정이 `working`/`blocked` 순간에 걸려 settle을 놓치면 `_late_watch` → noresult 재개가 먼저 나가고(막힌 대화로 들어가 같은 오류로 끝남) 다음 루프에서 재시작한다. 결과는 맞지만 요청 1건과 최대 약 1분이 낭비된다. 재현이 일정치 않고(claude r0003은 깨끗) 설계(재개 순서) 판단이 필요해 `결정 필요`로 넘긴다.
- 1.x plugin의 "연속 5회" 횟수는 사용자 턴을 가로질러 센다(정상 답이 없는 한). 이미 망가진 대화라 결과는 같다.
- 환경: 격리된 HOME에서 opencode 1.x 첫 시작이 6~8분 걸렸다(`loading path=…`에서 멈춘 듯 보임, 네트워크로 추정, 캐시가 생긴 뒤에는 수십 초). j0057의 "TUI가 시작하지 못함"과 같은 현상으로, 기다리면 시작한다.

## 5. 확인 못 한 것

- 실제 Anthropic/opencode provider 원문 오류(가짜 서버의 400으로 대신). claude의 선제 auto-compact.
- 2.x에서 plugin 없는 상태의 "연속 반복 끊기"(2.x는 plugin이 아니라 bridge, 반복 시나리오 미시험).
- agy 전부(설계상 대상 아님).
- 도구 호출 중 hook이 도는 실제 권한 요청 경로(가짜 모델의 도구는 Write뿐이라 권한 창이 뜨지 않음). hook 명령의 환경 보존은 단위 테스트로만 확인.

## 6. 재현에 쓴 것

`/tmp/hcm`(삭제함)의 `fake_llm2.py`(위 규칙), `bin-e <시나리오> <포트> <명령>`(`env -i` 래퍼, guard `PYTHONPATH`), `hctrl --project … up --no-watch` / `run one --detach` / `watch` / `ask T "…[[OVERFLOW]]"`, claude 준비는 j0057 문서의 `.claude.json` 방식(가짜 키 승인, 폴더 신뢰), `herdr integration install claude|opencode`(분리 HOME).

## 7. hook 실측 (실측 4: 무인 모드 권한 hook의 PYTHONPATH)

측정일: 2026-12-10, commit 09c5862 기준(작업 트리 소스, 코드 변경 없음). 격리는 §0과 같고 상태 guard만 바꿨다: `PYTHONPATH`가 아니라 격리 HOME의 **`usercustomize.py`**가 `HCQ_STATE`를 읽어 `STATE_HOME_OVERRIDE`를 건다(그래야 상속 `PYTHONPATH`를 비워 둔 경우도 격리된다). 같은 `usercustomize`가 `*-hook` 인자로 뜬 파이썬마다 `{argv, 시작 시점의 PYTHONPATH, herdr_ctl.__file__, guard}`를 로그 파일에 남겨 hook 프로세스가 실제로 쓴 값을 증거로 삼았다. 가짜 모델(Anthropic + OpenAI 호환)은 사용자 글의 `[[BASH:<명령>]]`을 Bash 도구 호출로 바꾸고, 도구 결과 뒤에 결과 파일을 Write로 쓴다.

| 확인 | claude | opencode 1.x |
|---|---|---|
| 무인 모드 `approve` + hook → 질문 생성(`hctrl pending`) | **확인함** (`q0001 [권한] … Bash: python3 -c "open('ran-allow.txt'…)"`) | **확인함** |
| `hctrl answer <qid> allow` → 도구 실행 | **확인함** (`ran-allow.txt` 생김, 단계 done) | **확인함** (`ran-allow.txt`, done) |
| `hctrl answer <qid> deny 사유` → 도구 거절 | **확인함** (`ran-deny.txt` 없음, 모델이 받은 결과 `[hctrl user] 실측: 거절`) | **확인함** (`ran-deny.txt` 없음, 결과 `The user rejected permission to use this specific tool call.`) |
| hook이 작업 트리 소스를 씀 | **확인함** (`herdr_ctl` = `…/herdr-ctrl/src/herdr_ctl/__init__.py`; 시스템 파이썬에는 `herdr_ctl`이 설치돼 있지 않아 hook 명령의 `PYTHONPATH=`가 없으면 import 자체가 안 됨) | **확인함** (같음) |
| 상속된 `PYTHONPATH` 유지 | **확인함** (pane에 `PYTHONPATH=…:/tmp/hcm/marker`를 물려 주면 hook 시작 때 `…/src:…/src:…/marker`) | **확인함** (같음) |
| 상속된 `PYTHONPATH`가 비어 있을 때 | **확인함** (herdr 서버를 `PYTHONPATH` 없는 환경에서 먼저 띄움 → hook의 `PYTHONPATH`는 `…/src` 한 개, 끝에 `:` 없음, 동작) | **확인함** (같음) |
| `.pyz`(`scripts/build_pyz.py`로 빌드한 배포 형태) | **확인함** (hook 명령 `PYTHONPATH=<pyz>${PYTHONPATH:+:$PYTHONPATH} python3 <pyz> … _perm-hook`, `herdr_ctl`=`<pyz>/herdr_ctl/__init__.py`, allow 동작) | **확인함** (`_oc-hook`, 같은 결과) |

- 발견한 문제: **없음.** 수정한 코드 없음.
- 부수 관찰(모두 문제 아님): claude는 허용된 Bash가 끝난 뒤 Write 도구 결과를 한 user 행으로 합쳐 보낸다(가짜 서버가 도구 결과 개수를 부분 단위로 세야 했음). opencode는 `permission.bash: ask`를 설정 파일에 두어야 `permission.asked`가 난다(기본은 허용).
- 확인 못 한 것: opencode 2.x의 bridge가 부르는 `_oc-hook`(이번 범위 아님, bridge는 `PYTHONPATH`를 보존하는 `_clean_env`를 이미 쓴다), `hctrl update`로 pyz가 바뀌는 도중의 hook.
- 부작용: `scripts/build_pyz.py`는 저장소의 `dist/hctrl.pyz`(git 무시 대상)를 직접 덮어쓴다(scratch 출력 옵션 없음). 실측 중 한 번 실행해 **기존 `dist/hctrl.pyz`가 현재 소스로 다시 빌드된 것으로 바뀌었다**(릴리스 산출물은 따로 만든다면 영향 없음).
