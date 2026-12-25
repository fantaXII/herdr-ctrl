# `docs/hctrl_loop_v02.md` 설계 검토 리뷰

검토 대상: [`docs/hctrl_loop_v02.md`](hctrl_loop_v02.md) (작성일 2026-12-12, 개정일 2026-12-25)
리뷰 작성일: 2026-12-25
기준 커밋: `4fc7982` (`v2.39.0`)
경로 기준: 따로 적지 않으면 `src/herdr_ctl/` 아래다.

> 이 문서는 원본 설계 문서를 수정하지 않고, 현재 저장소 코드(`4fc7982`)와 대조해 발견한 설계 결함, 사실 오류, 수정 범위 누락, 추가 검토·실측 필요 항목을 정리한 별도 리뷰 문서다.

---

## 1. 총평 및 요약

### 총평

- `orch_turn`을 기존 `QUESTION`의 일시정지·재개(코루틴) 패턴으로 풀어 자기 지시 데드락을 피하는 설계, `readonly` orchestrator에서도 승인 창 없이 동작하도록 `hctrl verdict`·`hctrl diff`·`hctrl task` 명령을 두는 방향, 무인 모드에서 사전에 사용자가 `task.md`를 승인하게 하는 원칙은 현재 `herdr-ctrl`의 아키텍처·보안 경계와 잘 맞는다.
- 원본 문서의 코드 근거(`파일:줄`) 인용 대부분은 `4fc7982` 기준으로 정확하다.
- 다만 실제 구현에 들어가기 전에 반드시 확정·보완해야 할 **Blocker 5건**, **Major 7건**, **Minor 4건**이 확인되었다. 특히 **신뢰 경계(`project.secure_dir` 미사용)**, **런타임 상태 머신 충돌(잠금·`stop()`·`wait()` 레이스 컨디션)**, **`set_test_command`의 패턴 판별 불능**, **`hctrl diff`의 dirty tree·`.herdr-flow/work/` 오염·출력 잘림 판별 불가**가 핵심 리스크다.
- 또한 orchestrator의 `llm_context_restart` 지원 여부에 대한 **사실 오류 1건**(§3.2)과 `templates.py`/`ui_page.html`/`tabrename.py`/`ctxlimit.py`/`orchestrator.py` 등의 **수정 범위 누락**이 발견되었다.

### 심각도별 요약

| ID | 심각도 | 영역 | 핵심 문제 | 원본 절 |
|---|---|---|---|---|
| **B1** | Blocker | 무인 `task.md` 승인 | 승인 UX·신뢰 경계(`secure_dir`)·1회 소비/재실행 방지·시작 기본 모드 규칙 부재 | §4.6, §7 |
| **B2** | Blocker | `orch_turn` 신뢰 경계 | `step-N.md`를 거쳐 기존 `_judge`를 타면 작업 agent의 PASS 위조 가능 | §4.3 |
| **B3** | Blocker | 런타임 상태 머신 | `orch_turn` 대기 중 orchestrator 잠금 데드락, `stop()` 강제 인터럽트, `verdict` 직후 `wait()` 레이스, exit code 미정 | §4.3, §4.4, §6 |
| **B4** | Blocker | `set_test_command` | `dev-team`(대체)과 `debug`/`review`(유지+삽입)를 flow 구조만으로 구별 불가, 기존 prompt 상수 하위 호환 필요 | §5.3, §5.5, §5.7, §6 |
| **B5** | Blocker | `hctrl diff` | dirty tree 혼입, `.herdr-flow/work/` untracked 오염, 셸 도구 truncation 감지 불가, 변경 엣지 케이스 미정의 | §4.3 |
| **M1** | Major | 사실 오류 / `orchctx` | orchestrator는 이미 `llm_context_restart` 대상임(`orchctx.py`). 재시작 연동 위치 누락 | §3.2, §6 |
| **M2** | Major | `config.py` 검증 | orchestrator 단계의 마지막 위치·단일성·동일 탭·자기 `fail_to`·비-loop 허용 여부 누락 | §4.2 |
| **M3** | Major | 수정 위치 누락 | `templates.py:parse_import`, `ui_page.html`, `tabrename.py`, `ctxlimit.py`, `loopcmd.py`, `runner.py`, `orchestrator.py:guard` 누락 | §4.2, §4.4, §6 |
| **M4** | Major | 재지시·예산·수명주기 | `orch_job_span` 왜곡, 예산/`flood_guard`, 한 턴 내 거부 3회 카운트, `draft_in_pane`, `idle` 유예, `resume`, `auto off` 미정의 | §4.3, §4.4, §6 |
| **M5** | Major | `hctrl task` 명세 | actor 권한 차단, 긴 인자/특수문자 처리, `--add` 시맨틱, custom `cwd` 경로 불일치 위험 | §7 |
| **M6** | Major | 팀별 flow 엣지 케이스 | `debug` 재현 불가 탈출구, `design-review` 1회차 불필요 턴·앞 단계 결과 전달·초안 diff, `SAFETY_NOTE` 충돌 | §5.3~§5.7 |
| **M7** | Major | 회차 예산·비용 | `rounds: 5` 공유와 `orch★` FAIL 시 `fail_to: coder` 고정으로 인한 턴 낭비 | §5.1, §5.3 |
| **m1** | Minor | 문서 일관성 | `checker`/`verifier`의 `sonnet` 변경이 표에서는 확정처럼, 본문/§11에서는 미정으로 기술됨 | §5.2, §5.4, §5.5, §11 |
| **m2** | Minor | 제외 규칙 구체화 | 자동 생성 파일 기본 패턴과 커스터마이즈 여부 미정 | §4.3, §11 |
| **m3** | Minor | 마이그레이션 공백 | 3단계 완료 시점에 기존 탭에 `orch★`를 붙일 자동 경로 없음 | §5.2, §9 |
| **m4** | Minor | CLI 문법 표기 | 반복 가능한 옵션(`--scope`, `--ref`, `--decision`, `--rejected`, `--note`) 표기 불일치 | §7 |

---

## 2. Blocker — 구현 전 반드시 해결해야 할 설계 결함

### B1. 무인 모드 `task.md` 사전 승인의 UX·신뢰 경계·수명주기 명세 부재 (§4.6, §7)

원본 문서는 "무인을 켜기 전에 사용자가 `task.md`를 승인하고, 승인된 작업만 loop로 시작한다"고 **결정**했지만, 구현에 필요한 핵심 규격이 비어 있다.

1. **승인 UX가 전혀 정의되어 있지 않다**
   - CLI 명령(예: `hctrl task approve <탭>`), UI 버튼, 또는 `hctrl auto on` 실행 시점의 확인/승인 연계 중 어떤 경로를 제공할지 결정되어 있지 않다.
2. **신뢰 경계(`project.secure_dir`)와 actor 차단 규칙**
   - `.herdr-flow/` 아래 파일은 `edit`/`auto` 권한의 작업 agent가 자유롭게 수정할 수 있다(`project.py:100-104`, `orchestrator.py:39-40`). 따라서 승인 기록(승인한 `task.md` 해시, 상태, 시각, 승인자)은 반드시 **`project.secure_dir`**에 저장해야 한다.
   - `readonly` orchestrator는 `Bash(hctrl:*)` / `command(hctrl)` / `hctrl *`가 미리 허용되어 있다(`config.py:866`, `agy.py:25`, `oc2.py:180`). 승인 명령은 `current_actor(ctx).kind != "user"`이면 무조건 거부해야 하며, 필요하면 `hctrl auto on`과 동급의 우회 방지 검토(`cli.py:1071-1094`)를 적용해야 한다.
3. **1회 소비(consumed)·재실행·만료 규칙 부재**
   - §4.6은 "탭마다 작업 하나, 끝나면 멈춘다"고 정했으나, `task.md` 해시 일치만 검사하면 loop가 종료된 뒤 orchestrator가 **같은 승인된 `task.md`로 `hctrl loop`를 반복 재시작**할 수 있다.
   - 아래 수명주기를 구현 전에 확정해야 한다.
     - loop가 시작(또는 종료)될 때 승인이 **소비(consumed)** 되는지 여부
     - `hctrl auto off` 또는 무인 구간 종료 시 승인 상태를 유지할지 만료시킬지
     - 회차 초과 후 `hctrl loop --continue` 실행 시(`task.md`가 그대로일 때 / 바뀌었을 때) 재승인이 필요한지
     - 런타임 `hctrl auto on` 구간뿐 아니라 `config.yaml`의 **시작 기본 모드**(`unattended: questions|approve`, `unattended.py:358`)에서도 동일하게 사전 승인을 요구할지

### B2. `orch_turn` 판정·열람 기록의 신뢰 경계 및 `_judge` 위조 위험 (§4.3)

- §4.3 구현 메모는 "hctrl이 받은 답으로 그 단계의 결과 파일(마지막 줄 `판정:`)을 만들면 기존 `_judge`(`runner.py:508-546`)를 그대로 쓸 수 있다(**추정**)"고 적었다.
- 그러나 결과 파일 경로 `.herdr-flow/runs/<id>/round-N/step-N.md`는 `edit`/`auto` 작업 agent가 수정 가능한 위치다(`project.py:100-104`, `orchestrator.py:39-40`).
- 만약 `_judge`가 여전히 `parse_verdict(Path(step["out"]).read_text())`로 판정을 읽는다면, 작업 agent가 다음 단계 결과 파일에 미리 `판정: PASS`를 써 넣거나 열람 기록을 변조해 관문을 우회할 수 있다.
- **권고**:
  - `orch_turn`의 공식 판정(`PASS`/`FAIL`, 의견, 시각, `by`)과 `hctrl diff` 열람 기록(파일별 해시·페이지 열람 여부)은 **`project.secure_dir`**에 저장한다.
  - `_judge`는 `orch_turn` 단계에서 결과 파일 텍스트(`parse_verdict`)를 읽지 않고 `secure_dir`에 기록된 공식 판정만 신뢰해야 한다. `step-N.md`는 사람이 읽는 사본·요약 용도로만 기록한다.

### B3. `orch_turn`과 런타임 상태 머신 충돌 — 잠금, `stop()`, `wait()` 레이스 (§4.3, §4.4, §6)

`orch_turn`은 기존 일반 `_agent_step`과 달리 **orchestrator가 다른 hctrl 명령과 자기 대화를 병행하며 응답하는 대기 상태**다. 현재 `runner.py` 구조를 그대로 타면 다음 네 가지 충돌이 발생한다.

1. **orchestrator 잠금(Lock) 데드락**
   - 일반 `_agent_step`은 시작 시 `self._lock(name)`을 잡는다(`runner.py:648`).
   - `orch_turn` 대기 중에도 orchestrator에 잠금을 유지하면, 대기 도중 context 한도를 넘겼을 때 `orchctx.py:113-115`의 `watch.restart()`가 `LockBusy`를 맞아 재시작하지 못하고 영구 교착된다.
   - `orch_turn` 대기 중에는 orchestrator 잠금을 잡지 않아야 한다.
2. **`stop()`의 강제 인터럽트**
   - `runner.py:2167-2172`는 현재 단계가 `agent`이고 상태가 `running`/`question`이면 `_interrupt(ctx, cur["agent"])`를 호출해 `Esc`(opencode는 `Esc`×2 + `Ctrl+C`)를 보낸다.
   - `orch_turn` 대기 중 사용자가 `hctrl stop`을 실행했을 때, 사용자와 다른 대화 중이거나 입력창에 작성 중인 글이 있는 orchestrator에게 인터럽트 키를 보내지 않도록 예외 처리가 필요하다.
3. **`verdict` 직후 `hctrl wait` 레이스 컨디션**
   - orchestrator가 `hctrl verdict <run-id> fail "..."`를 호출한 직후 곧바로 `hctrl wait <run-id>`를 호출하면, worker가 아직 폴링 주기 전에 `run.json`을 갱신하지 못해 상태가 여전히 `orch_turn`일 수 있다.
   - 현재 `runner.py:2107-2113`의 `_question_pending()`과 동일한 역할의 `_verdict_pending()` 검사가 없으면 `hctrl wait`가 즉시 다시 "검토 대기"로 반환되는 무한 루프가 생긴다.
4. **`hctrl wait`의 exit code 및 호출자별 동작 미정**
   - `hctrl wait`가 `orch_turn`으로 반환할 때 `QUESTION`과 같은 exit code `3`(`cli.py:1007-1017`)을 공유할지, 별도 exit code를 둘지 정해야 한다.
   - **사용자가 터미널에서 `hctrl wait <run-id>`를 실행**한 경우, `orch_turn`에서 즉시 반환할지 아니면 orchestrator가 처리할 때까지 계속 대기할지(포그라운드 `hctrl loop` 포함) 명시해야 한다.

### B4. `set_test_command`가 대체(dev) vs 유지+삽입(debug/review)을 구별할 기준 부재 (§5.3, §5.5, §5.7, §6)

- 원본 문서는 팀별 테스트 명령 등록 방식을 서로 다르게 정의한다.
  - **`dev-team` (§5.3)**: `coder → tester★ → orch★`에서 `tester`의 `fail_to`를 제거하고 **뒤에** `build★`를 추가하며 `tester` prompt를 바꾼다 (`coder → tester → build★ → orch★`).
  - **`debug-team` (§5.5) / `review-team` (§5.7)**: `verifier★` / `reviewer★`의 `fail_to`를 **유지한 채 앞에** 쉘 판정을 끼워 넣는다 (`... → test★ → verifier★ → orch★`, `fixer → test★ → reviewer★ → orch★`).
- 그러나 `loopgen.py:120-175`의 `set_test_command(data, name, command)`는 `flow` dict 구조만 입력받는다. 위 두 패턴 모두 "`agent★ → orch★`" 모양이라 구조만으로는 "agent 판정을 대체하고 뒤에 넣을지", "agent 판정을 유지하고 앞에 넣을지"를 판별할 수 없다.
- **권고**: 명시적 모드/옵션(또는 flow 메타데이터)을 두거나, 모든 팀의 테스트 명령 등록 규칙을 일관되게 통일하는 설계를 먼저 확정해야 한다.
- **하위 호환**: `dev-team`의 `tester` prompt 상수(`loopgen.py:24-27, 176-189`)를 §5.3의 새 문구로 바꿀 때, v1 `dev-team`으로 이미 만들어진 기존 탭에서 테스트 명령 등록/해제가 깨지지 않도록 구버전 상수 쌍을 함께 인식하는 호환 처리가 필요하다.

### B5. `hctrl diff`의 기준점·`.herdr-flow/work/` 오염·분할 출력의 기술적 결함 (§4.3)

1. **Dirty tree 혼입과 스냅샷 방식 미정의**
   - 시작 시점에 `HEAD` 커밋만 기록하면, loop 시작 전부터 존재하던 uncommitted 변경까지 모두 `hctrl diff`에 섞여 관계없는 파일까지 열람해야 PASS할 수 있게 된다.
   - 실제 작업 폴더나 git 인덱스를 건드리지 않고 시작 스냅샷을 남기는 방법(예: 임시 `GIT_INDEX_FILE` + `git write-tree` 또는 untracked 포함 스냅샷)을 구체화해야 하며, loop 도중 커밋이 발생하거나 `--continue`로 이어 돌 때 기준점을 유지할지 갱신할지도 정의해야 한다.
2. **`.herdr-flow/work/` untracked 오염**
   - 현재 `project.py:12`의 `GITIGNORE_LINES`에는 `.herdr-flow/runs/`, `.herdr-flow/handoff/`, `.herdr-flow/var/`, `.herdr-flow/state.json`만 있고 **`.herdr-flow/work/`는 포함되어 있지 않다.**
   - 그대로 두면 `task.md`나 `debug-team`의 `repro.md` 등이 untracked 변경으로 매번 `hctrl diff`에 잡히고, 심지어 안 본 파일로 PASS 거부 대상이 될 수 있다. `.herdr-flow/` 내부 산출물을 `hctrl diff` 기본 대상에서 제외하는 규칙이 필수다.
3. **"잘린 출력을 본 것으로 치지 않기"의 실현 불가성**
   - §4.3은 "잘린 출력을 '본 것'으로 치지 않도록 끝까지 본 경우만 기록한다"고 제안했으나, `hctrl diff` CLI 프로세스는 상위 셸 도구(claude/agy/opencode)가 stdout을 중간에 잘랐는지 여부를 알 수 없다.
   - 실제로 보장하려면 **`hctrl diff` 자체가 각 CLI의 안전한 출력 한도 이내로 페이지네이션(줄 수 제한 + `--offset`/`--limit` 또는 hunk 페이징)을 강제**하고, 마지막 페이지까지 요청되었을 때만 해당 파일을 '본 것'으로 기록해야 한다. 대용량 fixture·스냅샷 파일 상한 처리도 함께 필요하다.
4. **변경 유형 및 예외 케이스 미정의**
   - "본 뒤에 다시 바뀐 파일은 안 본 것으로 친다"를 구현하려면 열람 시점의 파일 해시(git blob 또는 sha256)를 기록해야 한다.
   - 삭제된 파일, 이름 변경(rename), 바이너리 파일, 권한(mode)만 바뀐 파일의 출력/열람 판정 기준이 필요하다.
   - 변경 파일이 0건인 경우(`docs-team` 무수정 반박 등)와 **비-git 폴더**에서 PASS 거부 규칙을 어떻게 완화할지 명시해야 한다.

---

## 3. Major — 모순·누락·운영상 위험

### M1. 사실 오류 및 `orchctx` 연동 누락 (§3.2, §6)

- **사실 오류**: §3.2는 "orchestrator는 작업자 agent처럼 `llm_context_restart` 대상이 아니다(`config.py:51-52`)"라고 적었다.
  - 실제 코드(`orchctx.py:1-142`, `ctxlimit.py:17`)는 `claude`·`opencode` orchestrator에 대해서도 `llm_context_restart` 정책(`orchctx.py:78`)에 따라 자동으로 새 대화로 재시작한다. 미지원인 것은 `agy`뿐이다(`orchctx.py:62`).
  - §6의 "orchestrator 재시작: 새 대화에도 검토 대기를 다시 지시. context 한도로 대화가 망가지면 승인 대기" 문구와도 서로 어긋난다.
- **연동 누락**: `orch_turn` 대기 중 orchestrator가 context 한도로 재시작되는 경우 다음을 함께 다뤄야 한다.
  - `ctxlimit.py:418`: 활성 run 필터 `("pending", "running", "question")`에 `orch_turn` 상태 포함
  - `ctxlimit.py:416`: `job_lines()`는 ledger 또는 `actor == orch`로만 run을 찾으므로 **사용자가 CLI에서 시작한 loop(`actor == "user"`)가 재시작 프롬프트에서 누락**됨
  - `orchctx`가 보내는 첫 지시(`orch_prompt`, `ctxlimit.py:445-462`)와 `orch_turn` worker의 재지시가 동시에/연속으로 들어가 이중 프롬프트가 되지 않도록 조정 필요

### M2. `config.py` 허용 범위 검증 조건 미비 (§4.2)

- §4.2 표는 "`fail_to`가 있는 단계면 허용. `fail_to`가 orchestrator를 가리키면 오류"라고만 기술한다.
- 실제로는 아래 조건을 모두 `config.py:730-766`에서 검사해야 한다.
  1. orchestrator 단계는 **flow의 마지막 단계**여야 한다 (뒤에 다른 단계가 오지 못하게 함).
  2. 한 flow 안에 orchestrator 단계는 **최대 1개**만 허용한다.
  3. **같은 탭의 orchestrator**여야 한다 (`ftab`이 비어 있는 untabbed flow에서도 단계들의 탭이 orchestrator의 탭과 일치하는지 확인 필요).
  4. 자기 자신을 `fail_to`로 가리키는 설정은 오류다 (`fail_target`은 이전 단계만 찾지만 `orch` 단계가 1개뿐인 규칙과 함께 명시적 검사 권장).
  5. **비-loop flow(`fail_to` 없음)**에서의 orchestrator 단계 허용 여부: 현재 `config.py:734`는 `if loop and agent in orch_names:`로 loop flow만 막고 있으므로, 정책상 비-loop에서도 계속 둘지 함께 막을지 명시해야 한다.

### M3. 수정 대상 코드 위치 누락 (§4.2, §4.4, §6)

원본 문서 표에 빠져 있는 영향 위치는 다음과 같다.

- **`@orch` 템플릿 저장·검증·복원**
  - `templates.py:470-486` (`parse_import`): flow 단계의 `agent: "@orch"` 허용 여부와 `tab.orchestrator`가 없을 때의 검증 규칙.
  - **`ui_page.html:981-1130` (`copyPlan`, `copyTab`, 템플릿 편집기)**: 프론트엔드에서 템플릿을 프로젝트에 적용할 때 `map`과 `renameRefs`가 `@`로 시작하는 키를 제외하므로(`ui_page.html:1098`, `1111`), UI로 템플릿을 추가·복사하면 flow 단계의 `agent: "@orch"`가 실제 `<tab>-orch`로 치환되지 않고 깨진다.
- **`orch_turn` 신규 상태 검사 위치** (§4.4 목록 외 추가)
  - `tabrename.py:66` (`_busy`): `("pending", "running", "question")`에 `orch_turn` 추가
  - `ctxlimit.py:418` (`job_lines`): `("pending", "running", "question")`에 `orch_turn` 추가
  - `loopcmd.py:290` (`_target`): `status == QUESTION` 안내 분기 외에 `orch_turn` 분기 추가
  - `runner.py:2299` (`summary`): `QUESTION` 출력 분기 외에 `orch_turn` 출력 분기 추가
- **`check_scope` 예외 호출 경로**
  - `cli.py:1212`의 `cmd_resume`은 `orchestrator.guard(ctx, actor, "resume", targets, budget=True)` → `enforce()` → `check_scope()` 경로를 탄다(`orchestrator.py:514-525`). `loopcmd.py:312, 326`과 함께 판정 단계의 orchestrator 예외 처리를 일관되게 적용해야 한다.

### M4. `orch_turn` 재지시·예산·`orch_job_span`·`draft_in_pane`·`auto off` 세부 미정의 (§4.3, §4.4, §6)

1. **`orch_job_span` 시간 산정 왜곡**: `runner.py:1841`이 worker 시작부터 종료까지 `orch_job_span`을 열어 두기 때문에, `orch_turn` 대기 중 orchestrator가 일하는 시간까지 대기 시간으로 빠진다(`orchestrator.py:400-436`). `max_minutes_per_ask` 계산 시 `orch_turn` 중 span을 일시 정지할지 유지할지 결정해야 한다.
2. **예산 및 `flood_guard` 적용 기준**: `hctrl diff`(읽기 전용 → 예산 제외 명확화 필요)와 `hctrl verdict`가 비무인 상한(`max_steps_per_ask`, `max_answers_per_ask`)과 무인 구간 `flood_guard`에 어떻게 집계되는지 미정이다.
3. **재지시 3회 카운트 단위**: "안 본 파일 때문에 PASS가 거부된 것도 재지시 3번에 포함(**결정**)"할 때, orchestrator가 **한 턴 안에서** `hctrl verdict pass`를 3번 잘못 호출해 거부되면 턴이 끝나기 전에 즉시 승인 대기로 멈추는지, 아니면 턴 종료 후 재지시만 세는지 명확히 해야 한다.
4. **`draft_in_pane` 확인**: 재지시 프롬프트를 보내기 전에 `orchestrator.py:551`·`orchctx.py:92`와 동일하게 사용자 입력창의 미전송 초안(`draft_in_pane`)을 검사해 사용자 글을 덮어쓰지 않아야 한다.
5. **짧은 `idle` 오탐 방지 유예**: `hctrl loop --detach` 직후와 tool call 사이의 짧은 `idle` 상태를 판정 누락으로 오탐하지 않도록, 기존 `AnswerClock`의 `idle_grace_s()`(`unattended.py:603-645`)와 유사한 구체적 상태 머신·유예 시간이 필요하다.
6. **3회 초과 승인 대기(`blocked`) 후 `hctrl resume` 동작**: 사용자가 `hctrl verdict`를 먼저 넣고 `resume`하는 경우와, `verdict` 없이 `resume`만 실행했을 때 재지시 카운터를 초기화해 다시 요청할지 구분해야 한다.
7. **`orch_turn` 중 `hctrl auto off`**: 무인 모드를 껐을 때 진행 중인 `orch_turn`을 그대로 계속 진행시킬지, `blocked`로 멈추고 사용자에게 넘길지(`runner.py:1160-1161` 참고) 정해야 한다.

### M5. `hctrl task` 권한·입력 방식·`--add` 시맨틱·경로 일치성 미정의 (§7)

1. **Actor 권한 차단 누락**: §7에는 `hctrl task`를 누가 호출할 수 있는지 명시되어 있지 않다. 작업 agent가 스스로 완료 기준을 낮춰 쓰지 못하도록 `user`와 **해당 탭의 `orch`**만 허용하고 `agent`·`foreign`·타 탭 `orch`는 거부해야 한다.
2. **긴 인자·특수문자 리스크**: `dev-team`에서 바꿀 위치·방법·꼭 테스트할 경우를 상세히 적으면 CLI 인자(`--goal`, `--done`)가 길어지고 따옴표·개행·`$`/`$()` 같은 셸 특수문자가 섞인다. 이는 셸 오류뿐 아니라 `readonly` 허용 규칙에서 승인 창을 띄울 위험이 높다. `--stdin`/heredoc/JSON 입력 등의 대안을 함께 검토·실측해야 한다.
3. **`--add` 시맨틱 미정**:
   - `task.md`가 없는 상태에서 `--add`를 실행했을 때 오류로 거부할지 새로 생성할지
   - `--add`와 함께 `--goal`을 다시 지정했을 때 덮어쓸지 거부할지
   - 사용자가 수동으로 편집한 `task.md`에 `--add`할 때 기존 절 위치와 서식을 어떻게 보존할지
4. **agent별 custom `cwd` 시 경로 불일치 위험**: `loopcmd.py:217-224`의 `task_path()`는 `flow.steps`에 등장하는 첫 agent의 `member_cwd`를 기준으로 삼는다. `hctrl task <탭>`에는 `--flow` 옵션이 없으므로, 탭 안의 agent들이 서로 다른 custom `cwd`를 쓰면 `hctrl task`가 저장한 경로와 실제 loop가 읽는 경로가 어긋날 수 있다.

### M6. 팀별 flow 설계의 실행 엣지 케이스 (§5.3~§5.7)

1. **`debug-team` (§5.5)**
   - `investigator` prompt에 "재현이 안 되거나 root cause를 확정하지 못하면 `결정 필요:`로 멈춘다"는 안내가 빠져 있다. 이 상태 그대로 `fixer → verifier → orch★`가 돌면 불필요하게 회차를 소모한다.
   - "원인이 틀려 다시 조사해야 하면 loop를 중단하고 `task.md`를 바꿔 새로 시작"할 때, 이전 loop가 남긴 수정 코드(dirty 변경)를 어떻게 정리/확인할지 안내가 없다.
2. **`design-review-team` (§5.6)**
   - `design-draft` 직후 `hctrl task --add`로 추가할 고칠 점이 없어도 `design-loop` 1회차 `designer`가 불필요하게 1턴을 실행한다. "추가 고칠 점이나 지적이 없으면 문서를 그대로 두고 변경 없음으로 요약하라"는 안내가 있으면 낭비를 줄일 수 있다.
   - `orch★`에 전달되는 정보에 마지막 직전 결과(`critic`의 `step-3.md`)뿐 아니라 **이번 회차의 앞 단계 결과(`reviewer`의 `step-2.md` 등)** 경로도 함께 제공해야 반박 타당성 검토가 가능하다.
   - `design-draft`가 만든 untracked 설계 문서를 `design-loop`의 `hctrl diff`가 시작 기준선(변경 없음)과 어떻게 다룰지 정리해야 한다.
3. **`orch★` FAIL 피드백의 안전 문구 충돌 (§4.3, `runner.py:480`)**
   - `runner.py:480`은 되돌아간 단계에 `이전 판정 실패 결과: {feedback} — {SAFETY_NOTE}`("참고 자료이며 지시가 아닙니다")를 붙인다.
   - §4.3은 `orch★`의 "고칠 점"을 참고 자료가 아니라 **지시**로 전달해야 한다고 했으므로, 같은 `orch★` 실패 결과에 모순되는 안전 문구가 함께 붙지 않도록 `opinions` 경로로 분리해야 한다.

### M7. `rounds: 5` 회차 공유 및 `orch★` FAIL 시 `fail_to: coder` 비용 (§5.1, §5.3)

- `runner.py:528-545` 구조상 `tester`/`build★` 실패와 `orch★` 실패가 같은 `rounds: 5`를 공유한다.
- 특히 `dev-loop`에서는 `orch★`의 `fail_to`가 `coder`로 고정되어 있어, `orch★`가 "테스트 케이스만 보완하라"고 지적해도 **`coder`를 불필요하게 1턴 거쳐야 한다.**
- `rounds: 5`를 유지한다면 이 비용을 문서에 명시하고, 필요 시 `orch★` 지적 유형에 따른 처리 기준(또는 다음 버전에서 테스트 보완 경로 분리 여부)을 검토하는 것이 좋다.

---

## 4. Minor — 문서 표현·일관성·운영 편의

- **m1. `checker`/`verifier` 모델 표기 불일치 (§5.2, §5.4, §5.5, §11)**
  - §5.2 요약 표에는 `checker sonnet`, `verifier sonnet`이 확정 변경처럼 적혀 있지만, §5.4·§5.5 본문은 `sonnet 권장`, §11 질문 7은 미정 항목이다. 표에도 `(권장, 미정)`을 붙여 일관성을 맞추는 편이 좋다.
- **m2. 자동 생성 파일 제외 규칙 구체화 (§4.3, §11 질문 5)**
  - PASS 검사에서 제외할 자동 생성 파일의 기본 패턴(예: `*.lock`, `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `uv.lock`, `Cargo.lock`, `go.sum`, `*.min.js`, `*.min.css`, `.herdr-flow/**`)과 프로젝트별 override/설정 가능 여부를 정해 두어야 한다.
- **m3. 기존 탭 마이그레이션 경로 공백 (§5.2, §9)**
  - `hctrl ui`의 "이미 있는 loop 고치기"가 §9의 4단계로 미뤄져 있어, 3단계(5개 팀 전환) 완료 시점에 기존 탭 사용자가 `orch★`를 적용하려면 `config.yaml`을 수동 편집하거나 탭을 새로 만들어야 한다. 최소한의 마이그레이션 안내나 보조 명령 필요성을 검토해 둘 필요가 있다.
- **m4. `hctrl task` 반복 옵션 표기 통일 (§7)**
  - §7의 문법 줄은 `--done`만 `[--done "…"]` 반복 표기가 있고, 예시와 달리 `--scope`, `--ref`, `--decision`, `--rejected`, `--note`의 반복 가능 여부가 드러나지 않는다.

---

## 5. 구현 전 추가 검토·실측 체크리스트

### 5.1 실측 필요 (Live Probe)

| 항목 | 확인 대상 | 목적 |
|---|---|---|
| `readonly`에서 `hctrl task`/`verdict`/`diff` 승인 창 | claude, agy, opencode 2.x, opencode 1.x | 긴 인자·따옴표·개행·`$`/`$()`·heredoc 포함 시 승인 창 없이 통과하는지 확인 |
| 셸 도구 stdout truncation 한도 | claude, agy, opencode 2.x, opencode 1.x | `hctrl diff` 페이지네이션 기본 크기(줄 수/바이트) 결정 |
| 셸 도구의 `hctrl wait` 타임아웃 | claude, agy, opencode 2.x, opencode 1.x | 끊김 발생 주기 및 재지시 UX/임계값 설계 |
| claude `readonly`에서 `git diff` 실행 | claude | §4.3에 남겨 둔 확인 항목 확정 |

### 5.2 설계 결정 필요 (기존 §11 + 본 리뷰 추가 항목)

기존 §11의 열린 질문 8건(판정 명령 이름, 재지시 간격, 무인 예산 산정, `hctrl task` 이름·옵션, 자동 생성 파일 판별 규칙, `hctrl diff` 이름·옵션, `checker`/`verifier` 모델 상향, 1회 flow 사전 승인 적용)에 더해, 구현 전에 아래 항목을 추가로 결정해야 한다.

- [ ] **B1**: 무인 `task.md` 승인 방식(CLI/UI/`auto on` 연계), `secure_dir` 저장 형식, 1회 소비/재실행/`auto off`/`--continue`/시작 기본 모드(`unattended: questions|approve`) 적용 규칙
- [ ] **B2**: `orch_turn` 판정·열람 기록의 `secure_dir` 저장 구조와 `_judge`의 신뢰 경로 분리
- [ ] **B3**: `orch_turn`의 `hctrl wait` exit code(`3` 공유 vs 신규), 사용자 터미널 `hctrl wait` 반환 여부, `stop()` 비-인터럽트 규칙
- [ ] **B4**: `set_test_command`의 대체(`dev`) vs 유지+삽입(`debug`/`review`) 구분 방법 및 v1 `dev-team` prompt 하위 호환 전략
- [ ] **B5**: `hctrl diff` dirty-tree 스냅샷 구현 방식, `.herdr-flow/` 제외 규칙, loop 중 커밋/`--continue` 시 기준점 정책, 페이지네이션 규격, 변경 0건/비-git 폴더 PASS 규칙
- [ ] **M1/M4**: `orch_job_span` 처리, `diff`/`verdict` 예산 및 `flood_guard` 기준, 한 턴 내 PASS 거부 3회 카운트 방식, `orch_turn` 중 `auto off` 동작, context 한도 재시작 시 이중 프롬프트 방지
- [ ] **M2**: 비-loop flow에서의 orchestrator 단계 허용 여부
- [ ] **M5**: `hctrl task` 긴 입력 방식(`--stdin` 등), `--add` 세부 시맨틱, custom `cwd` 탭에서의 경로 지정

---

## 6. 코드 근거 검증 요약 (`4fc7982` 기준)

### 정확히 일치하는 주요 인용

원본 문서의 다음 코드 근거는 `4fc7982`와 일치함을 확인했다.

- `config.py:691, 734-735` (`orch_names` 및 loop flow orchestrator 단계 차단)
- `config.py:331, 57, 334-338, 866-867` (orchestrator 기본 `readonly` 및 claude `Bash(hctrl:*)` 허용)
- `loopgen.py:24-27, 55-71, 120-189` (`build_flow`, `set_test_command`, `DEV_TEAM_WRITER`/`DEV_TEAM_JUDGE`)
- `loopcmd.py:27, 217-236, 264, 289, 312, 326` (`ACTIVE`, `task_path`, `read_task`, `--continue`)
- `orchestrator.py:206-218, 400-436, 439-452, 480-574` (`_typed_by_user`, `_orch_minutes`, `check_scope`, `enforce`, `guard`, `ask`)
- `runner.py:25, 480, 508-546, 643-674, 938-949, 1125-1165, 1310-1329, 1841, 1881-1884, 2089-2113, 2167-2198, 2235, 2299`
- `cli.py:1001-1017, 1071-1094, 1185-1214`
- `templates.py:184-205, 580-600`
- `agy.py:24-25, 55-61`, `oc2.py:167-192`
- `roles.py:263-272`, `unattended.py:358, 417-438, 466-474, 603-645`
- `ui_page.html:3171-3265` (`loopHead`, `loopMembers`)
- `builtin_templates/*.yaml` (`dev-team`, `docs-team`, `debug-team`, `design-review-team`, `review-team`)

### 불일치 / 사실 오류 (1건)

- **`docs/hctrl_loop_v02.md` §3.2**: "orchestrator는 작업자 agent처럼 `llm_context_restart` 대상이 아니다(`config.py:51-52`)"
  - 실제: `orchctx.py:1-142` 및 `ctxlimit.py:17`이 `claude`·`opencode` orchestrator에 대해 `llm_context_restart` 정책(`orchctx.py:78`)을 적용해 자동 재시작한다. 미지원은 `agy`뿐(`orchctx.py:62`).

### 원본 문서 수정 목록에 추가해야 할 파일

- `project.py` (`secure_dir`, `GITIGNORE_LINES`)
- `orchctx.py` (`CtxGuard`, `LockBusy`, 재시작 후 재지시 연동)
- `ctxlimit.py` (`job_lines`의 `orch_turn` 및 `actor == "user"` loop 포함)
- `tabrename.py` (`_busy`의 `orch_turn` 포함)
- `templates.py:470-486` (`parse_import`의 `@orch` 검증)
- `ui_page.html:981-1130` (`copyPlan`/`copyTab`/`renameRefs`의 `@orch` 치환)
- `orchestrator.py:507-525` (`guard`를 통한 `cmd_resume` 예외 처리 일관성)
