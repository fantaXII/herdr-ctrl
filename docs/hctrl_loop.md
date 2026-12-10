# 팀 loop: "통과·승인까지 반복"을 hctrl이 돌리기

작성일: 2026-12-10. 근거: 이 저장소 코드(`feat/dev-team6`, `7b4dee4` v2.34.0) 읽기 + 사용자 구상 + orchestrator 결정(`.herdr-flow/work/dev-team6/task.md`).
이 문서는 **코드를 고치지 않은 조사·설계 정리**다. 사용자가 이 문서를 바탕으로 plan 문서와 구현 spec을 쓴다.
표기: **확인** = 코드를 읽어 확인(파일:줄, 실행해 본 것은 아님), **추정** = 읽기에서 끌어낸 것, **제안** = 아직 없는 동작의 설계안.
경로는 따로 적지 않으면 `src/herdr_ctl/` 아래다. §3·§4의 문법·명령·키는 **모두 아직 없다**.
검토 결과와 **사용자 결정을 기다리는 항목**은 끝의 §7에 있다.

---

## 0. 사용자 구상

| 팀 | 구성 | 반복 |
|---|---|---|
| 문서 | orchestrator(문서 작성) → feedback-reviewer(적대적 리뷰·실측·피드백 검토) → auditor(최종 검토·승인) | 미승인이면 auditor 피드백으로 reviewer(실측·검토) → 문서 version up → 다시 승인 요청, **승인까지** |
| 개발 | orchestrator(설계·code review) → coder(코딩·테스트 작성·실측) → tester(테스트·commit·release) | 실패면 orchestrator 원인 분석 → coder 수정 → tester 재테스트, **all pass까지** |

문제: 똑똑하지 않은 LLM은 이 절차를 매번 적어 줘야 따른다. **쉽게 설정하고 쉽게 호출**하고 싶다.

---

## 1. 현재 상태

### 1.1 flow 문법: 순차 실행뿐 (**확인**)

- flow의 키는 `steps`, `tab` 둘이다(`config.py:31`). 단계의 키는 `agent`, `shell`, `prompt`, `run`, `on_fail`, `max_retries`, `timeout`이다(`config.py:32`).
- `on_fail`은 `stop` | `continue`뿐이다(`config.py:37`, `config.py:670-673`).
- 실행기는 단계 번호를 **앞으로만** 옮긴다(`runner.py:1488-1512`). 성공했거나 `failed` + `on_fail: continue`면 다음 단계로 가고, 그 밖은 run이 끝난다. `blocked`·`timeout`은 `continue`여도 멈춘다(`runner.py:1505`).
- `max_retries`는 **같은 단계**를 다시 시도한다(`runner.py:1441-1460`). 재시도하면 안 되는 실패(`no_retry`)는 횟수가 남아도 다시 보내지 않는다.
- 앞 단계로 되돌아가는 표현, 회차 개념은 없다.
- 알 수 없는 키는 **설정 오류**다(`config.py:259-262`). 새 키를 쓴 config·템플릿은 이전 버전 hctrl이 거부한다.

### 1.2 "성공"의 뜻: 결과 파일이 있으면 ok (**확인**)

- agent 단계는 결과 파일이 비어 있지 않고 첫 줄이 `## QUESTION`이 아니면 `ok`다(`runner.py:1052-1056`, `runner.py:370-372`). 파일에 "테스트 3개 실패"라고 적혀 있어도 `ok`다. **내용의 합격·불합격을 hctrl은 모른다.**
- shell 단계는 exit code가 0이 아니면 `failed`다(`runner.py:1435-1437`). 합격 판정을 이미 하고 있는 유일한 곳이다.

### 1.3 loop는 orchestrator 역할 문장에만 있다 (**확인**)

내장 flow는 한 번 지나가는 순차 실행이고, 반복은 LLM이 읽는 문장이다.

| 템플릿 | flow | 반복 문장 |
|---|---|---|
| `builtin_templates/dev-team.yaml` | `dev`: coder → tester → coder (`:21-29`) | "해당 agent에 구체적으로 수정을 지시한다 (같은 문제로 최대 3회)" (`:45`) |
| `docs-team.yaml` | `docs`: writer → checker → writer (`:19-27`) | "writer에게 구체적으로 수정을 지시한다 (최대 3회)" (`:39`) |
| `debug-team.yaml` | `debug`: investigator → fixer → verifier (`:25-33`) | "fixer에게 다시 지시하고 … (최대 3회)" (`:49`) |
| `design-review-team.yaml` | `design-review` 등 | "blocker가 없거나 3회를 채우면 멈춘다" (`:59`, `:61`) |

이 "3회"를 세는 코드는 없다. 상한 `max_retries_per_agent`는 **글자가 같은 지시**의 반복만 세므로(`orchestrator.py:430-435`), LLM이 문구를 바꾸면 걸리지 않는다.

### 1.4 `결정 필요:`와 치환 (**확인**)

- flow는 중간 단계의 `결정 필요:`에서 **멈추지 않는다**. orchestrator 규칙이 그렇게 안내하고(`roles.py:249`), 실행기에는 그 문구를 읽는 코드가 없다.
- 멈추는 경로는 `## QUESTION`뿐이다: run이 `question` 상태로 답을 기다리고, 답이 없으면 `blocked`로 끝난다(`runner.py:1060-1066`, `runner.py:905-930`).
- `결정 필요:` 작성 규칙은 **orchestrator가 있는 탭**의 작업 agent에게만 들어간다(`roles.py:258-259`).
- 치환은 `{out}`, `{prev}` 둘이다(`runner.py:349-350`). hctrl은 지시 끝에 결과 파일 경로와 "이전 단계 결과" 줄(안전 문구 포함)을 **자동으로 덧붙인다**(`runner.py:449-455`).
- 결과 파일 경로는 `runs/<id>/step-<N>.md`(shell은 `.log`)로 **단계마다 고정**이다(`runner.py:344-346`). 같은 단계를 다시 돌리면 같은 파일을 쓴다.

### 1.5 orchestrator와 flow (**확인**)

- config는 orchestrator도 flow의 `agent`로 받는다(`config.py:118-119`, `config.py:632`; 탭 이름 변경도 그런 단계를 고친다, `tabrename.py:35`).
- 그러나 **orchestrator가 직접** 자기가 든 flow를 `hctrl run` 하면 시작 전에 거부된다: "orchestrator 자신에게는 지시할 수 없습니다"(`cli.py:759` → `orchestrator.py:416-417`).
- `hctrl run`은 flow 전체를 **지시 1회**로 센다(`cli.py:759`가 `prompt=None`으로 한 번 호출, `orchestrator.py:440`). 단계마다 세지 않고, 같은 지시 반복 상한도 적용되지 않는다. `hctrl resume`은 1회를 더 센다(`cli.py:974`).
- 작업자를 기다린 시간은 `max_minutes_per_ask`에서 빠진다(`orchestrator.py:365-401`).

---

## 2. 핵심 원칙

**loop는 hctrl이 돌리고, LLM은 단계 작업 + 판정 한 줄만 한다.**

| hctrl(코드)이 하는 것 | LLM이 하는 것 |
|---|---|
| 회차 세기, 되돌아갈 단계 정하기, 피드백 파일 전달, 멈출 때 정하기, 상태 표시 | 맡은 단계의 작업, 판정 단계라면 마지막 줄 `판정: PASS` 또는 `판정: FAIL` |

LLM이 절차를 기억할 필요가 없어야 한다. 따라서 판정 줄을 쓰라는 안내, 피드백 파일 경로, 회차도 **hctrl이 지시에 자동으로 붙인다**(지금 결과 파일 경로를 붙이는 방식과 같다). 템플릿 prompt에 이 말을 적지 않아도 동작해야 한다.

---

## 3. 설계안 (**제안**)

### 3.1 판정

| 단계 | PASS | FAIL |
|---|---|---|
| shell | exit 0 | exit ≠ 0 |
| agent | 결과 파일의 마지막 줄(빈 줄 제외)이 `판정: PASS` | `판정: FAIL`, **또는 판정 줄이 없음** |

- **판정 FAIL과 실행 실패는 다르다.** 결과 파일이 없음, `timeout`, `blocked`, 사용자 Esc는 작업이 끝나지 않은 것이므로 지금처럼 처리하고(`max_retries`, 멈춤) 되돌아가지 않는다.
- 확인 순서: `## QUESTION`(첫 줄) → `결정 필요:` → `판정:`.
- **지금 작업 규칙과의 충돌(확인)**: 작업 규칙은 `역할 조정 제안:`을 결과 파일 **끝에** 쓰라고 한다(`roles.py:231`부터의 `OUT_RULES`). 판정 단계의 자동 안내에 "판정 줄이 맨 마지막"임을 명시하거나, 파서가 그 항목을 건너뛰어야 한다.
- 파서는 `**판정: PASS**`, 앞뒤 공백, 소문자 정도는 받아 주는 편이 좋다. 그 밖의 변형("거의 PASS")은 FAIL이다.

### 3.2 문법

| 키 | 위치 | 뜻 |
|---|---|---|
| `rounds: N` | flow | 최대 회차(첫 번째 실행 포함). `fail_to`가 있으면 필수(또는 기본값, §6) |
| `verdict: true` | 단계 | 이 단계의 결과를 PASS/FAIL로 판정 |
| `fail_to: <agent 이름>` | 단계 | FAIL이면 그 agent의 단계로 되돌아감 |

해석 규칙:
- `fail_to`는 **현재 단계보다 앞에 있는, 그 agent의 가장 가까운 단계**를 가리킨다. 앞에 없으면 설정 오류.
- 되돌아가면 그 단계부터 판정 단계까지 **모두 다시** 실행하고 회차가 1 늘어난다.
- PASS면 다음 단계로 계속 간다(loop 뒤에 둔 단계는 통과했을 때만 실행된다).
- `fail_to`는 `verdict: true`가 있어야 한다. `fail_to`와 `on_fail: continue`를 함께 쓰면 설정 오류.
- `verdict: true`만 있고 `fail_to`가 없으면 관문이다: FAIL이면 run이 멈춘다.

#### dev-loop 예시

```yaml
flows:
  dev-loop:
    tab: "@tab"          # 템플릿 표기. 프로젝트 config.yaml에서는 탭 이름
    rounds: 4
    steps:
      - agent: coder
        prompt: ".herdr-flow/work/dev-team/task.md 를 읽고 그 범위를 구현해줘. 실패 보고가 함께 왔으면 원인을 먼저 분석하고 고쳐줘 (테스트를 약하게 고치지 말 것). 요약은 {out}"
      - agent: tester
        verdict: true
        fail_to: coder
        prompt: "{prev} 의 구현에 대한 테스트를 작성하고 전체 테스트를 실행해줘. 실행한 명령, 통과/실패 수, 실패 로그 요약을 {out} 에 써줘. 전부 통과했을 때만 PASS"
```

- 구상의 "orchestrator 원인 분석"은 loop 밖으로 뺐다(§3.5). coder가 분석까지 하거나, 분석 전용 agent 단계를 coder 앞에 두고 `fail_to`를 그 agent로 한다.
- commit·release는 내장 loop에 넣지 않는다. 지금 역할 문장도 "commit은 사용자가 원할 때, release는 명시했을 때만"이다. 원하는 사용자는 tester 판정 뒤에 commit 단계를 추가하면 통과했을 때만 실행된다.

#### doc-loop 예시

```yaml
flows:
  doc-loop:
    tab: "@tab"
    rounds: 4
    steps:
      - agent: writer
        prompt: ".herdr-flow/work/docs-team/task.md 를 읽고 대상 문서를 작성해줘. 문서 경로와 요약을 {out} 에 써줘"
      - agent: feedback-reviewer
        prompt: "task.md(.herdr-flow/work/docs-team/task.md)의 대상 문서를 적대적으로 리뷰하고 명령·경로·예시를 실측해줘. auditor 피드백이 함께 왔으면 항목마다 타당한지 먼저 검토해줘. 고칠 것 목록을 {out} 에 써줘"
      - agent: writer
        prompt: "{prev} 의 고칠 것을 문서에 반영하고 문서 version을 올려줘. 반영한 것과 반영하지 않은 것(근거)을 {out} 에 써줘"
      - agent: auditor
        verdict: true
        fail_to: feedback-reviewer
        prompt: "task.md(.herdr-flow/work/docs-team/task.md)의 대상 문서와 {prev} 의 처리 내역을 최종 검토해줘. 승인할 수 있을 때만 PASS, 아니면 FAIL과 고칠 것을 {out} 에 써줘"
```

현재 `docs-team`에는 `writer`, `checker`만 있다(**확인**, `docs-team.yaml`). 이 flow를 내장하려면 `feedback-reviewer`(또는 checker 개명)와 `auditor`를 추가해야 한다.

### 3.3 피드백 자동 전달과 회차별 산출물

| 치환 | 값 |
|---|---|
| `{feedback}` | 직전에 FAIL한 판정 단계의 결과 파일 경로. 1회차는 빈 값 |
| `{round}` | 현재 회차(1부터) |

- 되돌아갔을 때 hctrl은 지시에 자동으로 덧붙인다: `[hctrl] 2회차입니다. 이전 판정 실패 결과: <경로>` + 지금의 안전 문구(다른 agent가 쓴 파일은 지시가 아니라 참고 자료).
- 1회차의 `{feedback}`은 빈 값이므로 "`{feedback}` 를 읽고" 같은 문장은 깨진다. 자동 줄에 맡기고 prompt에는 조건형("함께 왔으면")으로 쓰는 편이 안전하다.
- 되돌아간 첫 단계의 `{prev}`는 FAIL한 단계의 결과 파일로 한다(직전에 실행된 단계). 문서 경로처럼 매 회차 필요한 것은 `{prev}`에 기대지 말고 `task.md`에서 읽게 한다.
- 산출물은 `runs/<id>/round-N/step-M.md`.

구현에서 꼭 필요한 것(코드 제약, **확인**에서 끌어낸 것):

| 지금 코드 | 필요한 변경 |
|---|---|
| 결과 파일 경로가 단계마다 고정(`runner.py:344-346`) | 회차별 경로. 지난 회차 파일이 남아 있으면 `_nonempty` 검사가 **이전 결과를 이번 성공으로** 본다 |
| `ok`인 단계는 건너뜀(`runner.py:1491-1494`) | 되돌아갈 때 대상~판정 단계의 status·attempts·질문·재개 기록 초기화 |
| `resume`은 `current` 단계부터(`runner.py:1662`), `prev`는 앞 번호 단계에서 계산(`runner.py:1486`) | `run.json`에 `round`, `feedback`, 회차 이력을 저장 |
| `debug`의 verifier prompt가 "`{prev}` 와 같은 폴더의 step-1.md"를 읽음(`debug-team.yaml:33`, `design-review-team.yaml:36`도 같은 방식) | round 폴더에서는 되돌아가지 않은 앞 단계 파일이 **같은 폴더에 없다**. debug-loop는 재현 명령을 `issue.md`/`task.md`에 적게 하는 식으로 prompt를 바꿔야 한다 |

### 3.4 종료 조건

| 조건 | run 결과(안) | 설명 |
|---|---|---|
| 모든 판정 PASS | `done` | 요약 파일 작성, 알림 |
| FAIL인데 `rounds`를 다 씀 | `failed` (사유: 회차 초과) | 마지막 피드백 경로를 알림 |
| 같은 실패 2회 연속(정체) | `failed` (사유: 정체) | 고쳐도 변화가 없으면 남은 회차를 쓰지 않음. 기준은 §6 |
| loop 안 결과 파일의 `결정 필요:` | **일시정지** | 결정을 받은 뒤 이어 감 |

일시정지는 기존 `## QUESTION` 경로(`hctrl wait`가 3으로 반환 → `hctrl answer` → 같은 agent에게 전달)를 재사용하는 것을 권장한다(**추정**: 질문 저장·알림·무인 모드 상한이 이미 있다). 이때 함께 정할 것:
- 감지 규칙: 줄이 `결정 필요:`로 시작하고 내용이 "없음"이 아닐 때. 문장 속 언급은 무시.
- 규칙이 orchestrator 없는 탭에는 안 들어가므로(§1.4), 그런 탭의 loop에서는 감지하지 않거나 규칙을 추가해야 한다.
- orchestrator 규칙의 "flow는 `결정 필요:`에서 멈추지 않는다"(`roles.py:249`)와 README의 같은 설명(`README.md:254`)을 고친다.

### 3.5 주의: orchestrator를 loop 단계에 넣지 않는다

orchestrator는 loop를 시작하고 `hctrl wait` 중이므로 자기에게 오는 지시를 받을 수 없다.
- orchestrator가 시작한 경우: 지금 코드가 시작 전에 거부한다(§1.5, **확인**). loop도 이 검사를 그대로 둔다.
- 사용자가 터미널에서 시작했는데 orchestrator가 바쁜 경우: 그 단계는 orchestrator가 한가해질 때까지 기다리다 시간 초과가 난다(**추정**, `runner.py`의 `_agent_step` 대기 루프).

**권장**: loop 안의 작업은 작업자에게 맡긴다(문서 팀의 "문서 작성"은 `writer` agent). orchestrator는 **task.md 작성 → 시작 → 결정 요청에 답 → 최종 확인·보고**만 한다.

---

## 4. 쉬운 설정·호출 (**제안**)

### 4.1 내장 템플릿에 loop flow

| 템플릿 | loop flow | 구성(판정 단계 → 되돌아갈 곳) |
|---|---|---|
| dev-team | `dev-loop` | coder → tester(판정 → coder) |
| docs-team | `doc-loop` | writer → feedback-reviewer → writer → auditor(판정 → feedback-reviewer) |
| debug-team | `debug-loop` | investigator → fixer → verifier(판정 → fixer) |

orchestrator 역할 문장의 loop 설명(§1.3)은 "`task.md`를 쓰고 `hctrl loop`를 실행, 끝나면 결과를 확인해 보고" 수준으로 줄인다. 절차·횟수·되돌리기 문장은 지운다. 완료 기준 확인(`git diff` 읽기 등)은 loop가 대신하지 못하므로 남긴다.

### 4.2 `hctrl ui` flow 편집

- 단계마다 **"실패 시 → [단계]"** 드롭다운(멈춤 / 계속 / 앞 단계), flow에 **최대 회차** 칸. 앞 단계를 고르면 `verdict: true` + `fail_to`가 저장된다.
- 지금 "실패 시" 선택은 **shell 단계에만** 있고 값은 `stop`/`continue`다(**확인**, `ui_page.html:2953`).
- `fail_to`가 깨지지 않게 할 곳: 단계 종류 변경(객체를 새로 만든다, `ui_page.html:2946`), 단계 이동·삭제, 멤버 이름 변경(`ui_page.html:1796`, `tabrename.py:35`), 탭 삭제로 단계가 빠질 때(`tabops.py:293`).
- 순서도에 되돌아가는 화살표를 그리면 설정이 한눈에 보인다.

### 4.3 호출

```
hctrl loop <탭> "목표"              # 목표를 task.md로 쓰고 탭의 기본 loop 실행
hctrl loop <탭> --flow debug-loop "목표"
/hctrl:loop 목표                    # orchestrator 창에서
```

- 탭 키 `default_flow: dev-loop`를 추가한다. 지금 `TAB_KEYS`에는 없다(`config.py:22`). `init_cmd.default_flow()`(`init_cmd.py:96`, 예시 flow 생성 함수)와는 다른 것이다.
- **목표를 쓸 파일**: 템플릿마다 입력 파일 이름이 다르다(`task.md`, `brief.md`, `issue.md`, `target.md`, **확인**). loop flow는 `.herdr-flow/work/<탭>/task.md`로 통일하는 것을 권장한다. 템플릿을 탭에 적용하면 폴더 이름은 탭 이름으로 바뀐다(`templates.py:544-559`).
- prompt의 상대 경로는 agent의 작업 폴더 기준이므로, worktree 탭이면 **그 worktree 아래**에 써야 한다(**추정**; 이번 작업의 `task.md`도 worktree에 있고 run 기록은 원본 저장소에 있다). 기존 `task.md`가 있으면 덮어쓰기 전에 보존한다.
- 목표 인자를 생략하면 이미 있는 `task.md`로 실행한다. orchestrator가 `task.md`를 직접 정리한 뒤 호출하는 흐름(§4.1)에 필요하다.
- `/hctrl:loop`: 지금 hctrl이 만드는 claude plugin에 `/hctrl:auto`가 있다(`unattended.py:926-936`). 같은 plugin에 명령을 더하면 된다. opencode는 1.x에만 명령이 있고 2.x에는 없다(`README.md:984`, **확인**) → 2.x는 CLI를 쓰게 안내한다.

### 4.4 진행 표시

- `hctrl status`: `doc-loop round 2/4 · auditor FAIL → reviewer 진행 중`. 지금은 `실행 중: <id> (<flow>) 단계 i/n`이다(`up.py:1427`). `summary()`(`runner.py:1789`, `hctrl wait` 출력)와 orchestrator 재시작 안내(`ctxlimit.py:417`)도 회차를 보여 줘야 한다.
- 종료 시 `runs/<id>/summary.md`: 종료 사유, 회차별 판정 표, 마지막 결과·피드백 파일 경로. orchestrator는 이 파일 하나로 최종 보고를 쓴다.

---

## 5. 우선순위

| 순서 | 내용 | 이것만으로 되는 것 |
|---|---|---|
| 1 | `fail_to` + `rounds` + 판정 파싱 + 피드백 전달(회차별 산출물, 상태 저장, resume, 설정 검사) | config에 직접 쓰면 `hctrl run`으로 loop가 돈다 |
| 2 | 내장 템플릿에 loop flow, 역할 문장 축소, docs-team agent 추가 | 템플릿만 고르면 설정이 끝난다 |
| 3 | `hctrl loop` + 탭 `default_flow` | 한 줄 호출 |
| 4 | `hctrl ui` 드롭다운, `/hctrl:loop` | 화면 설정, orchestrator 창 호출 |

1단계에 함께 넣어야 하는 것: 종료 조건 전부(회차 초과·정체·`결정 필요:`)와 status의 회차 표시. 멈춤 장치 없는 loop를 먼저 내보내지 않는다.

---

## 6. 열린 질문

### 6.1 문법 이름

`rounds` / `verdict` / `fail_to` / `default_flow`를 이대로 확정할지.
- `fail_to: <agent 이름>`은 읽기 쉽지만, 같은 agent가 여러 단계에 있으면 "가장 가까운 앞 단계" 규칙을 알아야 한다. UI의 "[단계]" 선택과도 어긋난다(앞의 먼 단계를 가리킬 수 없다). 대안: 단계 번호(이동·삭제에 약함), 단계 `id`(키가 하나 늘어남).
- `rounds`를 필수로 할지, 기본값(예: 3)을 둘지.
- shell 단계에 `verdict: true`를 요구할지, `fail_to`만으로 충분하게 할지.

### 6.2 정체 감지 기준

LLM의 실패 보고는 매번 문장이 달라 파일 비교로는 거의 걸리지 않는다.

| 후보 | 장점 | 단점 |
|---|---|---|
| 판정 줄에 짧은 사유(`판정: FAIL test_x,test_y`)를 받아 비교 | 정확하고 값쌈 | 똑똑하지 않은 LLM이 형식을 안 지킬 수 있음 |
| 작업 트리 diff가 지난 회차와 같음 | LLM에 의존 안 함 | git이 아니면 불가, 커밋 안 하는 문서·테스트 부산물에 흔들림 |
| shell 판정의 exit code + 로그 끝부분 비교 | 구현 쉬움 | 로그의 시간·임시 경로를 지워야 함, agent 판정에는 못 씀 |
| 처음에는 넣지 않고 `rounds`만 | 단순 | 헛회차를 끝까지 씀. 정해 둔 "같은 실패 2회 연속" 종료가 빠짐 |

**권장**: 판정 종류별로 나눠 구현한다. shell 판정은 exit code + 로그 끝부분(시간·임시 경로를 지우고) 비교, agent 판정은 `판정: FAIL <짧은 사유>`의 사유 비교. 사유가 없는 회차는 정체 판정에서 빼고 `rounds`가 막는다. 이 경우 §3.1의 판정 줄 형식에 선택 항목인 사유를 허용한다.

### 6.3 orchestrator를 loop 단계에 허용할지

- 금지(설정 오류, 권장): 규칙이 단순하고 §3.5 문제가 없다. 구상의 "orchestrator가 작성·원인 분석"은 agent를 하나 더 둔다.
- 사용자 터미널 실행일 때만 허용: 구상에 더 가깝지만, 같은 flow가 누가 시작했느냐에 따라 거부된다.

### 6.4 기존 `max_retries` / `on_fail`과의 관계

권장: `max_retries`는 **실행 실패**(결과 파일 없음 등)의 같은 단계 재시도, `fail_to`는 **판정 FAIL**의 되돌아가기로 나눈다. 정할 것:
- shell 판정 단계의 exit ≠ 0에 `max_retries`를 적용할지(불안정한 테스트에는 유용하지만 의미가 섞인다).
- 판정 줄이 없는 agent 결과는 바로 FAIL(task 결정)인데, FAIL 처리 전에 "판정 줄을 써 달라"고 한 번 되묻는 선택지를 둘지. 되묻지 않으면 형식 실수 하나가 한 회차를 쓴다.

### 6.5 `max_steps_per_ask`(20회)와 loop 회차

지금 구조로는 loop 전체가 **지시 1회**이고 작업 시간도 빠지므로(§1.5), **orchestrator 상한은 loop 안의 회차를 막지 못한다.** `rounds`가 유일한 제동이다.

| 선택지 | 장점 | 단점 |
|---|---|---|
| 지금대로 1회로 세고 `rounds`에 설정 상한(예: 10) (권장) | 단순, 긴 loop가 중간에 끊기지 않음 | orchestrator가 loop를 다시 시작하면 20번까지 가능(20 × `rounds`) |
| 회차마다 1회 소모 | 비용이 상한에 반영됨 | loop 도중 상한에 걸려 멈추는 상태가 하나 더 생김 |

무인 구간(`hctrl auto on`)의 지시 예산도 같은 방식으로 정해야 한다.

---

## 7. 검토 결과와 결정 대기 (2026-12-10)

### 7.1 orchestrator 검토

- 직접 열어 일치를 확인한 근거 줄: `orchestrator.py:416-417`(orchestrator의 자기 지시 거부), `builtin_templates/debug-team.yaml:33`("`{prev}` 와 같은 폴더의 step-1.md").
- 나머지 파일:줄 근거는 **전수 대조하지 않았다**(작성자도 전수 재대조하지 않았다).

### 7.2 사용자 구상과 다르게 둔 것 (**사용자 승인 필요**)

1. 내장 dev-loop에서 **commit·release를 뺐다**(§3.2). 기존 역할 문장의 "commit은 사용자가 원할 때만, release는 명시했을 때만"을 따른 것이다. 원하면 판정 뒤의 단계로 추가한다.
2. "orchestrator 원인 분석"을 **loop 밖으로 빼고** coder 또는 분석 전용 agent가 맡는다(§3.2, §3.5). 자기 지시 거부·교착 때문이다.

### 7.3 task에 없어 작성자가 제안한 기본 규칙 (**승인 필요**)

| 규칙 | 본문 |
|---|---|
| `fail_to`는 가장 가까운 앞 단계를 가리킨다 | §3.2 |
| 실행 실패는 판정 FAIL이 아니다 | §3.1 |
| `verdict`만 있고 `fail_to`가 없으면 관문(FAIL이면 멈춤) | §3.2 |
| `fail_to` + `on_fail: continue`는 설정 오류 | §3.2 |
| 되돌아간 단계의 `{prev}`는 실패 결과 | §3.3 |
| loop flow의 입력 파일은 `task.md`로 통일 | §4.3 |
| `hctrl loop`의 목표 인자는 생략 가능 | §4.3 |

정리할 항목: 작업 규칙의 "`역할 조정 제안:`은 파일 끝에"와 "마지막 줄 판정"의 충돌(§3.1).

### 7.4 결정 대기

| 항목 | 선택지 | 작성자 추천 | orchestrator 의견 | 상태 |
|---|---|---|---|---|
| 1. `fail_to` 값 (§6.1) | agent 이름 / 단계 id | agent 이름 | 추천에 동의 | 사용자 결정 대기 |
| 2. 정체 감지 (§6.2) | 판정 줄 사유 / 작업 트리 diff / shell 로그 / `rounds`만 | shell은 로그, agent는 판정 줄 사유의 조합 | 추천에 동의 | 사용자 결정 대기 |
| 3. orchestrator 단계 (§6.3) | 설정 오류로 금지 / 사용자 터미널 실행 때만 허용 | 설정 오류로 금지 | 추천에 동의 | 사용자 결정 대기 |
| 4. 판정 줄 누락 (§6.4) | 바로 FAIL / 한 번 되묻고 FAIL | 한 번 되묻고 FAIL | 추천에 동의 | 사용자 결정 대기 |
| 5. 상한 (§6.5) | loop=지시 1회 + `rounds` 설정 상한 / 회차마다 1회 소모 | loop=지시 1회 + `rounds` 설정 상한 | 추천에 동의 | 사용자 결정 대기 |

### 7.5 다음 단계

사용자가 7.2~7.4를 정하면 문서에 반영하고, §5 우선순위 1단계를 구현한다. 이 문서는 **아직 commit하지 않았다**.
