# opencode context 한도 초과 실측 (1.x · 2.x)

측정일: 2026-12-10. 환경: herdr 0.9.5, opencode **1.19.4**(PATH의 `opencode`), **2.4.3**(`opencode2` → `~/.local/opt/opencode-2.4.3/opencode`),
hctrl 2.33.0(저장소 소스), WSL2. 코드(`src/`, `tests/`)와 다른 문서는 수정하지 않았다.

표기: **실측** = 직접 실행해 본 결과, **소스** = 설치된 opencode 실행 파일의 번들(`strings`)을 읽은 것, **추정** = 위에서 끌어낸 것, **확인 못 함**.
작업 지시는 2.x를 `opencode2` 2.4.x로 적었지만, 이 PC에 있는 2.x는 2.4.3뿐이다(2.4.6은 없었다).

## 0. 방법과 안전 조치

- `env -i`에 `HOME`, `XDG_CONFIG/DATA/STATE/CACHE_HOME`을 `/tmp/hcp/h`(1.x), `/tmp/hcp/h2`(2.x)로 분리했다. herdr 서버도 분리 `HOME`에서 따로 띄웠다
  (세션 `hcp`, `hcp2`, `hcpj1`, `hcpj2`. 소켓 경로가 108바이트를 넘지 않도록 짧은 루트를 썼다). 2.x 서비스는 처음 기본 포트 49374로 약 30초 떠 있었고(PID 205917, 분리된 서비스), 곧 포트를 49391로 바꿔 다시 띄웠다
  (사용자의 `~/.local/state/opencode/service.json`은 49374를 가리키지만 그 PID는 이미 없었다. 같은 포트를 쓰지 않으려고 바꿨다).
- 사용자의 DB는 **읽기만** 했다. 실행 중에 쓰는 파일이므로 `opencode.db`(+wal)를 scratch로 복사해서 읽었고, 측정 뒤 그 복사본을 지웠다.
- LLM은 가짜 서버(`scripts/fake_llm.py`와 같은 OpenAI 호환 SSE 서버를 scratch에서 확장)였다. 유료 API 호출은 없다.
  요청 본문 글자 수 ÷ 4를 토큰으로 어림해, 한도를 넘으면 provider처럼 400 오류를 돌려주고, 성공 응답에는 `usage.prompt_tokens`로 같은 어림값을 보고한다.
  오류 모양은 `anthropic`(400 `{"type":"error","error":{"type":"invalid_request_error","message":"prompt is too long: N tokens > M maximum"}}`),
  `openai`(400 `code: context_length_exceeded`, "This model's maximum context length is …"), `openai-nocode`(code 없음)를 흉내 냈다.
  요약 요청(compaction)은 같은 한도로 판정하거나(`same`) 모든 요청을 거절(`always`)하게 했다. 요약에는 2.x가 요구하는 양식(`## Objective … ## Important Context`)으로 답했다.
- 모델 설정: provider `@ai-sdk/openai-compatible`, 모델 `limit.context` = 12000(일부 시험은 3000, 5000), `limit.output` = 300.
  1.x의 시스템 프롬프트와 도구 정의만으로 어림 약 8K 토큰, 2.x는 약 6.7K라서 12000은 "대화가 한두 번 오가면 넘는" 크기다.
- 1.x 이벤트는 측정용 plugin(모든 `event`를 파일에 기록)과 hctrl의 기록 plugin(`RECORD_PLUGIN_JS`를 `ocadapter`에서 꺼내 그대로 설치)으로, 2.x 이벤트는 서비스의 `GET /api/event`(SSE)로 받았다.
  herdr 상태는 0.1~0.15초 간격으로 폴링했다. hctrl 자체(`hctrl up/status/restart --no-handoff`)도 분리 환경에서 돌렸다(프로젝트 `pj1`, `pj2`, 상태 폴더는 `STATE_HOME_OVERRIDE`).
- **실수 1건과 복구:** `hctrl up`(watch 포함)이 띄우는 watcher·bridge 프로세스는 `STATE_HOME_OVERRIDE`를 물려받지 않아 실제 `~/.local/state/herdr_ctl/pj2-…/`를 만들었다
  (docs/opencode2-probe.md I0와 같은 함정). 곧바로 그 프로세스를 끄고 폴더를 지웠고, `opencode-version.json`(버전 캐시, 다시 계산되는 값)은 1.19.4 값으로 되돌렸다.
  `panes.json`의 수정 시각은 11:38로, 이 누출(12:14~16)보다 앞이다(그 사이 내 명령은 `STATE_HOME_OVERRIDE`가 걸린 CLI뿐이었다). 이후 bridge는 `STATE_HOME_OVERRIDE`를 건 채 직접 띄웠다.
- 그 밖에 실제 사용자 영역에 닿은 것: `~/.local/share/opencode/log/opencode.log`에 `cli starting … args=["--version"]` 한 줄(측정 첫 명령 `opencode2 --version`을 분리 전에 실행). 같은 로그의 `--version`, `--help` 한 줄씩은 내 것인지 가려내지 못했다.
- 끝난 뒤: herdr 서버 4개, 분리 서비스, bridge, 이벤트 수집기, 가짜 LLM을 모두 종료했고 `/tmp/hcp` 전체를 지웠다. 포트 18771, 49391 해제, 관련 프로세스 없음, `git status`는 시작 때와 같다(`docs/windows-native.md`만 untracked).
  사용자의 `~/.config/opencode`, `~/.local/state/opencode`, `~/.local/share/opencode`(`opencode.db`는 측정 시작 전 11:27 그대로)는 바뀐 것이 없다. 빈 `/tmp/opencode`는 opencode가 쓰는 공용 경로라 그대로 뒀다.

## 1. 요약

| | 1.x (1.19.4) | 2.x (2.4.3) |
|---|---|---|
| 오류 이름 | `ContextOverflowError` (`session.error`). 필드는 `message`, `responseBody`뿐: **statusCode, isRetryable 없음** | `provider.invalid-request`, status 400, 메시지는 provider 원문. compaction이 먼저 실패하면 `compaction.failed` |
| overflow 판정 | provider 오류 **메시지** 정규식(아래 §2.1). 이름만으로는 일반 400과 구분됨 | 같은 방식. 내부에 `classification: context-overflow`가 있지만 이벤트에는 나오지 않는다 |
| 자동 compaction | 응답의 usage가 한도에 가까우면(성공 뒤) 하고, **overflow 오류가 나도** 한다 | opencode 자신의 어림값이 한도를 넘으면 **요청 전에** 하고, provider가 거절해도 한다 |
| 자기 복구 중에도 오류 기록 | **남는다**(복구되는 경우에도 `session.error` + hctrl의 `error` 기록 + herdr `blocked` 순간) | 복구되면 `step.failed`/`execution.failed`가 없다(기록 없음) |
| 복구 불가일 때 herdr 상태 | `blocked` 0.2~0.5초 뒤 **`idle`(`done`)**. 입력은 받는다 | **`blocked`가 계속 유지**. `herdr agent prompt`는 `agent_blocked`로 거부, 창 입력은 된다 |
| 현재 `llm_status` | **None** (statusCode·isRetryable 없음) | **None** (400) |
| 같은 대화에 "이어서" | 다시 실패(0.5초) | 다시 실패(compaction을 한 번 더 시도하고 실패) |
| 수동 compact | `/compact`: 실패("Session too large to compact …") | `POST /api/session/<id>/compact`: 실패, 그러나 **turn은 `succeeded`로 끝나 `idle`로 돌아간다** |
| 같은 session으로 재시작 | 첫 입력에서 바로 같은 오류 | 같음(재시작 때 자동으로 이어 가지 않는다) |
| 새 대화(`hctrl restart --no-handoff`) | 9초, 역할 유지, 정상 | 21초, 역할(brief) 유지, `sessions.json`의 id가 새 것으로 바뀜, 정상 |
| 사용자 기록 속 실제 사례 | **없음**(§2.3) | 없음 |

## 2. 오류의 실제 모양

### 2.1 판정 로직 (소스)

1.x와 2.x의 번들에는 같은 계통의 LLM 라이브러리가 들어 있다. provider가 400/413으로 거절하면 **응답 본문/메시지**를 정규식 목록에 대 본다.

- 1.x(`An` 목록, 26개): `prompt is too long`, `request_too_large`, `input is too long for requested model`, `exceeds the context window`,
  `exceeds (the) (model's) maximum context length …`, `input token count … exceeds the maximum`, `maximum prompt length is N`, `reduce the length of the messages`,
  `maximum context length is N tokens`, `context[_ ]length[_ ]exceeded`, `request entity too large`, `context length is only N tokens`, `exceeds the available context size`,
  `too many tokens`, `token limit exceeded`, `model_context_window_exceeded` 등과, 본문 없는 `400/413 (no body)`.
  단 `rate limit`, `too many requests`, `throttling error:`, `service unavailable:`로 시작하는 메시지는 overflow가 아니다.
- 2.x: 위에 `range of input length should be`, `prompt (too long|exceeds max length|超长)` 등이 더해졌고, 413류(`request entity too large`, `payload too large`, `request too large`)는 `payload-too-large`로 따로 분류한다.
- Bedrock은 `validationException`의 메시지로 같은 판정을 한다.
- 1.x는 이를 `ContextOverflowError { message, responseBody? }`(앞 두 필드뿐)로 바꾸고, 세션 처리기(`SessionProcessor.halt`)가 받는다.
  2.x의 v2 이벤트에서는 이 분류가 `provider.invalid-request`로 합쳐진다(`Km()`: `InvalidRequest` → `provider.invalid-request`). v1 → v2 이전 코드에서만 `ContextOverflowError` → `provider.invalid-request`로 바꾼다.

**실측과 일치:** 세 가지 provider 모양을 모두 1.x가 `ContextOverflowError`로 분류했다.

| 가짜 응답 | 1.x `session.error` | 2.x `session.step.failed` |
|---|---|---|
| anthropic 400 | `ContextOverflowError`, message `prompt is too long: 13015 tokens > 12000 maximum`, `responseBody`에 원문 JSON | `provider.invalid-request`, status 400, 같은 message, `response.body` 원문 |
| openai 400 `context_length_exceeded` | `ContextOverflowError`, message `This model's maximum context length is 12000 tokens. However, your messages resulted in 24346 tokens. …` | (측정 안 함: 2.x는 anthropic 모양만 확인) |
| openai 400, code 없음 | 위와 같음(메시지 정규식으로 잡음) | (측정 안 함) |

실제 provider(Anthropic, OpenAI 등)의 원문은 이번에 받지 못했다. 위는 흉내 낸 응답이고, 실제 문구가 정규식 목록에 없으면 overflow로 분류되지 않는다(**확인 못 함**).

### 2.2 기록 원문

1.x `session.error` (이벤트 plugin이 받은 그대로, `responseBody`는 줄임):
```
session.error {"sessionID":"ses_…","error":{"name":"ContextOverflowError","data":{"message":"prompt is too long: 24395 tokens > 12000 maximum","responseBody":"{\"type\": \"error\", \"error\": {\"type\": \"invalid_request_error\", \"message\": \"prompt is too long: 24395 tokens > 12000 maximum\"}}"}}}
```
hctrl 기록 plugin이 쓴 `<agent>-llm.json`(실측, `ocadapter.RECORD_PLUGIN_JS` 그대로): 복구 실패 시
```
{type:'error', name:'ContextOverflowError', message:'prompt is too long: 24290 tokens > 12000 maximum'}   # statusCode, isRetryable 키 없음(JSON에서 빠짐)
{type:'error', name:'ContextOverflowError', message:'prompt is too long: 24279 tokens > 12000 maximum'}
{type:'error', name:'ContextOverflowError', message:'prompt is too long: 16994 tokens > 12000 maximum'}
```
`OpenCodeV1.llm_status(...)` → `None` (자동 복구된 경우도 같다: 마지막이 `done`이라 None).

2.x `session.step.failed`/`session.execution.failed` (SSE 원문, `location`/`durable` 줄임):
```
session.step.failed     {"error":{"type":"provider.invalid-request","message":"prompt is too long: 6858 tokens > 5000 maximum","status":400,"response":{"body":"{…}"}}}
session.execution.failed {"error":{"type":"provider.invalid-request","message":"prompt is too long: 6858 tokens > 5000 maximum","status":400, …}}
```
hctrl bridge의 기록(실측, `o1-llm.json`. 이 줄은 bridge를 나중에 띄워 `missed_failures`가 읽어 쓴 것이다. 처음 `hctrl up`이 띄운 bridge는 실제 상태 폴더를 보느라 세션을 몰라 기록이 없었다): `{type:'error', name:'provider.invalid-request', message:'prompt is too long: 7033 tokens > 12000 maximum', statusCode:400, isRetryable:false, final:true}`
→ `OpenCodeV2.llm_status(...)` → `None`. `retryAfterMs`, `isRetryable` 같은 재시도 표시는 없다.

compaction이 먼저 망가지는 경우의 2.x `execution.failed`는 type이 다르다:
```
session.compaction.failed {"reason":"auto","error":{"type":"compaction.failed","message":"The compaction request cannot be reduced further without losing the latest exchange or checkpoint"}}
session.execution.failed  {"error":{"type":"compaction.failed","message":"The compaction request cannot be reduced further without losing the latest exchange or checkpoint"}}
```
이 경로(`brief`가 한도보다 커서 일반 요청을 보내기 전에 compaction부터 하는 경우, §3.2)에서는 최종 오류가 `provider.invalid-request`가 아니라 `compaction.failed`다.
`bridge._record_llm`은 `error.type`을 그대로 `name`에 넣으므로 `name: "compaction.failed"`로 기록될 것이다(**추정**: 이 경로의 `llm.json`은 직접 확인하지 못했고 SSE 원문만 확인했다).
`compaction.failed`는 overflow만이 아니다: 요약이 양식에 맞지 않을 때도 `compaction.failed` + "Compaction summary did not match the required template"(실측, 가짜 LLM이 양식을 안 지켰을 때)가 나온다. 이름만으로 overflow를 단정하면 안 되고 메시지도 봐야 한다.

### 2.3 사용자 기록에서 찾은 실제 이력: 없음

지시의 "`ContextOverflowError` 22건, `prompt is too long` 7건, `context_length_exceeded` 3건"은 **사용자 기록이 아니라 opencode 1.x 실행 파일 안의 문자열 개수**와 정확히 같다
(`strings opencode.exe | grep -ao …`: 22, 7, 3. 2.4.3은 13, 5, 2). 오히려 사용자 기록(`opencode.db` 복사본 156MB의 `message`/`part`/`event`/`session_message`/`session_part`/`job`,
`storage/`, `tool-output/`, `log/`)을 `LIKE`와 `grep -a`로 훑으면 세 문자열 모두 **0건**이다.
`message.data.error`에 남은 오류 이름은 `APIError`(401 27건, 404 5건, 402 3건, 529 2건, 500 1건, 429 1건)와 `MessageAbortedError`(22건)뿐이고 `ContextOverflowError`는 없다.
그래서 "어느 provider/모델에서 났는지, 앞뒤에 compaction 시도가 있었는지"를 실제 이력으로는 확인하지 못했고, 위 §2.1(소스)과 가짜 LLM 재현으로 대신했다.

## 3. opencode 자체 동작

### 3.1 1.x (소스 + 실측)

- **성공한 단계 뒤(선제)**: `step-finish`에서 `tokens.total`(없으면 input+output+cache) ≥ `context − outputTokenMax`(`limit.input`이 있으면 `limit.input − reserved`, `reserved`는 설정 `compaction.reserved` 또는 `min(20000, …)`)이면 다음 단계 전에 compaction.
  실측: 한도 12000(출력 300 → 문턱 11700), 어림 13012 토큰의 응답이 **성공**한 직후 compaction 요청 1번 + "Continue if you have next steps…" 합성 메시지로 이어 감. `session.error` 0건, 화면에 `Compaction` 블록만.
- **overflow 오류 뒤(사후)**: `SessionProcessor.halt`가 `ContextOverflowError`를 받으면 `needsCompaction = true`로 두고 **`session.error`를 먼저 내보낸 뒤**(오류 기록이 남는다) compaction → 같은 요청을 다시 보낸다.
  `compaction.auto === false`이고 이번이 요약 메시지가 아니면 compaction 없이 오류로 끝낸다(`session.error` 1건 + `idle`; 실측으로 확인, 화면에 `prompt is too long: …`).
- **실측(자동 성공)**: hello(8K) → 큰 입력(13K): `session.error` → compaction 성공 → 다시 시도 → 다시 `session.error`(13028) → 두 번째 compaction(`overflow` 모드: 마지막 사용자 메시지를 떼어 두고 요약) → 성공 → `done`. 총 약 4초, 마지막 응답은 정상 (`OK, got it.`).
  이 사이 herdr 상태에 `blocked`가 짧게 끼고(`agent prompt --wait`가 `blocked`를 돌려줌), hctrl 기록에는 `error` 2건 + `done`이 남는다.
- **compaction 자체가 overflow일 때(실측)**: 요약 요청도 거절되면 compaction 처리기가 `needsCompaction`을 다시 받고 `"Conversation history too large to compact - exceeds model context limit"`(`overflow` 모드) 또는
  `"Session too large to compact - context exceeds model limit even after stripping media"`(수동/자동)로 요약 메시지를 `finish=error`, `error:{name:ContextOverflowError, data:{message}}`로 끝낸다.
  **이 메시지는 `session.error` 이벤트가 아니라 `message.updated`로만 나오고**, 그 전의 `session.error`는 provider 원문(`prompt is too long: …`)이다. DB `message.data.error`에도 같은 것이 남는다.
  화면에는 `Compaction` 블록 아래 `┃ Conversation history too large to compact - exceeds model context limit`.
  그 뒤 `session.status idle`, `session.idle`. 오류 이름·메시지로 compaction 실패를 구분하려면 `message.updated`(assistant, `mode:"compaction"`, `error.name`)를 봐야 한다.
- **끝없는 반복(실측, 주의)**: 한도(3000)가 시스템 프롬프트+도구 정의(8K)보다 작으면 overflow → compaction → 같은 요청 → overflow …가 **끝나지 않는다**
  (측정 약 1분 동안 요청 156건, `session.error` 70건, herdr `working` 유지, 오류 기록만 쌓이고 `done`은 없음; Esc 두 번으로 멈춤).
  한도가 8K보다 큰 12000일 때는 반복하지 않고(요청이 줄어들면 풀린다) 끝났다. 요약 후에도 같은 요청이 넘치는 구성이면 이 반복이 된다(**실측은 1건뿐, 일반화는 추정**).
  hctrl 기록 plugin은 `slice(-20)`이라 이 반복에서 오래된 기록이 밀려난다.

### 3.2 2.x (소스 + 실측)

- 설정 키: `compaction.auto`, `background`, `buffer`, `keep.tokens`(`opencode.config.compaction`). `auto: false` 동작은 **측정하지 않았다**.
- **선제**: opencode 자신의 토큰 어림값이 한도를 넘으면 **요청을 보내기 전에** compaction(`session.compaction.started reason:"auto"`)을 한다. 실측: 12K 한도에서 큰 입력(어림 14K) → LLM에는 **요약 요청만** 가고(어림 7.4K) 일반 요청은 가지 않음 → 성공하면 `compaction.ended` 뒤 정상 응답. 이때 provider 오류는 없다.
  단, 이때 큰 입력 자체가 요약에서 어떻게 다뤄졌는지(남았는지 잘렸는지)는 확인하지 못했다.
- **사후**: provider가 거절하면 "provider rejected the request as too long; compacting"(로그 문자열) 경로로 compaction을 한 번 한다. 실측(한도를 opencode 설정 12000, 가짜 서버 5000으로 어긋나게 둠):
  첫 요청(6936) 거절 → `compaction.started`(reason `auto`) → 요약 성공 → 다시 요청(6858) 거절 → **`session.step.failed` + `session.execution.failed`**(`provider.invalid-request`, 400). 이 요청 사이클에서는 반복하지 않고 끝난다(1.x와 다르다).
  첫 거절은 이벤트로 나오지 않는다(오류 기록이 남지 않는다).
- **compaction이 실패할 때(실측)**: 요약 요청도 거절(`always`)되면 `session.compaction.failed`(`compaction.failed`, "The compaction request cannot be reduced further without losing the latest exchange or checkpoint") → `step.failed`(provider 원문) → `execution.failed`.
  요약 양식이 틀려도 `compaction.failed`("Compaction summary did not match the required template").
  어림값이 한도를 넘는데 요약조차 못 보내는 경우(brief 120KB, §6)에는 일반 요청 없이 `compaction.failed` → `execution.failed(type compaction.failed)`로 끝난다.
- **2.x는 `blocked`가 남는다**: `execution.failed` 뒤 session의 `outcome`이 `failed`로 되고 herdr는 `blocked`를 유지한다(§4).

## 4. hctrl/herdr에서 보이는 상태

| 상황 | herdr 상태 | 화면 | `<agent>-llm.json` | `hctrl status` |
|---|---|---|---|---|
| 1.x 자동 복구 성공 | 짧은 `blocked`(≈0.2~0.5초, 폴링에 보이는 때도 있고 못 잡는 때도 있음) → `working` → `idle`/`done` | `Compaction` 블록, 정상 응답 | `error`(ContextOverflowError) 1~2건 → `done` | `done` |
| 1.x 복구 불가 | `working` → `blocked`(≈0.4초) → `idle`(`agent explain`은 `state: idle`, 훅 권한 판정) → `done`(안 본 상태 표시) | `┃ Conversation history too large to compact - …` 또는 `Session too large to compact - …` | `error` 2~3건(provider 원문), **`done` 없음**. compaction 실패 문구는 기록되지 않음 | `done` (정상과 같음) |
| 1.x `compaction.auto:false` | `blocked`(순간) → `idle`/`done` | `┃ prompt is too long: 13012 tokens > 12000 maximum` | `error` 1건 | `done` |
| 1.x 한도 < 시스템 프롬프트 | **`working`이 계속됨** | `Compaction` 블록이 끝없이 쌓임 | `error`가 계속 쌓임 | `working` |
| 2.x 자동 복구 성공 | `idle` → `working` → `idle` | `Compaction` 뒤 정상 응답 | 없음 | `idle` |
| 2.x 복구 불가 | `working` → **`blocked`가 계속**(관찰한 1분 이상 내내; 입력 전까지) | `Error: prompt is too long: …` 또는 `The compaction request cannot be reduced further …` | **실측한 것은 "bridge가 없던 동안의 실패를 접속 때 읽어 기록"(`missed_failures`)뿐**: `error`(`provider.invalid-request`, 400, `final:true`) 1줄. 실행 중 bridge가 이벤트로 기록하는 경로(`_record_llm`)는 overflow로는 **관찰하지 못함**(추정: `step.failed`(final 없음) + `execution.failed`(`final:true`) 2줄, opencode2-probe.md G1과 같은 모양) | `blocked (멈춤: 열린 요청 없음)` (**`(LLM 오류)`가 아님**) |
| 2.x 수동 compact 실패 | `blocked` → **`idle`** (turn은 `execution.succeeded`) | `The compaction request cannot …` | 없음 | `idle` |

- 현재 코드로 `OpenCodeV1/V2.llm_status`는 위 모든 경우 `None`이다(401/403 아님, 429·5xx·`isRetryable` 아님). 그래서 `hctrl run`의 LLM 재개(`_llm_recover`)와 orchestrator 재개(`orchresume`)는 이 오류를 재개 대상으로 보지 않는다.
- 2.x `hctrl status`가 `blocked (LLM 오류)`가 아닌 `blocked (멈춤: 열린 요청 없음)`인 것은 `llm_blocked`의 전제(재개 대상 오류 기록)가 없어서이고, 멈춘 사실만 알린다(docs/opencode2-probe.md H).
- 1.x는 복구 불가 상태가 **정상 완료와 겉으로 같다**(`done`, 입력도 받음). 2.x는 `blocked` + `outcome:"failed"`로 구별된다.

## 5. 복구 수단별 결과

| 수단 | 1.x | 2.x |
|---|---|---|
| (a) 같은 대화에 "이어서" 입력 | **다시 실패**: 요청 40643 → 거절 → 요약 33320 거절, 0.5초 만에 `idle`. (원인이 그대로이면 같다) | **다시 실패**: `compaction.failed` + `execution.failed`, 계속 `blocked`. 입력은 `herdr agent prompt`가 `agent_blocked`로 거부해 **`pane send-text` + Enter**로 해야 한다. 원인이 사라지면(요약이 성공하는 경우) compaction 후 정상 완료(실측: 요약 양식 오류로 막혔던 대화가 "이어서" 한 번에 풀림) |
| (b) 수동 compact | TUI `/compact`: **실패**("Session too large to compact - context exceeds model limit even after stripping media"). API 요약도 같은 처리기(소스; 실행은 안 함) | `POST /api/session/<id>/compact` `{}` → 200 `{type:"compaction", delivery:"steer"}`: 실패(`compaction.failed`, reason `manual`)하지만 **turn은 `succeeded`**라 `blocked`가 풀리고 `idle`이 됨. 성공하는 환경이면 요약될 것(**추정**: 자동 compaction 성공 경로와 같은 코드이고, 실패 경로만 실행했다) |
| (c) 같은 session 재시작 | `opencode --session <id>`: 화면에 실패 이력이 그대로 있고, **첫 입력에서 같은 오류** (재시작 자체는 아무것도 보내지 않음) | `opencode -s <id>`: **첫 입력에서 같은 오류**(원인 그대로). 주의: 이 재시작은 수동 compact(`execution.succeeded`로 turn이 끝남) **직후**라 session이 이미 `failed`가 아니었다. 시작 상태는 `idle`이었지만, **아직 `failed`인 session을 `-s`로 다시 열면 `blocked`가 그대로인지는 확인 못 함**(docs/opencode2-probe.md I2는 bridge 없이 복원된 failed 대화가 `blocked`로 남았다고 적음). 실패한 대화를 자동으로 이어 가지 않는 것은 보았다(재시작 때 요청 없음) |
| (d) 새 대화 (`hctrl restart <agent> --no-handoff`) | **정상**: 9초, `opencode -m fake/m`로 새 대화(컨텍스트 8.4K = 처음부터), 첫 요청에 역할 문구가 들어 있음(`KAPPA11`), 기록 plugin도 `done` 기록. 재시작 전 상태는 `done`이라 막히지 않음 | **정상**: 21초(`blocked` 상태에서 입력으로 종료 후 재시작), `sessions.json`의 `o1.id`가 `ses_…u6y4` → `ses_…TsB2`로 **갱신**, `opencode -s <새 id>`, brief의 역할 문구가 첫 요청에 들어 있음, 정상 응답 |

hctrl `restart --no-handoff`는 막힌 agent도 처리한다(`blocked`이고 열린 요청이 없으면 `stuck`으로 보고 입력으로 종료). 인수인계(`handoff`)는 `stuck`일 때 거부한다
(`watch.restart`: "blocked로 멈춰 있어 인수인계를 요청할 수 없습니다"). 즉 **복구 불가 대화에서 쓸 수 있는 수단은 사실상 (d)뿐**이다. (a)~(c)는 원인(요청 크기)이 그대로면 같은 오류로 돌아간다.

## 6. 새 대화에 이어 갈 정보를 넣을 때의 제약

- **2.x instruction entry**: 항목당 **262144바이트(JSON 문자열로 인코딩된 값 기준)**. 실측: 값이 문자열일 때 200,000바이트 → 204, 262,144바이트 → `413 InstructionEntryValueTooLargeError {actualBytes:262146, maxBytes:262144}`(따옴표 2바이트가 더해져 센다). 그러므로 문자열 값의 한계는 262,142바이트로 추정(그 값 자체는 시험하지 않았다). 한글은 3바이트라 `가`×100,000(300,002바이트)도 413.
  (docs/opencode2-probe.md E1의 "200,000바이트 통과, 2,000,000바이트 413"을 경계까지 좁힌 것이다. 항목은 여러 개 둘 수 있다.)
- 이 상한은 **context 한도와 별개**다. brief가 컨텍스트를 먹는다: 120KB brief(어림 37K 토큰, 한도 12K)를 넣은 새 대화는 첫 입력에서 일반 요청 없이 compaction부터 하고,
  요약 요청이 거절돼 `compaction.failed` → `execution.failed(compaction.failed)`로 끝났다(복구 불가, 새 대화인데도). 인수인계를 길게 쓸수록 "재시작 직후 다시 넘치는" 위험이 커진다.
- **1.x 첫 지시**: 크기 제한을 따로 두지 않는다. 약 20KB, 약 65KB(`lorem ipsum dolor `×1100, ×3600) 입력이 `herdr agent prompt`로 그대로 들어갔다(어림 13K·24K 토큰은 시스템 프롬프트 약 8K를 더한 요청 전체의 값). 제약은 모델 한도뿐이고, 한도를 넘으면 위 §3.1의 compaction이 입력을 요약한다.
  hctrl이 1.x에서 역할을 넣는 방식은 첫 요청에 포함됐다(`restart --no-handoff` 후 확인).
- 확인 못 함: 큰 입력이 compaction에서 요약되며 **원문이 사라지는지**(2.x 선제 compaction에서 마지막 큰 메시지가 후속 요청에 남지 않은 것으로 보임, 확인하지 못함), 인수인계 파일을 읽게 하는 첫 지시의 적정 크기.

## 7. 확인 못 한 것

- 실제 provider(Anthropic, OpenAI, 그 밖)의 overflow 응답 원문과 그것이 정규식 목록에 모두 걸리는지. 사용자 기록에는 실제 사례가 없다.
- 2.x에서 openai 모양 응답, 413(`payload-too-large`) 응답, `compaction.auto: false`의 동작.
- 2.x `compaction.failed` 경로(brief가 한도보다 큰 경우)의 `<agent>-llm.json` 기록 원문(SSE 이벤트만 확인).
- orchestrator가 있는 탭(`orchresume`)에서의 동작. 이번에는 work agent만(`hctrl up`의 plain agent) 돌렸다. 1.x plugin이 orchestrator에서 `session.error`를 추가로 기록하는지.
- 한도 이전에 sub-agent(Task 도구) 세션이 넘칠 때, 실제 도구 출력이 커서 넘치는 경우(이번 입력은 모두 사용자 메시지였다), 2.4.6 이후의 동작(docs/opencode2-probe.md I의 "서버 재기동 시 자동 이어가기"가 실패한 turn에 어떻게 작동하는지).
- 1.x 끝없는 반복이 한도 < 시스템 프롬프트 외의 구성(요약 뒤에도 같은 요청이 넘치는 큰 입력)에서도 생기는지. 1.x 수동 compact의 API 경로(TUI `/compact`만 실행).
- 가짜 서버의 토큰 어림(글자 ÷ 4)은 opencode의 어림과 다르다. 실제 provider에서는 "opencode는 들어간다고 보는데 provider가 거절"하는 어긋남이 더 흔할 수 있다(이번에는 한도를 어긋나게 두어 한 번 재현했다).
