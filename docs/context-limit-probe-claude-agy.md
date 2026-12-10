# context 한도 초과 실측 2: claude · agy · orchestrator 재시작에 필요한 사실

측정일: 2026-12-10. 환경: Claude Code **2.1.316**, agy **1.5.27**, opencode 1.19.4, herdr 0.9.5, hctrl 2.33.0(저장소 소스), WSL2.
opencode 쪽은 [opencode-context-probe.md](opencode-context-probe.md)에 있다. 코드(`src/`, `tests/`)와 다른 문서는 수정하지 않았다.

표기: **실측** = 직접 실행, **소스** = 설치된 실행 파일의 문자열/hctrl 코드를 읽은 것, **추정**, **확인 못 함**.

## 0. 방법과 안전 조치

- `env -i` + `HOME`, `XDG_*`, `CLAUDE_CONFIG_DIR`을 `/tmp/hcq/h`로 분리, 별도 herdr 서버(세션 `hcq`, `hcqj`). 사용자의 로그인(`~/.claude/.credentials.json`, `~/.gemini`)은 쓰지 않았다.
  Claude Code에는 가짜 키(`sk-ant-fake-…`)와 `ANTHROPIC_BASE_URL=http://127.0.0.1:18781`을 줬고, 가짜 Anthropic Messages 서버(`/v1/messages` SSE, 요청 본문 글자÷4를 토큰으로 어림해 한도를 넘으면 400 `prompt is too long: N tokens > M maximum`, 요약 요청은 성공/실패를 고름, 413·임의 메시지 변형 지원)가 받았다. 유료 호출 없음.
- **`STATE_HOME_OVERRIDE` 상속 실수를 처음부터 막은 방법**(지난번에는 watcher·bridge가 실제 `~/.local/state/herdr_ctl`을 썼다):
  `PYTHONPATH`에 `sitecustomize.py`가 든 폴더를 넣었다. 파이썬이 뜰 때마다 환경변수 `HCQ_STATE`를 읽어 `herdr_ctl.project.STATE_HOME_OVERRIDE`를 건다. `hctrl`을 부르는 모든 명령과 herdr 서버를 이 환경으로 띄웠으므로 pane 안의 자식도 상속한다(`_clean_env`는 `PYTHONPATH`를 보존한다).
  **증명한 범위:** watcher, worker(`_worker`), `restart`/`send`/`wait`/`status` CLI. **증명하지 못한 범위(알려진 구멍):** 도구 호출 때 도는 **hook**. claude hook 명령(`unattended.py`의 `PYTHONPATH=<src> hctrl …`)과 opencode plugin의 hook 명령(`ocadapter.plugin_source`의 `env PYTHONPATH=<PKG_PARENT> …`)은 `PYTHONPATH`를 **덮어써서** guard가 빠지고, hook이 `STATE_HOME_OVERRIDE` 없이 실제 상태 폴더를 읽을 수 있다. 이번에는 가짜 모델이 도구를 부르지 않아 hook이 한 번도 돌지 않았고(그래서 새지 않았다), opencode agent는 TUI가 안 떠 돌지도 않았다. 도구 호출을 시키는 다음 실측에서는 guard를 `PYTHONPATH`가 아닌 곳(예: 실제 상태 폴더를 읽기 전용으로 두는 별도 사용자, 또는 hook 명령에 `HCQ_STATE`를 넘기는 시험용 래퍼)으로 막아야 한다.
  확인: 상태 폴더는 `/tmp/hcq/state/pj-…`에 생겼고, 실제 `~/.local/state/herdr_ctl`에는 `pj-*`/`hcq*`가 **0개**, `panes.json`의 md5는 처음과 같다. 그 폴더의 다른 변화(`liveproj0-*`, `herdr-ctrl-…`, `opencode-agents.json`)는 다른 agent가 도는 동안 생긴 것이다(내 프로젝트 이름이 아님).
  `watch`(orchresume 포함)를 실제로 띄운 구간에서도 같다.
- 끝난 뒤 herdr 서버·watcher·claude·가짜 서버를 종료하고 `/tmp/hcq`를 지웠다. 포트 18781/18771 해제. 사용자 `~/.claude`에 `*hcq*` 프로젝트 폴더 없음. agy는 로그인이 필요해 격리 환경에서는 시작 화면까지만 봤다(§B).
- 측정 중 1.x opencode TUI가 이 환경에서 시작하지 못했다(`loading path=…/opencode.json` 로그 뒤 3분 넘게 멈춤. 지난번 같은 설정은 됐다; `ANTHROPIC_*` 환경 제거, node_modules 재설치로도 안 풀림, 원인 불명). 그래서 opencode orchestrator의 live 시험은 못 했다(§C3).

## A. claude

### A1. context 초과 때 보이는 것 (실측, 가짜 서버)

| 항목 | 내용 |
|---|---|
| 화면 | `⎿  Context limit reached · /compact or /clear to continue` (뒤에 `✻ Worked for 2s · done 12:29 PM`). **`API Error`로 시작하지 않는다.** auto-compact가 꺼진 경우의 문구 변형 `… · auto-compact is off · /config to turn it on`이 번들에 있다(소스, 실행은 안 함) |
| 상태(herdr) | `working` → `idle`/`done`. **`blocked`가 없다** (0.1초 폴링) |
| transcript(jsonl) | 마지막 assistant 행: `error:"invalid_request"`, `isApiErrorMessage:true`, 본문 `Prompt is too long` (화면 문구와 다름). 그 앞에 reactive compact의 흔적(`system/compact_boundary`, `isCompactSummary:true` 행) |
| 화면 문구가 달라지는 경우 | 같은 400이라도 메시지가 `input length and \`max_tokens\` exceed context limit…`이면 같은 `Context limit reached`. **HTTP 413**(`Request exceeds the maximum allowed number of bytes`)이면 `● Request too large (max 32MB). Accumulated images and attachments in the conversation pushed the request over the limit. Run /compact, or double press esc to go back and remove attachments.`(30초 걸림, `Churned for 30s`) — 이쪽은 `●` 블록 |

### A2. auto-compact 동작

- **사후(reactive)는 실측:** 400 `prompt is too long`을 받으면 Claude Code가 자동으로 요약(compact) 요청을 보내고(`CRITICAL: Respond with TEXT ONLY…`), 성공하면 요약으로 대화를 바꿔(`compact_boundary`) 같은 요청을 다시 보낸다. 큰 입력이 그대로 남아 다시 넘치면 위 화면으로 끝난다(마지막 사용자 입력은 요약 뒤에도 남는다).
- **compact도 실패하면(실측):** 요약 요청이 거절되면(`--compact fail`) 요약 입력을 줄여 가며 재시도(한 번에 6~7건), 마지막에 같은 `Context limit reached`로 끝난다. 번들에 `[earlier conversation truncated for compaction retry]`, `Conversation too long. Press esc twice to go up a few messages and try again.`, `Not enough messages to compact.`가 있다(소스).
- **선제(proactive)는 확인 못 함:** 응답의 usage가 한도에 가까우면 도는 auto-compact를 `CLAUDE_CODE_AUTO_COMPACT_WINDOW=20000`, `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=5`로 일으키려 했으나(13K~20K 토큰 보고) 요약 요청이 나가지 않았다. 환경변수 이름은 번들에 있다(소스). 가짜 서버가 보고한 모델 이름(`claude-opus-5-5`) 때문일 수 있다(추정).

### A3. 현재 hctrl 판정 (실제 함수 호출, 실측)

| 화면 | `runner.classify_llm_error` | `orchresume.claude_screen_error` |
|---|---|---|
| `⎿  Context limit reached · /compact or /clear to continue` (실제 화면, 작업 agent와 orchestrator 둘 다) | **None** | **None** |
| 400 `input length and max_tokens…` 변형(`Context limit reached`) | None | None |
| 413 `● Request too large (max 32MB)…` | None | None (`_last_block`은 `Request too large (max 32MB). Accumulated`로 잡히지만 `API Error`로 시작하지 않음) |
| 대조: `● API Error: 529 Overloaded…` | 'retry' | `('retry', 'API Error: 529 …')` |

즉 이 화면을 'retry'로 **잘못 보지 않는다**(`LLM_ERR_RE`의 `API Error` 부분에 걸리지 않음). 대신 **아무 것도 보지 못한다**: `hctrl status`는 `done`, `hctrl watch`를 45초 돌려도 `answers.jsonl`/재개 입력이 없었다(claude orchestrator `y-orch`가 이 상태). `claude_turn_ended`는 오류 행(`isApiErrorMessage`)을 건너뛰고 더 이른 정상 답을 찾는 구조라, 실제 `since`(오류 시각)를 주면 False일 것이다(추정; `since=0`으로 부르면 True라 시험은 의미 없었다).
부수 관찰: 막힌 orchestrator에 hctrl이 보낸 알림(`[hctrl] 'c9'가 새 설정으로 재시작됐습니다.`)도 같은 `Context limit reached`로 끝났고, 알림을 받을 때마다 orchestrator가 막힌 큰 대화를 다시 보낸다(요청 로그).

### A4. 복구 수단 (실측)

| 수단 | 결과 |
|---|---|
| (a) 같은 대화에 "이어서" | **다시 실패**(0.5~1초, 같은 요청 크기) |
| (b) `/compact` | 요약이 성공하는 환경이면 `Compacted (ctrl+o to see full summary)`, 이어서 입력하면 정상 응답(13K 토큰). 요약도 실패하는 환경(`fail`)이면 같은 화면. 첫 시험은 정상화(요약 요청이 큰 입력을 뺀 크기로 나감). 두 번째 시험은 작업 중에 입력해 붙여넣기와 섞여 **깔끔하지 못해** 결론을 내지 않는다 |
| (c) `claude --resume <id>` 재시작 | 재시작 자체는 됨. **첫 입력에서 같은 오류**(요청 42K, compact 시도 6건 후 같은 화면) |
| (d) `hctrl restart c9 --no-handoff` | **정상**, 14초. 새 transcript, 새 대화(첫 요청 어림 13K 토큰), **역할 유지**(첫 요청에 role 문구가 있음; claude는 `--append-system-prompt-file <briefs/c9.start.md>`로 시스템 프롬프트에 넣음). 재시작 직후 요청 로그에 크기 44K 토큰의 `remember: …` 요청이 한 번 더 보였는데, 이는 c9가 아니라 **막혀 있던 `y-orch`**의 것으로 보인다(`restart`가 보낸 `[hctrl] 'c9'가 새 설정으로 재시작됐습니다.` 알림을 받은 y-orch가 자기 대화를 다시 보냄. y-orch 화면에 그 알림과 `Context limit reached`가 나란히 있었다; 추정). orchestrator `y-orch`도 같은 방식으로 12.5초에 재시작(§C) |

claude는 `blocked`가 없으므로 `herdr agent prompt`가 그대로 통하고 `restart`의 `stuck` 처리도 필요 없다.

## B. agy (1.5.27)

| 항목 | 결과 |
|---|---|
| 가짜 서버로 돌릴 방법 | **확인 못 함 (추정: 불가)**. 확인한 것: agy는 Google 로그인(`Select login method: 1. Google OAuth / 2. Use a Google Cloud project`)이 있어야 시작하고, 격리 `HOME`에서는 그 화면에서 멈춘다. 번들에는 Google 쪽 gRPC 서비스(`exa.api_server_pb…`)가 들어 있고 base URL 재지정 설정은 찾지 못했다(`GOOGLE_GEMINI_BASE_URL` 문자열은 있으나 agy 설정인지 불명). `2. Use a Google Cloud project` 선택지와 `GOOGLE_GEMINI_BASE_URL`은 **시험하지 않았다**(Google 계정/프로젝트가 필요할 것으로 추정). 사용자 로그인은 쓰지 않았다 |
| 자체 compaction 유무 | **있음(소스)**: `Compact the conversation now (summarize history to free up the context window).`(사용자/내부 명령 문구), `Earlier turns were deterministically compacted to stay within the context window.`(번들 안내문), 응답 오류 문자열 `the input token count exceeds the maximum number of tokens allowed`(Google API 오류). 언제 도는지(임계값)와 실패 시 화면은 **확인 못 함** |
| 기존 transcript(읽기만) | `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl` 9개 대화. 레코드 type은 `GENERIC`, `PLANNER_RESPONSE`, `SYSTEM_MESSAGE`, `USER_INPUT`뿐이고 `prompt is too long`, `token count exceeds`, `compacted`, `RESOURCE_EXHAUSTED`, `Compact the conversation`은 **0건**. `context window`는 15개 파일에 있으나 도구 출력(파일 내용) 쪽이다. 실제 overflow 사례는 없다 |
| `hctrl restart --no-handoff` | **실행은 확인 못 함**(로그인 필요). 코드: agy는 claude와 달리 시스템 프롬프트 인자가 없어 `up.py`가 `brief_prompt(brief)`를 **첫 지시로 입력**한다(`kind != claude`, resume 아님). 로그인/폴더 신뢰 화면이면 `pending_brief`로 미뤘다가 `deliver_pending_brief`가 화면이 준비되면 넣는다. agy readonly orchestrator는 인수인계 파일을 쓸 수 없어 원래 `--no-handoff`로만 재시작된다(`agy.handoff_blocked`). 이전 측정(주석: agy 1.5.25, 런 j0050/j0051)에 근거 |
| hctrl 현재 판정 | `orchresume._hit`는 agy에서 `screen_limit`(쿼터/사용 한도 문구)만 본다. context 초과 문구는 모른다(모양 자체를 못 봄) |

## C. orchestrator 재시작에 필요한 사실

### C1. 새 대화로 시작하는 orchestrator에게 hctrl이 줄 수 있는 정보 (코드 + 실측)

| 정보 | 지금 어디에 있나 |
|---|---|
| 역할·규칙 | 이미 감: `briefs/<orch>.start.md`(claude는 시스템 프롬프트 인자, 그 밖은 첫 지시). 내용: 탭의 작업자, flow, 명령 사용법. **프로젝트 목표는 "(사용자가 hctrl ask로 전달)"** — 새 대화는 목표를 모른다 |
| 사용자의 마지막 요청 | **`hctrl ask`의 글은 hctrl이 저장하지 않는다**(`orchestrator.ask` → `start_ask`는 예산 시작 시각만 쓴다. `watch.py`/`cli.py`/`ui`의 로그(`log_line`, `hc.log`)와 `unattended.audit` 호출을 grep했으나 ask 본문을 기록하는 곳이 없다: `asked` 감사 줄은 agent의 질문용). 글은 orchestrator의 대화 기록에만 있다: claude `~/.claude/projects/*/<session>.jsonl`(`orchestrator._user_text`가 이미 "사람이 친 글"을 가려내는 규칙을 가짐, `[hctrl]`·`<…>` 시작 제외), opencode 1.x `opencode.db`의 `message`/`part`(`opencode_last_user_prompt`는 시각만 돌려주지만 같은 쿼리로 `text`도 읽을 수 있음; DB 경로는 `XDG_DATA_HOME`을 따름). 2.x는 같은 DB의 `session_message`(스키마 확인) 또는 서비스 `GET /api/session/<id>/message`를 읽어야 하며 이 쿼리로는 안 됨(미시험), agy `brain/<id>/…/transcript.jsonl`의 `USER_INPUT`. 창에 직접 입력한 글도 같은 기록에 남는다. 세션 id는 herdr `agent_session.value`. 단 **"가장 마지막 한 건"이 아니라 이 요청이 아직 진행 중인 그 요청인지**는 기록만으로 알 수 없다 |
| 탭의 task.md | 경로 규칙: `<프로젝트>/.herdr-flow/work/<탭>/`(`up.py`의 탭 작업 폴더). hctrl은 task.md라는 이름을 알지 못한다(폴더만 정의, 탭 종료 시 삭제 대상) |
| 진행 중인 run/job | `orch-jobs.json`(secure_dir, 7일): orchestrator가 시작한 job id, 시작 시각. 본체는 `.herdr-flow/runs/<id>/run.json`(상태 `pending/running/question/…`, 단계, `pid`)과 `step-N.md`(결과 파일). 실측: `hctrl status`가 "실행 중: j0002 (send:c9) 단계 1/1", c9에 "잠금: j0002 사용 중" 표시 |
| 대기 중인 질문 | `unattended.pending(project, tab)`(`hctrl pending`). 질문 id, 에이전트, run |

### C2. run/job이 있을 때 orchestrator를 재시작해도 안전한가 (실측)

- **`--detach`로 시작한 job/run(brief가 권장하는 형태): 안전.** worker(`_worker <id>`)는 `start_new_session`으로 분리돼 있다. 실측: `hctrl send c9 … --detach`(j0002) 실행 중에 `hctrl wait`를 `kill -9` 해도 run은 `running`으로 계속됐고 worker 생존, 다시 `hctrl wait j0002`가 이어서 기다렸다(종료 코드 0). **orchestrator를 `hctrl restart y-orch --no-handoff`로 재시작(12.5초)해도 j0002는 `running`, c9의 잠금 유지.** 에이전트 잠금은 `restart`가 대상(orchestrator) 이름으로만 잡는다.
- **`--detach` 없이 시작한 job: 위험할 수 있다(SIGTERM 모사 한 번만 본 것).** `hctrl send`가 orchestrator의 도구 프로세스 안에서 `execute`한다. 그 프로세스 그룹에 SIGTERM을 보내자 run이 **`stopped`**로 기록됐고 worker는 없었다. 실제 Claude 종료가 자식을 SIGTERM으로 죽이는지는 **확인 못 함**(SIGKILL이면 `run.json`이 `running`으로 남고 `wait`가 나중에 `failed`로 바꿀 것: 코드 `wait`의 `same_process_alive` 분기, 추정). 또 `watch.restart`는 대상이 `working`이면(최대 1800초) 끝날 때까지 기다리므로, orchestrator가 비분리 `send`를 **블록하고 있는 동안**에는 재시작이 그 job을 끊지 않는다. 실제 위험은 **턴이 끝났는데 Claude가 백그라운드로 넘긴 긴 명령**이 재시작 때 죽는 경우다(미실측). `hctrl resume <id>`로 이어 갈 수 있다(코드 `prepare_resume`, 실행은 안 함).
- 새 orchestrator는 job id를 모르므로, `orch-jobs.json`/`hctrl status`에서 찾아 알려 줘야 한다(위 C1).
- **재시작 알림:** 작업 agent를 재시작하면 hctrl이 orchestrator에 `[hctrl] '<agent>'가 새 설정으로 재시작됐습니다.`를 보낸다. orchestrator가 막힌 상태면 이것도 오류로 끝난다(실측).

### C3. `orchresume`의 현재 처리

- **claude orchestrator(실측):** context 초과 화면은 `claude_screen_error` → None. `watch`를 45초 돌려도 재개·`llm_skip` 기록이 없었다. 상태는 `done`/`idle`이라 `blocked` 단서도 없다.
- **opencode orchestrator(소스 + 이전 실측):** 1.x는 `ad.llm_status(...)`, 2.x는 `llm_blocked_now`가 판정하는데 둘 다 context 오류에는 None(opencode-context-probe.md §4). `_why_none`도 그 경우를 "skip"으로 남기지 않는다(오류 기록은 있으나 재개 대상이 아님). **live 실측은 못 했다**(위 §0의 TUI 시작 불가).
- **agy orchestrator:** `screen_limit`만(쿼터). context 초과는 보지 못한다.
- 결론: 세 종류 모두 지금은 context 초과를 "오류"로 인식하지 못해 **아무 일도 하지 않는다**(재개 입력이 나가지도, 알림이 가지도 않음). 그래서 이번 기능의 감지 신호는 새로 만들어야 한다(claude: 화면 `Context limit reached` + 마지막 transcript 행의 `isApiErrorMessage`/`Prompt is too long`; opencode: 지난 문서의 표지).

## D. 확인 못 한 것

- claude의 선제 auto-compact(환경변수 시도로는 재현 안 됨), 실제 Anthropic 응답 원문(가짜 서버의 400/413으로 대신), 이미지·큰 파일로 넘칠 때의 화면 전체.
- agy: 가짜 서버로의 실행, 실제 overflow 화면과 기록, auto-compaction 임계값, `restart --no-handoff`의 live 동작.
- opencode orchestrator의 live 시험(TUI 시작 불가), 2.x orchestrator.
