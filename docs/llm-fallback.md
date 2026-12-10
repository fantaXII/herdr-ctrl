# LLM 실패 시 대체(fallback) 모델로 전환해 같은 대화 이어 가기

작성일: 2026-12-10. 근거: `fallback-probe.md`(coder5 실측, 2026-12-10) + orchestrator 의견(`fallback-orch-notes.md`).
환경: WSL2, opencode **1.19.4**(PATH) / **2.4.3**(`opencode2`), claude **2.1.316**(자동 갱신으로 2.1.337에서도 확인), agy **1.5.27**.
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

### 2.1 kind별 가능 여부

| kind | 같은 대화로 모델 전환 | 수단 | 이전 기록 | 사용자 설정 변경 | 근거 |
|---|---|---|---|---|---|
| opencode 2.x | **가능** | service API `POST /api/session/{id}/model` (hctrl `oc2.sync_session`이 이미 쓰는 API) | 이어짐 (user, tool call/result, reasoning까지) | 없음(세션 상태만) | **실측** |
| opencode 1.x | **부분** | ① 서버 `POST /session/{id}/message` + `model`(plugin `client`와 같은 엔드포인트) ② TUI `/models` + 이름 + Enter | ①은 이어짐 | 없음 | **실측**(①), ②는 표시 변경만 실측 |
| claude | **가능(내장)** | `--settings`의 `"fallbackModel": ["haiku"]`(배열) 또는 `--fallback-model` | 이어짐 | 없음(단 `/model`은 **있음** → 사용 금지) | **실측** |
| agy | **확인 못 함** | TUI `/model` 선택창 | — | 저장될 수 있음(릴리스 노트) | **번들**, 동작 **확인 못 함** |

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
- 결론: claude는 hctrl이 `--settings` 파일(statusLine 래퍼 작업으로 모든 claude agent가 이미 받음)에 `fallbackModel` 배열을 넣기만 하면 된다. hctrl 쪽 전환·복귀 로직이 필요 없다. 한계: 과부하(529/500)에서만, Anthropic 모델끼리만.

### 2.5 agy (1.5.27)

- `--model`은 시작 인자뿐이다. 대화 중에는 TUI `/model` 선택창이 있다(설명: "Set a model, or run a single prompt on another model"). 릴리스 노트(**번들**)에는 `/model`의 `Orchestrator` 행(Planner/Executor 모델·Effort)과 "settings.json의 saved orchestrator choices"가 있어 선택이 사용자 설정에 저장될 가능성이 있다.
- 로그인 없이 오프라인으로 띄우면 선택창이 `No models available`이라 선택 동작(저장 여부, 이어 가기)을 **확인 못 함**. 모델 id 목록은 `agy models`(agy가 목록을 가져오는 읽기 호출)로 얻을 수 있다.
- agy는 자체 재시도가 있고 한도(`5-hour…`)는 이미 'limit'으로 알림만 한다. 근거 부족 → 1차 범위에서 제외 권장.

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

### 3.4 알림·표시

- 전환 시 **알림 1회 + audit(`llm_fallback`) + `hctrl status`에 `fallback 중: provider/model`**.
- orchestrator는 사용자의 대화이므로 대화창에도 `[hctrl] 모델을 X로 바꿔 이어 갑니다`를 남긴다(조용한 자동 전환은 혼란).
- 종료: fallback까지 실패해 종료할 때 **두 오류(원래 모델·fallback 모델)를 함께** 보여 준다.

### 3.5 context 크기

fallback 모델의 context가 작으면 긴 대화를 넘기는 순간 context 초과로 실패한다. UI 경고가 필요하고, opencode의 자동 압축(compaction)이 이때 동작하는지는 **확인 못 함**(§7).

### 3.6 provider 간 대화 호환

- 실측: OpenAI 호환 ↔ OpenAI 호환은 tool call·reasoning까지 문제없이 이어짐. 번들: 저장은 provider 중립, 요청 시 변환.
- **확인 못 함**: Anthropic thinking 서명, 연속 user 메시지(실패한 턴이 빠져 `user, user`가 됨), 한쪽에만 있는 tool 형식. 형식이 다른 provider로 전환했을 때 첫 요청이 400류로 실패할 수 있으므로, 전환 뒤 첫 응답이 또 실패하는 경우를 "fallback 실패"로 처리해야 한다.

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
| opencode 1.x | 2.x 다음 단계(plugin 변경·TUI 표시 불일치) |
| claude | 내장 `fallbackModel` 배열을 settings에 넣기만 함(`/model` 사용 금지). 529/500만 해당 |
| agy | 제외(근거 부족) |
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
- (c) opencode + claude 내장 키(구현 거의 없음, 사용자 구상 밖). 조사 의견: 2.x + claude 키 → 1.x 후속.
- agy는 제외 권장.

### 6.3 한도류(`limit`)를 전환 대상에 넣을지
- 현재: 한도류는 알림만 하고 재개하지 않음. 포함하면 "한도 걸린 provider에서 다른 provider로 계속"이 되지만 사용자가 원치 않을 수 있고 비용이 든다.
- orchestrator 의견: 한도·인증은 **즉시 전환**하되 같은 provider면 전환 안 함. 조사 의견: 포함하되 설정한 agent만, `auth`는 제외(후보도 같은 인증 문제일 수 있음). → 인증 오류를 전환 대상에 넣을지 의견이 갈린다. 열어 둔다.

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
- **opencode 1.x TUI 이후 프롬프트**: `/models`로 표시를 바꾼 뒤 TUI에서 친 프롬프트가 새 모델로 나가는지는 재현하지 못했다(임시 새 데이터 폴더에서 1.x TUI가 CPU 100%로 멈춤, 환경 문제로 추정). 실사용 1.x 세션에서 재확인 필요.
- **agy**: 로그인 없이는 `/model` 선택 동작·저장 여부를 볼 수 없었다. 선택이 `settings.json`에 저장되는지가 핵심(저장되면 claude `/model`과 같은 이유로 비권장).
- **context 압축**: fallback 모델의 context가 작을 때 opencode가 자동 압축으로 넘어가는지, 실패하는지.
- **2.x 세션 설정 보존**: 전환 뒤 agent·권한 규칙·brief가 그대로인지(추정만).
- **한도류 전환**: 실제 한도 응답(Google/Anthropic 형식 포함)을 2.x가 어떻게 분류하는지는 `cli-gap-probe.md` §6의 남은 일과 같다(Google 형식 429는 rate-limit으로 분류될 수 있음).
- claude 내장 fallback의 429 비전환은 가짜 서버 실측이며, 실제 구독 한도 응답에서의 동작은 확인하지 못했다.
- claude 5시간/주간 한도에서 `/model`만이 해결책일 수 있으나 사용자 설정을 바꾸므로 다루지 않았다.
- 실제 `hctrl` 경로(runner/orchresume)에서 end-to-end로 돌려 본 것은 없다(조사만; 구현 없음).
