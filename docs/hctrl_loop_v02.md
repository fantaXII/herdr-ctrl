# 팀 loop v0.2 검토: orchestrator 단계 제외 이유와 확장 가능성

작성일: 2026-12-12.
참고 문서: `docs/hctrl_loop.md`.
근거: 저장소 코드 확인(`913f66c` 기준) + 설계 논의 정리. 경로는 따로 적지 않으면 `src/herdr_ctl/` 아래다.

---

## 1. 배경 / 문제 제기

`hctrl loop add`, 설정 화면(`hctrl ui`)의 `[+ loop 추가]`, 또는 `config.yaml`의 `fail_to` 설정으로 loop를 구성할 때 **orchestrator는 단계나 `fail_to` 대상으로 지정할 수 없다.**

실제 팀 운영 구상(`docs/hctrl_loop.md` §0)에서는 다음처럼 orchestrator가 loop 안의 일부 역할을 맡고 싶은 요구가 나온다.

- **문서 팀**: orchestrator가 문서 초안 작성·개정을 맡고 reviewer·auditor와 반복
- **개발 팀**: orchestrator가 설계·코드리뷰·실패 원인 분석을 맡고 `coder`·`tester`와 반복

이 문서는 v1에서 orchestrator 단계를 금지한 이유와 코드 근거를 정리하고, 데드락을 기술적으로 피할 수 있는지와 역할별 권장 방향, v0.2 확장 후보를 검토한다.

---

## 2. v1에서 orchestrator 단계를 금지한 이유와 코드 근거

### 2.1 `docs/hctrl_loop.md`의 확정 규칙

- **§3.5 (`orchestrator는 loop 단계에 넣지 않는다`, 확정)**: orchestrator는 loop를 시작하고 `hctrl wait`로 대기하므로 자기에게 오는 지시를 받을 수 없다. 사용자가 터미널에서 시작해도 orchestrator가 바쁘면 대기하다 시간 초과가 날 수 있어, 누가 시작하든 설정 오류로 막는다.
- **§7.2 (`사용자 구상과 다르게 둔 것`)**: "orchestrator 원인 분석"은 loop 밖으로 빼고, 분석은 `coder` 또는 분석 전용 agent가 맡는다.
- **§7.4 (`결정`, 2026-12-11)**: orchestrator 단계는 설정 오류로 금지.

### 2.2 기술적 이유

1. **자기 지시 데드락**: orchestrator가 `hctrl loop --detach`로 loop를 시작한 뒤 `hctrl wait`로 결과를 기다리는 동안에는 자기 창이 대기 상태이므로, loop 실행기가 자기에게 보내는 프롬프트를 받아 처리할 수 없다. 현재는 `orchestrator.py`의 `check_scope`가 실행 전에 거부한다.
2. **CLI 실행 시 대기·시간 초과**: 사용자가 터미널(CLI)에서 loop를 시작하더라도 orchestrator가 다른 작업이나 사용자 대화 중이면, `runner.py` `_agent_step`의 `agent_wait` 루프가 턴 종료를 기다리다 timeout으로 끝날 수 있다.

### 2.3 코드 차단 및 관련 위치

| 위치 | 내용 |
|---|---|
| `config.py:691, 704, 734-735` | `orch_names`를 수집하고, `fail_to`가 있는 flow(`loop`)의 단계에 orchestrator가 들어 있으면 `"loop flow(fail_to가 있는 flow)에는 orchestrator 단계를 둘 수 없습니다"` 설정 오류 발생 |
| `config.py:331, 57, 334-338` | orchestrator 기본 권한은 `readonly`(작업 agent 기본은 `edit`). `agy`도 `AGY_ORCH_PERMISSIONS`에서 `readonly`를 지원하며 파일 쓰기(`write_file(*)`)를 차단하고 `hctrl` 명령만 허용 |
| `loopgen.py:55-71` (특히 `:69-71`) | `build_flow`에서 `[*steps, judge, fail_to]`에 orchestrator가 포함되면 `LoopError("orchestrator(<이름>)는 loop 단계에 넣을 수 없습니다")`로 차단 |
| `ui_page.html:3200-3203, 3221` | `loopMembers()`가 탭의 `agents`와 `shells` 키만 반환해 선택지에 orchestrator를 노출하지 않음. `[+ loop 추가]` 대화창에 `"위에서부터 차례로 일합니다. orchestrator는 넣지 않습니다."` 안내 문구 표시 |
| `orchestrator.py:405-418` (특히 `:417-418`) | `check_scope`에서 `actor.name in targets`이면 `ScopeError("orchestrator 자신에게는 지시할 수 없습니다")`로 사전 거부 |
| `runner.py:643-674` (특히 `:660-674`) | `_agent_step`에서 대상 agent가 `READY_STATES`가 아니면 `self.h.agent_wait(name, timeout_ms=timeout_ms)`로 대기하고, 시간 초과 시 `"timeout"` 반환 |
| `runner.py:25, 1125-1165, 1310-1329, 2076-2091` / `cli.py:1001-1017` | `## QUESTION` 또는 loop 내 `결정 필요:` 감지 시 run 상태를 `QUESTION`(`"question"`)으로 전환해 일시정지하고, `wait()`가 이를 반환하면 `hctrl wait`가 exit code `3`으로 종료 |

### 2.4 내장 템플릿의 역할 분리 원칙

내장 템플릿도 일관되게 **orchestrator는 직접 코딩·문서 작성을 하지 않고 지휘·판단만 맡는다**는 원칙을 따른다.

- `builtin_templates/dev-team.yaml:21-28, 30-46`: `dev-loop`는 `coder → tester`로 구성. orchestrator 역할에 `"직접 코딩하지 않는다"`(`:38`), loop 종료 후 `"결과 파일만 믿지 말고 git diff를 직접 읽어 완료 기준을 확인"`(`:43`)을 명시.
- `builtin_templates/docs-team.yaml:19-27, 29-40`: `docs` flow는 `writer → checker → writer`. orchestrator 역할에 `"직접 문서를 쓰지 않는다 (writer의 일)"`(`:32`)을 명시.
- `builtin_templates/design-review-team.yaml:22-43, 45-64`: flow는 `designer`·`reviewer`·`critic`으로 구성. orchestrator 역할에 `"직접 설계 문서를 쓰지 않는다 (designer의 일). 과정을 진행하고 판정한다"`(`:49`)을 명시.

---

## 3. 기술적 검토: 데드락과 사용자 입력 대기는 피할 수 있는가?

### 3.1 결론: 기술적으로 회피 가능

기존 `QUESTION`(`## QUESTION`, loop의 `결정 필요:`)에서 쓰는 **일시정지·재개(코루틴) 패턴**(`runner.py:1310-1329, 2089-2091`, `cli.py:1007-1016`의 `hctrl wait` exit 3 반환)과 동일한 구조로 데드락을 피할 수 있다.

#### orchestrator가 시작한 loop (`hctrl loop --detach` + `hctrl wait`)

```
hctrl worker : orchestrator 단계 도달 → 프롬프트 전송(herdr agent prompt) 생략
               → run 상태를 일시정지(예: `orch_turn`)로 전환
hctrl wait   : 일시정지 감지 → 별도 exit code와 결과 파일 경로 안내를 출력하고 반환
orchestrator : 깨어난 자기 턴 안에서 리뷰·분석·판정 수행
               → 해당 단계 결과 파일(runs/<id>/round-N/step-M.md 등) 작성
               → 재개 명령 호출 후 다시 `hctrl wait`
```

이 방식이면 orchestrator가 `hctrl wait`로 막혀 있는 동안 자기 창에 프롬프트를 밀어 넣지 않으므로 자기 지시 데드락이 발생하지 않는다.

#### 사용자가 CLI에서 시작한 loop

- orchestrator가 `ready` 상태이면 일반 agent 단계처럼 프롬프트를 전송해 실행할 수 있다.
- orchestrator가 `working` 상태이면 사용자가 대화 중일 수 있으므로, `Esc`로 강제 중단하기보다 현재 턴이 끝날 때까지 대기하는 편이 안전하다.

### 3.2 데드락을 없애도 남는 실제 트레이드오프

기술적 데드락을 해결하더라도 다음 세 가지 구조적 비용이 남는다.

1. **권한(`readonly` vs `edit`)**: 코드리뷰·원인 분석·승인 판정 같은 읽기 위주 작업은 orchestrator의 기본 `readonly` 권한(`config.py:331`)을 유지할 수 있다. 반면 문서 작성·편집이나 코드 수정까지 맡기려면 `edit` 이상 권한이 필요해 orchestrator 가드레일이 약해진다.
2. **컨텍스트 비대화·혼선**: orchestrator 창은 사용자와 직접 대화하는 창이다. loop의 반복 회차 작업이 이 창에 누적되면 컨텍스트가 빠르게 차고 사용자 대화 맥락과 loop 작업 맥락이 섞인다. 또한 orchestrator는 작업자 agent처럼 `llm_context_restart` 대상이 아니다(`config.py:51-52`).
3. **절차 준수 의존**: 일시정지로 깨어난 orchestrator가 **결과 파일 작성 → 재개 명령 호출 → 다시 `hctrl wait`** 절차를 스스로 빠뜨리지 않고 이어 가야 한다. v1 loop의 핵심 원칙("LLM이 절차를 기억할 필요가 없어야 한다", `docs/hctrl_loop.md` §2)과 긴장이 생긴다.

---

## 4. 역할별 권장 방향 (논의 결론)

**원칙적으로는 orchestrator와 loop 작업자를 별도로 분리 유지하는 것을 권장한다.** 다만 업무 성격(쓰기 vs 읽기·판단)에 따라 기준을 나눈다.

| 업무 성격 | 권장 방향 | 이유 |
|---|---|---|
| **쓰기/제작 업무** (문서 작성, 설계 문서 편집, 코딩) | **반드시 작업자 agent로 분리** (`writer`, `designer`, `coder`) | `edit` 이상 권한 필요, 반복 편집으로 컨텍스트 급증, orchestrator 가드레일 유지 |
| **읽기/판단 업무** (코드리뷰, 원인 분석, 최종 승인) | **기본은 분리 유지**, 창 최소화 요구 시 v0.2 확장 후보로 검토 | `readonly` 유지 가능하나 컨텍스트 누적·절차 준수 부담 존재 |

### 4.1 읽기/판단 업무의 기본 운영 (분리 유지, 현재 v1 권장)

- **단순 실패**: 작업자끼리 `rounds` 안에서 자체 해결(`coder → tester`, `fail_to: coder`).
- **회차 초과 시 원인 분석**: orchestrator가 `summary.md`와 실패 로그를 읽고 원인과 수정 방향을 정리해 `hctrl loop --continue "<원인과 방향>"`으로 재개.
- **최종 승인·코드리뷰**: loop 완료 후 orchestrator가 `git diff`나 문서를 직접 검토하고, 문제가 있으면 수정 지시 후 재실행.
- **매 회차 강제 리뷰가 필요한 경우**: 전용 `reviewer` agent를 탭에 추가해 loop 단계로 둔다.

### 4.2 v0.2 확장 후보 (예외 허용 시)

작업자 창 수를 최소화하려는 구성(예: `orch + coder + tester` 3창)에서 아래처럼 선언적 loop로 묶고 싶을 때만 예외 허용을 검토한다.

```
coder → tester → orchestrator(코드리뷰·승인, fail_to: coder)
```

- **대상 제한**: 쓰기/제작 단계는 제외하고, **읽기 전용 리뷰·판정 단계**에 한해 참여 허용을 검토한다.
- **실행 방식**: §3.1의 `hctrl wait` 일시정지·재개 패턴을 사용한다.

---

## 5. v0.2 검토 시 남은 열린 질문

1. **허용 범위**: 읽기 전용 판정/리뷰 단계(예: `fail_to`를 가진 판정 단계, 혹은 `readonly` 권한인 orchestrator)로 한정할지 여부, 그리고 `fail_to`의 되돌아갈 대상으로 orchestrator를 허용할지 여부.
2. **일시정지 상태 이름 및 재개 명령 UX**: run 상태 이름(예: `orch_turn` vs `question` 확장)과 재개 명령을 기존 `hctrl resume` / `hctrl answer`에 통합할지, 별도 서브커맨드로 둘지.
3. **CLI 시작 시 orchestrator `working` 처리**: 대기 시간 상한(timeout)과 사용자 알림 정책(얼마나 기다리고 어떻게 알릴지).
4. **기존 다음 버전 항목과의 우선순위**: `docs/hctrl_loop.md` §5의 다음 버전 항목(`doc-loop`, `debug-loop`, `hctrl ui`에서 이미 있는 loop 고치기, 정체 감지, `/hctrl:loop`) 대비 우선순위 결정.
