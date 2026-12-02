# 무인 모드 실측 기록 (P0/P1)

측정일: 2026-11-15. 환경: herdr 0.9.1, Claude Code v2.1.316 (haiku), opencode 1.19.4 (GLM-4.7), WSL2.
버리는 herdr 세션(`hctrl-p0`, `hctrl-p1`)에서 `hctrl up`으로 agent를 띄우고 `herdr agent prompt/read/send-keys`로 측정했다.

## 1. 화면 기반 (herdr 상태 + 키 입력)

| 상황 | herdr 상태 | 화면 단서 | 응답 키 | 결과 |
|---|---|---|---|---|
| claude 폴더 신뢰 대화상자 (시작 시) | blocked | "Quick safety check", 커서가 "No, exit"에 있음 | `down enter` (숫자 무효) | 수락. **Enter만 보내면 agent가 종료됨** |
| claude Bash 승인 | blocked (3–7초 뒤) | "Bash command", 점선 사이 명령, "Do you want to proceed?" 1 Yes / 2 항상 허용 / 3 auto mode 전환 / 4 No | `1` | 실행, 권한 모드 유지 |
| claude 거부 (Esc) | blocked → done | "Interrupted · What should Claude do instead?" | `esc` | 실행 안 됨, **턴 종료** |
| claude Write 승인 | blocked | "Do you want to create X?" 1 / 2(accept edits 전환) / 3 No. VS Code diff도 열림 | `1` | 생성됨 |
| AskUserQuestion | blocked (권한 요청과 같은 상태) | "☐ 제목", 1..n 선택지, "Type something.", "Chat about this" | 숫자 | 즉시 제출 후 진행 |
| 텍스트로 질문하고 턴 종료 | done | 마지막 메시지가 질문 | (후속 지시) | **상태만으로는 완료와 구분 불가** |
| opencode bash 승인 | blocked (~25초 뒤) | "△ Permission required", "Allow once / Allow always / Reject" | `enter` | Allow once로 실행 |
| opencode 거부 | blocked → done | — | `esc` | 실행 안 됨 |

- 권한 대화상자에는 영구적으로 권한을 넓히는 선택지("항상 허용", "auto mode 전환", "Allow always")가 기본으로 들어 있다. 응답 키를 LLM이 고르게 하면 안 된다.
- `blocked`는 권한 요청, 질문, 신뢰 대화상자를 모두 포함한다. 화면 문구로만 구분할 수 있다.
- herdr `agent get`에는 요청 내용이 없다. claude transcript JSONL 마지막 줄에는 대기 중인 `tool_use`(이름, 입력)가 있다.
- 프롬프트를 보낸 직후 상태가 잠시 이전 턴의 `done`으로 남아 있다. 완료 판정 전에 `working`으로 바뀌는 것을 먼저 기다려야 한다.
- (live 테스트에서 발견) `herdr agent prompt --wait`는 제출 후 **처음 관측한** idle/done에서 반환한다. claude가 생각을 마치고 도구를 호출하기 직전에 잠깐 done/idle을 보일 때가 있다. 그래서 결과 파일이 없을 때 바로 실패로 처리하면, 그 직후 뜬 승인 대화상자(훅 질문)를 놓친다. runner는 결과 파일이 없으면 `HC_SETTLE_S`(기본 3초) 동안 상태를 더 지켜본다.
- 폴더 신뢰 대화상자를 수락한 직후 claude는 몇 초 더 초기화한다. 이때 보낸 프롬프트는 `agent_prompt_stalled`가 된다.

## 2. claude PermissionRequest 훅 (`--settings`로 주입)

| 항목 | 결과 |
|---|---|
| 호출 시점 | 대화상자를 띄우는 것과 **동시에** 훅이 실행된다. 화면에 대화상자가 그대로 보이므로 사람이 먼저 답할 수도 있다 |
| 입력 (stdin JSON) | `hook_event_name`, `tool_name`, `tool_input`, `permission_mode`, `permission_suggestions`(영구 규칙 제안), `session_id`, `transcript_path`, `cwd` |
| 환경 변수 | `HERDR_PANE_ID`, `HERDR_SESSION`, `HERDR_SOCKET_PATH`, `CLAUDE_PROJECT_DIR`, agent 시작 시 넘긴 `HC_*` 포함 → 훅이 어느 agent인지 알 수 있다 |
| 블록 대기 | 훅이 40초 이상 결정을 기다려도 정상 동작한다(훅 timeout 120초로 설정). 대기 중 herdr 상태는 `blocked` |
| allow 반환 | "Allowed by PermissionRequest hook", 대화상자 닫히고 실행된다. 권한 모드 유지 |
| deny + message 반환 | "Denied by PermissionRequest hook", **턴은 계속되고** 모델이 Reason 문구를 받아 대응한다 (Esc와 다름) |
| deny (message 없음) | 실행 안 됨, 모델이 거부를 인지하고 턴 종료 |
| 무출력 | 대화상자로 넘어간다 (사람이 처리) |
| AskUserQuestion | **이 훅을 거친다.** `tool_input.questions`가 구조화되어 들어온다. `allow` + `updatedInput`에 `answers: {질문: 선택 label}`을 넣으면 "User answered Claude's questions"로 처리되고 진행된다 |
| acceptEdits 모드 | `echo > file` 같은 흔한 파일 명령은 묻지 않고 승인한다. 훅도 호출되지 않는다 |

## 3. hctrl 기존 동작에서 발견한 문제

- `permission: ask`는 인자를 넘기지 않아서, claude가 계정 기본값인 auto mode로 시작했다. `--permission-mode default`를 명시하면 manual mode로 시작한다.
- hctrl은 permission 인자를 사용자 `args` 뒤에 붙인다. 그래서 `args`에 넣은 `--permission-mode`가 덮어써지고, `hctrl check`는 경고하지 않는다.
- README는 `edit`를 "명령 실행은 승인 요청"이라고 설명하지만, 흔한 파일 명령은 승인 없이 실행된다.
- 처음 보는 폴더에서는 신뢰 대화상자 때문에 `blocked` 상태로 시작한다. `tests/test_live_agent.py`의 주석과 다르다.

## 4. 설계 결론

- claude 작업 agent의 승인/질문은 **PermissionRequest 훅**으로 처리한다. 화면 파싱이나 키 입력이 필요 없고, 입력이 구조화되어 있으며, 실패하면 자연스럽게 대화상자(사람)로 넘어간다.
- opencode는 훅이 없어 화면 파싱과 고정 키 입력이 필요하다. 1차 범위에서 제외하고 지금처럼 사람에게 넘긴다.
- 텍스트로 묻고 끝나는 질문은 결과 파일 규약(`## QUESTION`)으로 감지한다.

## 2단계 실측 (2026-11-29)

환경: herdr 0.9.5, Claude Code v2.1.316 (haiku), WSL2. 별도 herdr 세션(`p2probe`)에서 측정했고 끝난 뒤 중지했다. 실험 파일은 `/tmp/p2probe/`(가짜 `hctrl` 스크립트, 가짜 API 서버, 플러그인, 훅 스크립트). 가짜 `hctrl`은 PATH 앞에 두고 호출 기록만 남긴다. 제품 코드는 고치지 않았다.

### P1·P2 확인창 (`permissions.ask`)
`claude --model haiku --permission-mode <모드> --allowedTools 'Bash(hctrl:*)' --settings {"permissions":{"ask":["Bash(hctrl auto on:*)"]}}`

| 명령 | default | acceptEdits | auto | bypassPermissions |
|---|---|---|---|---|
| `hctrl auto` | 확인 없이 실행 | 같음 | 같음 | 미측정 |
| `hctrl auto off` | 확인 없이 실행 | 같음 | 같음 | 미측정 |
| `hctrl auto on approve --for 1h` | **확인창** | **확인창** | **확인창** | **확인창** |

- `ask` 규칙이 `--allowedTools`의 허용 규칙보다 우선한다. 확인창 문구: "Permission rule Bash(hctrl auto on:*) requires confirmation for this command." (auto 모드는 "Ask rule … overrides auto mode"). 선택지는 **1. Yes / 2. No 뿐**이다(영구 허용·모드 전환 선택지 없음). herdr 상태는 `blocked`.
- 확인창이 뜨기 전 `hctrl auto`, `hctrl auto off`는 각각 한 번만 실행됐다.
- bypassPermissions에서도 ask 규칙은 확인창을 띄운다. 그래도 설계대로 bypass orchestrator는 `on`을 거부하는 게 안전하다(다른 경로의 권한은 전부 우회되므로).

### P3 플러그인 커스텀 명령 (`--plugin-dir`)
```
plugin/
├── .claude-plugin/plugin.json     {"name":"hctrlprobe","version":"0.0.1","description":"…"}
└── commands/
    ├── hctrl-auto.md              frontmatter: description, disable-model-invocation: true
    └── …
```
- 명령은 **`/<플러그인이름>:<명령>`으로 네임스페이스가 붙는다**: `/hctrlprobe:hctrl-auto`. `/hctrl`을 치면 메뉴에 `(hctrlprobe) 설명`과 함께 나온다. `/hctrl-auto`만 입력하고 Enter하면 메뉴의 첫 후보(`/hctrlprobe:hctrl-auto`)로 확정돼 실행됐다. 단, 접두사 `/hctrl`로 시작하는 다른 후보가 있으면 그쪽이 먼저 뽑힐 수 있어 확실한 이름은 아니다. 플러그인 이름을 `hctrl`로 하면 `/hctrl:auto` 형태다. **`/hctrl-auto` 그대로의 이름은 플러그인으로는 만들 수 없다**(프로젝트 `.claude/commands/`는 미실험).
- `disable-model-invocation: true`: 모델이 Skill 도구로 부르면 "cannot be used with Skill tool due to disable-model-invocation. Ask the user to run … themselves" 오류로 거부된다. 이 값이 없는 대조 명령은 모델이 호출했다. 사용자가 직접 입력하면 실행된다.

### P4 PermissionRequest 훅 `*`, 무출력 exit 0
- 훅이 아무것도 출력하지 않고 종료하면 평소 확인창이 그대로 뜬다(3회 모두 "Do you want to proceed?"). 훅은 확인창이 뜨는 시점에 동시에 한 번 실행됐다.
- 지연: 확인창까지의 시간은 훅 유무와 구분되지 않았다(훅 있음 4.1~7.1초, 없음 2.4~5.6초, 모델 응답 시간이 지배). 훅 자체 비용은 `python3` 기동 0.04~0.06초, `import herdr_ctl.cli`까지 포함하면 0.16~0.42초.

### P5 훅이 끝난 뒤의 확인창
- 훅이 `timeout`(5초)을 넘기면 프로세스가 종료되지만 **확인창은 그대로 남는다**(40초 이상 확인). 훅은 대화상자와 동시에 시작됐으므로, 훅이 늦게 끝나도 화면의 확인창은 사용자가 처리할 수 있다.
- 훅 종료 후 승인을 외부에서 전달하는 방법: **herdr 화면 키 입력(`herdr agent send-keys <agent> 1`)뿐**이다. 키 `1`을 보내자 실행됐다. 훅 쪽 채널은 없음(훅은 이미 끝남). `--permission-prompts`/`--permission-prompt-tool`은 `--print` 전용이라 대화형에는 쓸 수 없다. → hctrl이 고정 키(허용 `1`/거부 `2`)만 보내는 방식은 가능하지만, 기존 결정(응답 키는 LLM이 고르지 않는다)과 영구 허용 선택지 위험을 다시 따져야 한다.

### P6 응답 대기 중 화면에서 계속 바뀌는 영역
가짜 API가 응답을 안 주는(300초 hang) 상태에서 2초마다 화면을 읽은 결과:
- 바뀌는 곳은 **스피너 줄 하나**뿐이다: `<글리프> <동사>… (<경과>[ · ↓ N tokens | thinking])`. 글리프(`✻ ✽ ✢ · *`)가 돌고, 동사(Schlepping/Simmering/Grooving…)가 임의로 바뀌며, 경과 시간이 2초 단위로(`17s`→`1m 8s`) 늘고, 토큰 수가 늘어난다. 처음 약 15초는 괄호 없이 `Schlepping…`만 나온다.
- 하단 상태줄(모델 | 컨텍스트 % | 폴더 | 모드, `current/weekly` 사용량)은 거의 안 바뀌지만, 토스트("Advisor Tool … /advisor")와 `← for agents` 힌트가 나타났다 사라지고, 사용량 %와 리셋 시각은 가끔 바뀐다. 입력창 위 구분선·`❯`는 고정.
- 따라서 **마지막 입력창 위의 스피너 줄(정규식 `^\S [^\s]+… ?(\(.*\))?$` 형태)과 하단 상태줄 3~4줄을 빼고** 나머지를 해시하면, 응답이 멈춘 동안 "무변화"가 된다. 모델이 글을 쓰는 중에는 본문이 계속 바뀌어 변화로 잡힌다(진행 신호).
- API가 재시도 중일 때는 스피너 대신 `✻ <오류> · Retrying in Ns · attempt k/10` 줄이 1초마다 카운트다운하며 바뀐다(아래 P7).

### P7 API 오류
`ANTHROPIC_BASE_URL`을 `http://127.0.0.1:<포트>`로 둔 가짜 서버(요청 기록용)가 모든 `/v1/messages`에 529/429/500을 돌려주게 했다.

| 응답 | 재시도 중 화면 (상태 `working`) | 최종 화면 | 최종 herdr 상태 |
|---|---|---|---|
| 529 | `✻ 529 Overloaded · Retrying in 4s · attempt 4/10` + `⎿ If it persists, check your inference gateway (…)` | `● API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment. If it persists, check your inference gateway (…)` / `✻ Worked for 2m 55s · done` | **done** |
| 429 | `✻ …rate limit · Retrying in Ns · attempt k/10` | `● API Error: Server is temporarily limiting requests (not your usage limit) · Number of request tokens has exceeded your per-minute rate limit` | **done** |
| 500 | `✻ 500 Internal server error · Retrying in Ns · attempt k/10` | `● API Error: 500 Internal server error. This is a server-side issue, usually temporary — try again in a moment.` | **done** |

- 재시도: **첫 요청 + 10회 재시도 = 요청 11번, 약 3분 4초~3분 12초** 동안(529: 10, 1, 1, 2, 4, 10, 17, 35, 36, 36, 32초 간격, 지수 증가 후 약 35초 상한, 난수 섞임). 모든 재시도가 끝나면 오류 줄을 남기고 턴이 끝나며 상태는 `done`(오류 때문에 `idle`/`blocked`가 되지 않음).
- 재시도 중에는 상태가 계속 `working`이고 화면에 이미 "529 Overloaded"가 보인다. 그래서 오류 문구만으로 판단하면 아직 재시도 중인 작업을 오류로 오인할 수 있다 → **`idle`/`done`이고 마지막 몇 줄에 `API Error:`가 있을 때**만 오류로 보는 2-8 규칙이 맞다. 오류 줄은 `● API Error: …` 고정 접두사라 패턴으로 쓰기 좋다(영문 고정, 429는 "Server is temporarily limiting requests").
- 연결 거부(서버 다운)와 401/403 등은 측정하지 않았다.

### P8 커스텀 명령 `!` 사전 실행과 deny
`--settings {"permissions":{"deny":["Bash(hctrl auto on:*)"]}}`, `--allowedTools 'Bash(hctrl:*)'`.

| 경로 | 결과 |
|---|---|
| 명령 본문의 ``!`hctrl auto on …` `` (frontmatter에 allowed-tools 없음) | **차단**: "Shell command permission check failed for pattern … Permission to use Bash with command … has been denied." 실행 안 됨 |
| 같은 본문 + `allowed-tools: Bash(hctrl auto on:*)` | **차단** (같은 오류). allowed-tools가 deny를 이기지 못한다 |
| 모델의 Bash 도구 호출 | **차단**: "Error: Permission to use Bash with command … has been denied." |
| 사용자가 프롬프트에 직접 입력한 `!hctrl auto on approve --for 3h` (bash 모드) | **실행됨**(가짜 hctrl 기록 확인). 출력이 대화에 들어가 모델도 볼 수 있다 |

- 즉 명령 본문의 `!`` ` `` 사전 실행은 deny 아래에서 쓸 수 없다. 사용자가 **직접 타이핑하는 `!` bash 모드만** deny를 우회한다(모델은 흉내 낼 수 없음). 따라서 "deny로 모델 호출을 막고 사용자가 `!hctrl auto on …`를 직접 입력"하는 B안은 성립하지만, `/hctrl-auto`가 사용자 대신 `!`를 실행해 주지는 못한다. `/hctrl-auto`는 안내 문구(입력할 정확한 `!` 명령)만 보여 줄 수 있다.

### Q1 늦은 답 계속 받기: 긴 훅 timeout과 사람의 화면 처리 (2026-11-29)

환경: claude v2.1.316 (haiku), 별도 herdr 세션(`q1probe`, 측정 후 중지). 훅은 `timeout: 86400`(24시간)으로 설정하고 90초 동안 자다가 `allow`를 출력하는 스크립트(`/tmp/q1probe/hook_long.py`). 권한 모드 default, `touch` 명령으로 확인창을 유도했다.

| 확인 | 결과 |
|---|---|
| claude가 `timeout: 86400`을 받아들이는가 | **예**. 시작 경고 없이 설정이 적용됐고 훅이 실행됐다 |
| 훅이 도는 동안 화면 확인창도 떠 있는가 | **예**. herdr `blocked`, "Do you want to proceed?" 1 Yes / 2 / 3 / 4 No가 그대로 보인다 |
| 사람이 `1`(허용)로 처리하면 | 명령이 실행되고 turn이 계속된다. **훅 프로세스는 정리되지 않고** 원래 시간(90초)까지 계속 살아 있다. 늦게 낸 `allow` 출력은 **무시**됐다(추가 동작 없음) |
| 사람이 `4`(No)/거절로 처리하면 | 명령은 실행되지 않고 turn이 끝난다. 훅 프로세스는 **즉시 종료**됐다(로그에 end가 없음 = 중단됨). 훅의 늦은 `allow`도 적용되지 않았다 |

결론: **성공**. 긴 timeout을 줘도 되고, 화면 확인창과 훅이 공존하며, 사람이 먼저 처리하면 훅 출력은 무시된다. 단 허용으로 처리한 경우 훅 프로세스가 스스로 끝나지 않으므로, hctrl 훅은 화면 처리를 감지(`blocked`에서 벗어남)하면 직접 종료해야 한다(기존 "화면에서 직접 처리됨" 로직).

## opencode 1.x 실측 (2026-11-29)

환경: opencode 1.19.4 (모델 zai/glm-4.7), oh-my-openagent(전역 plugin)와 herdr plugin(`~/.config/opencode/plugins/herdr-agent-state.js`)이 켜진 상태, herdr 0.9.5. 별도 herdr 세션 `ocprobe`(측정 후 중지), 실험 파일은 `/tmp/ocprobe/`(프로브 plugin `probe-plugin.js`, 설정 `opencode*.json`, 가짜 hctrl, 가짜 API 서버). plugin은 `OPENCODE_CONFIG`로 가리킨 설정에서만 불렀고, `~/.config/opencode`는 수정하지 않았다(파일 시각 불변). 가짜 `hctrl`은 PATH 앞에 두고 호출 기록만 남긴다.

| # | 결과 |
|---|---|
| P1 | **`permission.ask` 훅은 1.19.4에서 호출되지 않는다.** `permission.ask`를 정의하고 `output.status`를 allow로 줘도(3회, `allevents` 포함) 호출 기록이 없고 화면 확인창이 그대로 뜬다. 대신 plugin의 `event` 훅으로 `permission.asked` 이벤트가 온다(P2). 확인창은 사용자가 처리할 때까지 떠 있고, 이벤트와 API 응답을 20초 늦춰도 기다렸다(시간 제한 관찰 못 함, 90초 이상은 측정 안 함). |
| P2 | 이벤트 `permission.asked` = `{id, sessionID, permission:"bash", patterns:["touch …"], metadata:{command}, always:["touch *"], tool:{messageID, callID}}`, 처리되면 `permission.replied` = `{sessionID, requestID, reply:"once"\|"reject"}`. 응답 API: **`client.postSessionIdPermissionsPermissionId({path:{id:<sessionID>, permissionID:<id>}, body:{response:"once"\|"always"\|"reject"}})`** → `{data:true}`. `once`면 확인창이 닫히고 명령이 실행되며 turn이 끝난다(herdr `idle`). `reject`면 실행되지 않는다. **이미 화면에서 처리한 뒤** API를 보내면 `PermissionNotFoundError`(오류 응답, 부작용 없음) → "먼저 온 쪽이 처리" 구조가 그대로 성립한다. v1 client에는 `client.permission.*`이 없다. 대화상자 선택지: Allow once / Allow always / Reject(화면 키 `enter`=once). |
| P3 | 선택 질문 도구 **`question`이 있다**(`tool.execute.before question`). 이벤트 `question.asked` = `{id, sessionID, questions:[{question, header, options:[{label, description}]}], tool}`, 응답 후 `question.replied` = `{sessionID, requestID, answers:[["Dog"]]}`. 화면에는 선택지 + "Type your own answer". 응답 API: **`client._client.post({url:"/question/{requestID}/reply", path:{requestID}, body:{answers:[[label]]}})`** → `true`, 질문 창이 닫히고 agent가 이어서 진행한다. (`client.question.*`은 v1 client에 없고, `serverUrl`(`http://localhost:4096/`)로의 `fetch`는 응답이 없었다 — plugin 안에서는 `client._client`를 써야 한다.) reject 경로(`/question/{id}/reject`)는 측정하지 않았다. |
| P4 | `OPENCODE_CONFIG`가 가리키는 설정의 `"plugin": ["file:///절대경로.js"]`를 **불러온다**(`export default {id, server}` 형태). 전역 설정과 **병합**된다: oh-my-openagent(Sisyphus agent)와 herdr plugin(herdr 상태 working/blocked/idle 전환)이 함께 동작했다. 주의: opencode 시작에 약 20~25초가 걸리고(plugin 로드 시각 기준), 그 전에 보낸 prompt는 조용히 버려졌다(`agent prompt`가 성공처럼 보임, 화면에 입력 없음) — 준비 대기가 필요하다. 또 oh-my-openagent가 `--agent build`를 무시하고 Sisyphus로 뜬다. |
| P5 | 설정 `command`의 이름 **`hctrl:auto`가 허용된다**(`hctrl-auto`도 됨). `/` 메뉴에 둘 다 보이고, `/hctrl:auto approve 6h`를 입력하면 템플릿(`$ARGUMENTS` 치환)대로 실행됐다(첫 Enter는 메뉴 선택, 둘째 Enter가 실행). plugin 훅 `command.execute.before` = `{command:"hctrl:auto", sessionID, arguments:"approve 6h"}`와 이벤트 `command.executed`가 **사용자가 입력했을 때** 온다. 모델 스스로 실행: opencode 자체에는 명령 실행 도구가 없고, oh-my-openagent의 `skill` 도구가 `hctrl:auto`를 시도했지만 자기 목록에 없어 "not found"로 끝났다. 그 시도는 `tool.execute.before skill {name:"hctrl:auto", user_message}`로 plugin에 보인다(막을 수 있음). 프로젝트 `.opencode/command/*.md`가 skill 도구에 노출되는지는 측정하지 않았다. |
| P6 | `permission.bash = {"*":"ask", "hctrl*":"allow", "hctrl auto on*":"ask", "hctrl * auto on*":"ask"}` (뒤의 규칙이 이김). `hctrl auto`, `hctrl auto off`: **확인창 없이 실행**. `hctrl auto on approve --for 1h`: **ask**(확인창). `hctrl --project /x auto on approve`: **ask**. 절대경로 `/tmp/.../hctrl auto on`: `*` 규칙으로 ask(허용 목록 밖). `cd /tmp && hctrl auto on approve`: 하위 명령으로 쪼개 `hctrl auto on approve`가 ask. **`opencode --auto`**: ask 패턴이 있어도 `permission.asked`가 뜬 직후 `permission.replied once`가 자동으로 오고 **확인창 없이 실행**된다 → `--auto` orchestrator에서는 확인창으로 `hctrl auto on`을 막을 수 없다. 대신 plugin `tool.execute.before`에서 `throw`하면 `--auto`에서도 도구 실행이 막힌다(`hctrl --project /x auto on …`가 차단되고 모델이 "plugin 정책으로 사용자만 실행 가능"이라고 답함). |
| P7 | plugin(opencode 프로세스) 환경에 `HERDR_PANE_ID`, `HERDR_SESSION`, `HERDR_ENV`, `HERDR_SOCKET_PATH`, 시작 시 export한 `PATH`, `OPENCODE_CONFIG`가 **보인다**. plugin에서 `Bun.spawn(["hctrl", …])`는 **12~30ms**, `` input.$`hctrl …` ``는 **12~63ms**에 끝난다. |
| P8 | 가짜 서버(zai `baseURL`을 `http://127.0.0.1:<포트>/v1`로 덮어씀)로 529/429/500 재현. **재시도 중**: herdr 상태 `working`, 화면 하단 줄이 `<■⬝ 애니메이션> Provider is overloaded [retrying in 9s attempt #3]  esc interrupt`로 1초마다 카운트다운(429/500도 같은 방식). 재시도 간격 1s, 2s, 9s, 14s, 37s로 **총 6번 요청(5번 재시도), 약 75초** 뒤 포기한다. plugin 이벤트: `session.status {type:"retry", attempt, message, next}` → 소진 후 **`session.error {error:{name:"APIError", data:{message, statusCode:529, isRetryable:true, …}}}`** → `session.status idle`. 종료 화면은 `API Error:` 접두사 없이 대화 영역에 `┃  Overloaded` / `┃  Rate limit reached for requests` / `┃  The server had an error while processing your request`만 남고 herdr 상태는 **idle(529) 또는 done(429, 500)**. 응답이 없을 때(hang)는 상태 `working`, 화면에서 움직이는 곳은 맨 아래 줄의 `⬝⬝⬝■ esc interrupt` 애니메이션 한 곳뿐이었다(몇 초 뒤에는 정지). |

### 정리 (설계에 쓸 수 있는 것)
- 권한 질문은 `permission.ask` 훅이 아니라 **`permission.asked` 이벤트 + 응답 API**로 다룬다. plugin이 이벤트를 받아 hctrl(`Bun.spawn`)에 묻고, 답이 오면 `once`/`reject`를 API로 보낸다. 사람이 먼저 화면에서 처리하면 API가 `PermissionNotFoundError`로 끝나고 `permission.replied` 이벤트도 오므로 plugin은 대기를 접으면 된다. 선택 질문도 같은 방식(`question.asked` → `/question/{id}/reply`).
- 확인창 보장: `--auto`가 아닌 권한에서는 bash 패턴 ask로 충분하다(변형 포함). `--auto`는 확인창이 없으므로 plugin의 `tool.execute.before` 차단이 필요하다.
- LLM 오류: 화면 문구가 약하므로(`┃  <provider 메시지>`) plugin 이벤트(`session.status retry`, `session.error`의 `statusCode`·`isRetryable`)를 쓰는 편이 정확하다.
- 진행 신호: 맨 아래 줄(`esc interrupt` 애니메이션과 `[retrying in …]`)을 요약에서 뺀다.

### opencode 1.x 추가 실측: 15분 늦은 답과 question reject (2026-11-29)

환경은 위와 같다(opencode 1.19.4, 별도 herdr 세션 `ocprobe`, 측정 후 중지).

| 확인 | 결과 |
|---|---|
| 답을 **15분** 늦게 주면 확인창이 유지되고 API가 먹히는가 | **예**. `permission.asked`(23:06:00) 뒤 plugin이 900초 후 `client.postSessionIdPermissionsPermissionId({…, body:{response:"once"}})`를 보냈고 `{data:true}`, `permission.replied reply:once`, 명령이 실행됐다. 그 15분 동안 herdr 상태는 `blocked`, 확인창은 그대로였다(시간 제한 없음). |
| question reject 경로 | `client._client.post({url:"/question/{requestID}/reject", path:{requestID}})` — **본문 없이** → `true`. 이벤트 `question.rejected {sessionID, requestID}`, 질문 창이 닫히고 agent는 질문이 거절된 것으로 보고 `idle`로 돌아갔다. |

## LLM 오류 자동 재개 end-to-end 실측 (2026-12-02, commit 705c9bd)

**환경**: herdr 0.9.5, claude 2.1.316 (haiku 5.5, OAuth), opencode 1.19.4(모델 zai/glm-4.7)·2.4.3. 분리 herdr 세션 `hcj32a`(claude), `hcj32b`(opencode 1.x), `hcj32c`(opencode 2.x)와 scratchpad의 임시 프로젝트. 실행은 저장소 소스(`PYTHONPATH=src python -m herdr_ctl.cli`, 설치본 아님; 감시기 로그에 `orchestrator` 줄이 나오는 것으로 705c9bd 코드임을 확인). 정책 `llm_retry_interval: 10s`. 사용자의 opencode 2.x 서비스(PID 1597374, 49374)는 건드리지 않음: XDG_DATA/STATE/CACHE 분리, 2.x는 설정 홈도 분리(`/tmp/hcj32c`; `opencode service set port 49391`로 분리 서비스; 기본 포트는 이미 사용 중이라 시작이 거부됨). 끝난 뒤 세션·서비스·bridge·프록시는 PID로 종료, 복사한 zai 인증 파일 삭제, `~/.config/opencode` 파일 mtime 불변·1597374 생존 확인.

**가짜 서버**: 스크래치의 `proxy.py` — 지정한 마커 문자열이 본문에 있는 주 API POST(`/v1/messages`, `/chat/completions`)에만 429를 주고 나머지는 실제 API(`api.anthropic.com`, `api.z.ai/api/paas/v4`)로 스트리밍 그대로 중계한다(OAuth 토큰·zai 키가 프록시를 통과해 중계 성공 확인). 마커는 대화 맥락에 남아 재개한 요청도 걸리므로, 재개가 올 만큼 오류가 보이면(오류 기록/화면) 3초 뒤 실패 주입을 끈다. claude 429 본문 `rate_limit_error`, zai 429 본문 정확히 `The service is currently receiving too many requests. please wait for a moment`.

### 결과 요약
| # | 시나리오 | 결과 |
|---|---|---|
| 1 | claude 작업 agent | **성공** |
| 2 | claude orchestrator + `_hc` watcher | **성공** |
| 3a | opencode 1.19.4 작업 agent | **성공** (첫 지시는 콜드 스타트로 실패, 아래) |
| 3b | opencode 2.4.3 작업 agent | **성공** |
| 3c | opencode orchestrator (1.x·2.x 둘 다) | **실패: 재개 안 함** (오류 기록이 남지 않음) |
| 4 | 연속 상한 (`llm_retry_max: 2`, claude 작업 agent) | **성공** |

### 1. claude 작업 agent (hcj32a, haiku)
- `hctrl send x1 … --detach` → claude가 429를 11번 요청(첫 요청 + 10회 재시도, **3분 5초**, 간격 0.5→…→약 38초) 뒤 `● API Error: Server is temporarily limiting requests (not your usage limit) · Number of request tokens has exceeded your per-minute rate limit` / `✻ Cooked for 3m 5s · done`, herdr 상태 **done**.
- 10초 뒤 runner가 재개를 입력(`llm_retry n=1 streak=1 wait_s=10.0`), 이어서 `hello`를 쓰고 `send:x1: done  (LLM 오류 자동 재개 1회)`. 총 212초(오류 188초 + 재개 약 15초). step: `llm_streak 1, llm_worked true`.
- 참고: 실패 개수를 11개로 고정했던 첫 시도는 claude 자체 재시도가 세어 12번째 요청이 통과해 hctrl 재개 없이 끝났다(49초). 그래서 "오류가 보이면 끈다" 방식으로 바꿨다. 또 이 프로젝트의 마커 없는 요청 두 건에 실제 API가 429를 돌려준 흔적이 있다(시작 직후, 프록시 로그의 `injected:false, 429`) — 계정의 실제 한도로 보이며 시험과 무관.

### 2. claude orchestrator (hcj32a)
- `_hc` watcher 실행 중, `herdr agent prompt x-orch "ZZM3 … orch-ok"` → 3분 7초 뒤 같은 `● API Error: …` 화면(상태 done). 오류 후 약 14초 뒤 `hc.log`:
  `[hctrl watch] orchestrator 'x-orch': LLM 오류로 멈춰 이어서 하라고 지시했습니다 (1/10회, 10초 대기): API Error: Server is temporarily limiting requests …`
- 화면에 `❯ [hctrl] LLM 오류로 중단됐습니다. 하던 일을 이어서 진행하세요.` → `● orch-ok` / `✻ Cooked for 4s · done`. audit: `llm_retry agent=x-orch role=orchestrator n=1 streak=1 wait_s=10.0`.
- 입력창 위 마지막 블록이 `● API Error …`인 형태가 실제로 claude 2.1.316의 429 최종 화면과 일치함을 확인(오탐 방지 규칙의 근거).

### 3a. opencode 1.19.4 작업 agent (hcj32b)
- 429 한 번의 턴: 요청 6회(opencode 자체 재시도 5회, 약 75~85초: 간격 3, 4, 9, 20, 34초) 뒤 포기. plugin 기록 `o1-llm.json`: `retry` 5건(`attempt`, `message`) 뒤 `{"type":"error","name":"APIError","message":"The service is currently receiving too many requests. please wait for a moment","statusCode":429,"isRetryable":true}`. 화면은 `┃  The service is currently receiving too many requests. please wait for a moment`(접두사 없음) + `Sisyphus - Ultraworker · GLM-4.7`, 상태 **done**.
- 재개: 기록 후 약 10초에 `llm_retry n=1 streak=1 reason="APIError 429 The service is …"` → 같은 대화로 이어서 성공, `send:o1: done (LLM 오류 자동 재개 1회)`, 104초.
- **첫 지시는 실패**: 새로 뜬 1.x agent의 첫 지시는 첫 API 요청이 지시한 지 약 21초 뒤에야 나갔고(콜드 스타트), 그동안 herdr 상태가 idle이라 `agent_prompt_stalled` → "agent가 지시에 반응하지 않았습니다 … hctrl resume <id> --resend"로 `failed`(runner의 stall 감시 5초+15초를 넘김). LLM 오류와 무관한 기존 동작이지만 실제 사용에서 첫 지시가 이렇게 실패할 수 있음.

### 3b. opencode 2.4.3 작업 agent (hcj32c)
- 자체 재시도 10회(요청 11회, 약 85초). bridge 기록 `o1-llm.json`: `retry` 10건 `{"name":"provider.rate-limit","statusCode":429,"isRetryable":true}` 뒤 **`error` 2건(`session.execution.failed`/`step.failed`) `statusCode 429, isRetryable false`**. hctrl은 429를 재개 대상으로 보므로 문제 없음. 화면 `Error: The service is currently receiving too many requests. please wait for a moment` + `Build · GLM-4.7 · 1m 25s`, 상태 **blocked**(재개될 때까지 유지).
- 오류 기록 후 약 10.6초에 `llm_retry n=1 … reason="provider.rate-limit 429 …"`, 창 입력으로 재개 → `done`.

### 3c. opencode orchestrator — 재개되지 않음 (1.x, 2.x 공통)
- 1.19.4: `x-orch`가 위와 같은 오류로 멈춤(상태 done, 화면 `┃  The service is currently receiving too many requests…`). 75~85초 뒤에도 60초 넘게 `hc.log`에 재개 줄 없음, audit 없음, **`x-orch-llm.json` 파일이 만들어지지 않음**.
- 2.4.3: `x-orch` 상태 **blocked**로 계속 유지, 같은 결과(재개 없음, `x-orch-llm.json` 없음).
- 원인(코드): `orchresume`은 opencode orchestrator에서 `adapter.llm_status`/`llm_blocked_now`(= `<이름>-llm.json`)만 보는데, 그 파일을 쓰는 쪽이 orchestrator에는 없다. 1.x는 작업 agent용 plugin만 `llm_file`을 받고(`ocadapter.py:217`) orchestrator용 `ORCH_PLUGIN_JS`/`orch_entries`(`:247`)에는 `llm_file`이 없다. 2.x bridge의 `session_map`은 작업 agent 세션만 매핑해(`oc2bridge.py:90`) orchestrator 세션의 `session.retry.scheduled`/오류를 버린다(`_agent_of` → None, `_record_llm`이 return).

### 4. 연속 상한 (hcj32a, `llm_retry_max: 2`, claude 작업 agent)
- 매 턴이 약 3분(요청 11회)이라 3턴, 총 **591초**. `hctrl wait` → `failed`: `LLM 오류 반복 (자동 재개 2회 연속): rate limit`, step `(LLM 오류 자동 재개 2회)`. audit: `llm_retry n=1 streak=1`, `llm_retry n=2 streak=2`, **`llm_giveup n=2` 정확히 1건**.
- 알림(herdr toast)은 화면으로 확인하지 못했다(파일에 남지 않음). 코드상 `llm_giveup`과 같은 자리에서 한 번만 보낸다.
- 확인 못 한 것: opencode 쪽 상한, orchestrator 쪽 상한·인증 오류·사용자 입력 취소의 실제 동작(단위 테스트만), 401 실물.

### 3c 재실측 — opencode orchestrator 기록 추가 후 (2026-12-02, 수정: 1.x orchestrator plugin `llm_file`, 2.x bridge `llm_session_map`)
수정: 1.x `ORCH_PLUGIN_JS`가 `session.status(retry)`/`session.error` 이벤트를 `<이름>-llm.json`에 기록(작업 agent plugin과 같은 형식; 권한/질문 이벤트는 여전히 무시, `tool.execute.before` 가드 그대로), 2.x bridge는 LLM 기록에만 orchestrator 세션을 포함(`llm_session_map`; 권한·질문 처리는 `session_map`=작업 agent 그대로)하고 opencode orchestrator만 있는 탭에서도 bridge가 뜬다(`wanted`). 같은 환경(분리 herdr 세션 `hcj32d`(1.x)·`hcj32e`(2.x), 분리 opencode 서비스 49391, 가짜 서버가 마커 요청에 zai 429 `The service is currently receiving too many requests. please wait for a moment`, `llm_retry_interval: 10s`).

| | 1.19.4 | 2.4.3 |
|---|---|---|
| orchestrator 오류 후 상태 | done | **blocked** (재개될 때까지 유지) |
| `x-orch-llm.json` | retry 5건 뒤 `error 429, isRetryable true` | retry 10건 `429, retryable true` 뒤 `error 429, isRetryable false` 2건 |
| 화면 | `┃  The service is currently receiving too many requests. please wait for a moment` | `Error: The service is currently receiving too many requests. …` + `Build · GLM-4.7 · 1m 27s` |
| 오류까지 걸린 시간(요청 직후) | 95초 | 약 90초 |
| watcher 재개 | **성공**: 기록 후 약 10초에 `hc.log` `[hctrl watch] orchestrator 'x-orch': LLM 오류로 멈춰 이어서 하라고 지시했습니다 (1/10회, 10초 대기): APIError 429 …`, audit `llm_retry agent=x-orch role=orchestrator n=1 streak=1 wait_s=10.0` | **성공**: `hc.log` 같은 줄(`provider.rate-limit 429 …`), audit 동일, `blocked` 상태에서 창 입력으로 재개 |
| 이어서 완료 | 화면 `❯ [hctrl] LLM 오류로 중단됐습니다. 하던 일을 이어서 진행하세요.` → `orch-ok`, 상태 done | 같은 문구 → `orch-ok`, 상태 done |

정리: 두 세션·분리 서비스·bridge·프록시를 PID로 종료·삭제, 인증 복사본 삭제, 사용자 서비스(PID 1597374)·`~/.config/opencode` mtime 불변.

## 백그라운드 작업 대기와 opencode 1.x 콜드 스타트 stall (2026-12-03)

### 백그라운드 표시 판정 (claude)
- 근거 형태(지시에 적힌 실제 화면): 입력창(`─` 테두리) 아래 모드 줄 `⏵⏵ bypass permissions on · 1 shell` / `· 1 monitor`, 입력창 바로 위 턴 요약 `✻ Baked for 1m 20s · done 9:48 PM · 1 shell still running`.
- `runner.claude_background(screen)`: 마지막 테두리 아래 줄들에서 `· N shell|monitor|task…`, 또는 입력창 위쪽 테두리 바로 앞 마지막 비어 있지 않은 줄이 `✻ …N … still running`일 때만 표시로 본다. 대화 본문(`●` 문단)의 인용·들여 쓴 줄은 그 위치가 아니므로 무시(단위 테스트).
- `_late_watch`: 표시가 보이면 대기 창을 계속 갱신해 단계 시간 제한까지 기다리고(2초마다 확인, `HC_BG_POLL_S`), 표시가 사라지면 그때부터 `HC_LATE_RESULT_S`(60초)만 더 본다. 사용자가 `hctrl stop`하면 중단. step의 `bg_wait` 표시가 `hctrl status/wait` 요약에 "백그라운드 작업 대기 중: 1 shell"로 나온다.
- opencode: 1.19.4(여러 화면 발췌)·2.4.3 하단 줄은 `경로  tab agents  ctrl+p commands`뿐이고 백그라운드 작업 표시가 없다 → 범위 밖. 실물 claude 화면 확인은 다음 실측(3번)에서.

### opencode 1.x 콜드 스타트 (분리 세션, 임시 프로젝트, zai/glm-4.7 → 가짜 서버로 중계)
- 새 세션에서 `up` 후 입력 직후 `herdr agent prompt --wait`: 두 번 모두 **프롬프트가 화면에 전혀 안 나타남**(TUI 홈 화면 `Ask anything…`이 그대로, 50초 이상) → herdr `agent_prompt_stalled`(6~18초). 기존 `_dropped` 경로(화면에 없음 → 한 번만 재전송)가 처리하는 경우.
- 입력이 받아진 뒤의 타임라인(3회): idle + 입력창에 지시가 보임 0.9~2.3초 → working 1.3~2.8초 → 첫 API 요청 3.5~5.8초 → done. 즉 받아진 지시는 working으로 가기 **전에 idle인 채로 화면에 보이는 구간**이 있고, 부하가 크면(j0032: 동시에 다른 세션 3개와 claude 실행) 이 구간이 ~21초까지 늘었다(이 상태에서 첫 지시가 `failed`). 21초 지연 자체는 이번에 재현하지 못했다.
- 기준: 5초 stall + `HC_STALL_WATCH_S`(15초) 뒤에도 idle인데 지시 마지막 줄이 **보이는 화면**에 있고(`_dropped` False) opencode이면 `HC_STALL_ARRIVED_S`(90초)까지 working을 더 기다린다. 화면에 없으면 지금처럼(한 번 재전송). 그래도 안 시작하면 이전과 같은 실패. 재전송은 하지 않는다. plugin 기록(`<이름>-llm.json`)은 오류 때만 남아 도착 근거가 될 수 없어 화면만 쓴다.
- 정리: 세션 3개 stop/delete, 프록시 종료, 인증 복사본 삭제, 사용자 서비스(1597374)·`~/.config/opencode` mtime 불변.

### 실물 확인 (j0036, 2026-12-03; 소스 실행, claude haiku, 분리 세션·분리 opencode 서비스 49391, 가짜 서버는 zai 마커 요청에만 오류 주입)

**a) 백그라운드 작업 대기 (claude 작업 agent, haiku, 사용자의 실제 statusline/HUD 설정)** — 성공
- `sleep 90 && echo finished`를 `run_in_background: true`로 시키고 "알림 받으면 결과 파일 작성". 입력창 아래 실제 화면: `⏵⏵ bypass permissions on · 1 shell` (그 위에 HUD `Haiku 5.5 │ ✍️ 5% │ root │ ◑ default` / `current ●●○○… 29%` / `weekly …`). 판정 `claude_background` = `1 shell`.
- 턴은 약 17초에 먼저 끝났고(herdr `done`), runner는 60초(`HC_LATE_RESULT_S`)가 지나도 실패시키지 않고 기다림. 약 100초에 agent가 알림을 받아 다시 working → 결과 파일 `bg done` 작성 → `done` (총 109초; 2회차 108초, 같은 결과).
- `hctrl wait <id> --timeout 2` 출력: `[1/1] · x1 running step-1.md  (백그라운드 작업 대기 중: 1 shell)` ✔. **`hctrl status`에는 이 표시가 없음**(`실행 중: j0002 (send:x1) 단계 1/1`만; `up.py:1088`) — task.md의 "status/wait 표시" 중 status는 미반영.
- 오탐: 백그라운드 작업이 없는 claude 창(orchestrator·작업 agent, 위 HUD, 상태줄 `⏵⏵ accept edits on (shift+tab to cycle) · ← for agents` / `⏵⏵ bypass permissions on (shift+tab to cycle) · ← fo…` + `◐ medium · /effort`)은 모두 `None`. `· ← for agents`는 숫자가 없어 걸리지 않음. 실제 서브에이전트 `· N agents` 표시는 만들어 보지 않음.

**b) opencode orchestrator 자동 재개 (`llm_retry_interval: 10s`/40s, 429 = `The service is currently receiving too many requests. please wait for a moment`)**
- 상한(`llm_retry_max: 2`) — 1.x·2.x **성공**: 재개 2회(`1/2회`, `2/2회`) 뒤 `hc.log`에 `LLM 오류 반복 — 자동 재개 2회 연속 후에도 그대로라 멈춥니다` 1줄, audit `llm_retry n=1`, `n=2`, `llm_giveup n=2` **1건**, 이후 70초 동안 추가 시도·로그 없음(1.x는 상태 done, 2.x는 blocked 유지). 걸린 시간 약 5분(1.x 308초, 2.x 331초; 한 턴 약 90초).
- 401 — 1.x·2.x **성공**: 기록 `statusCode 401, isRetryable false`(1.x 이름 `APIError`, 2.x `provider.auth`), `hc.log`에 `LLM 인증 오류 — 사용자 확인 필요 (… 401 Authentication failed: invalid api key)` 1줄, audit `llm_auth` 1건, `llm_retry` 증가 0, 재개 문구 입력 없음.
- 대기 중 사용자 입력 — **부분 성공, 문제 2건**:
  - (i) 대기 12초째 입력창에 글자만 입력(Enter 없음): 첫 대기(40초)가 끝나는 시점(+30초)에는 재개가 **취소됨**(화면이 바뀌어 대기 재시작). 하지만 재시작한 40초가 지나자 재개가 **입력창에 쓰던 글 뒤에 붙어 전송됨**: `┃  사용자가 쓰는 중[hctrl] LLM 오류로 중단됐습니다. 하던 일을 이어서 진행하세요.` (1.x·2.x 모두).
  - (ii) 대기 12초째 사용자가 새 메시지를 보내고 정상 응답(`ok`, 3초 working)을 받음: 2.x는 이후 재개 없음. **1.x는 응답을 받은 뒤에도 옛 오류 기록으로 재개 문구를 한 번 더 보냄**(`ok` 다음에 `[hctrl] LLM 오류로 중단됐습니다…`, 각각 `진행 중인 작업이 없습니다…` 응답). 3초짜리 working이 5초 점검 사이에 끼어 관찰되지 않아 `since`가 갱신되지 않고, idle로 돌아온 뒤 `llm_status(since)`가 옛 오류 기록을 다시 돌려줌(화면이 바뀌어 대기만 재시작).

**c) 콜드 스타트 지연으로 `HC_STALL_ARRIVED_S` 경로 재현 시도 (opencode 1.x, CPU 부하 10/6/9개 busy loop)** — 재현 못 함
- 10개 + `up`부터 부하: ready 파일이 136초 뒤에야 생기고, 직후 지시가 **두 번 모두 화면에 안 들어가고**(TUI 홈 `Ask anything…` 유지) `agent_prompt_stalled` → 기존 재전송 1회도 버려져 `failed`("agent가 지시에 반응하지 않았습니다…"). 도착-하지만-느린 경우가 아니라 "입력 버림" 경우.
- 6개/9개 부하(이미 뜬 agent): 지시가 4.6/3.5초에 화면에 보이고 working 5.1/3.5초 — herdr 5초 감시 안에 working이 되어 stall 자체가 안 남. 첫 API 요청은 18.9초/6.1초(working 중). 즉 21초 지연은 working 중에 흡수되어 stall로 보이지 않았고, "화면에 있는데 idle로 20초 이상" 구간은 만들지 못함 → 90초 기다림 경로는 실물에서 쓰이지 않음(단위 테스트만).
- 정리: 세션·프록시·분리 서비스·bridge·부하 프로세스 PID로 종료, 인증 복사본·상태 디렉터리 삭제, 사용자 서비스 PID 1597374·`~/.config/opencode` mtime 불변.

### 재실측 (j0037): 대기 중 사용자 활동이면 그 오류의 재개를 포기 (2026-12-03)
변경: `orchresume`이 오류를 보고 기다리는 동안 화면 변화·working·herdr `state_change_seq` 변화(다른 턴이 돌고 지나감)가 보이면 그 오류를 '소비됨'으로 기억하고 재개를 포기한다. 다시 기다리는 조건은 새 오류일 때만(opencode: 더 늦은 ts의 오류 기록, claude: 오류 줄이 한 번 사라졌다 다시 나타남). 발사 직전에 입력창에 미전송 글이 있으면(claude `❯ …`, opencode 입력 상자 `┃ …`, 플레이스홀더 제외) 발사하지 않고 소비. 오류 직후 화면이 한 번 더 바뀌는 것(실측: 점검 두 번 사이에 1회 변함)은 사용자 활동이 아니므로 "바뀐 뒤 한 점검 더 같은 화면"을 기다렸다가 대기를 시작한다(`settle`). 우리가 입력한 재개는 `pending`을 비운 뒤라 활동으로 안 센다. `hctrl status`의 실행 중 줄에도 `(백그라운드 작업 대기 중: …)`.

- 첫 시도에서 **정상 재개마저 안 됐다**: 오류 직후의 화면 변화(1회)를 사용자 활동으로 오판해 포기함(1.x·2.x 모두; `HC_ORCH_LLM_S` 점검 사이에 `done` 화면이 한 번 바뀜). 위 `settle` 단계로 해결. 또 입력창에 글자만 입력한 시점이 아직 `pending` 생기기 전(점검 주기가 길어 두 점검이 12초 넘게 걸림)이면 변화로 안 잡혀 재개가 입력 글에 붙었다(2.x 재현) → 발사 직전 입력창 검사로 해결, 짧은 정상 턴이 점검 사이에 끼는 경우는 `state_change_seq`로 해결.
- 최종 재실측(분리 세션·분리 서비스 49391; 40초 간격 오류 대기 시나리오, 1.19.4 / 2.4.3):

| 시나리오 | 1.x | 2.x |
|---|---|---|
| 평범한 429(사용자 활동 없음) → 재개 | 성공(오류 후 22초에 발사, `hc.log`·audit `llm_retry`) | 성공(21초) |
| 대기 12초째 입력창에 글자만 입력(Enter 없음) | **재개 안 함**(70초 뒤에도 `retry audit +0`, 입력창 `┃  사용자가 쓰는 중` 그대로) | 재개 안 함 |
| 오류 직후(1초)에 입력창에 글자 입력 | 재개 안 함 | 재개 안 함 |
| 대기 12초째 새 메시지 → 정상 응답(`ok`) | 재개 안 함 | 재개 안 함 |

- 정리: 세션·분리 서비스·bridge·프록시·watcher 모두 PID로 종료·삭제, 인증 복사본 삭제, 사용자 서비스(1597374)·`~/.config/opencode` mtime 불변.

