# claude·opencode·agy 공통 기능 격차 실측

측정일: 2026-12-10. 환경: WSL2, claude **2.1.316**, opencode **1.19.4**(PATH) / **2.4.3**(`opencode2`), agy **1.5.27**.
이 문서는 코드를 고치지 않고 측정만 한 기록이다. 표기: **실측** = 직접 돌려 본 것, **번들** = 바이너리 `strings`에서 찾은 문구
(화면에 어떻게 조립되어 나오는지는 확인 못 함), **추정** = 읽기에서 끌어낸 것, **확인 못 함** = 하지 않은 것.

## 0. 측정 방법과 안전 조치

- claude: `HOME`을 임시 폴더로 돌리고(`.claude.json`에 온보딩·폴더 신뢰·가짜 키 승인만 적음) `ANTHROPIC_BASE_URL=http://127.0.0.1:<포트>` +
  가짜 `ANTHROPIC_API_KEY`로 가짜 서버(`/v1/messages`에 지정한 HTTP 상태·본문·헤더를 돌려줌)에 붙였다. 별도 tmux 창(140×40)에서 `hello` 입력.
  `~/.claude`는 건드리지 않았다. 외부 전송 없음(로컬 포트만).
- opencode: `HOME`·`XDG_CONFIG/DATA/STATE/CACHE_HOME`을 임시 폴더로 분리, provider `@ai-sdk/openai-compatible`의 baseURL을 가짜 OpenAI 호환 서버로.
  2.x는 `opencode2 --standalone`(사용자의 서비스는 건드리지 않음). 기록은 임시 `opencode.db`(`message`/`session_message`)를 읽었다.
- agy: **가짜 서버를 붙일 방법을 찾지 못했다**(§2). Esc 측정(§3)만 실제 agy를 `--mode plan`으로 띄워 짧은 프롬프트 3개를 보냈다
  (agy는 Google 로그인이 `~/.gemini`에 있어 `HOME`을 분리할 수 없었다. 폴더 신뢰·설정은 바꾸지 않았고, 대화 1개가
  `~/.gemini/antigravity-cli/brain/8a637814-…`에 남았다).
- 실제 계정 한도는 건드리지 않았다. 한도 응답은 모두 가짜 서버가 만들었다. 가짜 서버는 측정 뒤 모두 껐다.
- 측정용 스크립트는 저장소에 넣지 않았다(임시 폴더). 필요하면 1단계 결과에서 `scripts/`로 옮길 수 있다(`fake_anth.py`: 모드 429/credit/unified/billing/529/503).

---

## 1. 격차 1 — 사용 한도(quota/usage limit) 감지

### 1.1 claude

**실측** (가짜 Anthropic 서버). 입력 `hello` 뒤 화면. claude는 429·5xx를 **자체 재시도 10번**(약 3분, 간격 0.5→…→32초) 한 뒤 멈춘다.

| 서버 응답 | 재시도 중 줄 (`✻`) | 재시도가 끝난 뒤 마지막 블록 |
|---|---|---|
| 429 `rate_limit_error` "Number of request tokens has exceeded your per-minute rate limit" | `✻ 429 Number of request tokens has exceeded your per-minute rate limit · Retrying in 6s · attempt 6/10` | `● API Error: Request rejected (429) · Number of request tokens has exceeded your per-minute rate limit` |
| 429 `billing_error` "spend limit reached (daily; resets 2026-12-11 00:00 UTC)" | `✻ 429 spend limit reached (daily; resets 2026-12-11 00:00 UTC) · Retrying in 2s · attempt 5/10` | `● API Error: Request rejected (429) · spend limit reached (daily; resets 2026-12-11 00:00 UTC)` |
| 429 + `anthropic-ratelimit-unified-status: rejected`, `…-5h-status: rejected`, `…-representative-claim: five_hour`, `…-reset`(API 키 모드) | `✻ 5-hour limit reached · Retrying in 2s (1:52pm) · attempt 5/10` ← 헤더를 읽어 문구가 바뀜 | `● API Error: Request rejected (429) · Rate limited` (본문 메시지만 남고 한도 문구는 사라짐) |
| 400 `invalid_request_error` "Your credit balance is too low to access the Anthropic API…" | 재시도 없음 | `  ⎿  Credit balance too low · Add funds: https://platform.claude.com/settings/billing` (`API Error` 접두사 **없음**, 마커 `⎿`) |
| 529 `overloaded_error` | `✻ 529 Overloaded · Retrying in 19s · attempt 6/10` + `  ⎿  If it persists, check your inference gateway (127.0.0.1:18813).` | `● API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment. If it persists, check your` / `  inference gateway (…).` |

- 재시도 중에는 `esc to interrupt`가 푸터에 있고(작업 중), 끝나면 `✻ <동사> for 3m 8s · done HH:MM AM` 줄과 빈 입력창.
- **현재 코드에 대어 본 결과(실측, 위 화면을 그대로 넣어 `orchresume.claude_screen_error` / `runner.classify_llm_error` 호출)**:
  - credit 화면 → 둘 다 `None`. **잔액 부족은 감지되지 않는다.**
  - 429 4가지(일반·billing·unified·한도) → 모두 `('retry', …)`. 일반 429와 spend limit 429가 **같은 'retry'**로 분류되어 재개가 계속 반복된다.
  - 529 → `('retry', …)` (맞음).

**번들 문자열** (claude.exe `strings`, 조립 방식은 확인 못 함 — 구독 계정의 실제 한도 화면은 못 봤다):
`You've hit your ` / `You've reached your ` / `You're out of usage credits` / `You're out of extra usage` / `Out of usage credits` /
`usage credit limit reached` / `Usage limit reached` / `5-hour usage limit` / `you have reached your weekly usage limit` /
`You've hit your monthly spend limit.` / `You've hit your team's shared budget.` / `You've hit your channel's monthly spend limit.` /
`You've reached your Fable limit.` / `Credit balance is too low` / `Credit balance too low ` / `Budget limit reached ($` /
`Your org is out of usage ` / `Your usage allocation has been disabled by your admin` / `Your group's usage limit is set to $0` /
`new messages wait for your usage limit to reset` / `Automatic continue stopped after repeated usage limit hits` /
`/upgrade to increase your usage limit.` / `Fast limit reached and temporarily disabled` /
`Server is temporarily limiting requests (not your usage limit)` (이건 한도가 **아닌** 429 — 구분 필요).
- 자체 안내 문구(번들): `Anthropic API: "401", "Invalid API key", "Please run /login", "rate limited", "overloaded", "529", "credit balance too low", "usage limit reached"`.
- 구독 한도는 claude가 직접 기다렸다 이어 가는 기능(`Continue automatically at usage limit`, `wait for the limit to reset`)이 있다 — 켜져 있으면 화면이 "대기"로 보일 수 있다(**확인 못 함**).

### 1.2 opencode 1.x (1.19.4)

**실측** (가짜 OpenAI 호환 서버, TUI + `opencode.db`).

| 서버 응답 | 화면 | 기록 (`message.error`) | 동작 |
|---|---|---|---|
| 429 `rate_limit_exceeded` "Rate limit reached for requests", `retry-after: 2` | 입력 아래에 빨간 줄 `Rate limit reached for requests` (≈5번 재시도 뒤 멈춤) | `{"name":"APIError","data":{"message":"Rate limit reached for requests","statusCode":429,"isRetryable":true,"responseHeaders":{…"retry-after":"2"…},"responseBody":"{…rate_limit_exceeded…}"}}` | 재시도 ≈5번 후 오류로 끝 |
| 429 `insufficient_quota` "You exceeded your current quota, please check your plan and billing details." | `You exceeded your current quota, please check your plan and billing details. [retrying attempt #4]` (끝나지 않고 간격이 길어지며 계속 재시도, 5분 넘게 `error`가 안 생김) | `error` 없음(진행 중). 로그에 `AI_APICallError`가 반복 | **끝없이 재시도.** 429라서 `llm_status`는 'retry'로 본다 |
| 402 "Insufficient credits. Add more using https://openrouter.ai/settings/credits" | 빨간 줄 `Insufficient credits. Add more using https://openrouter.ai/settings/credits` | `APIError`, `statusCode:402`, **`isRetryable:false`**, 재시도 없음 | 즉시 오류로 끝 |

- 한도는 본문 `error.type/code`가 `insufficient_quota`여도 1.x는 429 + `isRetryable:true`로만 내보내 **일반 429와 구분되지 않는다**(`responseBody`에는 남음).
- 현재 `ocadapter.llm_status`: 402(non-retryable)는 `None`(재개 안 함, 알리지도 않음), 429는 모두 'retry' (한도 429도 재개 대상).
- plugin 기록(`<name>-llm.json`)에는 위 `APIError` 항목(`statusCode`, `isRetryable`, `message`)이 남는다(`ocadapter.py:704`가 그렇게 적는다 — 이번에 plugin을 켜 보지는 **못했다**).

### 1.3 opencode 2.x (2.4.3)

**실측**.

| 서버 응답 | 화면 | 기록 (`session_message`) |
|---|---|---|
| 429 rate limit (`retry-after: 2`) | `⚠ Retrying in 1s · attempt 6 · Rate limit reached for requests` (`attempt 11`까지 확인, **끝없이 재시도**) | assistant `retry:{attempt:11, at, error:{type:"provider.rate-limit", message, status:429, retryAfterMs:2000}}` |
| 429 `insufficient_quota` | `Error: You exceeded your current quota, please check your plan and billing details.` (재시도 없이 2.8초 만에 끝) | assistant `finish:"error", error:{type:"provider.quota", message, status:429, response:{body}}` + `idle {outcome:"failed", error:{type:"provider.quota",…}}` |
| 402 "Insufficient credits…" | `Error: Insufficient credits. Add more using https://openrouter.ai/settings/credits` (1.6초) | 동일하게 **`type:"provider.quota"`**, `status:402` + `idle {outcome:"failed"}` |

- **2.x는 한도류를 `error.type == "provider.quota"`로 구분해 준다** (재시도 없음, 429든 402든). 일반 429는 `provider.rate-limit`(+`retryAfterMs`)로 재시도 중.
- 푸터 `Build · m1 · 2.8s`(실패한 턴은 `interrupted`가 아님).
- 현재 `oc2.py`에는 `provider.quota`를 다루는 코드가 없다(grep 결과 없음). `llm_status`가 2.x 오류를 어떻게 'retry'/None으로 가르는지는 이번에 호출해 보지 않았다(**확인 못 함**).

### 1.4 agy (참고, 번들·기록)

`agy.LIMIT_RE`의 세 문구(`exhausted your quota`, `prepaid balance is insufficient`, `5-hour usage limit reached`)는 이번에도 **화면에서 재현하지 못했다**
(번들에서 `5-hour usage limit reached`는 changelog 문구로만 보임: "…showing an upgrade prompt instead of `"5-hour usage limit reached"` with a `"Select another model"` action…").
번들에는 `RESOURCE_EXHAUSTED`, 내장 가이드의 `Do not retry quota or capacity errors; report them.` / `**quota** (RESOURCE_EXHAUSTED, 429, quota …)`가 있다.
푸터 상단 한도 막대(`current ○○○○○○○○○○ 0% ⟳ 5:01pm` / `weekly ●○○○○○○○○○ 18% ⟳ dec 13, 1:20pm`)는 정상 화면에 늘 있으므로 **한도 판정에 쓰면 안 된다**.

### 1.5 권장 판정 규칙 초안 (격차 1)

"한도"는 **재시도해도 풀리지 않는 것** = 알리고(`LLM_LIMIT_MSG`) 재개하지 않음. 일반 429/5xx는 지금처럼 재개.

1. 판정 입력은 화면 끝(`LLM_TAIL_LINES`) 한 블록이며, **재시도 중인 줄(`Retrying in`, `retrying attempt`, `⚠ Retrying`)은 제외**한다(지금도 그렇다).
2. claude: 마지막 블록이 `API Error`로 시작하지 않아도 **`⎿`/`●` 블록 본문**이 아래 한도 패턴이면 'limit' (credit 화면이 `⎿ Credit balance too low`).
   - 확정(실측): `Credit balance too low`, `spend limit reached`(429 본문), `5-hour limit reached`(재시도 줄에서만 보임 — 최종 줄엔 없음).
   - 번들 근거(확정은 아님, 조립 확인 필요): `You've hit your`, `You've reached your`, `out of usage credits`, `usage limit reached`, `weekly usage limit`, `monthly spend limit`, `shared budget`, `Budget limit reached`, `out of extra usage`.
   - 일반 `Request rejected (429)` + `rate limit`(소문자, `per-minute`, `Rate limited`)는 'retry'로 둔다. `Server is temporarily limiting requests (not your usage limit)`는 한도 **아님**.
3. claude 재시도 중 줄의 `5-hour limit reached · Retrying in`은 지금처럼 "일하는 중"으로 두되, **같은 줄이 attempt 10/10 후 최종 `API Error … (429)`로 끝나면 'limit' 후보**임에 유의(최종 줄에는 한도 문구가 없으므로 재시도 중 줄을 한 번 기억해 두는 방법은 `decide`에 속한다).
4. opencode 1.x: 한도는 `statusCode 402` 또는 응답 본문(`responseBody`)·메시지에 `insufficient_quota|exceeded your current quota|Insufficient credits|billing` 이 있으면 'limit'. 429 + `isRetryable`만 있는 것은 'retry'. (402는 지금은 아무 일도 하지 않는데, 알려야 한다.)
5. opencode 2.x: **`error.type == "provider.quota"`** 이면 'limit'(402·429 모두). `provider.rate-limit`·`provider.transport` 등은 'retry'.
6. agy: 지금 정규식 유지 + 아래 §2의 오류 블록 형태를 알게 되면 추가. 한도 막대 줄은 제외.
7. 'limit'이면 재개 없이 한 번 알린다(`consumed` 처리해서 같은 한도를 반복 알림하지 않기).

---

## 2. 격차 2 — agy orchestrator의 LLM 오류 자동 재개

**실측 결과: 재현하지 못했다.**
- 가짜 서버로 503을 돌리는 방법이 없다: `agy --help`에 base URL/endpoint 플래그가 없고, 번들 `strings`에서도 API 주소를 바꾸는 환경변수(`*_BASE_URL`, `*_ENDPOINT`)를 찾지 못했다.
  agy는 Google 로그인(`~/.gemini/antigravity-cli/…oauth`)으로 자체 서버에 붙는다. 로그인 정보를 임시 HOME으로 복사해 다른 서버를 쓰게 하는 것은 이번 범위(계정 보호)에서 하지 않았다.
- 기존 `cli.log`, 7개의 `brain/*/transcript.jsonl`에는 LLM 오류 사례가 없다(로그의 오류는 `You are not logged into Antigravity` 계열뿐).
- 번들에서 찾은 것(오류 **형태**의 단서, 화면 문구는 아님): `Got an error:`, `Maybe retrying, last error: `, `Not retrying due to error type`, `ContinuationInterruptedError`, `capacityRetryProvider`,
  `retry_model_capacity_exhausted` 설정, transcript 상태 값 `"ERROR": Execution terminated due to an error.`.

**transcript로 "정상으로 끝난 턴"을 판정할 수 있나 — 실측(`brain/<id>/.system_generated/logs/transcript.jsonl`)**:
행 형태 `{step_index, source, type, status, created_at, …}`. 형태별로 본 것:

| 상황 | 마지막 행 |
|---|---|
| 정상 종료 (`Reply with just: ok`) | `{"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","content":"ok","input_tokens":…,"output_tokens":…}` — **`tool_calls` 없음, `content` 있음** |
| 도구 호출 중 (같은 PLANNER_RESPONSE에 `tool_calls:[…]`가 있음) | 뒤에 `GENERIC` 행이 이어짐(`DONE`/`RUNNING`/`ERROR`/`CANCELED`) |
| 도구 단계 오류 | `GENERIC` + `status:"ERROR"`, `error:"<문구>"` (예: 권한 거부 `permission check failed …`) |
| 사용자 취소(도구 대화상자에서) | `GENERIC` + `status:"CANCELED"`, `content:"…Step was canceled"` |
| 모델 응답 전에 Esc(생각 중) | **새 행 없음** — 마지막이 사용자 입력 `USER_INPUT`뿐 |
- LLM 호출 자체가 실패했을 때 행이 생기는지는 **확인 못 함**(재현 불가). 위 표대로면 "마지막 `USER_INPUT` 뒤에 `PLANNER_RESPONSE`가 없음"이 오류·중단·진행 중 모두에서 같아 보일 것이다.
- herdr 상태(idle/done/blocked)는 agy 오류 상태에서 **확인 못 함**(재현 못 함). 정상 종료 직후는 idle(화면 `>` 입력창 + `? for shortcuts` 푸터).

### 2.1 권장 판정 규칙 초안 (격차 2)

실제 오류 화면을 못 봤으므로 **구현 전에 근거를 더 모아야 한다**(아래 "결정 필요" 참고). 그래도 초안:
1. `_turn_succeeded(agy)`: transcript 마지막 `USER_INPUT`(`since` 이후) 뒤에 `PLANNER_RESPONSE`(`DONE`)가 있고 그 행에 `tool_calls`가 없고 이후 행이 없으면 True. 그 외 False(지금과 같은 보수적 동작).
2. 재개 대상은 "idle(READY)이고, 마지막 사용자 입력 뒤에 모델 응답이 없는데 `CANCELED`·Esc 표식(`Interrupted ·`)이 화면에 없고, 화면 끝에 오류 블록이 있는 경우"로 한정한다. 화면 오류 블록 정규식은 실제 문구를 본 뒤에 정한다.
3. 한도(`screen_limit`)는 지금처럼 알림만, 재개 안 함.
4. 같은 입력에 대해 재개 횟수 상한·간격은 claude orchestrator와 같은 `llmwait` 틀을 쓴다.

---

## 3. 격차 3 — agy 작업 agent의 noresult resume + 사용자 Esc 감지

실제 agy(`--mode plan`)를 tmux(140×40)에서 띄워 두 가지로 Esc를 눌렀다. **둘 다 같은 한 줄이 나온다.**

**(a) 도구 승인 대화상자에서 Esc** (plan 모드는 `wc -l …` 실행 승인을 묻는다 — 이 상태에서 눌렀다):
```
> /plan Read src/herdr_ctl/runner.py in chunks of 100 lines, one read_file call per chunk, …
▸ Thought for 8s, 637 tokens
  Checking the location and line count of src/herdr_ctl/runner.py before drafting the plan.
● Ran (wc -l src/herdr_ctl/runner.py) (ctrl+o to expand)
  ⎿  Interrupted · What should Antigravity CLI do instead?
──────────────────
>
──────────────────
Gemini 4 Neon │   1% │ herdr-ctrl (main*) │ plan │ ● high
```
(Esc 직전 화면: `> 1. Yes, run command` … `4. No, cancel` / `↑/↓ Navigate · tab Amend · ctrl+g edit/expand command` — herdr가 `blocked`로 보는 shell 대화상자.)
transcript: `{"type":"GENERIC","status":"CANCELED","content":"…Step was canceled"}` 행이 생김.

**(b) 모델이 생각 중(`⡿  Working...`, 도구 없음)일 때 Esc**:
```
> /plan Without using any tools, write a very long detailed essay (about 1500 words) on the history of the bicycle.
  ⎿  Interrupted · What should Antigravity CLI do instead?
```
transcript: **새 행 없음**(마지막이 `USER_INPUT`).

- 중단 표시 문구 원문: **`Interrupted · What should Antigravity CLI do instead?`** (앞에 `  ⎿  `, claude의 `Interrupted · What should Claude do instead?`와 같은 모양). 마커 `⎿`가 같아서
  `orchresume._last_block`/`claude_interrupted`와 같은 방식으로 읽을 수 있다. 푸터는 정상 화면과 같은 입력창 + 모델 줄.
- 비교: claude `Interrupted · What should Claude do instead?`(기존 코드의 가정; 이번엔 다시 재현하지 않음).
- 다음 정상 프롬프트(`Reply with just: ok`)는 평소처럼 처리됨(Esc 상태가 남지 않음).
- **한계**: (1) 장시간 도구 실행·스트리밍 중 Esc는 해 보지 않았다. (2) herdr 창 안에서 agy를 띄워 `agent_status`가 Esc 뒤 idle인지 done인지는 **확인 못 함**(tmux에서만 측정).
  (3) transcript로는 (b)를 구분할 수 없고 (a)만 `CANCELED` 행이 남는다 → **화면 판정이 주**가 되어야 한다.

### 3.1 권장 판정 규칙 초안 (격차 3)

1. `_aborted(agy)`: 화면(`pane_read` 80줄, 입력창 위 마지막 블록)이 `Interrupted · What should Antigravity CLI do instead?`로 시작하면 True. `agy`는 `("claude","opencode")` 제한을 풀어 이 분기를 추가.
   - 보조: transcript의 마지막 행이 `CANCELED`이고 `created_at ≥ sent_at-5`이면 True (화면을 못 읽었을 때).
2. `_noresult_resume(agy)`: 결과 파일이 없고 READY이고 `_aborted`가 False이고, 입력창에 사용자가 쓰던 글이 없을 때(`agy.input_has_text` 재사용 → `_draft_refusal`) "결과 파일이 아직 없습니다…" 문구를 보낸다. 횟수 상한은 기존 `noresult_max()`.
3. agy는 `agent_status`가 READY인데 도구 승인 대화상자(파일 쓰기류)는 idle로 보이는 경우(`agy.py` 주석: "herdr sees only the shell dialog as blocked")가 있다 → noresult resume 전에
   `agy.parse_dialog(screen)`이 None인지 확인해 대화상자 위에 문구를 타이핑하지 않도록 한다.

---

## 4. 결정과 남은 일

### 결정 (orchestrator)
1. **격차 2(agy orchestrator LLM 오류 자동 재개, agy `_turn_succeeded`): 보류(A).** 오류 화면을 재현하지 못해 근거가 없고, 근거 없는 정규식은 오탐 위험이 크다.
   agy 오류 화면을 실제로 만나면 캡처해서 §2.1 초안으로 구현한다.
2. claude unified 5시간 한도(최종 줄에서 한도 문구가 사라짐)는 잡지 않는다.
3. opencode 1.x `insufficient_quota` 429(끝없이 재시도, error 기록 없음)는 plugin(JS) 변경이 필요해 범위 밖이다. 402와 2.x `provider.quota`, 그리고 plugin 기록 메시지에
   `insufficient_quota|exceeded your current quota|Insufficient credits`가 있는 경우만 한도로 본다.
4. claude 한도 문구는 **오류 표식이 있는 블록**에서만 본다: `API Error`로 시작하는 블록(어디든) 또는 `⎿`로 **시작하는** 줄(credit 화면). agent가 대화 중 출력한 본문(이 저장소 코드를 읽는 agent 등)은 한도가 아니다.
   번들 근거 패턴(`You've hit your` 등)도 같은 조건으로만 쓴다.

### 구현됨 (이 문서의 근거 → 코드)
- `runner.CLAUDE_LIMIT_RE`/`claude_limit`/`claude_limit_line` → `runner.classify_llm_error`(작업 agent), `orchresume.claude_screen_error`(orchestrator, 이제 `'limit'`도 냄).
- `ocadapter.is_quota_error` → `llm_status`(1.x/2.x 공통): `provider.quota`, `statusCode 402`, 메시지 패턴 → `'limit'`. 일반 429·5xx는 `'retry'` 그대로.
- `agy.interrupted`(화면), `agy.transcript_canceled`(transcript) → `runner._aborted`(agy 추가). `runner._noresult_resume`에 agy 추가, 승인 대화상자(`agy.parse_dialog`)가 열려 있으면 재개하지 않음. 입력창 초안은 기존 `_draft_refusal`이 막는다.
- 단위 테스트: `tests/test_cli_gap.py`(위 실측 화면·기록 원문).

### 남은 일
- agy orchestrator 오류 재개(격차 2), claude 5시간 한도 최종 줄 승격, opencode 1.x `insufficient_quota` 429(plugin이 재시도 메시지/`responseBody`를 기록해야 함).
- 구독 계정의 실제 claude 한도 화면 캡처(번들 조각만 확인, 위 패턴은 실제 조립을 못 봤다).
- herdr 창 안에서의 agy `agent_status`(Esc 뒤 idle/done), opencode plugin `-llm.json` 실제 내용.

---

## 5. 남은 일 3건의 실측과 적용 (2026-12-10, claude 2.1.316 / opencode 1.19.4)

측정 안전: 가짜 서버는 로컬 포트만. 구독 계정 화면(C-2)은 **`unshare -rn`(loopback만 있는 네트워크 네임스페이스)** 안에서 가짜 OAuth 자격증명(임시 HOME,
`claudeAiOauth.subscriptionType: "max"`)과 가짜 서버로 돌려, 실제 Anthropic 서버로는 아무것도 나가지 않았다(같은 환경에서 `curl https://api.anthropic.com`이 막힘을 확인).
`~/.claude`는 건드리지 않았다.

### 5.A claude 5시간(unified) 한도

**실측 1 — 재시도가 끝난 뒤 transcript** (API 키 모드 + `anthropic-ratelimit-unified-*: rejected` 헤더 429, 10번 재시도 ≈3분):
- 화면: 재시도 중 `✻ 5-hour limit reached · Retrying in 2s (1:52pm) · attempt 5/10` → 끝에 `● API Error: Request rejected (429) · Rate limited`.
- transcript(`projects/*/<session>.jsonl`)의 `<synthetic>` assistant 행: `{"type":"assistant","error":"rate_limit","isApiErrorMessage":true,"apiErrorStatus":429,"apiErrorIsTransient":false,
  "message":{"model":"<synthetic>","content":[{"type":"text","text":"API Error: Request rejected (429) · Rate limited"}]}}` — **한도임을 알려 주는 필드가 없다**(헤더 정보 없음). 화면과 같은 글뿐.
  → transcript로는 판정할 수 없다. 우선순위 1("transcript에 드러나면")은 **적용 불가**.
- 대조(구독 계정 모드, §5.C): 같은 헤더에서 claude는 재시도 없이 즉시 `You've hit your 5-hour limit · resets …`를 내고 transcript에도 그 글이 `error:"rate_limit", apiErrorStatus:429`와 함께 남는다 —
  이 경우는 화면 판정(`⎿ You've hit your …`)만으로 이미 'limit'. §5.A의 "최종 줄에 한도 문구가 없음"은 **API 키 + unified 헤더**(실제로는 드문 조합)에서만 생긴다.

**실측 2 — 코드 확인**: `progress.claude_retry`는 `5-hour limit reached`를 reason으로 뽑고(`✻` 마커·`Retrying in…` 앞부분), `progress.sample`이 `llmwait.safe_set`으로 넣는다. 재시도가 끝나 agent가 멈추면
`_release_claude_wait`가 `classify_llm_error`가 None이 아니므로 항목을 **지운다**(사유 소실). `progress.sample`은 `tab.agents + [tab.orchestrator]`를 모두 표본으로 읽으므로 orchestrator도 대상이다(watcher가 돌 때).

**적용**(우선순위 2): `progress.sample`이 한도성 재시도 사유(`runner.claude_limit_retry`: `5-hour|weekly|opus|sonnet|fable|usage|spend|monthly|credit … limit reached` 또는 CLAUDE_LIMIT_RE)를 볼 때
`llmwait.remember_limit`로 **별도 파일**(`llm-limit-seen.json`, 900초)에 사유를 남긴다(화면 표시 동작은 그대로). 최종 화면이 `API Error … 429`이고 그 뒤에 사유가 남아 있으면
(`runner.claude_limit_after_retries`) 작업 agent(`runner._llm_recover`)와 orchestrator(`orchresume._hit`) 모두 `('limit', "<사유> → <최종 줄>")`로 올린다. 사유가 한도 문구가 아닌 일반 rate limit 429
(`Number of request tokens has exceeded your per-minute rate limit`, `Rate limited`만)는 계속 'retry'. 회복(`_release_claude_wait`의 recovered)되면 기억을 지운다.
한계: watcher(`hctrl watch`)가 돌지 않으면 재시도 줄을 보는 주체가 없어 기억이 안 남아 예전처럼 'retry'다.

### 5.B opencode 1.x `insufficient_quota` 429

**실측**: 가짜 OpenAI 호환 서버(429 `insufficient_quota`)로 1.19.4 TUI: `<메시지> [retrying attempt #4]`로 **끝없이 재시도**, `error` 기록 없음, 상태 working(5분 넘게 확인). 번들에서 확인: 재시도 상태의
`message`는 오류 메시지(`I.set(sessionID,{type:"retry",attempt,message:F.message,next})`)이고 plugin의 `record({type:"retry", attempt, message})`가 그것을 `<name>-llm.json`에 남긴다.
**plugin을 켠 실제 1.x 창으로는 재현하지 못했다**: 격리 환경(임시 XDG)에서 `plugin`을 설정하면 TUI가 시작 중 멈춘다(로그가 config 로드에서 끊김, 원인 미확인; plugin 없이는 정상, `opencode serve`도 prompt 뒤 응답 멈춤).
대신 **plugin의 `observe()`를 node로 직접 구동**해(`session.status {type:"retry", attempt, message:"You exceeded your current quota, please check your plan and billing details."}` 3개 주입)
`{"events":[{"ts":…,"type":"retry","attempt":1,"message":"You exceeded your current quota, …"}, …]}`가 기록됨을 확인했다. 즉 기록 형식은 확인, 실제 TUI→plugin 경로의 실사용은 **확인 못 함**.
(번들 참고: 같은 문구라도 OpenAI Responses/Codex 경로의 `insufficient_quota`는 `"Quota exceeded. Check your plan and billing details."` + `isRetryable:false`로 즉시 끝난다. openai-compatible 경로가 위 무한 재시도다.)

**적용**(plugin JS 변경 없음):
- `ocadapter._AdapterBase.quota_retry(project, name, since)`: since 이후 **최신** 기록이 `retry`이고 message가 `QUOTA_MSG_RE`면 그 메시지, 아니면 None(이후 error/done/interrupted가 있으면 끝난 것).
- 작업 agent: `runner._prompt`가 턴을 기다리는 동안(`agent_prompt --wait` 한 번의 blocking 호출) opencode agent면 `_quota_guard`가 **보조 스레드**로 `HC_QUOTA_POLL_S`(기본 5초)마다 기록 파일 한 개를 읽는다.
  hit이면 `_interrupt`(Esc)로 턴을 끝내고, `_quota_final`이 audit `llm_limit` + 알림 + `no_retry` + step 실패(`LLM_LIMIT_MSG: <메시지>`)로 처리한다. 재개하지 않는다.
- orchestrator: `orchresume._quota_stuck`이 working 틱마다 판정, 한 번만 알림·audit(`quota_told` 플래그, retry가 끝나면 해제). **Esc 없음.**
- 2.x는 대상 아님(`provider.quota`로 즉시 끝남).

### 5.C claude 구독 계정 한도 문구

**(1) 번들 JS에서 조립 코드 확정**(claude.exe 안의 평문 JS): `function M(e,n,r,s){return \`You've hit your ${e}${n}${s?.progressSavedSuffix?" · progress saved":""}\`}`.
한도 이름 표: `five_hour:"5-hour limit"`, `seven_day:"weekly limit"`, `seven_day_opus:"Opus limit"`, `seven_day_sonnet:"Sonnet limit"`(또는 pro/enterprise는 weekly), `seven_day_overage_included:"Fable limit"`,
`overage:"usage credit limit"`. 재설정 시각은 `· resets <시각>`. 조건: 응답의 `anthropic-ratelimit-unified-status`가 `rejected`(`Gt(e,n)`). 변형(같은 함수):
`You've hit your team's shared budget · …`, `You've hit your channel's monthly spend limit`, `You've hit your monthly spend limit` / `org's monthly spend limit` / `org's monthly usage limit`,
`You're out of usage credits · resets …`, `Your org is out of usage · add funds to continue | contact your admin`, `Your seat type doesn't include usage(credits)`, `Your usage allocation has been disabled by your admin`,
`Your group's usage limit is set to $0`, `You've reached your Fable limit.`, `<모델> requires usage credits.`, 마지막 대체 `You've hit your usage limit · …` / `You've hit your limit · …`.
(자동 이어가기) `Usage limit reached · continuing automatically at {when} · esc to cancel`, `Continuing automatically at {when} · Esc to cancel`, `Usage limit reached again …`.

**(2) 구독 계정 화면 재현**(loopback-only 네임스페이스, 가짜 OAuth, 헤더 `…unified-status: rejected`, `…-5h-status: rejected`, `…-representative-claim: five_hour`): 헤더의 `Claude Max` 표시 확인.
- **기본 설정(자동 이어가기 켜짐)**: `● Usage limit reached · continuing automatically at 3:33pm · esc to cancel`, 상태줄 `⚠ Usage limit reached · limit resets 3:33pm` / `Continuing automatically at 3:33pm · Esc to cancel`. 입력창은 비어 있고 claude가 스스로 기다렸다 이어 간다.
- **자동 이어가기 끔**(`--settings {"autoContinueAtUsageLimit":false}`): `  ⎿  You've hit your 5-hour limit · resets 3:34pm (Asia/Seoul)` + `✻ Brewed for 5s · done 1:34 PM` + 대화상자
  `What do you want to do? / ❯ 1. Stop and wait for limit to reset / 2. Wait here, then continue automatically at 3:34pm / 3. Upgrade your plan`.
- 두 경우 모두 **재시도 없음**(요청 1회), transcript의 `<synthetic>` 행: `error:"rate_limit"`, `apiErrorStatus:429`, `content[0].text == "You've hit your 5-hour limit · resets 3:33pm (Asia/Seoul)"`(자동 이어가기 켠 경우에도 이 글이 남는다).

**(3) 공개 이슈/문서**: 웹 검색은 하지 않았다(번들 JS 조립 코드와 loopback 재현으로 문구·위치가 확정돼 불필요하다고 판단).

**CLAUDE_LIMIT_RE 보정**(근거 정리):
- 유지(번들 확정): `you've hit your`, `you've reached your`, `you're out of (extra )?usage`, `out of usage credits`, `your org is out of usage`, `usage limit reached`, `credit balance (is )?too low`(실측), `spend limit reached`(실측).
- 추가(번들 확정): `requires usage credits`, `your seat type doesn't include usage`, `your usage allocation has been disabled`, `your group's usage limit is set to`.
- 제거(근거 없음): `weekly usage limit`(번들 문구는 `you have reached your weekly usage limit`=lower-priority 모드 종료 안내이지 오류 블록이 아님), `monthly spend limit`·`shared budget`(`you've hit your …`로 이미 포함),
  `budget limit reached`(CLI `--max-budget-usd` 종료 문구이지 계정 한도가 아님).
- 위치 확정: 구독 한도는 `⎿  You've hit your …`(자동 이어가기 끔) 또는 `● Usage limit reached · continuing automatically …`(기본). 앞의 것은 기존 `⎿`-시작 규칙으로 잡힌다. 기본값 쪽(`●`, `API Error` 아님)은 아래 결정 필요 때문에 **잡지 않는다**.

### 5.D 결정 필요 / 남은 일
1. **자동 이어가기(기본) 화면 `● Usage limit reached · continuing automatically at …`을 'limit'로 볼지**: claude가 reset 시각에 스스로 이어 가므로 step을 즉시 실패시키면 불필요하게 포기하는 것일 수 있고, 두면 step이 reset(최대 5시간)까지 working/idle로 대기한다.
   선택지: (a) 지금처럼 두기(추천: 사용자 설정·reset까지의 시간에 따라 달라 정책 결정 필요), (b) 알림만 한 번 주고 step은 계속 대기, (c) limit으로 보고 step 실패.
2. 5.B의 plugin 경로 실사용 확인(격리 환경 plugin 멈춤 원인) — 실제 hctrl이 띄운 1.x 창에서 한 번 확인 필요.
3. 한도 대화상자(`What do you want to do?`)가 herdr에서 blocked로 보이는지 — 확인 못 함.

## 6. opencode 2.x 한도 (2026-12-10, opencode 2.4.3)

실측 원문은 `oc2-quota-probe.md`(격리 환경 + 가짜 OpenAI 호환 서버, 외부 전송 없음). 요약:

| 가짜 응답 | 2.x 이벤트 | 재시도 | hctrl 판정 |
|---|---|---|---|
| 429 `insufficient_quota` | `session.step.failed` → `session.execution.failed`, 둘 다 `error.type:"provider.quota"`, `status:429` | 없음(요청 1회) | `limit` |
| 402 `Insufficient credits…` | 같은 두 이벤트, `provider.quota`, `status:402` | 없음 | `limit` |
| 429 `rate_limit_exceeded` | `session.retry.scheduled` ×10(attempt 2…11, 약 80초) 뒤 `provider.rate-limit` 최종 실패 | 10회 | `retry`(`quota_retry`는 메시지가 한도 문구가 아니라 반응 없음) |

- 경로: `oc2bridge._record_llm`(이벤트 `error.type` → 기록 `name`, `execution.failed`는 `final`) → `ocadapter.is_quota_error` → `llm_status` `'limit'` → 작업 agent는 재개하지 않고 한 번 알림(`runner` blocked/noresult 경로), orchestrator는 `orchresume._hit`의 `'limit'` 1회 알림. 2.x는 실패 뒤 herdr가 `blocked`로 두므로 `llm_blocked_now`(session `outcome: failed` 확인)를 거쳐 같은 판정을 받는다.
- 2.4.3 번들의 분류: `QuotaExceeded`(status 402, 한도 코드 집합 `insufficient_quota`·`billing_error`·`budgetlimiterror` 등, 429 + 한도 문구 정규식)는 재시도 불가로 `provider.quota`가 된다. 본문에 따라 다른 type이 된다: `FreeUsageLimitError` → `provider.free-limit`, `GoUsageLimitError` → `provider.go-limit`, `BudgetLimitError` → `provider.budget-limit`(본문에 `"coverage":"models"`면 `provider.model-budget-limit`), ChatGPT 구독 공유 한도 → `provider.chatgpt-limit` / `provider.chatgpt-workspace-limit`.
- 적용: `ocadapter.QUOTA_TYPES`에 위 7개 type을 두고 `is_quota_error`가 모두 `limit`로 본다(재시도해도 소용없는 사용 한도).
- **남은 일 / 확인 못 함**: (1) Google 형식 429(`Resource has been exhausted (e.g. check quota).`)는 한도 문구 정규식에 걸리지 않아 2.x가 `RateLimit`으로 분류해 10회 재시도 뒤 `provider.rate-limit`으로 끝날 수 있다 — 번들 코드 추론일 뿐 실측이 없어 구현하지 않았다(hctrl은 `retry`로 본다). (2) Anthropic 형식 `billing_error`는 `provider.quota`로 갈 것으로 추정(코드). (3) 실제 `hctrl _oc2-bridge` 프로세스가 서비스 SSE에서 같은 기록 파일을 쓰는지는 함수 단위 재생으로만 확인. (4) 2.x가 일반 429 재시도를 10회에서 멈추는 조건(횟수/시간)은 미확인.

## 7. statusLine 래퍼로 5시간·주간 한도 알기 (2026-12-10, claude 2.1.316 / agy 1.5.27)

실측 원문은 `statusline-probe.md`(가짜 Anthropic 서버 + 임시 HOME, loopback만 있는 네임스페이스, agy는 오프라인에서 프롬프트 없이 기동). 요약:
- claude `rate_limits.{five_hour,seven_day}.{used_percentage,resets_at}`는 **구독처럼 보이는 OAuth 로그인에서만** 채워진다(API 키 모드는 같은 헤더에도 키가 없음). 첫 호출(응답 전)엔 없고, rejected(5h-utilization 1.0)면 `used_percentage:100`. 새 응답이 오기 전엔 갱신되지 않는다.
- claude `--settings`의 statusLine이 local > project > user를 객체째 덮는다(managed는 미확인). `type: command`만 있다. 종료 코드가 0이 아니면 출력을 표시하지 않는다. 여러 줄·ANSI는 그대로 보인다.
- agy: 래퍼만 넣으면 기본 하단 줄이 사라지고, `stack_with_default:true`면 유지된다. 출력이 없고 stack도 없으면 상태줄이 통째로 사라진다. `quota.{gemini,3p}-{5h,weekly}.remaining_fraction`(남은 비율, 0~1) + `gemini-*`의 `reset_time`/`reset_in_seconds`, 모델은 `model.id`.
- 호출: claude는 이벤트 구동, agy는 한 턴에 ~7회·0.3초 간격. sh 래퍼 ≈13ms/호출.

적용(`statusline.py`):
- 래퍼 `sh <secure_dir>/statusline/wrap.sh <agent>.json <agent>.cmd`: stdin을 tmp + mv로 원문 저장(기록 먼저, 실패해도 화면은 깨지지 않음) → 시작 시점에 고정한 사용자 명령(`<agent>.cmd`)을 같은 입력으로 실행해 출력·종료 코드를 그대로 낸다.
- 모든 claude agent는 `--settings` 파일을 받는다(기존 hook/ask 설정에 `statusLine` 키 추가, 없던 agent는 statusLine만 든 파일). 모든 agy agent는 `--settings` 인라인 JSON을 받는다(orch readonly 권한과 병합; 사용자 statusLine이 없으면 `stack_with_default:true`, 있으면 그 명령 + 사용자의 `stack_with_default` 승계). fingerprint: claude/agy `sl`=1, agy `agy` 1→2(다음 `hctrl changes`에서 재시작 필요로 나타나며 강제 재시작 없음).
- 판정(`statusline.limit`): 기록이 10분 이내고 5h 또는 주간 창이 다 쓰였으면(claude used_percentage ≥ 100, agy remaining_fraction ≤ 0.001, 리셋 시각이 지난 창은 새 창이라 제외) 'limit'. agy는 `model.id`가 claude|opus|sonnet|haiku|gpt|openai면 `3p-*`, 아니면 `gemini-*` 창을 쓴다. 작업 agent(`runner._llm_recover`: 화면에 오류가 없거나 retry일 때)와 orchestrator(`orchresume._hit`)가 화면 문구 판정보다 뒤에 보조로 쓴다.
- 표시: `hctrl status`에 90% 이상 쓴 창만 `5h 한도 95% · 15:01 리셋`.
- claude 자동 이어가기 화면(`● Usage limit reached · continuing automatically at …`, 5.C/5.D 결정 5): 작업 agent 단계는 실패시키지 않고 계속 기다리며(`HC_LIMIT_WAIT_S`마다 상태 확인) 한 번만 알림, orchestrator는 재개하지 않고 한 번만 알림.
- agy 한도 문구에 `5-hour third-party usage limit reached` 추가(번들).
- 미확인/남은 일: managed 정책 statusLine이 있으면 래퍼가 무시될 수 있음(화면 문구 판정이 대안), 실제 agy quota 값·인라인 `--settings` 실기동(herdr 경유 인자 전달)과 실제 claude 구독 계정에서의 end-to-end는 확인하지 않았다.
