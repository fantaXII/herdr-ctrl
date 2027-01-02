# 사용자 창구를 orchestrator 하나로 (plan)

상태: **구현함(v2.48.0, opencode orchestrator와 1.x 작업 agent는 v2.49.0, agy orchestrator는 v2.50.0)**. 실제 동작은 README의 "orchestrator 창에서 답하기"를 본다. 아래 §3~§6은 설계 때의 글이고, 다르게 만든 것은 다음과 같다.

- 되는 범위는 claude·opencode(1.x·2.x)·agy orchestrator + claude·opencode(1.x·2.x)·agy 작업 agent다(agy 작업 agent는 v2.51.0, 무인 모드가 꺼진 탭).
- agy 작업 agent: 화면을 읽는 `agyresp`가 `run_hook`으로 요청을 만든다. 무엇을 묻는지는 화면이 아니라 `--add-dir` 훅(`hctrl _agy-tool`)이 적어 둔 호출 원문을 쓰되, 공백을 뺀 글이 화면의 창과 같은 호출이 하나뿐일 때만이다(agy의 `PostToolUse`는 거절된 호출에는 오지 않는다). 키를 넣기 직전에 창과 호출 id를 다시 본다. 훅이 없거나 죽으면 요청을 만들지 않고 그 창에서 기다린다고 알린다. 실측(agy 1.6.6): `accept-edits`는 작업 폴더 밖 파일 쓰기도 묻지 않아 hctrl 작업 agent에 파일 승인 창은 거의 뜨지 않는다. 거절 이유는 `No` 선택지에서 `tab`으로 여는 입력줄이며 agy에는 새 사용자 글로 들어간다. 복수 선택은 번호가 체크를 바꾸고 `enter`가 제출한다. 같은 훅이 `run_command`·쓰기 도구를 `safety`로 판정해 보류·거절은 deny로 막는다(docs/hctrl_nonstop.md §3.6 "agy 작업자에도 같은 규칙").
- agy orchestrator는 `--add-dir`의 hook(`PreInvocation`·`PreToolUse`)이 `hctrl _agy-prompt`에 묻는다. 인정 조건: 훅과 agy 사이에는 hook 명령을 돌리는 셸만 있고 둘이 같은 세션(sid)일 것(모델 도구는 자기 터미널의 새 세션에서 돈다), agy가 orchestrator pane의 셸이 직접 띄운 foreground 프로세스이고 print 모드가 아닐 것, 대화 id가 statusline이 알려 준 지금 대화일 것, 글이 대화 기록의 아직 처리하지 않은 새 행일 것. 모델 도구가 띄운 agy와 밖의 `agy -p --conversation`은 이 조건에서 걸러진다. 한계: agy의 설문 팝업은 watcher가 그 모양만 알아보고 `0`으로 닫는다. agy는 시작 직후 입력을 버리므로 `up`은 표시 글자가 실제로 보일 때까지 기다렸다가 안내를 보낸다. 훅은 fail-open이라 훅이 죽으면 창구가 조용히 지나간다. agy 작업 agent가 다른 대화에 글을 넣는 명령은 막지 않는다(그 글은 창구와 허락에서 인정되지 않는다).
- opencode orchestrator는 §4 표의 `hctrl answer` 방식이 아니라 TUI plugin을 쓴다. plugin이 Enter를 가로채 `hctrl _oc-prompt`에 묻고, 답이면 모델에 보내지 않는다. 목록은 watcher가 파일로 주고 plugin이 모델 호출 없이 보인다. id 없는 `1번`은 plugin이 "목록이 화면에 보인 뒤 다른 Enter가 없었다"고 알리고, orchestrator의 마지막 답에 번호 질문이 없음을 읽었을 때만 인정한다.
- 한계(opencode orchestrator): 긴 붙여넣기는 입력창에 요약만 보여 답·허락으로 보지 않는다. 제출 키를 바꾸면 가져가지 못한다. herdr가 복원한 pane은 재시작 전까지 창구가 꺼진다.
- 답은 메시지 전체가 답 형식일 때만 인정한다. id 없는 `1번`은 목록을 보여 준 바로 다음 글일 때만이다.
- 보류(§3 A)는 `h0001 실행`/`h0001 버리기`/`보류`. 되돌릴 수 없거나 판정할 수 없는 명령은 내용을 보여 주고 한 번 더 받는다. 실행은 분리한 프로세스가 하고 결과를 창에 보여 준다.
- 다른 승인(§3 C)은 orchestrator가 그 명령을 실행하면 `q…` 요청이 되고 `1번`/`2번`으로 답한다. 내용이 바뀌면 옛 답은 쓰지 않는다. 역할 편집, 검토 끄기, `init`·`up`·`down`·`tab`은 열지 않았다.
- 허락의 유지(§3 H)는 만료 시간만 쓴다(성공해도 소진하지 않음).

기준 코드 v2.47.0, 실측일 2026-12-30 (claude 2.1.358, opencode 2.6.4, tmux 3.4).

## 1. 요약

사용자는 **orchestrator 창만 보고** 모든 agent의 질문과 승인 요청에 답할 수 있어야 한다. orchestrator가 대신 결정하라는 뜻이 아니다.

- **무인 모드 off:** orchestrator는 **전달만** 한다. hctrl이 만든 원문과 선택지를 자기 창에 보여 주고, 사용자의 답을 그 agent에게 넘긴다. 스스로 답하거나 추천을 답으로 넣지 않는다. 의견을 덧붙이는 것은 된다.
- **무인 모드 on:** 지금 그대로 orchestrator가 답한다.
- 이것은 문장이 아니라 **코드**로 보장한다. off에서는 사용자가 친 글이 확인된 답만 agent에게 간다.

| | 지금 | 바뀐 뒤 |
|---|---|---|
| 작업 agent의 질문·승인 창 (off) | 각 agent 창 | orchestrator 창에 모아 표시, 글 한 줄로 답 (`q0012 1번`). agent 창에서 직접 답해도 된다 |
| 사용자가 자리에 없음 | 창에서 대기 | 열어 둔 채 대기. 자동으로 답하거나 거절하지 않고, 기다리는 agent만 멈춘다 |
| 보류한 명령 | 터미널에서 `hctrl hold run` | orchestrator 창에 `h0001 실행` |
| 알림 문구 | "화면에서 직접 처리하세요" | "orchestrator 창에서 답하세요" |

실측이 설계를 정한 것:

1. claude의 `UserPromptSubmit` 훅은 hctrl의 글을 창에 그대로 보여 주고(`systemMessage`), 사용자가 친 답을 **모델을 거치지 않고** 전달할 수 있다. 모델이 옮겨 적거나 고를 틈이 없다.
2. **질문 창(`AskUserQuestion`)은 전달 통로로 쓰지 않는다.** 창이 열린 동안 orchestrator가 멈추고, 창에 `2` 한 글자만 들어와도 Enter 없이 그 선택지가 골라진다(watcher가 넣는 글에 숫자가 있으면 승인될 수 있다).
3. 짧게 **붙여 넣은 글은 직접 친 글과 구분되지 않는다**.
4. 무인 모드를 켜는 확인(§3 I)에 빈틈이 있었고, v2.47.1에서 따로 고쳤다.

## 2. 사용자만 할 수 있는 일 (v2.47.0 코드)

| # | 일 | 코드 | 처리 |
|---|---|---|---|
| 1 | `hctrl hold run`·`drop` | `cli.cmd_hold` (`actor.kind != "user"`) | A |
| 2 | 경고가 있는 `hold run`의 y/N | `hold.run` (대화형 터미널) | A (경고를 보여 준 뒤 다시 답 받기) |
| 3 | `hctrl task --approve` (무인 시작 승인) | `cli.cmd_task` (사용자 + tty) | C |
| 4 | 역할 편집·초안·되돌리기·제안 승인/거절(`--accept`·`--reject`) | `cli.cmd_role` | C (승인/거절만. 편집은 터미널·UI 유지) |
| 5 | loop의 orchestrator 검토 끄기 | `cli.cmd_loop` (`REVIEW_OFF`) | C |
| 6 | 검토를 사용자에게 넘긴 run의 `resume`·`verdict` | `cli.cmd_resume`, `review.verdict` (`gave_up`) | C |
| 7 | 설정 적용 대기 agent의 재시작 (`hctrl changes`) | `cli.cmd_restart` | C (바뀌는 설정을 보여 주고 확인) |
| 8 | 탭 전체 재시작, `up`·`down`·`tab end/delete` | `orchestrator.guard` (대상 없음) | 범위 밖. orchestrator 자신이 닫히므로 터미널·UI 유지 |
| 9 | `ask`, `init`·`ui`·`update`·`template`, 세션 열기 | `guard`, `cli` | 예외. `ask`는 사용자의 지시 자체다 |
| 10 | `hctrl auto on` 확인창 | claude `ASK_RULES`, `oc2.ASK_PATTERNS` | 유지 (이미 orchestrator 창) |
| 11 | 무인 모드 off에서 `hctrl answer` | `unattended.answer` | D (사용자의 답이 확인될 때만) |
| 12 | 작업 agent 창의 승인 창 (mode off, `policy_escalation`, hctrl이 모르는 요청, agy) | `unattended.run_hook`, `runner`, `agyresp` | D |
| 13 | 작업 agent의 `## QUESTION`·선택 질문 (mode off) | `runner._text_question`, `run_hook` | D |
| 14 | 지시·시간 상한 초기화 | `orchestrator.enforce` | 유지. 사용자가 새 글을 치면 초기화된다 |
| 15 | orchestrator 창의 승인 대기·쓰다 만 글 때문에 `ask` 불가 | `orchestrator.ask` | orchestrator 창에서 직접 처리(창구가 그 창이다) |
| 16 | LLM 사용 한도·인증 오류 | `orchresume`, `runner` 알림 | 예외 (CLI 로그인·계정) |
| 17 | 로그인, 폴더 신뢰, auto 모드 안내 등 CLI 자체 창 | CLI | 예외 |

## 3. 설계

### A. 보류 처리를 orchestrator 창에서 (구현)

`hctrl hold run|drop <id>`를 **자기 탭의** orchestrator에게 허용한다. 작업 agent는 계속 불가.

- hctrl이 **보류가 기록된 뒤 사용자가 직접 친 글**에서 그 id의 실행(버리기) 요청을 확인해야 실행한다. 확인하는 방법은 D의 답 확인과 같다. "다 실행해"처럼 id가 없는 말은 인정하지 않는다.
- 강제 push, `reset --hard`, 삭제, 경고가 있는 항목은 **메시지 전체가 `h0001 실행` 형태**여야 하고, 처음에는 실행하지 않고 명령 전문·폴더·경고를 보여 준 뒤 그 뒤에 친 답을 다시 받는다. 두 번 확인은 되돌릴 수 없는 명령에만 하고, 사이에 다른 글이 와도 취소하지 않는다(10분 안이면 두 번째 `실행`으로 실행). push·배포 보류는 `실행` 한 번으로 실행하고, 그 탭에서 같은 종류를 2시간 허용한다(docs/hctrl_nonstop.md §3.6). 출력만 다루는 꼬리(`2>&1`, `| tail -60`, `; echo "EXIT=${PIPESTATUS[0]}"`)가 붙은 push·배포는 위험으로 치지 않아 한 번에 실행한다(`safety.recoverable`). `| sh`·`| xargs rm`·`; rm …`·`&& git push -f`가 붙으면 그대로 위험이다. 앞에 붙은 읽기 전용 git 조회(`git status`·`log`·`show`·`diff`·`rev-parse`·`describe`, 나열만 하는 `branch`·`tag`, `remote -v`)도 같다. `git config`·`git -c`·`git branch -D`·`git tag v1`·`git diff --output`처럼 바꾸거나 전역 옵션이 붙으면 위험이다.
- 답 끝의 `.`·`!`·`。`·`~`·공백은 무시한다(`h0002 실행.`도 `h0002 실행`). 다른 글자가 붙으면(`실행해줘`, `실행?`) 답이 아니다. 끝 기호 때문에 답으로 읽히지 않으면 일반 글로 넘어가 모델에게 전달되므로 허용한다.
- 모델에게는 항목별 실제 결과(실행을 시작함 / 아직 실행하지 않았고 사용자가 10분 안에 `h… 실행`을 한 번 더 써야 함(사이에 다른 글이 와도 됨)·확인창은 없음 / 버림 / 처리하지 못함)를 알린다. "hctrl이 처리하고 있다"처럼 고정된 말은 쓰지 않는다(`relayhold._for_model`).
- 확인이 안 되면 실행하지 않고 "보류 목록을 보고에 적고 끝내세요. 사용자는 `h0001 실행`이라고 답하면 됩니다"를 돌려준다. 창은 띄우지 않는다.
- `hold run`의 출력은 orchestrator(모델)가 보므로 B의 가리기를 적용한다.

### B. `.env`가 필요한 명령 (대부분 v2.47.0에 반영됨)

v2.47.0부터 시킨 push·배포를 위한 불러오기는 작업 agent가 직접 하고, 시키지 않은 것은 **보류**된다. 보류는 A로 처리한다. 그 밖의 안(구현하지 않음):

- `hold run`이 `.env`를 불러오는 명령을 실행할 때, 그 폴더 `.env*`의 값(8자 이상)을 출력과 저장하는 요약에서 `***`로 바꾼다. 변형(base64, 일부 출력)은 못 가린다.
- `hold run`은 `bash -c`라서 환경 변수는 실행하는 쪽(orchestrator 창)의 것이다. 사용자의 터미널에만 있는 변수는 없을 수 있다.
- `cat .env` 같은 읽기는 계속 거절한다.

**구현(v2.48.0).** `hold run`은 명령의 폴더와 명령에 적힌 폴더(`cd x`, `. x/.env`)의 `.env*` 값(8자 이상)을 출력과 저장하는 요약에서 `***`로 바꾼다. 파일을 읽지 못하거나, 여러 줄 값이 있거나, 어느 파일인지 글자로 알 수 없으면(`. "$F/.env"`) 출력을 보이지 않고 종료 코드만 남긴다. **못 가리는 것**: 변형한 값(base64, URL 인코딩, 일부만 출력), 8자 미만 값, 명령이 부르는 스크립트가 다른 폴더의 `.env`를 읽는 경우, `.env`가 아닌 곳에서 온 비밀(환경 변수, 설정 파일), `$VAR`로 다른 값을 조합해 만든 값.

### C. 다른 "사용자만" 명령 (구현)

§2의 3~7은 A와 같은 확인(보여 준 뒤에 친 글)을 쓰는 공통 함수 하나로 처리한다. 승인 대상의 전문(task.md, 역할 문구, 설정 차이)은 hctrl이 창에 보여 주고 해시로 묶는다. 8·9는 orchestrator에게 열지 않는다.

### D. 질문과 승인 요청 전달 (구현)

질문(선택·텍스트)과 승인 요청(셸·파일·MCP·계획)은 같은 흐름이다. orchestrator가 있는 탭에서 무인 모드가 off일 때(무인 `questions` 모드의 승인 요청, `approve`에서 `policy_escalation`으로 사용자 몫이 된 것도 포함):

```
agent의 창 ─ 요청 ─▶ hctrl이 q id로 기록 ─▶ watcher가 orchestrator 창에 [hctrl] 알림
                                              └▶ orchestrator 창에 hctrl이 만든 목록 표시
사용자가 orchestrator 창에 `q0012 1번` ─▶ hctrl이 친 글에서 답을 확인 ─▶ agent에게 전달 ─▶ 계속
```

**표시.** 본문(agent 이름, 종류, 원문, 폴더, 번호 매긴 선택지, 답하는 법)은 hctrl이 만든다. claude orchestrator는 `UserPromptSubmit` 훅이 `[hctrl]` 알림을 받으면 `systemMessage`로 그대로 보여 준다. 모델의 옮겨 적기에 기대지 않는다(Bash 출력은 창에서 접혀 보인다). 열린 요청은 **한 번에 모아** 보여 주고, 새 요청이 오면 전체 목록을 다시 보여 준다. 긴 원문은 앞뒤를 보이고 전문 파일 경로를 적는다.

**답 형식.** 메시지 **전체**가 답이어야 한다. 다른 말이 섞이면 전달하지 않고 평소처럼 orchestrator에게 간다.

| 입력 | 뜻 |
|---|---|
| `q0012 2번` | 2번 선택 |
| `q0012 2번: 테스트 먼저` | 거절·계획 계속의 이유를 함께 |
| `q0012 1번, q0013 2번` (또는 줄마다) | 여러 건 |
| `q0012: sqlite로 가되 경로는 data/` | 텍스트 질문의 답(콜론 뒤 그대로) |
| `2번` | **마지막으로 보여 준 목록에 한 건뿐이었고 지금도 그 한 건**일 때만 |

**확인과 전달(코드 보장).**

- claude orchestrator: 훅이 사용자의 prompt를 그대로 받아 답을 만들고 전달한다. 전달에 모델은 관여하지 않는다. 그 글은 모델에도 가므로 훅이 "이미 처리됨"을 문맥으로 붙인다. `[hctrl]`, `<`로 시작하는 글(작업 알림, 세션 간 메시지)은 답이 아니다.
- 그 밖의 orchestrator(opencode, agy): orchestrator가 `hctrl answer q0012`를 부르고, hctrl이 **대화 기록에서 사용자의 글을 직접 읽어** 답을 만든다. 명령에 적은 답은 버린다. 글이 없거나 요청보다 먼저면 거절한다.
- off에서 orchestrator의 `hctrl answer`는 위 확인 없이는 통과하지 않는다(지금은 off면 무조건 거절).
- agent의 셸에서 `hctrl _…` 내부 명령(훅)은 거절한다. 가짜 prompt를 훅에 넣어 승인을 만드는 것을 막는다.

**먼저 온 답.** agent 창에서 직접 답해도 된다.

- agent 창이 먼저: 도구는 바로 실행된다. claude는 기다리던 훅 프로세스를 **죽이지 않으므로**(실측) hctrl이 `PostToolUse`(거절은 상태 확인)로 알아채 요청을 닫고 훅을 끝낸다. 늦게 온 답은 무시되고(실측) 사용자에게 "q0012는 w1 창에서 이미 처리됐습니다"라고 보인다.
- orchestrator 창이 먼저: agent 창의 확인창이 닫힌다(실측).

**사용자가 자리에 없을 때.** 자동으로 답하거나 거절하지 않는다. 요청은 열린 채로 남고 **그 agent만** 멈춘다. orchestrator는 창을 띄우지 않으므로 다른 agent를 계속 본다. `answer_timeout`은 off에서는 알림을 한 번 더 보내는 시점일 뿐이다. run의 제한 시간에서는 대기 시간을 지금처럼 뺀다. 텍스트 질문이 10분 뒤 `blocked`로 끝나는 지금 동작은 없앤다.

- claude 작업 agent 훅의 제한 시간은 7일이다. 넘으면 훅만 죽고 확인창은 남아, **그 창에서만** 답할 수 있다(실측, 짧은 제한 시간으로). 그때 orchestrator 창에 "w1 창에서 기다립니다"를 남긴다. claude의 상한은 확인하지 못했다.
- 위험 명령의 보류는 지금 그대로다. 확인창까지 가지 않는다.

**전달할 수 있는 창** (`permission: ask` agent의 승인 창도 대상이다. 답하는 사람이 사용자이므로 뜻이 같다. `always`와 모드 전환 선택지는 내지 않는다.)

| 종류 | claude 2.1.358 | opencode 2.x | opencode 1.x | agy |
|---|---|---|---|---|
| 셸 승인 | **됨**(실측: 허용·거절) | 됨(기존 bridge: once/reject+사유) | 됨(코드: once/reject, 사유 없음) | 화면 키 입력(코드, 확인 못 함) |
| 파일 수정 승인 | **됨**(실측) | 됨(같은 경로, off 전달은 새로 필요) | 됨(코드) | 화면 키(확인 못 함) |
| MCP·그 밖의 도구 | **됨**(실측: 가짜 MCP) | 지금은 모르는 action을 사용자에게 남김 → 원문 전달을 더하면 됨(확인 못 함) | 같음 | 확인 못 함 |
| 선택 질문 | **됨**(실측) | 됨(코드: form 응답) | 됨(코드: question reply) | 화면 키(확인 못 함) |
| 텍스트 질문(`## QUESTION`) | 됨(hctrl 자체 흐름, 코드) | 같음 | 같음 | 같음 |
| 계획 승인 | **됨**(실측: `updatedInput`에 원래 입력을 넣어야 함. `allow`만으로는 창이 남음) | 해당 창 확인 못 함 | 확인 못 함 | 확인 못 함 |
| 로그인·폴더 신뢰·모드 안내 | 안 됨 (훅이 없는 CLI 자체 창) | 안 됨 | 안 됨 | 안 됨 |

안 되는 창은 watcher가 `blocked` 상태와 화면으로 알아채 orchestrator 창 목록에 "**w1 창에서** <창 종류>를 기다립니다. 그 창에서 답해 주세요"를 넣는다(답 번호 없음).

지금 무인 `approve`의 계획 승인도 `allow`만 돌려주므로 먹지 않는 것으로 보인다(코드 `_output`과 위 실측에서 추정). 0단계에서 확인해 고친다.

### F. 알림과 안내 문구 (구현)

- "화면에서 직접 처리하세요", "처리: hctrl hold run …", "사용자만 합니다"를 orchestrator가 있는 탭에서는 "orchestrator 창에서 …라고 답하세요"로 바꾼다(`hold.record`·`note`, `runner`, `unattended`, `roles.py`, `agyresp`).
- orchestrator 규칙에 더한다: 무인 모드가 꺼져 있으면 답하지 말고 전달만 한다. 의견은 말할 수 있지만 답으로 보내지 않는다. 사용자에게 `!` 명령이나 터미널 입력을 요구하지 않는다.
- 이 규칙은 문장이므로 A·C·D가 코드로 뒷받침한다.

### G. `CLAUDE.md` (구현)

"설계 기준"에 한 줄: "사용자는 orchestrator 창에서 결정하고 실행은 hctrl이 한다. 무인 모드가 아니면 orchestrator는 전달만 하며, 승인의 근거는 사용자가 직접 친 글이고 코드가 확인한다."

### H. push·배포 허락의 유지 (구현)

지금은 `explicit.latest`가 **마지막 글 하나**만 본다. release를 시킨 뒤 "어디까지 됐어?"라고 물으면 허락이 사라진다. 실측으로 Esc 중단이 남기는 `[Request interrupted by user for tool use]`도 마지막 글로 읽힌다.

| 안 | 내용 | 위험 |
|---|---|---|
| 가. 지금 | 마지막 글 하나 | 좁다. 다시 보류되고 A로 풀어야 한다 |
| 나. 작업이 끝날 때까지 | run/job 종료까지 | orchestrator와의 대화에는 job 경계가 없는 경우가 많다(직접 지시, 여러 run). 끝을 코드로 정하기 어렵다 |
| **다. 추천** | push·배포를 **언급한 마지막 글**이 유효(언급 없는 글은 건너뜀). 취소어(멈춰, 취소, 중단, 하지 마, stop, cancel)나 중단 표시가 뒤에 있으면 무효. 성공하면 그 종류는 소진, 2시간이 지나면 만료 | 대상 없는 "하지 마"를 취소로 보면 가끔 과하게 무효(안전한 쪽). 성공 판정이 필요하다(명령 종료 뒤 훅). 그 전까지는 시간 만료만 |

범위가 넓어지므로 **사용자가 정한다**. 강제 push 등은 어느 안에서도 그대로 보류다.

**구현(v2.48.0).** 안 "다"를 만료 시간만으로 넣었다(`explicit.granting`). push·배포를 언급한 마지막 글이 2시간 동안 유효하고, 뒤의 취소어(멈춰·중단·취소·그만·하지 마·stop·cancel·don't 등, "멈추지 말고"는 제외)나 `[Request interrupted by user…]`가 있으면 무효다. 창의 답(`q… 1번`, `h… 실행`, `보류`)과 언급 없는 글은 건너뛴다. **성공해도 소진하지 않는다**: 한 번의 release가 브랜치 push, 태그 push, 배포를 여러 명령으로 나눠 하므로 소진하면 중간에 막힌다. 강제 push·태그·원격 가지 삭제는 그대로 보류다. 한계: "다른 작업은 하지 마"처럼 push와 무관한 "하지 마"도 취소로 본다(안전한 쪽).

**전달 범위(v2.48.0).** claude orchestrator 탭의 claude 작업 agent와 opencode 2.x 작업 agent(bridge: 셸·파일·그 밖의 action·선택 질문, 하위 agent 포함). opencode 1.x와 agy 작업 agent, 글로 쓰는 form, orchestrator가 opencode·agy인 탭은 지금처럼 각 창에서 답한다(v2.49.0에서 opencode 1.x 작업 agent와 opencode orchestrator 탭을 더했다)(claude orchestrator 탭에서는 "w1 창에서 기다립니다"로 알린다).

### I. `hctrl auto on` 확인 (고침: v2.47.1)

확인창 규칙(명령 글의 패턴)만으로는 켜기를 확실히 묻지 못했다. v2.47.1부터는 패턴이 아니라 확인의 증거를 본다. opencode 2.x는 bridge가 사용자의 확인창 응답을 본 경우에만 켜지고, claude orchestrator는 정해진 한 가지 형태만 훅을 통과하며, opencode 1.x는 guard plugin이 그 밖의 형태를 거절한다. 2.x에서 셸의 pane 정보로 호출자를 판정하던 문제는 v2.48.0에서 세션으로 판정하도록 고쳤다.

## 4. CLI별 차이 (orchestrator 쪽)

| | claude | opencode (v2.49.0) | agy |
|---|---|---|---|
| 목록 표시 | `UserPromptSubmit` `systemMessage` (40줄 실측) | TUI plugin이 모델 호출 없이 (2.x synthetic, 1.x `noReply`) | 확인 못 함 |
| 답 전달 | 훅이 직접 | plugin이 `hctrl _oc-prompt`로 (pane 프로세스 확인) | 같음 |
| 사용자 글 읽기 | 대화 jsonl | 서비스 API·DB. 2.x의 허락 근거는 창에 친 글만 | transcript(이미 씀) |

## 5. 실패·자리 비움 때

| 상황 | 동작 |
|---|---|
| 질문·승인 요청, 사용자가 없음 | 열린 채 대기. 그 agent만 멈춤. 자동 답·거절 없음 |
| 보류(위험 명령), 사용자가 없음 | 지금처럼 거절·보류하고 계속. 끝날 때 id를 모아 보고 |
| 대기가 훅 제한 시간(7일)을 넘음 | 훅이 죽고 agent 창의 확인창만 남음. orchestrator 창에 그 창을 알림 |
| 답 형식이 틀림, 이미 처리됨, 없는 id | 전달하지 않고 이유와 현재 목록을 보여 줌 |
| 훅이 죽음, 대화 기록을 못 읽음 | 전달하지 않음. agent 창에서 직접 답하기는 그대로 |
| orchestrator가 바쁨 | 친 답은 바로 처리됨(실측: claude 훅). 알림 prompt는 지금처럼 대기 중일 때 넣음 |
| 사용자의 입력창에 쓰다 만 글 | watcher는 넣지 않고 다음에 시도(지금 동작) |
| orchestrator가 멈춤·망가짐 | agent 창, 터미널 명령, UI를 그대로 유지 |
| bridge가 멈춤 (opencode) | 요청은 서비스에 남고 다시 읽음. agent 창에서 답할 수 있음 |
| orchestrator 없는 탭 | 지금 그대로 |

## 6. 고칠 곳, 단계, 테스트

| 단계 | 고칠 곳 | 테스트 |
|---|---|---|
| 0 (v2.47.1에서 함) | I: `cli._check_orch_auto_on_form`, `oc2bridge`(표 기록), `unattended.safety_hook`. 계획 승인의 `updatedInput` | §3 I 표의 모든 철자가 거절, 표는 한 번만, `always` 뒤 거절. 계획 승인 대화형 실측 |
| 1 (claude) | 새 `relay.py`(요청 목록 본문, 답 문법, 확인), `unattended.run_hook`(off에서도 대기), `_prompt-hook`과 `build_claude_settings`, `watch`(알림), `unattended.answer`(off의 확인), `safety`(`hctrl _…` 거절), 작업 agent `PostToolUse`(화면 답 감지) | 답 문법(섞인 말, 붙여넣기 표시, 요청 전 글, 다른 탭, `2번`의 조건), 모델이 준 답 무시, 먼저 온 답, 두 agent 동시, 자리 비움. 대화형 e2e |
| 2 | opencode 2.x·1.x, agy의 전달(`oc2bridge`, plugin, `agyresp`를 mode off에서도) | 종류별 전달, 안 되는 창의 안내 |
| 3 | A·B: `cli.cmd_hold`, `explicit`(보류 id), `hold.run`(가리기) | 인정·불인정, 위험 항목의 두 번 확인, 값 가리기 |
| 4 | F·G·C: 문구, `roles.py`, `CLAUDE.md`, README, 다른 승인 | 문구에 기대는 기존 테스트 갱신 |
| 별도 | H: `explicit.latest`, `requested` | 예문 표(취소어, 중단 표시, 만료) |

새 훅은 claude·opencode agent를 `hctrl changes`로 한 번 재시작해야 적용된다. 무인 모드 on의 동작은 바꾸지 않는다.

할 일 (v2.48.0):

- 사용자 전용 명령의 호출자 식별을 세션 기준으로 바꾼다.
- 무인 `approve`의 계획 승인: hctrl이 확인한 계획 파일 경로 하나만 설정 항목 판정에서 뺀다.

## 7. 남는 위험

- **붙여 넣은 글**: 3줄·700자 정도까지의 붙여넣기는 친 글과 같게 기록된다. 메시지 전체가 답 형식이어야 하므로 로그를 붙인 것은 답이 되지 않지만, `q0012 1번` 한 줄을 붙여 넣으면 인정된다.
- **다른 세션이 보낸 글**: claude의 세션 간 메시지는 `<cross-session-message …>`로 감싸진다(실제 claude에서 확인). 답 형식에 맞지 않는다.
- **watcher가 넣는 글과 사용자의 입력이 섞이는 것**: 섞인 글은 답 형식이 아니라 전달되지 않는다.
- orchestrator의 권한이 넓을수록 확인 장치를 우회할 여지가 있다. 사고 방지 장치이지 보안 경계가 아니다.
- 같은 사용자 계정에서 도는 agent와 CLI의 로컬 서비스 사이에는 강한 경계가 없다(이 기능 전에도 같다).
- 훅 입출력과 대화 기록 형식은 CLI 버전에 기대므로, 바뀌면 전달하지 않는 쪽으로 멈춘다.
- 사용자가 orchestrator 창만 보면 승인 원문을 목록에서만 읽는다. 길어서 줄인 원문은 파일이나 agent 창에서 확인해야 한다.

## 8. 버린 안

| 안 | 버린 이유 |
|---|---|
| 모두 보류로 돌리고 `hold run`으로 처리 | 셸만 실행할 수 있고, `edit` 권한에서는 평범한 명령도 승인 요청이라 작업이 끊긴다 |
| 자리에 없으면 셸 승인은 거절하고 계속 | 사용자가 답할 기회가 없어진다. 요청은 열어 둔다 |
| `AskUserQuestion` 창으로 전달 | orchestrator가 멈추고, 숫자 한 글자로 선택되며, 4건까지고, claude만 된다 |
| `PreToolUse` `ask` 확인창 | 사유가 약 11줄에서 잘리고 펼칠 수 없다 |
| 훅의 `decision: block`으로 모델 없이 처리 | 차단한 글이 입력창에 남아 다음 입력에 붙는다(실측) |
| orchestrator가 읽고 답을 인자로 넘기기 | 모델의 말은 근거가 아니다 |
| opencode 승인 창(`hctrl hold run`을 ask) | 무엇을 승인하는지(id만) 안 보이고 `Always allow`가 저장된다 |
| 모든 `hctrl`을 ask로 (I) | 빈틈이 남고 bridge에 의존 |
| `up`·`down`·탭 삭제까지 orchestrator에게 | 자신이 닫히고 되돌리기 어렵다 |

## 9. 실측 결과

claude 2.1.358 tmux 대화형(따로 적은 것만 `-p`). 전달 시험은 시험용 `PermissionRequest` 훅(파일을 기다림), 가짜 `hctrl`, 작업 claude(Haiku 5.5) 1~2개와 orchestrator claude.

| 항목 | 결과 | 근거 |
|---|---|---|
| 작업 agent 요청 → orchestrator 창 → 사용자 답 → agent 재개 | **됨** | 두 agent(셸 승인, 선택 질문)가 동시에 물음 → `[hctrl]` 알림 → 목록 → `q1 1번 q2 2번` → 코드가 대화 기록에서 확인 → 둘 다 이어짐 |
| 모델 없이 표시·전달 (`UserPromptSubmit`) | **됨** | `systemMessage` 40줄 전부 표시. orchestrator가 `sleep 30`을 돌리는 동안 친 `q1 1번`도 바로 전달(모델이 생각 중인 순간은 따로 확인 못 함). 작업 알림에도 훅이 불리므로 걸러야 함 |
| 종류별 훅 답 | **됨**: 셸 허용·거절, 파일 쓰기, MCP, 선택 질문, 계획 승인(`updatedInput` 필요) / 계획 승인에 `allow`만: **안 됨** | 기다리는 동안 agent 창에도 확인창이 떠 있음 |
| agent 창에서 먼저 답하기 | **됨** | 도구 실행. 훅 프로세스는 살아 있고 늦은 반대 답은 무시 |
| 질문 창(`AskUserQuestion`)으로 전달 | 됨(쓰지 않음) | 요청 2건을 한 창에 → 허용·거절 선택 → 코드가 도구 결과에서 확인 → 각각 실행·거절 |
| 40분 뒤 답 | **됨** | 2400초 뒤에도 훅 프로세스와 확인창이 남아 있었고, 답한 지 2초 뒤 명령 실행(훅 제한 90000초). 측정 당시 hctrl의 제한은 25시간, 지금은 7일 |
| 훅 제한 시간 초과 | 확인창은 남음 | 제한 15초: 훅이 SIGTERM, 늦은 답은 안 씀, 창에서 답하면 실행 |
| 질문 창에 숫자가 들어옴 | **바로 선택됨** | `2` 한 글자 → 2번 선택, 창 닫힘. 글자 `q`로 시작하면 자유 입력으로 감. 글+Enter는 강조된 선택지를 고름 |
| 훅 `ask` 사유가 긴 여러 줄을 다 보이는가 | **안 됨** | 60줄 사유에서 12줄 + `+24 more lines`, 펼칠 수 없음 |
| `auto on` 확인창에 "다시 묻지 않기" | claude **없음** / opencode **있음** | 화면 |
| `auto on` 확인창 규칙만으로 충분한가 | **안 됨** (v2.47.1에서 고침) | §3 I |
| opencode 확인창에 사유 표시 | **안 됨** | `$ 명령` 앞 8줄, `Allow once / Always allow / Reject` |
| 붙여 넣은 글이 친 글과 구분되는가 | 짧으면 **안 됨** | 1·3줄, 700자: 표시 없음. 5줄·900자부터 `<pasted_content>` |
| 파일 내용·도구 출력이 친 글로 읽히는가 | 안 읽힘 | `tool_result`, 작업 알림 제외 |
| 한 agent의 병렬 확인창 여러 개, 7일짜리 훅 제한 시간, opencode·agy의 off 전달 전 과정, 세션 간 메시지 실전송 | **확인 못 함** | |
