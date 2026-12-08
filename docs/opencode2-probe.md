# opencode 2.x 실측 기록

측정일: 2026-11-30. 환경: herdr 0.9.5, opencode **2.4.3** (`~/.local/bin/opencode2` → `~/.local/opt/opencode-2.4.3/opencode`),
PATH의 `opencode`는 1.19.4, 모델 zai/glm-4.7, WSL2. 코드(`src/`, `tests/`)는 수정하지 않았다.

표기: **실측** = 직접 실행해 본 결과, **추정** = 출력·코드 읽기에서 끌어낸 것, **확인 못 함** = 하지 않은 것.

## 0. 측정 방법과 안전 조치

- 시작 전에 `~/.config/opencode`, `~/.local/state/opencode`, `~/.local/share/opencode`를 scratch로 복사하고 파일 목록(크기·mtime)을 남겼다.
  끝난 뒤 목록을 비교한 결과 **config와 state는 변경 없음**, share는 `log/opencode.log`와 `opencode.db-wal/-shm`만 달랐다.
  이는 사용자가 13:11부터 띄워 둔 2.x 서비스(PID 1597374)가 계속 쓰는 파일이다. 이 서비스는 건드리지 않았고 지금도 떠 있다.
- 측정용 opencode는 **XDG 환경 변수로 완전히 분리**했다(`XDG_CONFIG_HOME/DATA_HOME/STATE_HOME/CACHE_HOME`). 2.x는 이를 따른다
  (`opencode2 debug paths`로 확인). 인증 파일(`auth.json`)만 분리된 data 폴더로 복사했다.
- herdr는 소켓 경로가 108바이트를 넘으면 시작하지 않아(`local socket name length exceeds capacity of sun_path`) 분리 루트를 짧은 경로로 두었다.
- 버리는 herdr 세션 `hctrl-oc2`(workspace 2개, agent 2개)에서 측정했고, 끝난 뒤 agent를 /exit로 끄고 **분리된 서비스(`service stop`)와 herdr 세션을 중지**했다.
  남은 opencode 프로세스는 사용자의 서비스 1개뿐이다.
- `opencode2 upgrade/uninstall`, `herdr integration install/uninstall`, 전역 설정 수정은 하지 않았다. LLM 호출은 약 12회, 짧은 프롬프트.
- 1.x 영향: §A8 참고(사용자가 이미 2.x를 실행해 DB가 이전된 상태. 이번 측정으로 새로 생긴 영향은 없음).

## A. 기본 모드

### A1. herdr가 2.x를 opencode agent로 인식하는가 — **된다 (실측)**
- `herdr agent start oc2a --kind opencode --pane … ` (PATH의 `opencode`가 2.x일 때) → 4초 만에 `agent: opencode, agent_status: idle, interactive_ready: true`.
  herdr는 PATH의 `opencode`를 그대로 실행한다. 2.x를 쓰려면 PATH 앞에 `opencode` → 2.4.3 심볼릭 링크를 둔 폴더를 두었다(§A7).
- 상태 변화: `idle → working(+1.7초) → idle` (프롬프트 한 건), 권한 요청 때 `blocked`, 응답하면 1초 안에 `working`. `done`은 herdr 플러그인이 없는 agent에서만 나왔다(아래).
- **herdr는 이미 2.x 전용 플러그인을 설치해 두었다.** `~/.config/opencode/cli.json`에 `"plugins": ["./herdr-opencode"]`, 그 폴더의 `tui.js`는
  `../herdr-tui-session.js`를 다시 내보낸다(주석 `HERDR_INTEGRATION_ID=opencode-tui-v2`, v13). `herdr integration status`는 `opencode: current (v13)`.
  이 파일은 한 객체에 1.x용 `tui(api)`와 2.x용 `setup(api)`를 모두 담고 있고, 2.x에서는 `setup`이 불린다(§B1). 상태 보고에는 `api.data.session.permission.list`, `form.list`를 쓴다(권한·질문 = blocked).
  1.x용 `plugins/herdr-agent-state.js`(서버 플러그인)는 2.x에서 쓰이지 않는다(2.x는 `plugins/` 폴더를 읽지 않음, 로그에 로드 흔적 없음).
- herdr가 보고하는 `agent_session`(`source: herdr:opencode`, `value: ses_…`)이 첫 프롬프트 뒤부터 나온다. 시작 직후 `agent get`의 `agent_session`은 None.
- 플러그인 없이 TUI를 띄운 경우(아래 §A5의 `OPENCODE_CLI_CONFIG_CONTENT`): 화면 감지로 인식은 되지만 `agent_session`이 None이고 완료 상태가 `done`으로 나온다.
- 확인 못 함: herdr 상태 `done`/`idle` 구분이 hctrl runner에 미치는 영향(1.x 쪽은 이미 처리).

### A2. `herdr agent prompt --wait` — **된다 (실측)**
- "PONG을 파일에 쓰고 done이라고 답하라" → 6초, 파일 생성됨, 반환 시 `idle`, `completion_seq` 증가. 결과 파일 쓰기까지 한 턴이 정상 종료.
- `--timeout`은 `--wait`과 같이만 쓸 수 있다(`--timeout requires --wait`).
- 주의(실측 1회): `--auto`로 시작한 agent에서 `prompt --wait`가 `agent_status: blocked`를 돌려주고 끝났다. 같은 시각 0.5초 폴링 로그에는 blocked가 없었다.
  자동 승인되는 순간 상태가 잠깐 blocked가 된 것으로 보인다(추정). `--wait`의 반환 상태가 blocked일 때 hctrl runner는 "승인 대기"로 다루므로 `--auto` 조합에서 확인이 필요하다. 1회 관찰이라 재현율은 모른다.
- `/exit`를 `agent prompt`로 보내면 TUI가 종료된다(실측 1/2; 한 번은 직전 응답을 처리하는 중이라 먹히지 않았다). Ctrl+C 한 번으로도 입력창이 비었을 때 종료된다. 종료 화면:
  ```
  Session   <제목>
  Continue  opencode -s ses_dd3944dc0ffevHVW1Zibls40Zx
  ```

### A3. hctrl이 쓰는 실행 인자의 2.x 대응

hctrl이 1.x에 주는 것(`config.agent_args`, `up.py`): `-m <제공자/모델>`, `--agent <primary_agent>`, `--auto`(permission: auto), 사용자 `args`;
역할은 **셸에서 `OPENCODE_CONFIG`를 export**해 그 파일의 `instructions`(봉인된 brief)로 주입하고 플러그인도 같은 파일의 `plugin` 키로 로드한다(`up.arm_pane_shell`).

| 항목 | 2.x 결과 | 근거 |
|---|---|---|
| `-m provider/model` (TUI 최상위) | **실패.** `Unrecognized flag: -m`, 도움말을 출력하고 종료 → `herdr agent start`가 60초 뒤 timeout | 실측. 로그 `cli process failed … ShowHelp` |
| `--agent` (TUI 최상위) | 같은 이유로 **실패** (최상위 플래그는 `--standalone --server --auto -c -s --prompt`뿐) | `--help`, `-m`과 같은 경로 |
| `--auto` | **된다.** 권한 설정이 `ask`여도 대화상자 없이 실행되고 하단에 `Build auto`로 표시 | 실측 (`out4.txt` 생성, blocked 없음) |
| `-s <id>` | 있는 세션을 이어서 열거나 **없으면 그 ID로 새로 만든다**(문서). API로 미리 만든 세션에 붙으면 그 세션의 agent·권한·지시가 적용됨 | 실측 |
| `-c` | "마지막 세션 이어가기" (폴더 기준 추정). 여러 agent가 같은 폴더를 쓰면 모호 → `-s`가 안전 | 추정 (확인 못 함) |
| `--prompt` | 있음. 시작 프롬프트. 미측정 | `--help` |
| 작업 폴더 | 위치 인자 `[<directory>]`, 또는 pane의 cwd. pane cwd로 동작 확인 (위치 인자는 확인 못 함) | 실측(cwd) |
| 모델 지정 대안 | (a) 설정 `model: "zai/glm-4.7"` — 서비스 모드에서는 **서버가 읽는 설정**이어야 함(A5). (b) 세션 API `POST /api/session`의 `model: {id, providerID}` (스키마에 있음. **실제로 넣어 보지는 않았다** — 생성은 `permissions`·`location`·`title`만 실측, `agent`·`model` 필드는 스키마로만 확인). (c) `opencode mini -m provider/model --agent …`은 플래그가 있으나 herdr에서 인식되는지 **확인 못 함** | |
| primary agent 대안 | 설정 `default_agent`, `agent.<이름>` 정의(1.x 형식 그대로 읽힘: `prompt`→`system`, `permission.bash`→`shell`), 세션 API `agent`, `POST /api/session/{id}/agent` | `debug config`·`debug agents` 실측 |
| 역할(시스템 프롬프트) 주입 | **`OPENCODE_CONFIG`는 2.x에서도 읽히지만(`debug config`, `--standalone`에서 brief 반영 실측) 기본(서비스) 모드에서는 agent 쪽 환경 변수가 서버에 전달되지 않아 무시된다.** 실측: 서비스 모드에서 `OPENCODE_CONFIG`로 준 `instructions`·`default_agent`가 적용되지 않았고(에이전트 "Build", brief 모름), `--standalone`에서는 둘 다 적용됐다("BRIEFMARK42", "PROBE-ROLE"). 서비스 모드 대안: 세션별 지시 `PUT /api/experimental/session/{id}/instructions/entries/{key}` (실측: `-s`로 붙은 TUI가 "ZETA77"을 답함) | 실측 |

### A4. `opencode models`, `opencode agent list` 대응
- `opencode models` — **있음.** 출력 형식 동일(줄마다 `provider/model`, 623줄, `--standalone`로 약 수 초). 서비스에 붙는 명령이라 서비스가 없으면 시작한다.
- `opencode agent list` — **없음.** 대응은 `opencode debug agents`: **JSON 배열**(`id, name, mode(primary|subagent), hidden, permissions[], model, system …`). hctrl `parse_agent_list`는 `이름 (primary)` 텍스트 줄을 파싱하므로 2.x에서는 그대로는 **빈 목록**이 된다.
  2.x 기본 agent: `build`(primary), `plan`(primary), `explore`·`general`(subagent), `compaction`·`summary`·`title`(hidden primary).
  hidden 플래그가 있어 `HIDDEN_AGENTS` 상수 없이 걸러낼 수 있다. 서버 API `GET /api/agent`도 있다.
- 확인 못 함: `debug agents`의 소요 시간(1.x는 12~20초). 이번 측정에서는 몇 초.

### A5. 백그라운드 서버 모델의 영향 (실측)
- 기본은 서비스 모드다. 첫 `opencode`(TUI)가 `opencode serve --service`를 **분리된 프로세스로 띄우고**("Starting background server…") 이후 모든 TUI·`api`·`models`가 같은 서버에 붙는다.
  **포트는 고정 49374**(설정 `opencode service set port N`). 이미 서비스가 있으면 다른 XDG 환경의 서비스는 같은 포트로 못 떠서 실패한다(로그: `Managed service port 49374 … already in use`).
  서비스 정보(URL, 비밀번호, PID)는 `~/.local/state/opencode/service.json`(0600). 비밀번호는 HTTP Basic(사용자명 `opencode`)으로 쓴다.
- TUI 종료(`/exit`, Ctrl+C) 후에도 **서비스는 남는다**(PID 유지). 끝낼 때 `opencode service stop`.
- agent 여러 개가 한 서비스를 공유한다. 같은 폴더에서 두 agent를 띄우면 세션은 분리된다(`ses_…` 각각, herdr `agent_session`도 각각).
  **설정(`opencode.json`, 플러그인)은 폴더(location) 단위로 서버가 읽으므로 같은 프로젝트 폴더의 agent들은 같은 설정을 본다.** agent별로 다른 설정을 주려면 환경 변수 방식이 안 된다.
- 서비스 프로세스의 환경에는 agent의 `OPENCODE_CONFIG`가 없다. 한편 서버 플러그인 안의 `process.env`에는 **서비스를 처음 띄운 agent의 HERDR_* 변수**가 들어 있었다(§B5). 그래서 agent별 환경은 서버 쪽에서 믿을 수 없다.
- `--standalone`: agent마다 비공개 서버(`opencode serve --stdio --port 0`, TUI의 자식 프로세스)를 쓴다. 환경 변수(`OPENCODE_CONFIG`)가 적용되고 TUI 종료 시 같이 끝난다.
  단점: HTTP 주소가 없어 **외부에서 `opencode api`나 SSE로 권한 요청에 응답할 수 없다**(stdio 연결). 실측에서 확인한 것은 `OPENCODE_CONFIG` 적용과 프로세스 구조이고, 외부 접근 불가는 `serve --stdio --port 0` 인자에서의 추정.
- 서비스 모드에서의 per-agent 설정 대안(실측): **hctrl이 세션을 먼저 만든다.** `POST /api/session`(실측한 필드: `permissions[]`, `location.directory`, `title`. 스키마에는 `agent`, `model`, `metadata`, `id`도 있음) → `PUT …/instructions/entries/<key>`(brief) → `opencode -s <세션ID>`로 TUI를 붙인다.
  세션 권한(`shell deny`)이 적용돼 실제로 bash가 막혔고, 지시가 반영됐다. 이 방식이면 **세션 ID = agent 식별자**가 된다.
- TUI 플러그인을 agent별로 주는 방법(실측): 환경 변수 **`OPENCODE_CLI_CONFIG_CONTENT`**(문자열 JSON, cli.json과 같은 형식)에 `{"plugins":["<폴더>"]}`를 넣으면 그 TUI 프로세스만 플러그인을 로드한다.
  단 이 값은 `cli.json`을 **합치지 않고 대체**했다(herdr 플러그인이 로드되지 않아 `agent_session`이 None). 쓰려면 herdr의 `~/.config/opencode/herdr-opencode` 폴더도 목록에 넣어야 한다. 대체 vs 병합은 herdr 플러그인 유무 비교로 판단(추정에 가까움, 두 agent 비교 1회).
- 그 밖에 바이너리 문자열에서 확인한 환경 변수(동작은 미검증): `OPENCODE_CONFIG_CONTENT`, `OPENCODE_CONFIG_DIR`, `OPENCODE_DISABLE_PROJECT_CONFIG`, `OPENCODE_SESSION_ID`, `OPENCODE_SERVER_PASSWORD`.

### A6. 설정 파일 위치·형식 — **1.x와 같은 파일을 읽는다 (실측)**
- 전역 `~/.config/opencode/opencode.json`, 프로젝트 `opencode.json`(폴더), `OPENCODE_CONFIG` 파일. 1.x 키가 그대로 읽힌다: `model`, `permission`, `agent`, `instructions`, `plugin`, `default_agent`.
  내부 표현으로 바뀐다(`opencode debug config`): `permission: {bash: ask}` → `permissions: [{action: "shell", resource: "*", effect: "ask"}]`(**bash가 `shell`로**, `edit`는 그대로),
  `agent.<n>.prompt` → `system`, `plugin` → `plugins`, `model "a/b"` → `{providerID, model}`.
- 2.x 기본 권한은 **전부 허용**(`* allow`), 단 `.env` 읽기·`skill …@sha256:*`는 ask, `browser`는 deny. `question`은 allow. 따라서 `permission: ask`인 hctrl agent는 2.x에서도 설정으로 `permission` 키를 줘야 묻는다.
  1.x의 키 이름 `permission.bash` 패턴 규칙(`hctrl auto on*` ask 등)이 2.x에서 같은 의미인지 **확인 못 함**(키는 `shell`로 변환됨).
- 서비스에 설정 변경을 알리려면 `opencode reload`. 새 TUI를 열면 읽는다.
- TUI 전용 설정은 `cli.json`($schema `https://opencode.ai/v2/cli.json`): `plugins`, `diffs`, `session`, `animations`. 서비스 설정은 `config/opencode/service.json`(port, password).

### A7. 버전 확인 — `ocadapter.detect`가 `opencode2`를 못 쓴다
- `find_binary()`는 `shutil.which("opencode")` 고정. 이번 측정처럼 `opencode2`가 따로 있으면 hctrl은 1.19.4로 판단한다.
- herdr도 `opencode`를 PATH에서 찾아 실행한다(실측: PATH 앞에 심볼릭 링크 폴더를 두고 확인). 따라서 hctrl이 `opencode2` 이름을 쓰게 하려면 hctrl과 herdr 양쪽이 같은 실행 파일을 보도록 PATH/별칭을 맞춰야 한다.
  hctrl 쪽만 `HC_OPENCODE_BIN` 같은 설정을 지원하면 detect는 맞아도 herdr가 다른 파일을 띄운다.
- `opencode --version`은 `opencode v2.4.3`로 출력, `VERSION_RE`(`\d+\.\d+\.\d+`)가 그대로 맞고 `major=2`가 나온다. 소요 시간은 미측정.

### A8. 1.x 환경에 대한 영향
- 사용자의 실제 `~/.local/share/opencode/opencode.db`는 **1.x와 2.x가 같은 파일**이다(`opencode2 debug paths`, 같은 경로). 사용자의 2.x 서비스가 이미 이전을 마쳤다(`GET /api/experimental/migration/v1` → `completed`).
  DB에는 1.x 테이블(`session, message, part, permission, todo, __drizzle_migrations`)과 2.x 테이블(`session_v2, session_message, session_part, session_inbox, event, …`)이 함께 있다.
- **복사본(실제 DB를 scratch로 복사)에서 1.19.4가 `session list`를 정상 수행**했다. 즉 이전 후에도 1.x가 DB를 읽는다(실측, 복사본, 읽기 전용 명령 1개).
  다만 오늘(11/30) 2.x에서 만든 세션은 1.x 목록에 나오지 않았다 → 2.x 세션은 `session_v2`에 있어 1.x에서 안 보인다(추정). 반대로 이전 뒤 1.x가 만든 세션이 2.x에 보이는지는 **확인 못 함**(이전은 한 번만 수행된 것으로 보임).
- **결정 필요 사항으로 올림**: 2.x와 1.x를 같은 DB로 병행해도 되는지(§결정). 실제 DB에는 쓰는 명령을 실행하지 않았다.

## B. 무인 모드

### B1. 2.x 플러그인 구조 (실측)
- **플러그인은 폴더**다. `plugin: ["/절대경로/폴더"]`. 파일 경로를 주면 `configured plugin path must be a directory` 경고 후 로드하지 않는다(`file://…js`는 실패).
  폴더 안 진입 파일: **`server.js`**(서비스 프로세스에서 실행)와 **`tui.js`**(TUI 프로세스에서 실행). `index.js`·`plugin.js`는 읽히지 않았다. `package.json`은 없어도 됨(있어도 `main`은 무시됨, 한 번 확인).
  TUI 플러그인은 설정이 아니라 `cli.json`의 `plugins`(또는 환경 변수 `OPENCODE_CLI_CONFIG_CONTENT`)로 로드한다. `opencode plugin list`는 cli.json 쪽(TUI) 플러그인을 보여 준다.
  서버 플러그인 목록은 `GET /api/plugin?location[directory]=…`(내장 100여 개 포함).
- 파일 형식: ES 모듈 `export default { id, setup(api) { … } }`. 1.x식 `export const X = async (ctx) => ({event})` 이름 내보내기는 호출되지 않았다(로그 없음). `tui(api)`, `server(api)` 메서드는 호출되지 않고 **`setup(api)`가 호출**됐다.
  변경 감시: 폴더와 `server.js`를 파일 감시하며 `reload`로 다시 읽는다.
- 서버 플러그인 `api` 키(실측): `app, location, options, agent, aisdk.hook, command, credential, event.subscribe, experimental, generate, model, provider, integration, mcp,
  permission{assert,get,hook,list,reply}, plugin, reference, rpc, skill, storage{get,remove,scan,set}, tool.hook, vcs, websearch, worktree, session{…hook, prompt, interrupt, wait, instructions, switchAgent, …}, shell.hook`.
  → `permission.hook`/`permission.reply`/`event.subscribe`가 무인 모드에 필요한 후보. **훅 서명과 반환 형식은 확인 못 함**(함수만 확인, 호출해 보지 않음).
- TUI 플러그인 `api` 키: `client`(서버 API 클라이언트: `permission`, `form`, `session`, …), `data`(`on`, `session`, …), `ui`, `keymap`, `attention`, `storage`, `location`, `app`.

### B2. 권한 요청·질문이 생길 때의 이벤트와 입력 형식 (실측)
서버 SSE `GET /api/event?types=a&types=b…`(Basic 인증; `types`는 **반복 파라미터**, 쉼표 구분은 오류). 관련 이벤트: `permission.asked/replied`, `form.created/replied/cancelled`,
`session.execution.started/succeeded/failed/interrupted`, `session.status`, `session.idle`(1.x의 `question.asked`는 없고 **질문은 form**).

권한 요청 (`permission.asked`, `GET /api/session/{id}/permission`, `GET /api/permission/request?location[directory]=…`):
```json
{"id":"per_22c67e1fc001r3JBxinyuETOmS","sessionID":"ses_dd39…","action":"shell",
 "resources":["echo second > /…/out3.txt"],"save":["echo *"],
 "source":{"type":"tool","messageID":"msg_…","id":"…"}}
```
- 1.x(`permission` + `metadata.command` + `patterns`)와 다르다: **`action`**(bash는 `shell`, 편집은 `edit`), **`resources`**(명령 문자열 또는 경로 목록), `save`(영구 허용 시 저장될 패턴). 이벤트에는 `location.directory`가 붙는다.
  `permission.replied`: `{sessionID, requestID, reply: "once"|…}`.

질문 (`form.created`, `GET /api/session/{id}/form`, `GET /api/form`):
```json
{"id":"frm_22c68681d001gvG4jNSarviI0p","sessionID":"ses_…","title":"Questions",
 "metadata":{"kind":"question","tool":{"messageID":"msg_…","id":"…"}},
 "fields":[{"key":"q0","title":"Color choice","description":"Which color?","type":"string",
            "options":[{"value":"red","label":"red","description":"…"},{"value":"blue",…}],"custom":true}]}
```
- 질문 하나 = 필드 `q0, q1, …`. `custom: true`면 직접 입력 허용. 다른 용도의 form이 있을 수 있어 `metadata.kind == "question"`로 구분한다(다른 kind는 **확인 못 함**).
- 필드 `type`은 string/number/integer 등과 `when`(조건부), 다중 선택 표현은 스키마에 있으나(`options` 배열 등) 다중 선택 질문은 **측정 못 함**.

### B3. 외부에서 응답하는 방법 (실측)
- 권한: `POST /api/session/{sessionID}/permission/{requestID}/reply` 본문 `{"decision":"once"|"always"|"reject","message"?:"…"}` → **204**.
  once: 명령이 실행됨(`out2.txt`/`out3.txt` 생성), 상태 blocked → working 1초 이내. reject(+message): 204, 그 턴은 곧 종료되어 idle(메시지는 모델이 받는지 **확인 못 함**). **`always`는 쓰지 않는다**(영구 규칙 저장).
- 질문: `POST /api/session/{sessionID}/form/{formID}/reply` 본문 `{"answer":{"q0":"blue"}}` → 204, 모델이 "blue"로 답함. 질문 거절(reject)은 `DELETE …/form/{formID}`(`session.form.cancel`)로 보이나 **호출해 보지 않았다**(추정).
- 이미 처리된 요청에는 `FormAlreadySettledError`(409), `PermissionNotFoundError`(404)가 스키마에 있다(**동시에 사람이 먼저 응답한 경우의 실제 응답은 확인 못 함**).
- 호출 경로: `opencode api POST <경로> -d '<json>'`(서비스 주소·비밀번호를 알아서 읽음, `--param location[directory]=…` 가능) 또는 `service.json`의 URL·비밀번호로 직접 HTTP(Basic `opencode:<비밀번호>`, 실측 200/204).
  `opencode api GET /api/event`는 스트림이라 파이프로 받으면 출력이 지연/누락되어(타임아웃 후 빈 파일) **SSE는 curl이 확실**했다.
- 플러그인에서: 서버 플러그인 `api.permission.reply`, TUI 플러그인 `api.client.permission`/`client.form`이 있다(함수 존재만 확인, 호출 못 함).
- 화면 키: 필요 없다. 응답 대화상자는 `Allow once / Always allow / Reject` (←→ 선택, Enter 확인)이라 키로는 가능하지만 "Always allow" 오입력 위험이 있어 권하지 않는다.

### B4. 화면 단서와 herdr 상태·지연 (실측)
| 상황 | herdr 상태 | 화면 단서 | 시간 |
|---|---|---|---|
| bash 권한 | blocked | `△ Permission required`, `$ <명령>`, `Allow once   Always allow   Reject   ctrl+f fullscreen  ⇆ select  enter confirm` | 프롬프트 후 working 1.7초, blocked 약 5.6~7.3초(모델 응답 시간 포함) |
| 질문(question 도구) | blocked | `→ Asked 1 question`, `Questions`, 번호 선택지, `3. Type your own answer`, `↑↓ select  enter submit  esc dismiss` | 프롬프트 후 약 3초 |
| 응답 후 | working | — | 응답 후 약 1초 |
| `--auto` | (거의 blocked 안 됨) | 하단 `Build auto` | — |
- 권한이 생긴 직후 API(`/permission`)에 즉시 조회된다(폴링 지연 없음, SSE `permission.asked`가 같은 순간 도착).
- 한 요청을 응답하면 모델이 곧바로 다음 도구(`cat`)를 호출해 같은 대화상자가 연속으로 뜰 수 있다(실측). 폴링/이벤트 방식은 요청 ID 단위로 처리해야 한다.

### B5. 플러그인이 어느 agent(pane)인지 아는 방법 (실측)
| 위치 | `HERDR_PANE_ID` 등 | 비고 |
|---|---|---|
| **TUI 플러그인**(`tui.js`) | **그 TUI 프로세스의 환경**: pane마다 다름(`w1:p1`, `w2:p1`). 셸에서 export한 `HC_AGENT` 등도 보임 | agent별 구분 가능. 단 TUI가 살아 있는 동안만 |
| **서버 플러그인**(`server.js`, 서비스 프로세스) | 서비스를 **처음 띄운 agent의 값**(`w1:p1`)이 들어 있음. 다른 pane의 agent도 같은 값 | **agent 식별 불가**(서비스 환경은 공유). 서비스 프로세스 `/proc/<pid>/environ`에는 HERDR 변수가 보이지 않았는데 플러그인의 `process.env`에는 있었다(차이 원인은 확인 못 함) |
- 그래서 서버 쪽 처리는 **세션 ID → agent 이름 표**로 식별해야 한다. 세션 ID는 (a) hctrl이 미리 만든 세션(`-s`)이거나 (b) herdr `agent get`의 `agent_session.value`(herdr TUI 플러그인이 보고, 첫 프롬프트 뒤부터)에서 얻는다.

### B6. 1.x adapter(`ocadapter.py`) 중 쓸 수 있는 것 / 바꿔야 하는 것 (읽기 기반 판단 + 위 실측)
| 요소 | 2.x에서 | 비고 |
|---|---|---|
| `detect()` 버전 확인·캐시·`ADAPTERS` 딕셔너리·`support_line` | **그대로** (`major=2` 추가 가능) | 실행 파일 이름만 §A7 문제 |
| 공통 코드: 질문 저장소, `hctrl _perm-hook` 판단(`unattended.run_hook`), 모드·구간·늦은 답변·요약 | **그대로** | `to_common()`이 만드는 claude형 PermissionRequest 페이로드를 그대로 쓰면 됨 |
| `to_common()` 입력 변환 | **바꿈**: 권한 `permission`→`action`(shell/edit…), `metadata.command/patterns`→`resources`, 질문 `question.asked(properties.questions)`→`form`(`fields[]`) | `DECIDABLE`의 키(`bash`→`shell`; `write/patch/multiedit`은 2.x에 `edit` 하나로 합쳐졌는지 **확인 못 함**) |
| `from_decision()` 출력 변환 | **바꿈**: `{reply:"once"/"reject"}`→`{decision:"once"/"reject"}`, 질문 `{answers:[[…]]}`→`{answer:{q0:…}}`, 질문 거절→form cancel | "always 금지" 규칙은 그대로 |
| 플러그인 코드 `PLUGIN_JS`(서버에서 이벤트 `permission.asked`→SDK 응답), `write_plugin`, `config_entries`(`plugin: ["file://….js"]`) | **쓸 수 없음**: 파일이 아니라 폴더, `server.js`+`setup(api)`, SDK 클라이언트 형태 다름. 서버 플러그인은 agent 식별 불가(§B5) | 플러그인 대신 외부 처리(아래 후보 A)가 더 단순 |
| `orch_entries()`의 ask 규칙 `permission.bash` 패턴, `/hctrl:auto` 명령(`command` 키) | **미검증**: `bash`→`shell` 변환은 확인. 패턴 의미와 `command.<n>.template`이 2.x에서 같은지 **확인 못 함** | |
| `llm_status()`(LLM 오류 기록) | **바꿈**: 1.x 플러그인이 `session.error` 이벤트를 기록. 2.x는 `session.execution.failed`, `session.step.failed`, `session.retry.scheduled` 이벤트 | 이벤트 payload 미측정 |
| `up.arm_pane_shell`(셸에 `OPENCODE_CONFIG` export로 brief·플러그인 주입) | **서비스 모드에서는 무효**(§A5) | `--standalone` 또는 세션 API 방식으로 대체 |
| `config.agent_args`(`-m`, `--agent`) | **바꿈**: 2.x TUI는 두 플래그를 거부 | §A3 |
| `parse_agent_list` + `opencode agent list` | **바꿈** (`debug agents` JSON) | §A4 |
| `runner.wait_plugin_ready`(플러그인 ready 마커) | 플러그인을 안 쓰면 불필요. 쓰면 마커 로직 재작성 | |

## C. 요약

1. **herdr는 이미 2.x를 지원한다**(v13 TUI 플러그인이 `cli.json`에 설치됨). idle/working/blocked, `agent prompt --wait`, 세션 ID 보고 모두 동작.
2. **hctrl 기본 모드가 2.x에서 막히는 곳**: ① `-m`, `--agent` 플래그 거부로 agent가 **시작되지 않는다**. ② 기본(서비스) 모드에서 `OPENCODE_CONFIG`(역할 주입·플러그인)가 **무시된다**. ③ `agent list` 텍스트 파싱이 빈 목록. ④ 바이너리 이름 `opencode2`. 그 외(send/wait/결과 파일/`--auto`/`-s` 이어가기/`/exit`)는 된다.
3. **서비스 모드의 외부 API가 무인 모드의 열쇠**: 권한·질문 요청을 SSE로 받고 REST로 `once/reject`·답변할 수 있다. 플러그인은 필요 없다.
4. 1.x와 2.x는 같은 DB를 쓴다(2.x가 이미 이전 완료). 1.x가 읽기는 되지만 병행 시 세션 가시성·충돌은 확인하지 못했다.

## D. 확인 못 한 것 (정리)
- 서버 플러그인 `permission.hook` 서명·반환, TUI `client.permission.reply` 호출. 여러 선택(다중) 질문, 질문 거절 `DELETE form`. 사람과 동시 응답 경쟁.
- `opencode mini`를 herdr agent로 쓸 수 있는지. `-c`의 폴더 기준 동작. 위치 인자 `<directory>`.
- 두 agent 동시 권한 요청, 서비스 재시작 중 세션 복구, 서비스 장시간 안정성, 메모리.
- `--auto`와 `prompt --wait`의 blocked 반환 재현율.
- opencode 2.x의 `--standalone`에서 herdr TUI 플러그인과 권한 응답 흐름(`serve --stdio`).
- 1.x가 이전 뒤 새로 만든 세션의 2.x 가시성, 1.x/2.x 병행 시 DB 락.

## E. P0 추가 실측 (P1 구현용)

측정일: 2026-11-30, 같은 분리 환경(XDG 분리 + 버리는 herdr 세션 `hctrl-oc2`, PATH 앞에 2.4.3 링크). 끝난 뒤 분리 서비스와 세션을 중지했다.
사용자의 2.x 서비스(PID 1597374)와 실제 `~/.local/*/opencode`에는 쓰지 않았다(config·state 목록 변경 없음; share의 `opencode.db`/`-wal`/`-shm`/`log` mtime만 바뀌었고
크기는 같아 사용자 서비스의 WAL 체크포인트로 보인다(추정)). LLM 호출 약 25회.
사용 설정: 프로젝트 `opencode.json` = `permission: {bash: ask, edit: ask}` + `agent.probe2`(`prompt`에 `[P2]` 태그 지시, model zai/glm-4.7).

### E1. 세션 선생성 (`POST /api/session` + `-s <id>`) — **된다 (실측)**
세션: `{"title","agent":"probe2","model":{"id":"glm-4.5-air","providerID":"zai"},"location":{"directory":…},"permissions":[…]}` + `PUT …/instructions/entries/hctrl-brief`.
| 항목 | 결과 |
|---|---|
| agent | 응답에 `"agent":"probe2"`, TUI 하단 `Probe2 · …`, 답변이 `[P2]`로 시작 → **적용됨** |
| model | 응답에 `model:{id:"glm-4.5-air",providerID:"zai",variant:"default"}`, TUI 하단 `GLM-4.5-Air Z.AI`(설정 기본은 GLM-4.7) → **세션 값이 이김, 적용됨** |
| brief | `instructions/entries/hctrl-brief`의 "secret word KAPPA11"을 답함 → 시스템 지시로 적용됨(재확인 1회) |
| 세션 permissions `ask` | 세션 규칙 `shell "hctrl auto on*" ask` → 해당 명령에서 `△ Permission required` 대화상자, herdr `blocked`, `GET …/permission`에 `{action:"shell", resources:["hctrl auto on approve --for 1h"], save:["hctrl *"]}` |
| `location` 생략 | 세션 디렉터리가 `/home/fanta`(서비스 기본)로 잡힘 → **항상 `location.directory`를 줘야 함** |
| `id` 지정 | `ses…`로 시작하는 임의 ID로 생성됨(`ses_hctrlprobe0000000000000001`). 그 ID로 GET 됨 |
| brief 크기 | 항목당 **최대 262144바이트**. 200,000바이트는 204(0.05초), 2,000,000바이트는 `413 InstructionEntryValueTooLargeError {actualBytes, maxBytes:262144}`. 값은 문자열 외 JSON(객체)도 받아들임(1건 확인). 항목은 여러 개 둘 수 있음(`hctrl-brief`, `sizetest` 동시에 존재) |
- 확인 못 함: 세션의 `agent`가 설정에 없는 이름일 때의 응답, `model` 없는 세션의 기본 모델 선택, 세션 `metadata`의 용도.

### E2. 같은 `-s <id>`로 재접속 — **이어진다 (실측)**
- `/exit` → 화면에 `Continue  opencode -s <id>` → 같은 `-s`로 다시 시작(3초) → 이전 대화(만든 파일 이름 `p0a.txt`)와 brief(KAPPA11), agent(`Probe2`), 모델(`GLM-4.5-Air`)이 그대로.
- **서비스를 `stop` 후 `start`해도 세션·permissions·instruction 항목이 남아 있다**(DB에 저장; `GET /api/session/<id>`, `…/instructions/entries` 확인).
- hctrl restart(같은 대화로 이어서)는 세션 ID만 보관하면 된다. 새 대화(`--fresh`)는 세션을 새로 만든다.

### E3. 서비스 기동·준비 확인 (실측)
- 서비스가 꺼진 상태에서 `opencode service start`: **1.4~3.6초**(두 번 측정), 표준 출력에 URL(`http://127.0.0.1:<포트>`), 반환 시점에 이미 HTTP 200. `service status` → URL 또는 `stopped`. 이미 떠 있을 때 `start`는 같은 URL을 출력(1회 확인).
- `service.json`: `$XDG_STATE_HOME/opencode/service.json`(기본 `~/.local/state/opencode/service.json`, 0600). 형식 `{"id","version","url","pid","password"}`. **`service stop` 하면 파일이 사라진다**(서비스 실행 중에만 존재).
  포트 고정 설정은 `$XDG_CONFIG_HOME/opencode/service.json`(`{"port","password"}`)이 따로 있다.
- 인증: HTTP Basic, 사용자 `opencode` + `service.json`의 `password`.
- 호출 속도(서비스 실행 중, `GET /api/info`): **직접 HTTP(curl) 6~30ms**, `opencode api` 0.32~0.40초. → hctrl은 `service.json`을 읽어 **직접 HTTP**가 낫다(요청이 많은 SSE·폴링은 필수). `opencode api`는 서비스를 자동으로 시작해 주는 편의가 있어 초기 확인용으로만.
- 서비스 없이 TUI/`debug agents` 같은 명령을 실행하면 **서비스가 자동으로 뜬다**(`debug agents` 8.9초에 서비스 기동 포함, 이후 `service status`가 URL을 보임). hctrl이 세션 API를 먼저 부르려면 `service start` → `service.json` 읽기 순서로 하면 된다.
- 확인 못 함: 서비스가 비정상 종료돼 `service.json`이 남은 경우의 처리(PID 확인 필요), 포트 충돌 시 동작(이전 측정에서 다른 환경의 서비스와 같은 포트면 기동 실패 확인됨).

### E4. 세션 permissions 패턴 규칙 — **된다 (실측)**
- 세션 `permissions: [{shell,"*",allow},{shell,"hctrl auto on*",ask}]`:
  - `echo p0a > file` → 대화상자 없이 실행(allow *).
  - `hctrl auto on approve --for 1h`, `hctrl auto on answer --for 1h` → `ask`(대화상자). **뒤에 오는 구체 규칙이 앞의 `*`를 이긴다**(마지막 일치 규칙 우선으로 보임. 순서를 뒤집은 경우는 **확인 못 함**).
  - `resource`는 명령 문자열에 대한 글롭이다(`hctrl auto on*`이 `hctrl auto on approve --for 1h`에 일치). `save`는 영구 허용 시 저장될 패턴(`hctrl *`)이라 **Always allow는 `hctrl *` 전체를 열어 버린다** → 쓰지 않는 규칙 유지.
- `hctrl -p …`처럼 옵션이 앞에 오는 형태(`hctrl --project x auto on`)는 1.x의 `ASK_PATTERNS`처럼 `hctrl * auto on*` 패턴을 따로 줘야 하는지 **확인 못 함**.

### E5. 무인 모드 대비
| 항목 | 결과 (실측) |
|---|---|
| form 거절 `DELETE /api/session/{id}/form/{formId}` | **204**. 그 턴이 중단돼 agent는 idle, 화면에 `interrupted`. 모델은 질문 답을 못 받고 끝난다 |
| 이미 처리된 form에 다시 DELETE/reply | **409 `FormAlreadySettledError`** |
| 이미 처리된 권한 요청에 reply | **404 `PermissionNotFoundError`**. 사람이 화면에서 먼저 Esc(거부)한 뒤 REST once를 보내도 같은 404 |
| 사람이 form에 먼저 답한 뒤 REST | 직접 측정 안 함. 위 409와 같은 settled 상태일 것(**추정**) |
| 알 수 없는 권한 ID | 404 같은 오류 |
| 다중 선택 질문 form | 한 form에 질문 여러 개 → 필드 `q0, q1, …`. 단일: `type:"string"`, 다중: **`type:"multiselect"`**(옵션 `{value,label,description}`, `custom:true`). 제목은 `title`(짧은 header), 질문 문장은 `description` |
| 다중 선택 답변 형식 | `{"answer":{"q0":"red","q1":["apple","cherry"]}}` → 204. 다중 필드에 문자열을 주면 **400 `FormInvalidAnswerError` "Expected string array for form field: q1"** |
| reject + message | `{"decision":"reject","message":"…HCTRL-NOTE-77…"}` → 204. **message가 도구 오류 문구로 모델에 전달됨**(모델이 "HCTRL-NOTE-77"을 인용). 턴은 계속되고 모델이 대응 문구를 낸다(reject without message는 1.x/이전 측정처럼 턴 종료로 보이나 이번엔 비교 측정 안 함) |
- 질문 form 판별: `metadata.kind == "question"`(+ `metadata.tool`). 다른 kind의 form은 만나지 못했다.

### E6. `--auto`와 `prompt --wait` — **재현됨, `--auto`가 원인으로 보임 (실측 5/5)**
`--auto`로 시작한 agent(프로젝트 권한 `shell ask`)에 "echo runN > file 실행" 프롬프트를 `agent prompt --wait`로 5회:
| 회차 | `--wait` 반환 상태 | 파일 | 0.3초 폴링 상태열 |
|---|---|---|---|
| 1 | **blocked** | 생성됨 | idle, working |
| 2 | **done** | **없음**(반환 시점에 아직 안 만들어짐) | working, done, working |
| 3 | **blocked** | 생성됨 | working |
| 4 | **blocked** | 생성됨 | done, working, blocked, working |
| 5 | done | 생성됨 | done, working, done |
- 대조(`-s <세션>` 붙임, 세션 `shell allow *`, `--auto` 없음) 4회: **모두 `idle` 반환, 파일 생성됨**.
- 해석(추정): `--auto`는 권한 요청이 생겼다가 즉시 자동 응답되는 짧은 `blocked`를 거치고, herdr `--wait`가 그 `blocked`(또는 이전 턴의 남은 `done`)를 처음 관측한 상태로 반환한다. 이 agent는 완료 상태가 `done`으로 보고되는 점도 달랐다(plugin이 세션 ID를 보고하기 전이거나 `--auto` 경로의 차이일 수 있음, 원인 **확인 못 함**).
- **P1 영향**: `permission: auto`를 `--auto` 플래그로 구현하지 말고 **세션 `permissions`의 `allow *`**(필요하면 `.env` 읽기 ask 등 deny/ask는 유지)로 대체하는 것이 안전하다. 같은 조건의 대조에서 정상 동작.

### E7. `debug agents` 소요 시간과 판별 (실측)
| 조건 | 시간 |
|---|---|
| 서비스 실행 중, 처음(해당 폴더 첫 사용) | **16.6초** (출력 11.7KB) |
| 서비스 실행 중, 두 번째 | **1.8초** (14.3KB — 폴더 설정 반영으로 agent 목록이 늘어 크기가 다름) |
| `--standalone` (캐시 없음) | 15.8초 → 서비스 없이 재측정 시 5.8초 |
| 서비스 꺼짐(자동 기동 포함) | 8.9초 |
| 서버 API `GET /api/agent` (서비스 실행 중) | 빠름(직접 HTTP). 위치 인자 `?location[directory]=…` |
| `opencode models` | 0.77초(서비스 실행 중), `--version` 0.5초 |
- 판별: 배열 요소의 **`mode`** (`primary`/`subagent`)와 **`hidden`**(불리언). primary이면서 `hidden:false`인 것만 선택 가능: 기본 `build`, `plan` + 사용자 정의 primary(`probe2`). `compaction/summary/title`은 `hidden:true`. 1.x의 `HIDDEN_AGENTS` 상수 필요 없음.
- **P1 영향**: 서비스가 떠 있을 때는 `GET /api/agent`(직접 HTTP)가 `debug agents`보다 훨씬 싸다. UI/검증은 서비스 기동 + API, 없으면 `debug agents`(10~20초 timeout 필요, 기존 `AGENTS_TIMEOUT_S=90` 유지).

### E8. 프로젝트 `opencode.json`과 세션 permissions 충돌 — **세션이 이긴다 (실측)**
- 프로젝트 `permission.bash: ask`(= `shell ask`)인데 세션이 `shell * allow`이면 `echo`가 **대화상자 없이 실행**됐다(`p0a.txt`, `ctl1~4.txt`).
- 반대로 프로젝트가 allow이고 세션이 `ask`인 경우는 E4(세션 ask가 대화상자)에서 확인(프로젝트 설정은 ask였으므로 엄밀한 반대 조합은 아님, **확인 못 함**).
- agent 정의(`agent.probe2.model`=GLM-4.7)와 세션 `model`(GLM-4.5-Air)이 다르면 세션 값이 이겼다.

## F. 구현 결과와 P3 live 확인

P1(`oc2.py`, v2.20.0)과 P2(`oc2bridge.py`)로 구현했고, P3에서 실제 환경으로 종합 확인했다(2026-11-30, opencode 2.4.3, herdr 0.9.5).

### F1. 구현 방식 요약
| 영역 | 구현 |
|---|---|
| 버전 분기 | `ocadapter.detect()`의 major==2면 2.x 경로. 1.x 경로는 그대로 |
| 시작(P1) | 서비스 확인/기동(`opencode service start`, `service.json`을 읽어 직접 HTTP, Basic `opencode:<password>`) → `POST /api/session`(location, title, agent, model, permissions) → `PUT …/instructions/entries/hctrl-brief` → `opencode -s <세션 ID>`. 세션 ID는 sessions.json에 저장(agent 식별자이자 재시작 키) |
| 권한(P1) | 세션 permissions: ask/edit/readonly/auto·bypass 매핑. auto·bypass는 `* allow` 뒤에 2.x 기본 보호 규칙(`.env` ask 등)을 다시 붙임(E의 실측: 세션 `* allow`가 기본 규칙을 덮어씀). orchestrator는 끝에 `hctrl auto on*` 계열 ask 4개 |
| 이어가기(P1) | 같은 세션 ID로 재접속하며 권한(PATCH)·brief·agent·모델을 새 설정으로 갱신(실패는 경고) |
| 무인 모드(P2) | 프로젝트별 bridge(`hctrl _oc2-bridge`): 서비스 SSE 구독 → 이 프로젝트 작업 agent 세션의 요청만 → `hctrl _oc-hook`(공통 판단) → REST `once`/`reject`(+message), form `answer`/`DELETE`. `always` 미사용, 404/409는 사람이 먼저 처리한 것으로 기록 |
| bridge 수명 | agent 시작·`hctrl auto on`·watch 60초 점검에서 멱등하게 띄움. flock + pid/proc_start로 프로젝트당 1개, 설치 버전이 바뀌면 교체, 일이 없으면 종료 |
| 보조 | agent 목록(`/api/agent` 또는 `debug agents`), LLM 오류 기록(`<agent>-llm.json`), 진행 감지 화면 마스크(2.x), check/status 문구, UI 권한 선택칸 |

### F2. P3 live 확인 결과
환경: XDG 분리 + PATH 앞 2.4.3 링크 + 버리는 herdr 세션(`hctrl-oc2p3`), orchestrator(claude haiku, `hctrl`은 이 저장소의 개발 소스를 실행하는 shim) + 2.x 작업 agent, 별도 탭에 opencode 2.x orchestrator.

| 항목 | 결과 | 근거 |
|---|---|---|
| orchestrator(claude)가 직접 답하는 경로: bash 승인 | **성공** | agent 요청 → `q0001`(권한) → x-orch가 `hctrl answer q0001 allow`(`answered_by: x-orch`) → bridge `응답 once` → 명령 실행 |
| 같은 경로: 질문 | **성공** | `q0002`(선택) → x-orch가 첫 선택지 `red`로 답 → bridge `응답 답변` → agent 진행 |
| `answer` 모드 | **성공** | 권한 요청은 질문이 만들어지지 않고 화면 승인 창이 남음(사람이 Enter로 Allow once → 실행), 질문은 `hctrl pending`에 올라옴 |
| 무인 모드 off | **성공** | 요청이 화면에 남고 `hctrl pending` 없음, bridge 로그 줄 수 변화 없음 |
| flow(`hctrl run`) | **성공** | 2.x 작업 agent 한 단계, 6초, 결과 파일 `flow ok` |
| 서비스 재시작(`service stop/start`) 뒤 재접속 | **성공** | 로그 `스트림 끊김 … 503`(서비스 기동 중) 한 번 뒤 재접속, 이후 승인 요청이 `q0004`로 처리됨. TUI도 서비스 재시작 뒤 계속 동작 |
| bridge 교체 | **성공** | 기록된 버전을 바꾼 뒤 `ensure_bridge` → 이전 프로세스 종료(`bridge 끝`) 뒤 새 프로세스 시작, 이전 pid는 사라짐 |
| 2.x orchestrator의 `hctrl auto on` 확인창 | **성공** | opencode orchestrator가 `hctrl auto on approve --for 1h`를 실행하자 `△ Permission required`가 뜸(권한 `edit`/`readonly` 계열 세션의 ask 규칙). Esc로 거부, 무인 모드는 켜지지 않음 |
| LLM 오류 이벤트의 실제 payload | **성공(인증 오류)** | 격리 DB에 잘못된 키를 활성화하고 요청 → `session.step.failed`·`session.execution.failed`의 `error`가 `{"type":"provider.auth","message":"token expired or incorrect","status":401,"response":{"body":…}}`. bridge가 `{"type":"error","name":"provider.auth","statusCode":401}`로 기록하고 `OpenCodeV2.llm_status`가 `("auth", "provider.auth 401 token expired or incorrect")`로 해석. 사용자 Esc 중단은 `{"type":"aborted","message":"Step interrupted"}`로 기록되고 `llm_status`는 None |

### F3. live에서 알게 된 것
- **LLM 오류가 난 2.x agent는 herdr에서 `blocked`로 보인다**(오류 후 `agent get`이 blocked, `herdr agent prompt`가 `agent_blocked`로 거부). herdr의 TUI plugin이 세션 오류를 blocked로 취급하기 때문으로 보이며(plugin 소스: `session.error` → blocked), 1.x용 plugin과 같은 로직이다. hctrl은 이를 승인 대기와 구분하지 못한다. 다음 턴이 시작되면(화면에서 입력) 풀리는지는 확인하지 못했다.
- 존재하지 않는 모델로 전환하면 서버 이벤트 없이 TUI가 `(unavailable)`로 표시만 한다(오류 이벤트로 잡히지 않음).
- 서비스 재시작 직후 이벤트 스트림 접속은 `503`을 한 번 받는다(백오프 1초로 해결).
- `session.execution.failed`와 `session.step.failed`가 거의 동시에 둘 다 와서 기록이 두 줄 생긴다(해석에는 영향 없음).
- 인증 파일(`auth.json`)을 바꿔도 이미 가져온 자격 증명(DB의 `credential`)은 바뀌지 않는다. 오류를 일으키려면 `POST /api/credential`(`value: {"type":"key","key":…}`, `activate`)로 새 자격 증명을 활성화해야 한다.
- 새 hctrl 소스를 쓰는 orchestrator 창을 만들려면 PATH 앞에 `hctrl` shim이 있는 환경에서 herdr 서버를 띄우면 된다(pane이 서버의 환경을 물려받음).

### F4. 확인 못 한 것
- LLM 오류가 아닌 429/5xx(재시도 가능) 이벤트 실물, `session.retry.scheduled`의 실제 발생(스키마 기준으로만 기록).
- opencode orchestrator가 `auto`/`bypass` 권한일 때 ask 규칙이 살아 있는지 live(P0의 `* allow` + 뒤의 ask 규칙 실측과 단위 테스트로만 확인; 이 경우 hctrl은 `hctrl auto on`을 거부).
- `hctrl auto on` 확인창을 사용자가 허용했을 때의 전체 흐름(허용하면 무인 모드가 켜짐은 1.x와 같은 코드).
- 다중 선택 질문과 질문 거절(`DELETE form`)의 bridge 경유 live(REST는 E5에서, bridge 로직은 단위 테스트로 확인).
- 서비스가 비정상 종료되어 `service.json`이 남은 경우(재시작으로 복구하는 코드는 단위 테스트만).
- 2.4.3 이외 버전.

## G. LLM 오류와 herdr `blocked` (실측과 구현)

분리 환경(XDG 분리, 버리는 herdr 세션, 임시 프로젝트)에서 가짜 LLM 서버(`openai-compatible` provider, 요청마다 401/429/500/503을 고르게 함)를 붙여 1.19.4와 2.4.3을 각각 측정했다. herdr의 opencode TUI plugin(`herdr-tui-session.js`)은 분리 환경의 `XDG_CONFIG_HOME`에 복사해 썼다(plugin이 없으면 화면 감지라 `blocked`가 나오지 않는다).

### G1. 실측 결과
| 항목 | 1.x (1.19.4) | 2.x (2.4.3) |
|---|---|---|
| 401 직후 herdr 상태 | `working`(~1초) → `done`. **오류 순간에만 `blocked`**: `herdr agent prompt --wait`가 `blocked`를 돌려주는 경우가 8번 중 2번(빠른 폴링 20ms에도 `blocked`는 보이지 않음) | `working` → **`blocked`가 계속 유지**(3분 넘게 확인, 시간 제한 없음). 다음 입력이 들어올 때까지 그대로 |
| 5xx(500/503) | opencode 자체 재시도 5번(약 75초, `retry` 기록 5건) 뒤 `session.error` → `done` | 자체 재시도 약 10회(약 85초) 동안 `working`, 포기하면 `blocked`. 최종 오류는 `isRetryable: false`, `statusCode: 500`(hctrl은 5xx를 재개 대상으로 봄) |
| 열린 권한/질문 | 없음(plugin에는 기록 없음, 화면에 대화상자 없음) | 없음: `GET /api/session/<id>/permission`, `/form` 모두 `{"data":[]}`. 세션 `GET`의 `outcome`이 **`failed`**(정상 턴 뒤에는 `succeeded`) |
| `herdr agent prompt` | `done`이면 정상 전달. `--wait`가 `blocked`를 돌려준 직후에도 곧 `done`이라 다음 prompt는 받음 | **`agent_blocked`로 거부** |
| 재개 방법 | 일반 `agent prompt` | ① `herdr pane send-text <pane> "<글자>"` + `pane send-keys <pane> Enter` → 1~2초 안에 `working` → 턴 종료(`blocked` 해제, 성공). ② 서비스 `POST /api/session/<id>/prompt {"text":…}`도 동작(`blocked` → `working` → `done`, `outcome: succeeded`) |
| 오류 기록(`<agent>-llm.json`) | plugin이 `retry`/`error` 기록, ts는 오류 시각(지시 시각 이후) | bridge가 `error`(`provider.internal 500` 등)를 같은 파일에 기록. `session.execution.failed`와 `session.step.failed`로 두 줄 |
| 화면 | `┃ fake 401` 오류 줄 + `Build · m` | `Error: fake 401` + `Build · m · 457ms` |

### G2. 구현 (코드)
- 판정(`ocadapter.llm_blocked`, 1.x·2.x 공통): agent가 `blocked`이고, 이번 지시 이후(`sent_at`) LLM 오류 기록이 있고, 열린 요청이 없으면 "LLM 오류로 멈춤". 열린 요청의 판단은 1.x는 훅 질문 + 화면(`Allow once`, `Permission required`, `esc dismiss`), 2.x는 서비스의 권한·질문 목록(+ 세션 `outcome == "failed"`). 서비스에 닿지 않는 등 확실하지 않으면 판정하지 않고 기존 동작(승인 대기)을 유지한다.
- runner: `blocked`를 만나는 경로(`_finish_turn`의 첫 `blocked`, `_await_hook` 대기 중 3초마다 재판정, 무인 모드 off, `hctrl resume`의 `_settle_after_interrupt`)에서 위 판정이면 기존 `_llm_recover`(고정 간격 `llm_retry_interval`, 연속 `llm_retry_max`, 인증 오류 즉시 실패, 총 상한)로 처리한다. 대기하는 동안 `blocked`는 "누가 다시 시작함"으로 보지 않는다(3초마다 재판정해서 다른 요청이 생겼을 때만 중단).
- 재개 지시: `herdr agent prompt`가 `agent_blocked`로 거부하면 `pane send-text` + `Enter`로 입력하고, `blocked`를 벗어나거나 더 새로운 오류 기록이 생길 때까지(`HC_TYPE_WAIT_S`, 기본 20초) 기다린 뒤 일반 prompt처럼 턴 종료를 기다린다. 반응이 없으면 `failed`.
- `hctrl status`: 이 경우 `blocked (LLM 오류)`로 표시, 단계가 시작될 때 이미 이 상태면 (v2.21.2부터) 재개 간격 없이 지시를 바로 입력해 보냅니다(인증 오류만 "LLM 오류로 멈춰 있습니다"로 멈춤). 자세한 것은 H.

### G3. live 확인 (개발 소스로 `hctrl run`)
- 2.x: 오류로 `blocked`인 agent에 `hctrl status`가 `blocked (LLM 오류)`, `hctrl run`은 시작 때 "LLM 오류로 멈춰 있습니다" 보고. 503 오류로 막힌 단계는 `llm_retry` 2건을 남기고 입력으로 재개됨(화면에 `[hctrl] LLM 오류로 중단됐습니다…` 입력, 가짜 LLM은 파일을 쓰지 못해 결과는 `failed`). 401은 2초 만에 "LLM 인증 오류" `failed`. 같은 상태에서 `POST …/permission`으로 열린 권한을 만들자 `hctrl status`가 그냥 `blocked`, `hctrl run`은 "승인 대기 중입니다".
- 1.x(무인 모드 off): 401 단계를 10번씩 돌려 이전 소스는 4번 "승인 대기 중입니다"(거짓 `blocked`), 새 소스는 8번 모두 "LLM 인증 오류".
- 확인 못 함: 재개 입력이 모델의 응답을 만들어 결과 파일까지 쓰는 완전한 성공(가짜 LLM은 도구를 호출하지 못함, 단위 테스트로 확인), 429 실물(5xx와 같은 재시도 경로로 가정), 1.x에서 `blocked`가 계속 유지되는 경우(관찰되지 않음).



## H. 일이 끝났는데 `blocked`로 남은 agent (열린 요청 없음)

분리 환경(G와 같음)에 도구 호출을 지원하는 가짜 LLM(요청 큐: 도구 호출, 텍스트, 401/400, 스트림 끊김, 지연)을 붙여 측정했다.

### H1. 후보별 재현 여부 (herdr 상태는 20ms 간격 폴링 + `herdr agent explain`)
| 후보 | 1.x (1.19.4) | 2.x (2.4.3) |
|---|---|---|
| 사람이 권한 대화상자에 Allow once | `blocked` → `working` → `done`. 남지 않음 | (G, 승인 흐름은 기존 live) |
| 사람이 Reject (+ 이유 입력 상자 Enter) | `blocked` → `working` → `done`. 이유 입력 상자 화면에는 `Reject permission … esc cancel`이 나옴(대화상자 표시 목록에 추가) | — |
| 권한/질문 대화상자에서 Esc | 질문·부모 권한: `blocked` → `done`. 하위 세션 권한: Esc는 무시되고 `blocked` 유지(대화상자가 계속 열려 있으므로 실제 대기) | — |
| 하위 에이전트(task 도구)의 권한 Allow / Reject | 부모 `blocked` → … → `done`. 남지 않음 | — |
| 하위 에이전트의 LLM 401 | 부모는 `done`, 기록에 `error 401`. 남지 않음 | — |
| 무인 모드 approve에서 hctrl plugin이 권한에 답함 | 남지 않음(`permission.replied`가 와서 풀림) | — |
| 도구 실행 중 Esc 중단 | `done`. 기록에 `MessageAbortedError`(재개 대상 아님) | — |
| 스트림 중간 끊김 | opencode가 재시도해 `done`(`retry` 기록) | — |
| LLM 401 | 오류 순간만 `blocked` (G) | `blocked` 유지, 기록 있음 (G) |
| **LLM 400(재개 대상 아닌 오류)** | (1.x는 401과 같이 순간만 `blocked`) | **`blocked`가 다음 입력까지 유지**. 기록은 있으나 `isRetryable:false`, 상태 400이라 LLM 재개 정책의 대상이 아님 → 이전 hctrl은 "승인 대기"로 멈췄다. 세션 `outcome`은 `failed`, 권한·질문 목록은 비어 있음 |
| 사용자 환경의 1.x "끝났는데 `blocked` 유지" | **재현 못 함.** 위 후보들은 모두 정상적으로 풀렸다. 1.x TUI plugin 코드상 남을 수 있는 경로: `session.error`가 `idle` 뒤에 도착, 응답 없이 남은 요청(abort 뒤 서버에 남은 permission 목록) | — |

원인 정리: 2.x는 재개 대상이 아닌 LLM 오류(400 등)가 실제로 `blocked`로 남는 것을 재현했다. 1.x는 재현하지 못했으므로, 원인이 무엇이든 "열린 요청이 없는데 `blocked`"를 상태로 판정해 다루는 방식을 택했다(원인에 의존하지 않음). 1.x의 stale `blocked`는 `herdr pane report-agent`로 만든 모의 상태에서만 확인했다(`agent prompt`가 `agent_blocked`로 거부되고, 창 입력은 정상 전달됨. 모의 보고의 `seq`가 plugin보다 커서 plugin의 이후 보고가 무시되므로 풀림까지는 볼 수 없었다).

### H2. 창 입력으로 보내는 지시
- 여러 줄 텍스트(`send-text`)는 1.x·2.x 모두 줄바꿈이 입력란에 그대로 들어가고(Enter로 제출되지 않음), `Enter` 한 번으로 하나의 메시지로 전달된다. 모델 쪽 저장 텍스트가 `line one\nline two\n\nline four [hctrl] x`로 원문 그대로임을 1.x DB와 2.x 서비스 메시지 목록에서 확인. 그래서 지시 본문을 파일로 옮기지 않는다.
- 2.x에서 400으로 `blocked`가 된 agent에 위 입력 → 1~2초 안에 `working` → 끝나면 `done`(blocked 해제).

### H3. 판정 (`ocadapter.stale_blocked`)
열린 요청 없음(`open_request`가 False) **그리고** 입력 화면에 있음.
- 1.x: hook 질문 없음, 화면에 대화상자 표시(`Allow once|Allow always|Permission required|esc dismiss|Reject permission|esc cancel`) 없음, 화면 아래 `ctrl+p commands` 푸터 있음(대화상자가 열려 있으면 푸터가 사라짐: 권한 대화상자·질문 대화상자 모두 실측).
- 2.x: 서비스의 permission·form 목록이 비어 있고 세션 `time.idle >= time.busy`(실측: 실행 중 `busy > idle`, 끝난 뒤 `idle >= busy`, 성공·실패 모두).
- 러너는 이 판정이 `HC_STALE_BLOCKED_S`(기본 6초) 동안 계속 참일 때만 stale로 본다(1.x 오류 순간처럼 잠깐 지나가는 `blocked` 제외). 하나라도 알 수 없으면(서비스 무응답, 푸터 없음) 승인 대기.

### H4. 동작
- 단계 시작(`hctrl run`/`resume`/`send` 모두 같은 runner): stale 또는 LLM 오류(재개 대상)면 기다림 없이 지시를 창에 입력. 인증 오류(401/403)만 멈춤.
- 단계 중(`_finish_turn`, `_await_hook` 3초마다 재판정): 결과 파일이 있으면 성공, 없으면 `[hctrl] 입력이 멈춰 있었습니다. 이어서 …`를 입력(최대 3회, 이후 `failed`: "열린 요청 없이 blocked가 반복").
- `hctrl status`: `blocked (멈춤: 열린 요청 없음)`.

### H5. live 확인 (개발 소스, 2.x)
- 400으로 `blocked`가 된 agent: `hctrl status` = `blocked (멈춤: 열린 요청 없음)`. `hctrl send o1 "<여러 줄>"` → 지시가 창 입력으로 전달, 모델이 shell 도구로 결과 파일을 쓰고(권한은 사람이 Allow once) 작업 `done`.
- 확인 못 함: 1.x에서 stale `blocked`가 실제로 풀리는 것(재현 못 함, 위), 사용자 환경.

## I. 2.4.6: herdr 복원과 재부팅 (실측)

측정일: 2026-12-08~09. 환경: herdr 0.9.5, opencode **2.4.6** (`~/.local/opt/opencode2-path/opencode`), hctrl 2.29.0(저장소 소스), WSL2.
코드(`src/`)는 수정하지 않았다.

### I0. 방법과 안전 조치
- `env -i`에 `HOME`, `XDG_CONFIG/DATA/STATE/CACHE_HOME`을 scratch로 분리, 버리는 herdr 세션 `hctrl-oc2r`, LLM은 `scripts/fake_llm.py`를 scratch에서 확장(받은 요청의 모델·system 표시 기록, 429, 셸·질문 도구 호출).
- herdr 2.x 연동은 `herdr integration install opencode`를 분리 `HOME`에서 실행(`$HOME/.config`를 쓴다. `XDG_CONFIG_HOME`만 분리하면 안 된다).
- **hctrl의 상태 폴더는 `HOME`·`XDG_*`를 따르지 않는다**(`project.state_home`, 의도된 설계). 첫 시도는 실제 `~/.local/state/herdr_ctl/`에
  프로젝트 폴더, `panes.json` 2행, 버전 캐시를 남겨 지웠다. 이후에는 격리 `PYTHONPATH`의 `sitecustomize.py`로 `STATE_HOME_OVERRIDE`를 걸었다.
- 끝난 뒤 분리 서비스·herdr 세션·bridge·watch·가짜 LLM을 모두 종료. 전역 `~/.config/opencode`, `~/.local/{state,share}/opencode`, `~/.config/herdr`의 파일 목록(크기·mtime)은 전후가 같았다.
- 구성: opencode orchestrator(모델 `m2`) + opencode 작업 agent(모델 `m`, `permission: ask`), 무인 모드 `approve`, `llm_retry_interval: 10s`.

### I1. herdr 서버만 죽었다 다시 뜬 경우 (서비스는 살아 있음)
| 항목 | 결과 |
|---|---|
| 복원 명령 | **`opencode --session <id>`** (hctrl이 시작할 때 쓴 `-s <id>`의 긴 형태). 같은 대화에 붙는다 |
| 역할·권한·모델 | **유지**(서비스의 대화에 저장). 복원 뒤 LLM 요청에 역할 표시, 설정한 모델, 권한 요청이 그대로 |
| 지시를 한 번도 안 받은 새 대화 | 역시 `--session <id>`로 복원 |
| bridge | 살아남아 권한 요청에 계속 답함 |
| `hctrl watch` | **되살아나지 않는다**(`_hc` 창은 쉘). `hctrl up`(agent는 "이미 실행 중")이 다시 띄움 |

### I2. 재부팅 모사 (herdr 서버·서비스·bridge·watch·TUI 전부 `kill -9`)
| 항목 | 결과 |
|---|---|
| 서비스 | 복원된 TUI가 **자동으로 다시 띄움**. 남아 있던 `service.json`은 새 PID로 갱신. 포트 49374 그대로 |
| 비밀번호 | **바뀌지 않음**(`$XDG_CONFIG_HOME/opencode/service.json`에 저장) |
| 대화 데이터 | 대화, 권한, 모델, agent, 지시 항목 모두 유지 |
| bridge·watch | 없음. `hctrl up` 뒤 **3초 안에** bridge가 접속하고, 꺼진 동안 열려 있던 권한 요청도 처리 |
| LLM 오류 → 자동 재개 (`hctrl up` 뒤) | **동작**: 429를 opencode가 11번 시도(약 82초) → `retry`·`error` 기록 → herdr `blocked` → hctrl이 재개 지시 입력 → `done` 기록 |
| **응답 중에 전부 죽은 턴** | **2.4.6이 서비스 재기동 때 스스로 이어 간다**: 합성 메시지 `The server restarted while you were working. Continue from where you left off without repeating co…`가 LLM에 간다 |
| **bridge가 없는 동안 난 LLM 오류** | **기록되지 않고, `hctrl up` 뒤에도 재개되지 않는다**(90초 관찰, orchestrator는 `blocked`). `hctrl status`의 `blocked (LLM 오류)`는 이전의 옛 기록에서 나온 것 |

- 위 상태는 서비스에서 알 수 있다: `GET /api/session/<id>`의 `outcome: "failed"`, 메시지 목록의 마지막 `{type:"idle", outcome:"failed", error:{type, message, status}, time.created}`.

### I3. 2.4.3 → 2.4.6
확인한 범위에서 hctrl이 의존하는 동작의 **차이는 없었다**.
- `service start/stop`, `service.json`(`id, version, url, pid, password`), Basic 인증, `GET /api/info`
- `POST /api/session`(permissions, model, location), `PATCH` 권한, 모델 전환, `PUT/GET …/instructions/entries`, `-s <id>` (`hctrl restart`의 대화 유지 포함)
- 이벤트: `session.execution.succeeded/failed/interrupted`, `session.step.failed`, `session.retry.scheduled`, `permission.asked`, `form.created`(bridge 기록·응답으로 확인)
- 권한 `once` 응답, 질문 form 답변, `GET /api/session/<id>/message`, `debug agents`
- 429의 최종 `session.execution.failed`는 재시도 가능 표시가 없지만 상태 코드 429로 재개 대상이 된다. 429 실물 경로는 이번에 처음 확인.

### I4. 그 밖에 관찰한 것
- **Esc로 중단하면 원래 지시가 입력창에 되돌아온다.** 그 뒤 hctrl 알림(`[hctrl] 'o1'가 … 다시 시작됐습니다`)이 `agent prompt`로 들어가 **중단했던 지시와 합쳐져 다시 실행됐다**(1회, LLM 요청 본문으로 확인).
- 첫 측정 시도 1회에서 `hctrl up` 직후 **orchestrator의 대화가 서비스에서 사라졌다**(TUI는 새 대화를 만들어 기본 agent·모델로 응답, 역할·권한 없음). 그때 서비스는 hctrl이 띄운 것이 아니라 TUI가 다시 띄운 것이었다. 데이터를 비운 첫 설치 상태 3회를 포함해 이후 **재현하지 못했다**(원인 확인 못 함).
- 2.x 서비스는 XDG와 무관하게 `/tmp/opencode`를 임시 경로로 보고한다(이번 측정에서 내용 변화는 없었다).

### I5. 확인 못 한 것
- 실제 WSL/OS 재부팅(프로세스 `kill -9`로만 모사). 실제 LLM provider. herdr 클라이언트를 붙인 상태의 복원(headless 서버만).
- 설정 `args`를 준 2.x agent의 복원(herdr 명령에는 `--session`만 있어 빠질 것으로 보임, 추정).
- 서버 재기동 자동 이어가기가 권한 대기 중이던 턴에서 어떻게 되는지.

### I6. 수정 뒤 확인 (2026-12-09, 같은 격리 환경, 실측)
- **bridge가 없던 동안의 실패**: bridge가 접속할 때 `outcome: failed`인 대화의 마지막 `idle` 메시지를 읽어 실패 시각으로 기록한다. 429 → `hctrl up` → 기록 → 자동 재개 → `done`.
- **입력창의 글**: `orchresume.input_has_text("opencode", …)`는 2.4.6 화면에서 빈 입력창이면 거짓, Esc 뒤에는 참. `hctrl ask`는 거절, 재시작 알림은 보내지 않음, 글이 있는 agent의 `hctrl restart`는 Ctrl+C로 종료. 어느 경우도 멈춘 지시가 다시 LLM에 가지 않았다.
