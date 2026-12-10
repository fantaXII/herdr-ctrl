# LLM 실패 시 대체(fallback) 모델로 전환해 같은 대화 이어 가기

작성일: 2026-12-10. 근거: `fallback-probe.md`(coder5 실측, 2026-12-10) + orchestrator 의견(`fallback-orch-notes.md`) + 실측 5(2026-12-10, 같은 대화를 다른 모델로 재시작, §2.6).
환경: WSL2, opencode **1.19.4**(PATH) / **2.4.3**(`opencode2`), claude **2.1.316** / **2.1.337**(자동 갱신 뒤; §2.6은 2.1.337), agy **1.5.27**.
이 문서는 **코드를 고치지 않은 조사·설계 정리**다. 사용자가 이 문서를 바탕으로 plan 문서와 구현 spec을 쓴다.
표기: **실측** = 가짜 서버로 직접 돌려 확인, **번들** = 바이너리 문자열·코드에서 확인(동작까지는 확인 못 함), **추정** = 읽기에서 끌어낸 것,
**확인 못 함** = 하지 않았거나 재현하지 못한 것.

---

## 1. 목적과 사용자 구상

opencode가 LLM 오류로 재시도를 다 쓰고 멈추면, 사용자는 보통 다른 LLM으로 바꿔 같은 대화를 이어 간다. 이것을 hctrl이 자동으로 하게 한다.

사용자 구상:
- 대상은 **opencode 1.x / 2.x**.
- UI에서 agent별로 대체(fallback) LLM을 **provider + 모델 1개**로 고른다(선택 사항, 비우면 사용 안 함).
- 원래 모델이 실패(opencode 자체 재시도 10회를 다 쓰는 경우 등)하면 fallback 모델로 바꿔 **같은 대화**를 이어 간다.
- fallback 모델도 10회 재시도에 실패하면 **종료**한다(더 이어 가지 않음).

조사 중 확인한 것: claude에는 같은 목적의 **내장 기능**(`fallbackModel`)이 있고, agy는 근거가 부족하다. 대상을 어디까지 넓힐지는 §6에서 열어 둔다.

---

## 2. 실측 결과

### 2.0 측정 방법과 안전 조치

- opencode 2.x: `HOME`·`XDG_*`를 임시 폴더로 분리하고 서비스를 별도 포트(46402)에 띄웠다(기본 포트에는 다른 서비스가 있어 건드리지 않음). provider 두 개(`pa`: 실패용·`ok`·`tool` 모델, `pb`: 정상 `ok2`)를 가짜 OpenAI 호환 서버(127.0.0.1) 하나에 정의하고, 서버가 요청 body를 jsonl로 남기게 해 **새 모델에 실제로 어떤 messages가 가는지** 확인했다.
- opencode 1.x: 같은 가짜 서버, `opencode --port <p> -m pa/fail500`으로 TUI를 띄워 TUI가 가진 서버 API를 직접 호출.
- claude: 임시 HOME, 가짜 Anthropic 서버, `unshare -rn`(loopback만 있는 네임스페이스) 안에서 실행.
- agy: 로그인 없이 오프라인 네임스페이스에서 TUI만 띄움(실제 호출·모델 선택은 하지 않음).
- 사용자 설정·서비스는 건드리지 않았고 외부 전송은 없다. 프로세스는 직접 띄운 PID·tmux 세션 이름으로만 종료했다.
- 실측 5(§2.6)는 `env -i`와 분리 `HOME`/`XDG_*`/`CLAUDE_CONFIG_DIR`, 별도 tmux 소켓, 가짜 서버(모든 본 요청의 `model`·`messages` 기록, 모델별 429/500 주입)로 돌렸고, 실행 전후에 사용자 설정(`~/.claude`·`~/.config/opencode`·opencode DB)과 격리 설정 파일이 바뀌지 않았음을 확인했다. 종료는 직접 띄운 tmux 서버(자기 소켓)·가짜 서버 PID와 격리 HOME의 자동 생성 프로세스만이다.

### 2.1 kind별 가능 여부

| kind | 같은 대화로 모델 전환 | 수단 | 이전 기록 | 사용자 설정 변경 | 근거 |
|---|---|---|---|---|---|
| opencode 2.x | **가능** | service API `POST /api/session/{id}/model` (hctrl `oc2.sync_session`이 이미 쓰는 API) | 이어짐 (user, tool call/result, reasoning까지) | 없음(세션 상태만) | **실측** |
| opencode 1.x | **부분** | ① 서버 `POST /session/{id}/message` + `model`(plugin `client`와 같은 엔드포인트) ② TUI `/models` + 이름 + Enter (`--session <id> -m X`는 이어 가는 세션에서 무시됨, §2.6) | ①은 이어짐 | 없음 | **실측**(①), ②는 표시 변경만 실측 |
| claude | **가능(내장)** | `--settings`의 `"fallbackModel": ["haiku"]`(배열) 또는 `--fallback-model`, 또는 `--resume <id> --model X`로 재시작(429 포함 모든 오류에 쓸 수 있음, §2.6) | 이어짐 | 없음(단 `/model`은 **있음** → 사용 금지) | **실측** |
| agy | **확인 못 함** | TUI `/model` 선택창 (`--conversation=<id> --model X`는 인자 오류 없이 받아들여지나 효과 확인 못 함, §2.6) | — | 저장될 수 있음(릴리스 노트) | **번들**, 동작 **확인 못 함** |

opencode 1.x·2.x 번들에는 자체 fallback 설정 키가 **없다**(**번들**; `small_model`은 제목 생성용). 재시도는 고정 정책이다.

### 2.2 opencode 2.x (2.4.3)

**핵심 API (실측)**
- 모델 전환: `POST /api/session/{id}/model` body `{"model":{"id":"ok2","providerID":"pb"}}` → 세션 객체의 `model`이 바뀌고 이벤트 `session.model.selected`, 대화 기록에 `model-switched` 항목이 남는다.
- 이어 가기: `POST /api/session/{id}/prompt {"text":"..."}`. TUI에 입력해도 같다.

**실패 → 전환 → 이어서 정상 (실측)**
1. `pa/fail429`(insufficient_quota 429)에 프롬프트 → `session.step.failed`, `session.execution.failed`(`error.type: provider.quota`), 재시도 없음, 세션 `outcome:"failed"`.
2. 모델을 `pb/ok2`로 전환 → 같은 세션에 두 번째 프롬프트.
3. 새 모델 `ok2`에 간 messages(시스템 제외): `user "Remember the word BANANA…"`, `user "Which word…"`. 즉 **실패한 턴의 사용자 메시지가 그대로 넘어가고**, 실패한 assistant 메시지는 빠져 **user가 연속 두 개**가 된다. 응답 `pong-ok2`, `session.execution.succeeded`.

**재시도 도중 전환 (실측)**: `pa/fail500`(재시도 가능한 500)이 재시도 중(요청 t=0, 2, 9, 17초)일 때 30초에 모델을 `pb/ok2`로 바꾸니 **다음 재시도 요청이 `ok2`로 나가 성공**(`outcome:"succeeded"`). 재시도를 다 쓰기 전에도 전환할 수 있다.

**TUI가 떠 있을 때 (실측, `opencode2 -s <id>`)**
- TUI에서 실패(`Error: You exceeded your current quota…`, 하단 `Build · fail429 pa`) → service API로 전환 → **몇 초 안에 하단이 `Build · ok2 pb`로 바뀐다**.
- 그 뒤 TUI에서 입력한 프롬프트는 `ok2`로 나가 `pong-ok2`가 표시되고 서버에는 이전 기록이 함께 간다. 즉 hctrl이 `herdr agent prompt`로 보내는 이어 하기 지시도 새 모델로 처리된다.

**도구 호출·reasoning 기록 (실측)**: 모델 `tool`(가짜가 `reasoning_content` + `glob` tool_call을 내고 결과를 받은 뒤 답함)로 한 턴을 끝낸 뒤 `pb/ok2`로 전환해 이어 갔더니 `ok2` 요청 messages에 `user`, `assistant{tool_calls: glob, reasoning_content}`, `tool{tool_call_id, content}`, `assistant`, 새 `user`가 모두 실렸다(두 provider 모두 openai-compatible).

**provider 간 변환 (번들)**: 2.x의 대화 저장은 provider 중립 형식이다(part: `text`/`reasoning`/`tool-call`/`tool-result`…, 항목 `model-switched`·`agent-switched`). 요청을 만들 때마다 provider별 변환기(예 `OpenAIChat.fromRequest`)가 저장 기록에서 provider 형식으로 다시 만든다.

**재시도 정책 (기존 실측 `cli-gap-probe.md` §6 + 이번 확인)**: 일반 429·5xx는 10회 재시도(약 80초) 뒤 `provider.rate-limit` 등으로 실패, 한도류(`provider.quota` 등)는 재시도 없이 즉시 실패.

### 2.3 opencode 1.x (1.19.4)

- **서버 API (실측)**: TUI의 서버에서 세션이 `pa/fail500`로 재시도 중일 때 `POST /session/{id}/abort` 후 `POST /session/{id}/message` body `{"model":{"providerID":"pb","modelID":"ok2"},"parts":[{"type":"text","text":"…"}]}` → 응답 `modelID:"ok2"`, 화면에 `pong-ok2`, 서버에 이전 기록 포함 메시지가 갔다. hctrl plugin의 `client.session.prompt({path:{id}, body:{model, parts}})`가 같은 엔드포인트다.
- **TUI 표시 불일치 (실측)**: 이 방식은 **그 메시지 한 건만** 그 모델로 보낸다. TUI 하단 모델 표시는 원래(`fail500 pa`) 그대로여서, 사용자가 TUI에서 이어 치면 다시 실패한 모델을 쓴다. (orchestrator 의견: 이것은 "되돌리기가 저절로 해결"되는 측면이기도 하다. 반대로 hctrl이 같은 step에서 보내는 **모든** 이어 하기 지시를 API 메시지(모델 지정)로 보내야 한다는 뜻이다.)
- **TUI 키 입력 (실측 일부)**: 프롬프트에 `/models` Enter → 선택창, 이름 입력(`ok2`) → Enter → 하단 표시가 `Build · ok2 pb`로 바뀐다. 필터가 한 항목에만 맞아야 하고 키 입력에 의존한다.
- 1.x는 `insufficient_quota` 429를 **끝없이 재시도**한다(기존 실측). 한도류는 hctrl의 `quota_retry`가 Esc로 끊은 뒤에야 전환할 수 있다.
- hctrl 1.x plugin은 현재 `abort`만 쓰고 prompt를 보내지 않는다 → 이 방식은 plugin 변경(`ADAPTER_VERSION` 상승) 필요.

### 2.4 claude (2.1.316 / 2.1.337)

- **`/model <이름>` (실측)**: `/model haiku` → `Switch model? … Switching to Haiku 5.5 means the full history gets re-read`(1.Yes / 2.No) 확인 창 → Enter → `Set model to Haiku 5.5 and saved as your default for new sessions`. 다음 요청은 `claude-haiku-5-5`로 나가고 이전 assistant 응답이 history에 포함됐다. **그러나 임시 HOME의 `~/.claude/settings.json`에 `"model": "haiku"`가 기록됐다.** hctrl이 쓰면 사용자의 기본 모델이 바뀌고, 되돌리려고 사용자 설정을 쓰는 것도 금지 원칙에 어긋나므로 **쓰지 않는다**.
- **내장 fallback (실측)**: `claude --fallback-model <model>`(쉼표 목록)과 settings 키 `fallbackModel`. 도움말: "Models to fall back to when the main model is busy or unavailable (comma-separated, in order). The main model is tried again at the start of each turn."

  | 오류(가짜 서버, `sonnet`에만 적용) | 결과 |
  |---|---|
  | 529 Overloaded | 3번 시도 뒤 `∷ Switched to Haiku 5.5 due to high demand for Sonnet 5.5` → `pong-claude-haiku-5-5` (CLI 플래그와 `--settings` 둘 다 확인) |
  | 500 | 두 번째 요청부터 `haiku`로 전환되어 응답 |
  | 429 (rate limit) | **전환 안 함**, 10회 재시도(`429 Overloaded · retrying … attempt 7/10`까지 확인) |
  | 5시간/주간 구독 한도(rejected 429) | 429이므로 **전환 대상 아님**(추정: 429 계열은 같은 경로) |

  - settings 키는 **배열**이어야 한다. 문자열 `"haiku"`는 `Expected array, but received string`으로 거부되고 오류가 화면에 남는다.
  - 같은 세션에서 이어지고, 다음 턴에는 주 모델을 다시 시도한다(문서화된 동작).
- 결론: claude에는 두 수단이 있다. (1) 내장 `fallbackModel`: hctrl이 `--settings` 파일(statusLine 래퍼 작업으로 모든 claude agent가 이미 받음)에 `fallbackModel` 배열을 넣기만 하면 되고 hctrl 쪽 전환·복귀 로직이 필요 없다. 한계: 과부하(529/500)에서만, Anthropic 모델끼리만. (2) `--resume <id> --model X`로 같은 대화를 다른 모델로 재시작: 429·한도를 포함해 어떤 오류에도 쓸 수 있고 사용자 설정을 바꾸지 않으며 이전 기록(thinking 제외)이 이어진다(§2.6, **실측**). 복귀는 설정 모델로 다시 재시작한다.

### 2.5 agy (1.5.27)

- `--model`은 시작 인자뿐이다. 대화 중에는 TUI `/model` 선택창이 있다(설명: "Set a model, or run a single prompt on another model"). 릴리스 노트(**번들**)에는 `/model`의 `Orchestrator` 행(Planner/Executor 모델·Effort)과 "settings.json의 saved orchestrator choices"가 있어 선택이 사용자 설정에 저장될 가능성이 있다.
- 로그인 없이 오프라인으로 띄우면 선택창이 `No models available`이라 선택 동작(저장 여부, 이어 가기)을 **확인 못 함**. 모델 id 목록은 `agy models`(agy가 목록을 가져오는 읽기 호출)로 얻을 수 있다.
- agy는 자체 재시도가 있고 한도(`5-hour…`)는 이미 'limit'으로 알림만 한다. 근거 부족 → 1차 범위에서 제외 권장.

### 2.6 같은 대화를 다른 모델로 재시작(실측)

`watch.restart(resume=True)`에 모델 지정을 더해 "같은 대화 + 다른 모델"로 시작하는 방식을 kind별로 확인했다. 가짜 서버(Anthropic `/v1/messages`·OpenAI 호환, 모든 본 요청의 `model`과 `messages`를 기록, 모델별로 429/500 주입)와 격리 HOME으로 실행했고 유료 호출·사용자 설정 접근은 없다(측정 방법은 §2.0 마지막 항목).

| kind | 시작 인자 | 새 모델 적용 | 이전 기록 | 되돌리기 | 사용자 설정 변경 | 재시작 시간 | 판정 |
|---|---|---|---|---|---|---|---|
| claude | `--resume <id> --model haiku` | **첫 요청부터** 새 모델(`claude-haiku-5-5`), 헤더도 `Haiku 5.5` | 이어짐(아래) | `--resume <id> --model sonnet`이면 다시 sonnet(thinking도 복원). **`--model` 없이 `--resume <id>`만 하면 마지막에 쓴 모델(haiku)로 이어진다** | **없음**(`settings.json`은 만들어지지 않음, `.claude.json`에도 model 키 없음) | 헤더+입력창까지 약 2.6초 | **성립** (실측) |
| opencode 1.x | `--session <id> -m fk/m2` | **적용되지 않음**: 요청은 계속 원래 모델(`m`), 화면도 `Build · model-one`. `OPENCODE_CONFIG_CONTENT='{"model":"fk/m2"}'`를 같이 줘도 같음 | 이어짐 | (바뀌지 않으므로 해당 없음) | 설정 파일 변경 없음 | 헤더까지 약 19초(첫 기동은 격리 HOME에서 5~6분) | **성립 안 함** (실측) |
| opencode 2.x | 없음 | TUI가 `-m`을 거부: `Unrecognized flag: -m in command opencode`(종료 코드 1). 모델은 API 전환뿐 | (§2.2 참고) | `sync_session`이 설정 모델로 되돌림(**번들**·코드) | 없음 | — | API 전환(이미 실측)이 유일 |
| agy | `--conversation=<id> --model X` | **확인 못 함** | 확인 못 함 | 확인 못 함 | 확인 못 함 | — | 확인 못 함 |

**claude `--resume <id> --model <다른 모델>` (실측)**
- **이전 기록**: user, assistant, tool_use/tool_result, 앞선 턴의 assistant 텍스트가 모두 새 모델 요청에 실린다. 단 **thinking 블록은 새 모델로 보내는 요청에서 빠진다**(원래 모델 sonnet: `assistant[thinking, tool_use]` → haiku로 재시작한 첫 요청: `assistant[tool_use]`). 같은 대화를 다시 `--model sonnet`으로 이어 가면 thinking이 **되살아난다**(기록 파일에는 남아 있음). thinking 서명 문제(§3.6)를 claude 자체가 피하는 셈이다.
- **새 모델 적용**: 재시작 뒤 첫 요청과 그다음 요청 모두 `claude-haiku-5-5`. 화면 상단이 `Haiku 5.5 · API Usage Billing`으로 바뀐다. 응답 `pong-claude-haiku-5-5`.
- **되돌리기**: 설정 모델을 다시 명시(`--model sonnet`)하면 즉시 복귀한다. hctrl은 `agent_args`가 항상 `--model <설정값>`을 넣으므로 일반 재시작은 자동 복귀하지만, **`model`을 설정하지 않은 claude agent는 복귀 인자가 없어 fallback 모델에 머문다**.
- **429로 실패한 대화를 이어 가기**: 가짜 서버가 `sonnet`에 429를 주면(`CLAUDE_CODE_MAX_RETRIES=1`로 재시도를 줄임) 화면은 `API Error: Request rejected (429)` + `Resend your message to try again`로 멈춘다. 그 대화를 `--resume <id> --model haiku`로 이어 가 새 입력을 보내면 정상 응답(`pong-claude-haiku-5-5`)이고, 요청의 messages에는 **실패한 턴의 user 글과 새 user 글이 한 user 메시지의 text 블록으로 합쳐져** 간다(연속 user 메시지가 되지 않음). 즉 **내장 `fallbackModel`이 전환하지 않는 429에서도 이 방식이 통한다**.
- **사용자 설정**: `CLAUDE_CONFIG_DIR/settings.json`은 실행 전후 모두 없다. `/model`(§2.4)과 달리 `--model` 시작 인자는 기본 모델을 저장하지 않는다.

**opencode 1.x `--session <id> -m <다른 모델>` (실측: 성립 안 함)**
- 같은 세션(모델 `fk/m`으로 두 턴 진행, reasoning + 도구 호출 포함)을 `opencode --session <id> -m fk/m2`로 열고 입력을 보내면 가짜 서버가 받은 요청의 `model`은 **`m`(원래)**이고, 화면 하단과 프롬프트 줄은 `Build · model-one`이다. `-m`은 새 세션을 만들 때만 쓰이고 이어 가는 세션은 그 세션의 마지막 모델을 쓰는 것으로 **추정**한다. 환경변수 `OPENCODE_CONFIG_CONTENT`로 `model`을 덮어도 같다(요청 모델 `m`).
- 이전 기록은 이어진다: 요청 messages에 user, assistant(reasoning_content + tool_calls), tool, assistant, user가 모두 있었다(OpenAI 호환 provider끼리). 그러나 모델이 안 바뀌므로 fallback 수단이 못 된다.
- 실패 뒤: `m`에 500을 주고 재시도 중(`fake 500 [retrying in 10s attempt #4]`)이던 세션을 `--session <id> -m fk/m2`로 다시 열어 입력을 보냈지만 요청 모델은 계속 `m`이었고 같은 재시도가 이어졌다. 이때 요청 messages 끝은 **`user, user`**(실패한 턴의 user 글 + 새 글; 1.x는 합치지 않고 그대로 보낸다. 다른 provider가 연속 user를 받는지는 **확인 못 함**).
- 사용자 설정: 격리 `opencode.json`의 md5가 전후 동일, 모델 키 추가 없음.
- 따라서 1.x에서 확인된 수단은 §2.3의 서버 `POST /session/{id}/message` + `model`(메시지 한 건 단위)뿐이다.

**opencode 2.x**: `opencode2 -m fk/m2 -s ses_x` → `Unrecognized flag: -m in command opencode`, 종료 코드 1(도움말 FLAGS에는 `--standalone --server --auto --continue --session --prompt`뿐). 모델은 세션에 있다(`config.agent_args` 주석: "its TUI refuses -m / --agent"). 코드(`oc2.sync_session`)는 이어 가는 대화를 시작할 때 `POST /api/session/{id}/model`로 **설정 모델(`m.model`)로 되돌린다**. 그래서 2.x에서 fallback으로 바꾼 모델은 hctrl 재시작 때 자동 복귀하고(§3.3과 일치), "fallback 모델로 재시작"은 시작 인자가 아니라 `switch_model` API로만 할 수 있다.

**agy (1.5.27)**: `--conversation <id>`(별칭 `--resume`, `-r`)와 `--model`은 도움말에 함께 있고, 함께 줘도 인자 오류가 없다(`agy --conversation=abc --model foo` → `warning: conversation "abc" not found`, `--resume abc --model gemini-x --print hi` → `error: conversation "abc" not found`). `--settings`는 도움말에 "Settings for this session only, never saved"로 적혀 있다. **번들** 단서: `UserSettings.GetLastSelectedModel`/`GetLastSelectedModelName`(사용자 설정에 마지막 선택 모델이 저장되는 필드), `Print mode: resuming conversation %s`. `--model`의 도움말은 "Model for the current CLI session"이다. **`--model` 시작 인자가 마지막 선택 모델로 저장되는지, 이어 가는 대화의 모델을 실제로 바꾸는지, 이전 기록이 새 모델로 가는지는 로그인·서버가 없어 확인 못 함**(세션 한정일 가능성이 높다는 것은 도움말에 따른 **추정**).

**hctrl 연결 지점 (코드 읽기, 수정 안 함)**
- `config.agent_args`가 claude는 `["--model", m.model]`, opencode 1.x는 `["-m", m.model]`, agy는 `["--model", m.model]`을 만들고, `up.start_agent`는 이어 가기일 때 `resume_args(kind, rid) + args`(claude `--resume <id>`, opencode `--session <id>`, agy `--conversation=<id>`)를 앞에 붙인다. 모델 덮어쓰기는 `m.model` 대신 fallback 값을 `agent_args`에 넘기는 작은 변경이다(claude 한정으로 유효).
- 충돌 없음: claude `--settings`(statusLine 래퍼·hook)는 모델과 독립이고 `--model`은 별도 인자다. opencode 1.x의 `OPENCODE_CONFIG`(`instructions`/`plugin`만 담음)에는 `model`이 없다.
- `up.fingerprint`는 `m.model`을 포함한다. 덮어쓴 모델을 지문에 넣으면 재시작이 "설정 변경"으로 보이므로 넣지 않는다. 복귀는 같은 인자로 설정 모델을 다시 주는 재시작이다. `runner._ctx_restart`가 이미 쓰는 `watch.restart(lock_owner=…)` 흐름에 얹을 수 있다.

**측정 근거 (요약)**
- claude A(sonnet): 요청 `[user, system]` → `[assistant{thinking,tool_use}, user{tool_result}]` → 응답 → 둘째 질문. haiku로 재시작한 첫 요청: `[u(첫 질문), s, a{tool_use}, u{tool_result}, a{text}, u(둘째), a{text}, u{text,text}, s]`, model `claude-haiku-5-5`. sonnet으로 재시작한 첫 요청은 `a{thinking,tool_use}`가 복원됨. 모델 인자 없이 재시작(마지막 모델이 haiku인 대화): model `claude-haiku-5-5`.
- claude 429: `sonnet`에 429 → `API Error: Request rejected (429) · fake 429` + `Resend your message to try again`; haiku 재시작 첫 요청 `[u{text,text,text,text}, s]`.
- opencode 1.x: `-m fk/m2` 재시작 요청 `model: m`, `[s,u,a{reasoning,tool_calls},t,a,u,a,u]`; 실패 뒤 `… u, u`.
- 설정 전후: claude `settings.json` 없음(전후 동일), opencode `opencode.json` md5 전후 동일.

---

## 3. 설계 고려 사항

### 3.1 전환 시점 — 오류 종류별 (orchestrator 의견 포함)

| 오류 종류 | 전환 | 이유 |
|---|---|---|
| 한도(quota·잔액: opencode `provider.quota`·`free-limit`·`go-limit`·`budget-limit`·`chatgpt-limit` 등, 402) | **즉시** | 같은 모델로는 안 풀림. 2.x는 재시도 없이 바로 실패함(실측) |
| 인증 오류 | **즉시**(단 아래 "같은 provider" 제외) | 같은 모델·키로는 안 풀림 |
| 일시 오류(rate limit, 5xx, 연결 끊김) | opencode의 **10회 재시도가 끝난 뒤 즉시** (hctrl의 같은 모델 재개 `llm_retry_max`는 건너뜀) | opencode가 이미 10회 재시도했으므로 같은 모델로 또 기다릴 이유가 약함 |
| 사용자 Esc(`aborted`), 잘못된 요청(invalid request), 콘텐츠 정책 | **전환 안 함** | 사용자가 멈춘 것이거나, 모델을 바꿔도 같은 결과일 가능성 |

참고: 2.x는 재시도 도중에도 전환이 다음 시도에 반영된다(실측). 따라서 "10회가 끝나기 전에 바꾸는" 선택도 기술적으로 가능하다(§6.4). 1.x의 한도류는 끝없이 재시도하므로 `quota_retry`(재시도 기록 + 한도 문구 → Esc)로 끊은 뒤 전환한다.

### 3.2 같은 provider fallback의 한도 문제

OpenAI `insufficient_quota`처럼 계정 단위 한도는 **같은 provider의 다른 모델도 막힌다**. 따라서
- 같은 provider를 고르면 UI에 "한도 오류에는 효과 없음" 안내를 보인다.
- 한도·인증 오류일 때는 같은 provider fallback으로 **전환하지 않고** 종료한다.
- 일시 오류(과부하)에는 같은 provider의 다른 모델이 유효할 수 있다(모델 단위 과부하).

### 3.3 되돌리기 (가장 중요)

- fallback은 **그 작업 단계(hctrl send / flow step)가 끝날 때까지만** 쓰고, 다음 단계는 **원래 모델로** 시작한다. 원래 모델이 또 실패하면 다시 전환되므로 회복 여부가 자연스럽게 확인된다.
- 확장: 한도 리셋 시각(§statusLine 래퍼, 5h/주간)을 알면 그때까지 원래 모델 시도를 건너뛴다.
- opencode **2.x**는 세션 단위 모델이라 **명시적으로 되돌려야** 한다(API 한 번). 재시작·이어가기 때는 `oc2.sync_session`이 config의 `model`로 다시 맞추므로 자동 복귀한다.
- opencode **1.x**는 메시지 단위 지정이라 다음 TUI 입력은 자동으로 원래 모델로 돌아간다(실측: TUI 표시 그대로). 다만 같은 step 안의 이어 하기도 원래 모델로 가지 않도록 hctrl이 API 메시지로 보내야 한다.
- 되돌릴 때 사용자가 중간에 모델을 직접 바꿨다면 덮어쓰지 않는다("hctrl이 바꾼 값일 때만 복귀").
- 같은 step 안에서 전환 횟수 상한을 둔다(원래 모델이 계속 실패해도 왕복하지 않게).
- claude의 재시작 방식(§2.6)에서는 `--model`을 주지 않으면 마지막에 쓴 모델로 이어지므로, 복귀할 때 설정 모델을 `--model`로 **명시**해야 한다. 설정에 `model`이 없는 claude agent는 복귀 값이 없어 fallback 모델에 머문다.

### 3.4 알림·표시

- 전환 시 **알림 1회 + audit(`llm_fallback`) + `hctrl status`에 `fallback 중: provider/model`**.
- orchestrator는 사용자의 대화이므로 대화창에도 `[hctrl] 모델을 X로 바꿔 이어 갑니다`를 남긴다(조용한 자동 전환은 혼란).
- 종료: fallback까지 실패해 종료할 때 **두 오류(원래 모델·fallback 모델)를 함께** 보여 준다.

### 3.5 context 크기

fallback 모델의 context가 작으면 긴 대화를 넘기는 순간 context 초과로 실패한다. UI 경고가 필요하고, opencode의 자동 압축(compaction)이 이때 동작하는지는 **확인 못 함**(§7).

### 3.6 provider 간 대화 호환

- 실측: OpenAI 호환 ↔ OpenAI 호환은 tool call·reasoning까지 문제없이 이어짐. 번들: 저장은 provider 중립, 요청 시 변환.
- **확인 못 함**: Anthropic thinking 서명, 연속 user 메시지(실패한 턴이 빠져 `user, user`가 됨), 한쪽에만 있는 tool 형식. 형식이 다른 provider로 전환했을 때 첫 요청이 400류로 실패할 수 있으므로, 전환 뒤 첫 응답이 또 실패하는 경우를 "fallback 실패"로 처리해야 한다.
- 실측(§2.6): claude는 `--model`을 바꿔 이어 가면 요청에서 thinking 블록을 빼고(원래 모델로 돌아가면 되살림), 실패한 턴의 user 글을 새 user 글과 한 메시지로 합쳐 보낸다. opencode 1.x는 연속 user 메시지를 합치지 않고 그대로 보낸다.

### 3.7 2.x 세션 설정 보존

`POST /api/session/{id}/model`은 모델만 바꾼다. 이 조사에서는 모델 전환 뒤에도 기록·응답이 정상이었으나, **agent·권한 규칙·brief(instructions)가 전환 뒤에도 그대로인지**는 별도로 확인하지 않았다(세션 객체의 다른 필드를 바꾸지 않는 API이고 `sync_session`이 같은 API를 이미 쓰므로 유지될 것으로 **추정**). 구현 전 확인 항목(§7).

### 3.8 1.x TUI 표시 불일치

1.x는 API로 보낸 메시지만 다른 모델로 가고 TUI 하단은 원래 모델이다. 사용자가 보는 화면과 실제 모델이 어긋나므로 hctrl이 알림·`hctrl status`로 알려야 한다(§3.4). TUI 키 입력(`/models`)으로 표시까지 맞추는 방법은 취약하다(필터 일치, 입력 타이밍).

### 3.9 fingerprint (재시작 필요 여부)

- opencode: fallback 설정은 **실행 중 읽기만** 하면 되므로 fingerprint에 넣지 않는다(orchestrator 권장). 1.x plugin이 바뀌면 `ADAPTER_VERSION`만 올린다.
- claude: `fallbackModel`이 `--settings` 파일에 들어가므로 값이 바뀌면 **재시작이 필요**하다(fingerprint 또는 settings 내용 비교 필요). claude는 §6.2 결정에 따라 포함 여부가 달라진다.

### 3.10 설정 검증

- 고른 모델이 `opencode models` 목록에 있는지 UI와 `hctrl check`에서 확인한다(1.x/2.x의 provider 목록이 다를 수 있음).
- 형식: opencode `provider/model[#variant]`(기존 `oc2.model_object` 규칙), claude는 모델 별칭/ID.
- 기본 model과 같은 값·중복은 경고한다(claude CLI도 "Fallback model cannot be the same as the main model"). 모델 존재 여부는 시작 전에는 모르므로 실패 시 audit로 남긴다.
- kind가 opencode·claude가 아니면 "적용되지 않습니다" 경고(기존 `effort` 검증과 같은 방식).

### 3.11 비용

fallback 모델이 더 비쌀 수 있고, 같은 context를 새 모델이 다시 읽는다(claude `/model`은 "full history gets re-read"를 경고). 전환 알림이 필수이고 기본은 꺼짐이다. UI에 단가 표시까지 할지는 검토 사항(§6).

---

## 4. hctrl 연결 지점 (읽기만 한 결과)

| 영역 | 위치 | 역할·변경 |
|---|---|---|
| 작업 agent 전환 시점 | `runner._llm_recover` | 재시도 상한(`llm_retry_max`)에 도달해 `final` 실패하기 직전 / `kind == "limit"`(지금은 알림만, `no_retry`) / `auth`. 여기서 남은 후보가 있으면 전환 후 같은 이어 하기 지시를 보낸다 |
| orchestrator 전환 시점 | `orchresume._one`의 `gave_up`, `kind == "limit"` 분기 | 위와 같은 판정. 대화창 안내(`[hctrl] 모델을 X로…`)를 `said`에 추가 |
| opencode 기록 판정 | `ocadapter.llm_status`('retry'/'limit'/'auth'), `is_quota_error`/`QUOTA_TYPES` | 오류 종류 분류의 기준(§3.1). 2.x는 `final` 기록(execution.failed) |
| 2.x 모델 전환 | `oc2.sync_session`(모델 단계가 이미 `POST /api/session/{id}/model`) + **새 `oc2.switch_model(svc, session_id, model_obj)`** | 전환·복귀 API 호출. `oc2.model_object`로 형식 변환 |
| 1.x 모델 지정 | `ocadapter` plugin JS(`client.session.abort`만 사용 중) + `quota_retry` | plugin에 `client.session.prompt({body:{model,parts}})` 추가(`ADAPTER_VERSION` 상승). 한도는 Esc 뒤 전환 |
| 설정 키·검증 | `config.py`: `AGENT_KEYS`/`ORCH_KEYS`(허용 키), `Member` 필드(`effort` 선례), model·effort 검증(`config.py:340~360`) | `fallback_model`(또는 목록) 키·필드·검증 추가. `hctrl check`에 모델 존재 확인 |
| UI | `ui_page.html`(agent 편집 행, `effortControl` 선례 ~1987행), `ui.py` 저장·검증 | provider + 모델 선택 컨트롤, 같은 provider 안내, 비용·context 안내 |
| 표시 | `up.status`(agent 줄, 기존 llmwait·한도 표시처럼), `llmwait` | `fallback 중: provider/model` |
| 복귀 | step 종료 처리(`runner`), 재시작은 `sync_session` | step 끝에 원래 모델로 복귀 |
| claude | `statusline.claude_settings`와 같은 settings 파일 생성 경로(`up.start_agent`) | `fallbackModel` 배열 추가, fingerprint |
| 시작 인자로 모델 바꿔 재시작 | `config.agent_args`(model 인자), `up.start_agent`(`resume_args + args`), `watch.restart(resume=True)` | claude 한정: 설정 모델 대신 fallback 모델을 `--model`로 넘기는 재시작(지문에는 넣지 않음). 복귀는 설정 모델로 재시작 |

---

## 5. 권장안

| 항목 | 권장 |
|---|---|
| 선택 | provider + 모델 1개(선택 사항), 저장은 `fallback_model` (목록 `fallback_models`로 확장하기 쉽게) |
| 전환 시점 | 한도·인증 오류는 즉시, 일시 오류는 opencode 10회 재시도가 끝나면 즉시. Esc·잘못된 요청·콘텐츠 정책은 전환 안 함 |
| 같은 provider | 한도·인증 오류일 때는 전환하지 않음(UI 안내) |
| 되돌리기 | 다음 작업 단계부터 원래 모델(2.x는 명시적 복귀, 1.x는 메시지 단위라 자동) |
| fallback도 실패 | 종료하고 두 오류를 함께 보고 |
| 표시 | 알림 1회, audit, `hctrl status`, orchestrator 대화창 안내 |
| opencode 2.x | hctrl이 `oc2.switch_model()`로 전환하고 같은 이어 하기 지시 전송 (실측으로 가능 확인) |
| opencode 1.x | 2.x 다음 단계(plugin 변경·TUI 표시 불일치) (시작 인자 `-m`은 이어 가는 세션에서 무시되므로 재시작 방식은 쓸 수 없음) |
| claude | 내장 `fallbackModel` 배열(529/500) **+ 429·한도에는 `--resume <id> --model X` 재시작**(`/model` 사용 금지, §2.6) |
| agy | 제외(근거 부족) |
| 시작 인자 재시작 | claude에서만 성립(실측). 1.x는 `-m` 무시, 2.x는 TUI가 `-m` 거부, agy는 확인 못 함 (§2.6) |
| fingerprint | opencode는 넣지 않음(실행 중 읽기). claude는 settings 내용이라 재시작 필요 |
| 기본값 | 꺼짐(설정한 agent만) |

---

## 6. 미결정 사항

사용자 구상과 orchestrator·조사 의견이 다른 곳은 둘 다 적는다.

### 6.1 설정 형식
- (a) **1개** `fallback_model: provider/model` — 사용자 구상, UI 단순, orchestrator도 1개 권장하되 나중에 목록으로 확장 가능하게.
- (b) **목록** `fallback_models: [..]` — 조사(coder5) 초안은 목록이었음. 후보가 여러 개면 대체도 실패했을 때 다음 후보로 넘어갈 수 있으나, 사용자 구상은 "fallback도 실패하면 종료"라 불필요할 수 있다. claude 내장 키는 배열을 요구한다(값 1개짜리 배열로 변환하면 됨).

### 6.2 1차 범위
- (a) opencode 2.x만 (실측으로 확실, 가장 작음)
- (b) opencode 1.x + 2.x (사용자 구상 그대로, 1.x는 plugin 변경·TUI 표시 불일치 비용)
- (c) opencode 2.x + claude(내장 키 + `--resume --model` 재시작). claude의 429·한도 전환이 같은 대화로 가능해져 범위가 넓어진다(§2.6). 1.x는 plugin의 메시지 단위 모델 지정만 가능해 후속. 조사 의견: 2.x + claude(키·재시작 방식) → 1.x 후속.
- agy는 제외 권장.

### 6.3 한도류(`limit`)를 전환 대상에 넣을지
- 현재: 한도류는 알림만 하고 재개하지 않음. 포함하면 "한도 걸린 provider에서 다른 provider로 계속"이 되지만 사용자가 원치 않을 수 있고 비용이 든다.
- orchestrator 의견: 한도·인증은 **즉시 전환**하되 같은 provider면 전환 안 함. 조사 의견: 포함하되 설정한 agent만, `auth`는 제외(후보도 같은 인증 문제일 수 있음). → 인증 오류를 전환 대상에 넣을지 의견이 갈린다. 열어 둔다.
- claude는 내장 `fallbackModel`이 429에서 전환하지 않으므로, 한도·429 전환은 `--resume --model` 재시작(§2.6)으로만 가능하다.

### 6.4 전환 시점
- (a) opencode의 10회 재시도가 끝나면 즉시 (사용자 구상·orchestrator 권장, hctrl `llm_retry_max` 건너뜀).
- (b) hctrl `llm_retry_max` 도달 직전 (기존 재개 정책과 한 곳에서 처리, 단 opencode 10회 + hctrl 재개 반복으로 오래 걸림).
- (c) 재시도 도중(예: 절반) — 2.x는 재시도 중 전환이 반영돼(실측) 기술적으로 가능, 더 빠르나 일시 오류가 곧 풀릴 수도 있음.

### 6.5 복귀 시점
- (a) 작업 단계(step)가 끝나면 (orchestrator·조사 권장)
- (b) 다음 재시작 때 (2.x는 `sync_session`이 자동)
- (c) 전환 유지
- 확장: 한도 리셋 시각까지 원래 모델 시도 건너뛰기.

### 6.6 UI 입력 형태
- provider 선택 + 모델 선택(2단 드롭다운, `opencode models` 목록 기반) vs 한 줄 입력(`provider/model`) vs (목록이면) 순서 있는 칩. 같은 provider 안내·비용·context 경고 표시 위치.

### 6.7 대체 모델도 실패했을 때
- 사용자 구상: 종료. orchestrator: 두 오류를 함께 보고. 열린 점: 종료 상태(실패 vs 사용자 확인 필요), 원래 모델을 마지막으로 한 번 더 시도할지, 사용자에게 알리는 문구와 위치(알림·audit·step 오류·orchestrator 대화창).

---

## 7. 확인 못 한 것 / 추가 실측 필요

- **Anthropic·Google 형식 provider 사이 전환**: 가짜 서버로 재현하지 못함(thinking 서명, 연속 user 메시지, tool 형식). 형식이 다른 provider로의 전환 뒤 첫 요청 성공 여부.
- **opencode 1.x TUI 이후 프롬프트**: `/models`로 표시를 바꾼 뒤 TUI에서 친 프롬프트가 새 모델로 나가는지는 재현하지 못했다(임시 새 데이터 폴더에서 1.x TUI가 CPU 100%로 멈춤, 환경 문제로 추정). 실사용 1.x 세션에서 재확인 필요. 또 `--session <id> -m X`는 이어 가는 세션에서 `-m`이 무시되는 것을 실측했다(§2.6). `-m`이 어떤 조건에서 쓰이는지(새 세션만인지, 세션에 모델이 없을 때인지)는 확인 못 함.
- **agy**: `--conversation`과 `--model`을 함께 주면 인자 오류가 없는 것까지만 확인했다(§2.6). 이어 가는 대화의 모델이 바뀌는지, 시작 인자가 `UserSettings`의 마지막 선택 모델로 저장되는지, 이전 기록이 새 모델로 가는지, 그리고 TUI `/model` 선택이 `settings.json`에 저장되는지(저장되면 claude `/model`과 같은 이유로 비권장)는 로그인 없이는 확인 못 함.
- **context 압축**: fallback 모델의 context가 작을 때 opencode가 자동 압축으로 넘어가는지, 실패하는지.
- **2.x 세션 설정 보존**: 전환 뒤 agent·권한 규칙·brief가 그대로인지(추정만).
- **한도류 전환**: 실제 한도 응답(Google/Anthropic 형식 포함)을 2.x가 어떻게 분류하는지는 `cli-gap-probe.md` §6의 남은 일과 같다(Google 형식 429는 rate-limit으로 분류될 수 있음).
- claude 내장 fallback의 429 비전환은 가짜 서버 실측이며, 실제 구독 한도 응답에서의 동작은 확인하지 못했다.
- claude 5시간/주간 한도에서 `/model`만이 해결책일 수 있으나 사용자 설정을 바꾸므로 다루지 않았다.
- **claude `--resume --model`의 실제 Anthropic 응답**: 가짜 서버 실측이다. 서명을 검증하는 실제 서버에서 모델 변경 때 thinking이 어떻게 되는지(claude가 빼서 보내므로 문제없을 것으로 **추정**), 이어 가는 대화의 cache 재독 비용은 확인 못 함.
- **opencode 1.x 격리 첫 기동 지연**: 새 HOME에서 TUI가 입력을 받기까지 5~6분 걸렸다(이어 가기 창은 약 19초). 실사용 영향은 확인 못 함.
- 실제 `hctrl` 경로(runner/orchresume)에서 end-to-end로 돌려 본 것은 없다(조사만; 구현 없음).
