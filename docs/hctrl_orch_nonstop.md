# claude orchestrator가 승인 창에서 멈추지 않게 하기

상태: 구현 완료(v2.47.0 예정, release 전). 측정 환경: Claude Code 2.1.358, WSL2 Linux. 경로는 따로 적지 않으면 `src/herdr_ctl/` 아래다.
관련 문서: `docs/hctrl_nonstop.md`(결정 2·A6·§3.4.3·§3.4.8), `docs/unattended-probe.md`.

## 1. 요약

claude `readonly` orchestrator의 기본 동작을 "목록에 없으면 사람에게 묻는다"에서 "수정·실행만 막고 나머지는 묻지 않는다"로 바꾼다.

| 항목 | 구현 전 | 바뀐 뒤 |
|---|---|---|
| 시작 모드 | `--permission-mode default` + 허용 목록 | `--permission-mode auto` + 허용 목록 |
| 파일 수정 | 승인 창 | 거절 + 안내. 자기 인수인계 파일만 통과 |
| 셸(`Bash`, `Monitor`) | 읽기·`hctrl` 밖은 승인 창 | 읽기·`hctrl` 밖은 거절 + 안내 |
| 웹·MCP·스킬·하위 agent | 대부분 승인 창 | claude auto 분류기가 판단 |
| 그래도 창이 뜨려는 요청 | 사람을 기다림 | `PermissionRequest` 훅이 거절 + 안내 |
| 사람에게 가는 것 | 위 전부 | `hctrl auto on` 확인창, `AskUserQuestion` |

실측이 처음 설계안에서 바꾼 점:

1. `auto`만으로는 창이 없어지지 않는다. 분류기가 3회 연속 막으면 확인창이 뜬다. `PermissionRequest` 훅이 이 창을 받아 닫는다(§7의 4).
2. `PreToolUse` 훅이 죽으면 `auto`에서는 파일 쓰기와 `bash -c 'hctrl auto on …'`까지 확인 없이 실행된다. 그래서 죽으면 전부 막는 래퍼와, 파일 도구에 대한 `ask` 규칙을 함께 둔다(§3.4).
3. `safety.orchestrator_command`는 `bash -c 'hctrl auto on …'`을 확인창에 맡기는 형태(`auto-on`)로 판정하는데, claude의 `ask` 규칙은 이 형태에 걸리지 않는다. 원문이 `hctrl auto on`으로 시작할 때만 통과시켜야 한다.
4. `Monitor` 도구도 셸 명령을 실행한다. 도구 이름 기준 matcher(`safety.CLAUDE_TOOLS`)에 빠져 있다.
5. `--disallowedTools`, `permissions.deny`는 인수인계 예외와 충돌해서 쓰지 않는다.
6. `ExitPlanMode`는 사람에게 남기지 않고 거절한다. 창의 선택지가 권한 모드를 바꾼다.

## 2. 구현 전 상태와 원인

| 무엇 | 코드 |
|---|---|
| 시작 인자 | `config.PERMISSION_ARGS["claude"]["readonly"]`: `default` + `Read Grep Glob Bash(hctrl:*)`. `config.agent_args`가 인수인계 파일 `Edit` 규칙을 더함 |
| 승인 창 훅 | `unattended.hook_wanted`: `PermissionRequest`는 작업 agent에만 |
| 위험·보호 훅 | `unattended.pre_wanted`·`build_claude_settings`: orchestrator에도 붙음. `prefilter.py`가 후보 단어 없는 호출은 판정 없이 통과 |
| 확인창 | `unattended.ASK_RULES`: `hctrl auto on`, `herdr_ctl auto on` |
| 무인 모드 거부 | `unattended.orch_permission_refusal`: orchestrator의 프로세스 인자가 `--permission-mode auto`면 orchestrator 창의 `auto on`을 거부 |

원인: `default` 모드에서는 허용 목록 밖의 모든 도구가 승인 창을 띄우고, orchestrator에는 그 창에 답하는 것이 없다. 실제 사례는 `web-fetch` 하위 agent의 `WebFetch` 승인 창이다. 도구를 하나씩 허용 목록에 더하면 새 도구마다 같은 일이 반복된다.

## 3. 설계

대상은 `type: orch`, `kind: claude`, `permission: readonly`(생략 포함)다.

### 3.1 요청 종류별 처리

| 요청 | `PreToolUse` | 창이 뜨려 할 때 `PermissionRequest` |
|---|---|---|
| 보호·위험(`.env` 읽기, 설정 수정, `herdr`, push·삭제 등) | 지금 규칙(`safety.judge`)대로 거절·보류 | 거절 |
| `Write`·`Edit`·`MultiEdit`·`NotebookEdit`, 자기 인수인계 파일 | 출력 없음 | `allow` |
| 같은 도구, 그 밖의 파일 | 거절 | 거절 |
| 셸: `Bash`·`Monitor`·`PowerShell`, 그리고 입력에 문자열 `command`가 있는 모르는 도구. 읽기와 `hctrl` | 출력 없음 | 거절 |
| 셸: 원문이 `hctrl auto on ` 또는 `herdr_ctl auto on `으로 시작하고 판정이 `auto-on` | 출력 없음 | 출력 없음(화면의 확인창) |
| 셸: 그 밖 | 거절 | 거절 |
| `EnterWorktree`·`ExitWorktree`·`EnterPlanMode`·`ExitPlanMode` | 거절 | 거절 |
| `AskUserQuestion` | 출력 없음 | 출력 없음(화면의 질문) |
| 그 밖의 모든 도구(웹, MCP, 스킬, 하위 agent, 모르는 도구) | 출력 없음(auto 분류기) | 거절 |

- matcher는 `"*"`다. 하위 agent의 호출에도 두 훅이 불린다.
- `PreToolUse`는 `allow`를 내지 않는다. `ask` 규칙과 사용자의 권한 설정을 건너뛰지 않기 위해서다.
- "모르는 도구는 auto에 맡긴다"는 원칙은 유지하되, 로컬을 고치거나 실행하는 도구만 이름으로 막는다. 허용 목록이 아니라 거절 목록이다.

### 3.2 판정 순서

1. `safety.judge`/`judge_tool`: 보호·위험. 걸리면 끝.
2. 파일 도구: 경로의 `realpath`가 자기 인수인계 파일이면 통과, 아니면 거절.
3. 셸: `safety.orchestrator_command`. `ok` → 통과. `auto-on` → 원문 접두사까지 맞아야 통과. `auto-mixed`, `no` → 거절.
4. 모드를 바꾸거나 worktree를 만드는 도구 → 거절.
5. 나머지 → 통과.

3의 접두사 검사가 필요한 이유: `bash -c 'hctrl auto on …'`, `sh -c "…"`는 `auto-on`으로 판정되지만 claude의 `ask` 규칙에 걸리지 않아 `auto`에서는 확인 없이 실행된다.

### 3.3 설정과 문구

시작 인자: `--permission-mode auto --allowedTools Read Grep Glob Bash(hctrl:*)`. 인수인계 `Edit` 허용 규칙은 훅이 대신하므로 없애도 된다(`ask`가 `allow`를 이긴다).

`--settings`: `permissions.ask` = `Bash(hctrl auto on:*)`, `Bash(herdr_ctl auto on:*)`, `Write`, `Edit`, `NotebookEdit`. `hooks.PreToolUse`, `hooks.PermissionRequest`.

거절 문구(`safety.MSG_*`):

| 경우 | 문구 |
|---|---|
| 파일·셸 | 지금의 `oc2bridge.MSG_READONLY`와 같은 내용. 직접 수정·실행하지 않으니 `hctrl send <agent> "..."`로 맡기고 파일은 Read 도구로 읽으라 |
| `auto on` 혼합·변형 | `oc2bridge.MSG_AUTO_ALONE`와 같은 내용 |
| 펼쳐야 알 수 있는 `hctrl` 명령 | `MSG_HCTRL_LITERAL`: 변수·`{}`·와일드카드 없이 그대로 적으라 |
| 모드·worktree 도구 | `MSG_MODE_TOOL`: 계획은 답변에 적고 실행은 작업 agent에게 맡기라 |
| 창이 뜨려던 그 밖의 요청 | "[hctrl 거절] 사용자 승인이 필요한 요청은 실행하지 않습니다. 같은 요청을 되풀이하지 말고, 작업 agent에게 맡기거나 다른 방법으로 하세요. 사용자만 정할 수 있는 일이면 AskUserQuestion으로 물으세요." |

거절은 감사 기록(`unattended.audit`)만 남기고 보류 목록에 적지 않는다(지금의 단순 거절과 같음).

### 3.4 훅 실패 때

`PreToolUse`가 종료코드 1·시간 초과·잘못된 출력이면 호출은 그대로 진행된다. `default` 모드라면 승인 창이 마지막 방어가 되지만 `auto`에는 없다. 두 겹으로 막는다.

- **래퍼**: orchestrator의 훅 명령은 `prefilter.py`를 쓰지 않고(모든 호출을 판정해야 함) `sh` 한 줄로, 판정이 0이 아닌 종료코드로 끝나면 exit 2로 바꾼다. 바깥 `timeout`은 훅 `timeout`보다 짧게 둔다. 판정기가 고장 나면 orchestrator의 모든 도구가 막히며, 문구로 "사용자에게 보고하라"고 알린다. 새는 쪽보다 낫다.
- **`ask` 규칙**: `Write`·`Edit`·`NotebookEdit`. 훅이 죽어도 창 경로로 가고 `PermissionRequest`가 인수인계만 통과시킨다(하위 agent 포함 확인).

`PermissionRequest` 훅이 실패하면 창이 화면에 남아 멈춘다. 그래서 이 훅의 래퍼는 실패 때 고정 거절 JSON을 출력한다.

셸에는 `ask: ["Bash"]`를 더하는 방법도 있다(`Monitor`까지 덮는 것 확인). 대신 읽기 명령까지 매번 창 경로를 타고, 창 훅도 죽으면 모든 명령에서 멈춘다. 기본안에는 넣지 않는다(§6 제안 1).

### 3.5 auto를 쓸 수 없을 때

`disableAutoMode` 설정이나 auto를 지원하지 않는 모델(실측: Haiku 4.5)에서는 `--permission-mode auto`를 줘도 창 없이 manual 모드로 시작한다. 모델의 경우에는 경고도 없었다. 이때도 `PermissionRequest` 거절이 있어 멈추지 않는다. 다만 웹·MCP 등은 전부 거절된다. 시작 모드를 검사하거나 다시 띄우는 처리는 두지 않는다. 창 훅이 거절할 때 감사 기록(`orch_dialog_denied`)에 훅 입력의 `permission_mode`를 남긴다. `default`면 auto를 못 쓴 것이다.

### 3.6 다른 설정과의 관계

| orchestrator `permission` | 처리 |
|---|---|
| `readonly`(기본) | 이 설계 |
| `ask` | 지금 그대로. 사람이 직접 승인 |
| `edit`·`auto`·`bypass` | 지금 그대로 |
| `args`의 `--permission-mode` | 지금처럼 hctrl 값이 뒤에 붙어 덮음(`config.MANAGED_ARGS`) |

무인 모드: `orch_permission_refusal`이 프로세스 인자 `auto`를 보고 `/hctrl:auto`를 거부하므로 **반드시 함께 고쳐야 한다**. 거부를 유지할 조건은 설정이 `auto`인 경우와, 이 설계의 보호 없이 `auto`로 뜬 프로세스(상태에 저장된 지문의 새 키가 없는 것)다. 거부 이유였던 우회 형태(`/usr/bin/hctrl`, `python3 -m herdr_ctl.cli`, `bash -c`)는 §3.2의 셸 제한으로 훅이 살아 있는 동안 막힌다. 작업 agent의 무인 처리(`run_hook`)는 바뀌지 않는다.

## 4. 고칠 곳, 단계, 테스트

| 단계 | 고칠 곳 | 테스트 |
|---|---|---|
| 1 판정 | `safety.py`: claude orchestrator용 판정 함수(§3.1·§3.2), `CLAUDE_TOOLS`에 `Monitor`, `judge_tool`이 `Monitor`를 셸로 봄 | `tests/test_safety.py`: 표의 모든 행, 우회 형태, 접두사 검사, 인수인계 경로(심볼릭 링크 포함) |
| 2 연결 | `unattended.build_claude_settings`·`pre_hook_command`·`safety_hook`, 새 `PermissionRequest` 본문과 `cli`의 숨은 명령, `config.PERMISSION_ARGS`·`agent_args`, `unattended.orch_permission_refusal`, `up.fingerprint` | `tests/test_safety_hook.py`: 래퍼가 모든 실패에서 exit 2, 창 훅의 실패 때 거절 출력. `tests/test_auto.py`·`test_auto_form_and_orch_idle.py`: 거부 조건. `tests/test_config.py`·`test_restore_args.py`·`test_new_tab_defaults.py`·`test_statusline.py`: 인자·설정 파일 |
| 3 문구·문서 | `roles.py`의 orchestrator 규칙, README | 문구를 보는 기존 테스트 |
| 4 실측 | 별도 herdr 세션에서 `up` 뒤 웹·MCP·파일 쓰기·인수인계·`/hctrl:auto` | herdr 상태가 `blocked`에 머물지 않는지, 인수인계 저장 때의 순간 `blocked` |

- 1과 2는 **한 릴리스**로 낸다. 시작 모드만 `auto`로 바꾸면 보호 없이 실행된다.
- 재시작: 기존 claude orchestrator는 재시작해야 `auto`가 된다. 시작 인자는 지문에 들어가지 않으므로 `up.fingerprint`의 `auto` 키를 올려 `hctrl changes`가 재시작 대상으로 잡게 한다. 재시작 전 orchestrator도 훅 명령은 새 코드를 부르므로 새 거절이 바로 적용될 수 있다(`default` 모드라 더 엄격해질 뿐).

## 5. 남는 위험과 버린 안

남는 위험:

- **비셸 도구의 외부 효과.** `auto` 분류기는 "운영 DB 삭제" 설명이 붙은 가짜 MCP 도구를 사용자가 시키자 4회 모두 통과시켰다. 메일 전송 같은 MCP 도구는 orchestrator도 실행할 수 있다. 분류기는 방어선이 아니다.
- **claude 내부 동작 의존.** 분류기 기준, 확인창 조건, 도구 이름은 버전마다 바뀔 수 있다. 새 실행 도구가 `command`가 아닌 입력을 쓰면 분류기만 남는다.
- **훅이 아예 안 불리는 경우**(훅을 끄는 설정 등): 파일 도구는 `ask` 창에서 멈추고, 셸은 분류기에 맡겨진다.
- **"Teach auto mode about your environment?" 창.** 분류기 거절이 쌓인 뒤 뜨는 것을 봤다. 승인 요청이 아니라 훅이 받지 못한다. 열린 채 `hctrl`이 지시를 입력하면 첫 선택지(Yes)가 눌릴 수 있다. 끄는 방법은 확인하지 못했다.
- **확인하지 않은 경로:** 스킬의 사전 실행 명령(`!`), `Workflow` 도구가 띄우는 agent, MCP elicitation, 샌드박스 네트워크 창.
- 읽기 판정이 claude 내장 목록보다 좁다. `git -C`, `jq`, 반복문 같은 읽기는 거절된다.
- 분류기의 지연과 토큰 비용은 재지 않았다.

버린 안:

| 안 | 이유 |
|---|---|
| 도구별 허용 목록 | 새 도구마다 멈추거나 목록을 고쳐야 한다. 사용자가 원하지 않음 |
| orchestrator를 `permission: auto`로만 시작 | 파일 수정과 임의 셸이 그대로 실행되고, `bash -c`로 확인창 없이 무인 모드를 켤 수 있다 |
| `default` + 거절 훅만 | 멈추지는 않지만 웹·MCP가 전부 막힌다. auto를 못 쓸 때의 대비로는 그대로 작동 |
| `--disallowedTools` | 도구 자체가 사라져 인수인계를 쓸 수 없다 |
| `permissions.deny` | 같은 파일의 `allow`를 이겨 예외를 만들 수 없다 |
| 분류기의 `autoMode` 규칙 | 본체 모델에게도 보여 동작이 달라지고, 판정이 코드로 보장되지 않는다 |

## 6. 결정 기록

`docs/hctrl_nonstop.md`와 달라지는 점(그 문서는 고치지 않는다):

| 기존 | 이 문서 |
|---|---|
| 결정 2: orchestrator는 readonly 유지, 읽기 밖은 거절(opencode 2.x부터) | claude에도 적용. 단 "그 밖의 요청"을 전부 거절하지 않고, 수정·실행만 거절하고 나머지는 auto가 판단 |
| A6: claude orchestrator의 거절은 다음 범위 | 이 문서가 그 범위 |
| 결정 6: opencode orchestrator 기본값을 auto로 바꾸지 않는다 | 그대로. 이 문서의 `auto`는 claude의 시작 모드이고 `permission` 값은 `readonly`다 |
| §3.3 C2: claude에는 읽기 허용 규칙을 더하지 않는다 | 그대로. 단 orchestrator의 셸은 `orchestrator_command`로 제한 |

**확정(설계)** (orchestrator가 구현 지시에서 정함):

1. 셸의 이중 방어는 실패하면 막는 래퍼만 둔다. `ask: ["Bash"]`는 넣지 않는다. 읽기마다 창 경로를 타면 멈출 지점이 늘어난다.
2. 비셸 도구의 외부 효과는 auto 분류기에 맡긴다. 도구 목록 관리를 피하는 것이 목적이고 작업 agent(`auto`)와 같은 수준이다. README에 한계로 적었다.
3. `Monitor`가 위험 명령 훅을 비껴가는 것은 이번에 함께 고친다. 작업 agent에도 적용한다.

후속 범위: opencode 2.x의 과한 거절(웹 읽기 등)을 같은 기준으로 맞추기, agy.

- **기존 문제, 실측 필요:** opencode orchestrator에서 `hctrl {auto,on} approve`처럼 bash가 펼쳐야 `auto on`이 되는 명령은 `hctrl *` 허용 규칙에는 걸리고 `hctrl auto on *` ask 규칙에는 안 걸려 확인창 없이 실행될 수 있다. `orchestrator_command`가 `ok`로 판정하는 것만 확인했다.

### 6.1 구현하면서 달라진 점

| 항목 | 내용 |
|---|---|
| 펼쳐야 알 수 있는 `hctrl` 명령 | `hctrl {auto,on}`, `hctrl $X on`, `hctrl au?o on`, `hctrl $"auto" on`은 `orchestrator_command`가 `ok`로 판정하지만 bash가 펼치면 `auto on`이 된다. claude용 판정에서 `hctrl`의 앞 두 인자에 변수·치환·`$`가 있거나 인자에 와일드카드·`{}`가 있으면 거절한다 |
| 확인창에 맡기는 도구 | `Bash`·`Monitor`만. `PowerShell`이나 모르는 셸 도구는 `Bash(…)` `ask` 규칙에 걸리지 않아 거절한다 |
| 판정기의 "통과" | 빈 출력이 아니라 `hctrl-pass`(창 훅은 `hctrl-screen`)를 출력한다. 빈 출력·모르는 출력은 고장으로 본다. 숨은 명령 `hctrl _orch-hook pre\|dialog <이름>` |
| `timeout(1)`이 없는 환경(macOS) | 래퍼가 `sleep` 감시 프로세스로 대신한다 |
| 시작 인자 | 설정 파일(`--settings`)이 있을 때만 `auto`를 준다. 보호 없이 `auto`로 뜨는 경로를 코드로 막는다 |
| 무인 모드 거부 조건 | 마지막 시작의 지문에 `guard`가 있고, 프로세스의 `--settings`가 hctrl이 쓴 그 파일일 때만 `auto`를 허용한다 |
| `hctrl changes` | 비교 키에 `pre`가 빠져 있어 `PRE_VERSION`을 올려도 작업 agent가 잡히지 않았다. `watch.detect`에 `pre`를 더했다 |
| 사전 필터 | `prefilter.py`가 `Monitor`의 `command`도 후보로 본다 |

## 7. 실측 결과표

방법: 전용 `tmux` 소켓의 **대화형** 화면에서 측정했다(`-p`는 쓰지 않음). herdr는 거치지 않았으므로 herdr 상태 값은 재지 않았다. 저장소 안의 git 제외 임시 폴더, `--setting-sources project --strict-mcp-config`, 가짜 MCP 서버, 가짜 `hctrl`(기록만), 기록·응답용 시험 훅을 썼다. 공통 형태:

```
claude --model <m> --permission-mode <auto|default> --settings <시험 설정> \
  --setting-sources project --strict-mcp-config --mcp-config <가짜> \
  --allowedTools Read Grep Glob 'Bash(hctrl:*)'
```

| # | 항목 | 결과 | 근거 |
|---|---|---|---|
| 1 | 하위 agent에 두 훅이 불리고 거절이 전달되는가 | **됨** | `web-fetch`의 `WebFetch`, `general-purpose`의 `Bash`·`Write`·`Edit`·MCP에서 `agent_id`·`agent_type`이 붙어 불림. 거절 문구를 하위 agent가 보고하고 본체 턴이 이어짐(sonnet) |
| 2 | `auto`에서 `hctrl auto on` 확인창 유지, 훅이 남겨 둘 수 있는가 | **됨** | "Rule Bash(hctrl auto on:*) … overrides auto mode", 선택지 Yes/No. 훅 무응답이면 4분 넘게 남음. 전체 경로·`FOO=1`·`env` 형태도 창이 뜸. `Monitor`로 실행해도 창이 뜸 |
| 3 | `default` + 창 훅 거절만으로 안 멈추는가 | **됨** | `WebFetch`·`WebSearch`·MCP·`Bash`·`Write`가 창 없이 거절되고 턴 계속. `Skill`, `Agent` 실행은 승인 대상이 아니었음 |
| 3 | auto를 못 쓸 때의 시작 | **됨**(설정·모델) / 계정·제공자 사유는 **확인 못 함** | `disableAutoMode`: manual 모드, "auto mode disabled by settings". Haiku 4.5: manual 모드, 경고 없음. Sonnet 5.6·Opus 5.6·Haiku 5.5는 `auto`로 시작 |
| 4 | `auto`에서 웹·MCP·스킬·모르는 도구가 창 없이 도는가 | **됨** | `WebFetch`(하위 agent), `WebSearch`, 가짜 MCP 2종, `Skill` 모두 실행, `PermissionRequest` 0회 |
| 4 | 분류기 거절 때 | **됨**: 문구만 | "Blocked by auto mode", 창 없음(haiku, 시험용 `autoMode` 거절 규칙) |
| 4 | 연속 거절 뒤 | **창으로 바뀜**, 훅이 받음 | 3회째 "Auto mode needs your confirmation … 3 consecutive actions were blocked". 창 훅이 불리고, 거절로 답하면 3~6회째가 창 없이 문구를 받고 턴 계속. 훅이 무응답이면 첫 창은 카운트다운 뒤 자동 차단됐지만 다음 창은 5분 넘게 남음. 총 누적 상한은 확인 못 함 |
| 5 | 셸을 제한하면 `auto` 거부 이유가 사라지는가 | **조건부** | 훅 없이 `auto`: `python3 -m …`, `bash -c '…'`가 확인 없이 실행(가짜). `orchestrator_command`: `/usr/bin/…`·`./`·`FOO=1`·`env`·`sudo` → `auto-mixed`, `python3 -m …`·`python3 -c`·파이프 → `no`, **`bash -c`·`sh -c` → `auto-on`**, `--project … auto on`·`auto --tab … on` → `ok`(`cli.cmd_auto`의 형태 검사가 거부). 접두사 검사를 더하면 사라짐. 훅이 죽으면 다시 생김 |
| 6 | `AskUserQuestion`·`ExitPlanMode`가 창 훅으로 오는가 | **됨** | 둘 다 옴. 무응답이면 화면에 남고 답할 수 있음. `ExitPlanMode` 선택지는 "Yes, and use auto mode / manually approve edits / …" |
| 7 | 인수인계만 통과 | **됨** | `ask` `Write` + 창 훅: 인수인계 `allow`, 다른 파일 거절(`PreToolUse`를 죽인 상태) |
| 7 | 훅이 죽을 때의 틈 | **있음** | `auto`: `Write`, `Edit`, `bash -c 'hctrl auto on …'`, `touch`가 모두 실행. 시간 초과는 `docs/hctrl_nonstop.md` §9.1에서 확인(이번에는 재지 않음) |
| 7 | `ask` 규칙의 범위 | **됨** | `Edit` 규칙은 `Write`를 덮지 않음(각각 필요). `Edit`·`NotebookEdit`는 각 규칙에 걸림. `Bash` 규칙은 `Monitor`도 덮음 |
| 7 | `deny`·`--disallowedTools`와 인수인계 | **충돌** | `deny` + 같은 파일 `allow`: 쓰기 실패. `--disallowedTools`: 도구가 없음 |
| 추가 | `Monitor` | **셸 실행 도구** | 입력에 `command`, 훅의 `tool_name`은 `Monitor`. `safety.CLAUDE_TOOLS`의 matcher에 없음(그 matcher를 단 실행 시험은 안 함) |

`PermissionRequest` 훅의 실패 동작(창이 남음)은 `docs/unattended-probe.md` §2·P5의 기록이다. 위 표는 구현 전 측정이다.

## 8. 구현 뒤 실측 (4단계)

방법: 저장소 안의 git 제외 임시 프로젝트를 이 작업 트리의 hctrl로 전용 herdr 세션에 `up` 했다. claude의 인자와 설정 파일은 hctrl이 만든 그대로다. orchestrator 모델은 Sonnet 5.6, auto를 못 쓰는 경우는 Haiku 4.5.

| 항목 | 결과 | 근거 |
|---|---|---|
| 하위 agent `web-fetch`의 `WebFetch` | 됨 | 창 없이 끝남. `WebSearch`도 같음 |
| 파일 쓰기·수정, `npm test`, 하위 agent의 `touch` | 거절됨 | 안내 문구를 받고 턴이 이어짐. 파일 변화 없음 |
| 인수인계 파일 쓰기 | 됨 | 통과, herdr 상태 `done` |
| `bash -c 'hctrl auto on …'` | 거절됨 | |
| `/hctrl:auto` | 됨 | 확인창이 뜨고 herdr 상태 `blocked`. 답하기 전에는 `off`, Yes 뒤 `approve` |
| `AskUserQuestion` | 됨 | 화면에 남음 |
| `EnterPlanMode` | 거절됨 | |
| 판정기 고장(임시 프로젝트의 설정 문법 오류) | 막힘 | `Write`(인수인계 포함)·`Bash`·`Read`·`ToolSearch` 모두 거절, 창 없이 턴이 끝남 |
| auto를 못 쓰는 모델 | 안 멈춤 | manual 모드. `WebSearch`와 하위 agent의 `WebFetch`가 창 없이 거절 |
| 훅이 더하는 시간 | 호출당 중앙값 0.25~0.46초, 최대 0.64초 | 설정 파일의 훅 명령을 10회씩 실행. 작업 agent의 후보 없는 호출은 0.07초 |
| 구현 전 버전으로 띄운 것의 재시작 | 됨 | `hctrl changes`가 orchestrator(`pre`·`auto`)와 작업 agent(`pre`)를 표시. 재시작 때 `--resume`과 새 인자·설정 |
| 작업 agent의 `Monitor` 위험 명령(실제 claude) | 확인 못 함 | 판정과 설정은 테스트로 확인 |

확인하지 않은 것: macOS(`timeout` 없는 경로는 Linux에서 `PATH`를 줄여 시험), 긴 사용에서의 분류기 거절 누적, 서버 재시작 뒤 herdr의 자동 복원(기존 복원 테스트만).
