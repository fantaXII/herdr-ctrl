# opencode 멈춤 재현·측정

측정일: 2026-12-07~08. 환경: herdr 0.9.5, opencode **1.19.6**, **2.3.2**, WSL2.

- `HOME`/`XDG_*`를 임시 폴더로 돌리고 별도 herdr 서버 세션을 썼다. 사용자의 opencode 설정은 바꾸지 않았다.
- LLM은 [`scripts/fake_llm.py`](../scripts/fake_llm.py)(OpenAI 호환 SSE), provider는 `@ai-sdk/openai-compatible`. 시나리오는 프롬프트의 `[S1]` 표시로 고른다.
- `hctrl`은 쓰지 않았다(`herdr` 명령만). 지시는 창 입력(`pane send-text` + `Enter`)으로 보냈다.
- 이벤트: 1.x는 모든 이벤트를 파일에 적는 측정용 plugin, 2.x는 서비스의 `GET /api/event`(SSE).
- 아래 "hctrl의 지금 동작"은 코드를 읽고 판단한 것이며, 이 측정에서 hctrl을 돌려 확인한 것이 아니다.

## 1. 시나리오

| | 가짜 서버의 응답 |
|---|---|
| S1 | reasoning delta 3개 뒤 finish_reason·`[DONE]` 없이 스트림 종료 (HTTP 응답은 정상 종료) |
| S1T | S1 + 본문 text 조금 |
| S1B | reasoning 뒤 HTTP 응답 중간에 연결 끊기 |
| S2 | reasoning만, `finish_reason=stop` + `[DONE]` |
| S3 | reasoning 뒤 연결을 연 채 아무것도 안 보냄 |
| S4 | text + stop (대조군) |
| S5 | HTTP 503 (재시도 중 Esc를 보려고 추가) |

## 2. 결과 요약

| | 1.19.6 herdr 상태 | 1.19.6 결과 | 2.3.2 herdr 상태 | 2.3.2 결과 |
|---|---|---|---|---|
| S4 | working → idle (6초) | `finish=stop`, text | working → idle (2초) | `finish=stop`, text, `execution.succeeded` |
| S2 | working → idle (4초) | `finish=stop`, **reasoning만** | working → idle (4초) | `finish=stop`, **reasoning만**, `execution.succeeded` |
| S1 / S1T | **계속 working** (7분까지) | **`finish=unknown`으로 다음 step을 끝없이 반복** (7분에 요청 306번, 오류 없음) | working → **blocked** (94초) | `provider.invalid-output` 재시도 10번 → `execution.failed` |
| S1B | working → idle (74초) | 재시도 5번 → `session.error` `APIError` (`isRetryable: true`) | working (46초에 Esc) | `provider.transport` 재시도 반복. 끝까지 보지 않음 |
| S3 (기본 설정) | 계속 working | **300초 뒤 `SSE read timed out`**, 재시도 | 계속 working (**7분 동안 아무 일 없음**) | 오류·재시도·이벤트 없음 |
| S3 (`chunkTimeout` 15초) | working → idle (163초) | 재시도 5번 → `APIError` (`isRetryable: true`) | working → **blocked** (79초) | `provider.transport` 재시도 3번 → `execution.failed` |

## 3. 시나리오별 기록

### 3.1 마지막 assistant 메시지

| | finish | error | parts | tokens(input/output) | 완료 시각 |
|---|---|---|---|---|---|
| 1.x S4 | `stop` | 없음 | step-start, text, step-finish | 11 / 7 | 있음 |
| 1.x S2 | `stop` | 없음 | step-start, reasoning, step-finish | 11 / 7 | 있음 |
| 1.x S1, S1T (반복 중 완료된 것) | `unknown` | 없음 | step-start, reasoning, (text), step-finish(`unknown`) | 0 / 0 | 있음 |
| 1.x S1B, S3(15초) | 없음 | `APIError` | step-start·reasoning이 재시도마다 쌓임 | 0 / 0 | 있음 |
| 1.x S3(기본) | 없음 | 없음 | step-start, reasoning, … | 0 / 0 | **없음** |
| 2.x S4 | `stop` | 없음 | text | 11 / 7 | 있음 |
| 2.x S2 | `stop` | 없음 | reasoning | 11 / 7 | 있음 |
| 2.x S1, S1T | `error` | `provider.invalid-output` "OpenAI Chat stream ended without finish_reason" (status 200) | reasoning, (text). 재시도마다 새 메시지 | 없음 | 있음 |
| 2.x S1B | `error` | `provider.transport` "Connection lost while reading the response: ECONNRESET…" | reasoning | 없음 | 있음 |
| 2.x S3(15초) | `error` | `provider.transport` "Timed out waiting for response data" (status 200) | reasoning | 없음 | 있음 |
| 2.x S3(기본) | 없음 | 없음 | reasoning | 없음 | **없음** |

2.x는 턴이 끝나면 `{"type":"idle","outcome":"succeeded"|"failed"|"interrupted"}` 메시지가 하나 더 생긴다.

### 3.2 이벤트

1.x (plugin `event`):

| | 순서 |
|---|---|
| S4, S2 | `session.status busy` → `message.part.updated`(step-start … step-finish `stop`) → `message.updated finish=stop` → `session.status idle` → `session.idle` |
| S1, S1T | step-finish `unknown` → `message.updated finish=unknown` → `session.status busy` → 다음 assistant 메시지 … 반복. **`session.idle`도 `session.error`도 없다** |
| S1B, S3 | (`session.status {type: retry, attempt, message, next}` → `busy`) × 5 → `session.error` → `status idle` → `session.idle`(2번) |

2.x (SSE):

| | 순서 |
|---|---|
| S4, S2 | `session.execution.started` → `step.started` → `reasoning.*`/`text.*` → `step.ended {finish: stop}` → `execution.succeeded` |
| S1, S1B, S3(15초) | (`step.failed` + `retry.scheduled`) × N → `step.failed` → `execution.failed` |
| S3(기본) | `reasoning.delta` 뒤 아무것도 없음 |

**2.x SSE에는 `session.idle`이 없었다.** 턴의 끝은 `session.execution.succeeded` / `failed` / `interrupted`다.

## 4. Esc의 기록 모양

| 언제 눌렀나 | 버전 | 기록 | 화면 | 마지막 메시지 |
|---|---|---|---|---|
| 스트리밍 중(S3) | 1.x | `session.error {name: MessageAbortedError}` → `session.idle` | `▣  Build · m · interrupted` | `error=MessageAbortedError` |
| S1 반복 중 | 1.x | 같음 | 같음 | 같음 |
| **재시도 대기 중(S5)** | 1.x | **`session.error` 없음.** `status retry` … → `status idle` → `session.idle` | **`▣  Build · m` (`interrupted` 없음)** | **finish 없음, error 없음, parts `[]`, 완료 시각 있음** |
| 스트리밍 중(S3) | 2.x | `step.failed {type: aborted}` + `execution.interrupted {reason: user}` | `Build · m · 15.3s · interrupted` | `error.type=aborted`, outcome `interrupted` |
| **재시도 대기 중(S1T, S1B, S5)** | 2.x | **`execution.interrupted {reason: user}`만** (`aborted` 없음) | **`interrupted` 없음** (`⚠ Retry due …`가 남거나 아무 표시 없음) | 앞 시도의 오류 또는 빈 메시지, outcome `interrupted` |

herdr 상태는 모든 경우 곧바로 `idle`이 됐다.

**측정 당시의 hctrl(v2.27.0 + T1, T2, Esc 변경)은 "재시도 대기 중의 Esc"를 알아보지 못했다.** 화면에 `interrupted`가 없고, 기록의 마지막은 `retry`(2.x S1T는 `error`/`retry`)라서 중단으로 보지 않는다. 작업 agent라면 "결과 파일이 아직 없습니다" 재개가 입력될 수 있다. 2.x bridge는 `session.execution.interrupted`를 구독하지 않았다.

**이후 수정(6.0 반영):** 1.x plugin과 2.x bridge가 `interrupted`를 기록하고, runner와 orchestrator 재개가 이 기록을 본다. S5에서 `hctrl send` 중 Esc를 실측했다(orchestrator 없는 탭): 수정 전 동작(기록만 뺀 사본)은 1.x에서 1회, 2.x에서 2회 "결과 파일이 아직 없습니다" 재개가 입력됐고, 수정 뒤에는 두 버전 모두 재개 없이 "사용자가 중단(Esc)" 실패로 끝났다.

## 5. hctrl의 지금 동작 (코드 기준 추정)

| | 작업 agent (runner) | orchestrator (orchresume) |
|---|---|---|
| 1.x S1/S1T | 단계 시간 상한까지 기다림. 아무것도 하지 않음 | 아무것도 하지 않음 |
| 1.x S1B, S3 | 끝난 뒤 LLM 재개. S3는 기본값이면 약 30분(300초 × 6) 뒤 | 같음 |
| S2 | T1의 "결과 파일 없음" 재개 | 아무것도 하지 않음 |
| 2.x S1, S1B, S3(시간 초과) | `blocked` → 열린 요청 없음 → 창 입력으로 재개(최대 3회) | 오류가 재개 대상이 아니라(`isRetryable: false`, 200 또는 상태 없음) `llm_skip not_retryable` |
| 2.x S3(기본) | 단계 시간 상한까지 기다림 | 아무것도 하지 않음 |

멈춤 의심 알림(`stall_notice`, 기본 10분): 2.x는 스피너 줄을 가려서 S3에 알림이 온다. **1.x는 `⠦ Thinking` 줄이 `MASK_RE`에 안 걸려 화면 요약값이 계속 바뀌므로 알림이 오지 않는다**(저장한 화면에 `screen_digest`를 적용해 확인).

## 6. 판정 조건 제안

우선순위 순.

### 6.0 먼저: 사용자의 중단을 정확히 기록 (Esc는 재개하지 않음)
- 2.x: `session.execution.interrupted`(`reason: user`)를 `interrupted`로 기록.
- 1.x: `MessageAbortedError`(지금처럼) **또는** "`session.status retry`를 본 뒤, `session.error` 없이 `session.idle`이 오고, 마지막 assistant 메시지에 finish도 error도 없음".
- runner의 `_aborted`와 orchresume은 이 `interrupted` 기록을 본다.

### 6.1 1.x 반복(S1/S1T)
- 조건: 같은 턴에서 `finish=unknown`이고 tool part가 없는 assistant 메시지가 **연속 3번**.
- 조치: plugin이 세션을 중단(`session.abort`)하고 `stall`을 기록 → 아래 6.4의 재개.
- **주의:** plugin이 중단하면 `MessageAbortedError`와 `interrupted` 화면이 남아 사용자 Esc처럼 보인다. plugin이 자기 중단을 `stall`로 먼저 적고, Esc 판정은 그 경우를 제외해야 한다.
- 정상과 구분: 정상 턴의 중간 step은 `finish=tool-calls`, 마지막은 `stop`이다. `unknown`이 한 번 있는 것은 두고, 연속만 본다.

### 6.2 답 없이 끝난 턴(S2)
- 조건: 턴이 정상 종료(1.x `session.idle`, 2.x `execution.succeeded`)했고 마지막 assistant 메시지가 `finish=stop`인데 **text도 tool part도 없음**.
- 작업 agent는 T1(결과 파일)이 이미 처리하므로 **orchestrator에만** 쓴다.
- 정상 S4와의 차이는 text part 유무뿐이다. 도구를 쓴 뒤 말없이 끝내는 모델이 있으면 오판할 수 있어, 연속 상한을 둔다(2회).
- tokens는 판정에 쓰지 않는다(S2도 output이 0이 아니었다).

### 6.3 2.x의 실패(S1, S1B, S3 시간 초과)
- 조건: `execution.failed`이고 `error.type`이 `provider.invalid-output` 또는 `provider.transport`.
- 조치: 이 두 종류를 재개 대상으로 기록(`stall`). 지금은 orchestrator가 재개되지 않는다.
- 그 밖의 오류(400, 인증 등)는 지금처럼 둔다.

### 6.4 재개는 한 곳
- 감지는 기록만 한다(`<agent>-llm.json`에 `stall` / `interrupted`).
- 재개는 지금의 두 곳이 나눠 맡는다: 실행 중인 단계가 있는 작업 agent는 runner, orchestrator는 orchresume. 대상이 겹치지 않는다.
- 연속 상한은 LLM 재개와 같은 방식(`llm_retry_max` 또는 별도 2회).

### 6.5 working 정체(S3)
- **1순위: `chunkTimeout` 설정.** 두 버전 모두 따랐고, 그러면 S3가 일반 오류가 되어 6.3과 기존 LLM 재개로 처리된다. 1.x는 기본 300초가 있고, 2.x는 7분 안에는 시간 초과가 없었다.
  - hctrl이 넣으려면 agent의 provider id에 `provider.<id>.options.chunkTimeout`을 써야 한다. 1.x는 agent별 `OPENCODE_CONFIG`로 가능해 보이지만 **확인하지 않았다**. 2.x 서비스 모드는 `OPENCODE_CONFIG`가 적용되지 않아(opencode2-probe.md A5) 사용자 설정이 필요하다.
  - 너무 짧으면 생각이 긴 모델이 끊긴다. 300초 정도를 권한다.
- **2순위: 알림만.** 1.x `MASK_RE`에 braille 스피너 줄을 더해 기존 `stall_notice`가 동작하게 한다(작은 변경).
- 자동 중단(Esc 보내기)은 권하지 않는다. 오래 걸리는 도구 실행과 구분하려면 "실행 중인 tool part 없음 + delta 없음 N분"을 봐야 하고, 오판의 대가가 크다.

## 7. 어디서 감지할지

| | 제안 | 이유 |
|---|---|---|
| 1.x | **plugin** | 이벤트와 `client.session.abort`를 모두 가진다. 다만 지금 **orchestrator 없는 탭의 작업 agent에는 plugin이 없다**(기록이 아예 없음). 기록용 plugin은 항상 넣어야 한다 |
| 2.x | **bridge** | 서버 플러그인 없이 SSE로 다 보인다. `session.execution.succeeded`/`interrupted`를 `EVENT_TYPES`에 더한다. 다만 bridge는 필요할 때만 떠 있으므로(`wanted()`), 대상 조건을 함께 넓혀야 한다 |

## 8. 반영한 것과 실측 (2026-12-08)

6.0~6.3과 6.5를 반영했다(6.4대로 감지는 plugin/bridge, 재개는 runner와 orchresume). `hctrl up`(watcher 포함)으로 실측했다.

| 시나리오 | 1.19.6 | 2.3.2 |
|---|---|---|
| S2, orchestrator | 재개 1회 → 정상 답 | 같음 (bridge가 REST로 마지막 메시지를 읽음) |
| S2 반복, orchestrator | 2회 재개 뒤 `llm_giveup` | 같음 |
| S1, orchestrator | 요청 3번에서 plugin이 중단 → 화면 `interrupted`에도 재개 | 재시도 10번 → `execution.failed` → 재개 |
| S1, orchestrator 없는 탭의 작업 agent | 요청 3번에서 중단 → LLM 재개 1회 | 재시도 10번 → LLM 재개 1회 |

- S3의 알림: 1.x `⠦ Thinking` 줄을 화면 비교에서 뺐다. `chunkTimeout`은 README에 안내만 한다.

## 9. 확인하지 못한 것
- 실제 provider에서 어떤 형태의 끊김이 일어나는지. 여기의 재현은 가짜 서버의 모양이다.
- 2.x S1B의 최종 상태(46초에 Esc). S1·S3처럼 `execution.failed`가 될 것으로 추정.
- 도구 호출이 섞인 턴의 끊김(가짜 서버는 도구 호출을 하지 않는다).
- 1.x 반복(S1)의 상한: 7분까지 없었다.
- 2.x S3의 기본 시간 초과: 7분보다 길 수 있다.
- `chunkTimeout`을 hctrl 설정으로 넣는 방법.
- 하위 agent(task 도구) 세션의 반복과 도구 호출이 섞인 반복의 실제 동작(단위 테스트만).
