# 팀 loop: "통과·승인까지 반복"을 hctrl이 돌리기

작성일: 2026-12-10. **개정일: 2026-12-12** (사용자 확정 반영).
근거: 이 저장소 코드 읽기 + 사용자 구상 + orchestrator 결정. 파일:줄은 `514b612`(v2.35.1) 기준이다(처음 작성은 `7b4dee4`, v2.34.0).
이 문서는 조사·설계 정리로 시작했고, **첫 버전은 1~4단계로 구현되었다**(브랜치 `feat/loop`: 1단계 `82bf4b4`, 2단계 `45c6e87`, 3단계 `2e0c955`, 4단계 설정 화면). **구현 상태**: §3의 문법·판정, §4.1·§4.3~4.7의 명령(`hctrl loop`, `loop add`, `--continue`)과 설정 화면(§4.2의 표시·추가·테스트 명령 등록)이 모두 있다. 아직 없는 것은 §5의 "다음 버전"이다(이미 있는 loop의 순서·판정·회차 고치기, `doc-loop`, `debug-loop`, `/hctrl:loop`, 정체 감지). 아래 본문의 "제안"·"아직 없다"는 설계 당시의 말이며, 설계와 다르게 구현한 곳은 각 절과 §6.2·§7.5에 적었다.
표기: **확인** = 코드를 읽어 확인(파일:줄, 실행해 본 것은 아님), **추정** = 읽기에서 끌어낸 것, **제안** = 설계안, **확정** = 사용자가 2026-12-11·12-12에 승인한 것. 파일:줄은 설계 당시 코드 기준이라 지금과 다를 수 있다.
경로는 따로 적지 않으면 `src/herdr_ctl/` 아래다.
남은 결정은 §6, 결정 이력은 §7에 있다.

---

## 요약

### 사용 모습

기본은 orchestrator에게 말로 시키는 것이다(**확정**).

```
사용자      : 로그인 오류 고쳐줘, loop로
orchestrator: 목표·범위·완료 기준을 task.md에 정리 → loop 시작 → 대기
hctrl       : coder → tester(판정) → 불합격이면 coder로 되돌아감 (기본 3회까지)
orchestrator: 결과 확인 후 보고
```

테스트 명령을 알려 주면 tester 대신 그 명령의 exit code로 판정한다(**확정**, §3.2).

개발이 아닌 일도 순서·판정자·되돌릴 곳만 말하면 새 loop를 만든다(**확정**, §4.6).

```
사용자      : 블로그 글을 loop로 써줘 (조사 → 작성 → 검토, 불합격이면 작성부터)
orchestrator: 초안을 보여 주고 모르는 것만 물음 → 동의 → hctrl이 flow 추가
```

말을 하지 않아도 설정 화면의 [+ loop 추가]로 만들 수 있고(§4.2), 필요한 때에는 orchestrator가 loop를 제안한다(**확정**, §4.7).

CLI는 보조다.

```
hctrl loop <탭>                    # 정리해 둔 task.md로 시작
hctrl loop --continue "의견"       # 회차를 다 쓰고 끝난 loop에 의견을 주고 더 돌림
hctrl loop add <탭>                # 새 loop 만들기 (명령 이름은 제안, §4.6)
```

목표 한 줄로 시작하는 `hctrl loop <탭> "목표"`는 두지 않는다. loop가 없는 탭에서 "loop로 해줘"라고 하면 orchestrator가 대화로 동의를 받아 추가한다(§4.6). loop가 도는 탭에는 다른 지시(`hctrl send`/`hctrl run`)를 받지 않는다(§4.5).

설정의 핵심은 `fail_to` 하나다. 이 키가 있는 단계가 판정 단계이고, 불합격이면 거기 적은 agent의 단계로 되돌아간다.

```yaml
- agent: tester
  fail_to: coder
  prompt: "{prev} 의 구현을 테스트해줘. 결과는 {out}"
```

### 첫 버전 범위 (**확정**)

| 첫 버전 | 다음 버전 |
|---|---|
| `fail_to`, 개발용 loop, `hctrl loop`, 회차 표시를 한 번에 | 문서 loop(`doc-loop`), 디버그 loop(`debug-loop`) |
| 멈춤 장치: 회차 상한, `결정 필요:`·질문에서 일시정지 | `hctrl ui`에서 이미 있는 loop 고치기 |
| 시작 전 `task.md`·완료 기준 검사, `--continue` | 정체 감지 |
| 테스트 기준선(시작 때 1회 실행), 탭당 loop 하나 | |
| 새 loop 만들기(orchestrator 대화, 터미널, 설정 화면), 탭을 템플릿으로 저장해 재사용 | |
| `hctrl ui`의 loop 표시(읽기 전용)와 [+ loop 추가] | |
| 사용자가 loop를 알게 되는 곳(§4.7) | |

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
- `on_fail`은 `stop` | `continue`뿐이다(`config.py:37`, `config.py:696-699`).
- 실행기는 단계 번호를 **앞으로만** 옮긴다(`runner.py:1599-1623`). 성공했거나 `failed` + `on_fail: continue`면 다음 단계로 가고, 그 밖은 run이 끝난다. `blocked`·`timeout`은 `continue`여도 멈춘다(`runner.py:1616`).
- `max_retries`는 **같은 단계**를 다시 시도한다(`runner.py:1552-1571`). 재시도하면 안 되는 실패(`no_retry`)는 횟수가 남아도 다시 보내지 않는다.
- 앞 단계로 되돌아가는 표현, 회차 개념은 없다.
- 알 수 없는 키는 **설정 오류**다(`config.py:260-263`). 새 키를 쓴 config·템플릿은 이전 버전 hctrl이 거부한다.

### 1.2 "성공"의 뜻: 결과 파일이 있으면 ok (**확인**)

- agent 단계는 결과 파일이 비어 있지 않고 첫 줄이 `## QUESTION`이 아니면 `ok`다(`runner.py:1081-1085`, `runner.py:392-394`). 파일에 "테스트 3개 실패"라고 적혀 있어도 `ok`다. **내용의 합격·불합격을 hctrl은 모른다.**
- shell 단계는 exit code가 0이 아니면 `failed`다(`runner.py:1546-1548`). 합격 판정을 이미 하고 있는 유일한 곳이다.

### 1.3 loop는 orchestrator 역할 문장에만 있다 (**확인**)

내장 flow는 한 번 지나가는 순차 실행이고, 반복은 LLM이 읽는 문장이다.

| 템플릿 | flow | 반복 문장 |
|---|---|---|
| `builtin_templates/dev-team.yaml` | `dev`: coder → tester → coder (`:21-29`) | "해당 agent에 구체적으로 수정을 지시한다 (같은 문제로 최대 3회)" (`:45`) |
| `docs-team.yaml` | `docs`: writer → checker → writer (`:19-27`) | "writer에게 구체적으로 수정을 지시한다 (최대 3회)" (`:39`) |
| `debug-team.yaml` | `debug`: investigator → fixer → verifier (`:25-33`) | "fixer에게 다시 지시하고 … (최대 3회)" (`:49`) |
| `design-review-team.yaml` | `design-review` 등 | "blocker가 없거나 3회를 채우면 멈춘다" (`:59`, `:61`) |

이 "3회"를 세는 코드는 없다. 상한 `max_retries_per_agent`는 **글자가 같은 지시**의 반복만 세므로(`orchestrator.py:431-436`), LLM이 문구를 바꾸면 걸리지 않는다.

### 1.4 `결정 필요:`와 치환 (**확인**)

- flow는 중간 단계의 `결정 필요:`에서 **멈추지 않는다**. orchestrator 규칙이 그렇게 안내하고(`roles.py:249`), 실행기에는 그 문구를 읽는 코드가 없다.
- 멈추는 경로는 `## QUESTION`뿐이다: run이 `question` 상태로 답을 기다리고, 답이 없으면 `blocked`로 끝난다(`runner.py:1089-1095`, `runner.py:934-959`).
- `결정 필요:` 작성 규칙은 **orchestrator가 있는 탭**의 작업 agent에게만 들어간다(`roles.py:258-259`).
- 치환은 `{out}`, `{prev}` 둘이다(`runner.py:371-372`). hctrl은 지시 끝에 결과 파일 경로와 "이전 단계 결과" 줄(안전 문구 포함)을 **자동으로 덧붙인다**(`runner.py:472-478`).
- 결과 파일 경로는 `runs/<id>/step-<N>.md`(shell은 `.log`)로 **단계마다 고정**이다(`runner.py:366-368`). 같은 단계를 다시 돌리면 같은 파일을 쓴다.

### 1.5 orchestrator와 flow (**확인**)

- config는 orchestrator도 flow의 `agent`로 받는다(`config.py:119-120`, `config.py:658`; 탭 이름 변경도 그런 단계를 고친다, `tabrename.py:35`).
- 그러나 **orchestrator가 직접** 자기가 든 flow를 `hctrl run` 하면 시작 전에 거부된다: "orchestrator 자신에게는 지시할 수 없습니다"(`cli.py:759` → `orchestrator.py:417-418`).
- `hctrl run`은 flow 전체를 **지시 1회**로 센다(`cli.py:759`가 `prompt=None`으로 한 번 호출, `orchestrator.py:441`). 단계마다 세지 않고, 같은 지시 반복 상한도 적용되지 않는다. `hctrl resume`은 1회를 더 센다(`cli.py:974`).
- 작업자를 기다린 시간은 `max_minutes_per_ask`에서 빠진다(`orchestrator.py:366-402`).

---

## 2. 핵심 원칙

**loop는 hctrl이 돌리고, LLM은 단계 작업 + 판정 한 줄만 한다.** 테스트 명령으로 판정할 수 있으면 판정도 LLM에 맡기지 않는다.

| hctrl(코드)이 하는 것 | LLM이 하는 것 |
|---|---|
| 회차 세기, 되돌아갈 단계 정하기, 피드백 파일 전달, 멈출 때 정하기, 상태 표시, shell 판정 | 맡은 단계의 작업, agent가 판정 단계라면 마지막 줄 `판정: PASS` 또는 `판정: FAIL` |

LLM이 절차를 기억할 필요가 없어야 한다. 따라서 판정 줄을 쓰라는 안내, 피드백 파일 경로, 회차도 **hctrl이 지시에 자동으로 붙인다**(지금 결과 파일 경로를 붙이는 방식과 같다). 템플릿 prompt에 이 말을 적지 않아도 동작해야 한다.

---

## 3. 설계안 (**제안**, **확정** 표시한 것은 승인됨)

### 3.1 판정

`fail_to`가 있는 단계가 판정 단계다(**확정**). 판정 여부를 켜는 별도 키는 없다. 처음 안의 `verdict` 키는 폐기했다.

| 판정 단계 | PASS | FAIL |
|---|---|---|
| shell | exit 0 | exit ≠ 0 (기준선에 실패가 있으면 새로 생긴 실패, 아래) |
| agent | 결과 파일의 마지막 줄(빈 줄 제외)이 `판정: PASS` | `판정: FAIL`, 또는 한 번 되물은 뒤에도 판정 줄이 없음 |

- 판정 줄이 없으면 **한 번 되묻고**, 그래도 없으면 FAIL이다(**확정**).
- **판정 FAIL과 실행 실패는 다르다.** 결과 파일이 없음, `timeout`, `blocked`, 사용자 Esc는 작업이 끝나지 않은 것이므로 지금처럼 처리하고(`max_retries`, 멈춤) 되돌아가지 않는다(**확정**).
- shell 판정 단계의 FAIL은 `max_retries`로 같은 단계를 다시 돌리지 않고 **바로 `fail_to`로 되돌아간다**. `max_retries`는 실행 실패에만 쓴다(**확정**). 지금은 exit ≠ 0이 `failed`가 되어 `max_retries`만큼 다시 도므로(`runner.py:1546-1571`, **확인**) 바꿔야 한다.
- 확인 순서: `## QUESTION`(첫 줄) → `결정 필요:` → `판정:`.
- 판정 줄은 **항상 결과 파일의 맨 마지막 줄**이다. `역할 조정 제안:`은 그 앞에 쓰도록 판정 단계의 자동 안내에 명시한다(**확정**). 지금 작업 규칙은 그 항목을 파일 **끝에** 쓰라고 하므로(`roles.py:231`부터의 `OUT_RULES`, **확인**) 안내가 필요하다.
- 파서는 `**판정: PASS**`, 앞뒤 공백, 소문자 정도는 받아 주는 편이 좋다. 그 밖의 변형("거의 PASS")은 FAIL이다.

#### 잘못된 PASS 막기 (**확정**)

개발 loop는 **가능하면 테스트 명령(shell 단계)의 exit code로 판정한다.** 다만 내장 `dev-loop`는 프로젝트의 테스트 명령을 모르므로 **기본은 tester(agent) 판정**이고, 사용자가 명령을 알려 주면 shell 단계로 판정한다(**확정**, §3.2). LLM 판정은 잘못 통과시킬 수 있으므로 설정 화면에서 테스트 명령을 등록하도록 안내한다(**확정**, §4.2).

원래 실패하던 테스트가 있으면 합격 기준은 **"새로 생긴 실패 없음"**이다. exit code만으로는 새 실패와 원래 실패를 구분하지 못하므로 기준선을 잡는다. 테스트 명령(shell) 판정의 방식은 다음과 같다(**확정**).

1. loop를 시작할 때 테스트 명령을 **1회** 실행한다.
2. 전부 통과하면 이후에는 exit code로 판정한다.
3. 실패가 있으면 실패 목록을 저장하고, **새로 생긴 실패만** FAIL로 한다.
4. 실패 목록을 읽을 수 없으면 **시작하지 않고** 이유와 방법(아래의 B·C)을 안내한다.

비용은 시작할 때 테스트 1회만큼의 시간이다.

- 실패 목록의 형식은 **JUnit XML**이다(**확정**). 원래 실패가 있을 때만 필요하고, 전부 통과하면 exit code만 본다. XML 파일을 hctrl이 받는 방법은 §6.1.
- agent 판정에는 첫 버전에서 기준선이 **없다**(**확정**). "새로 생긴 실패"를 따지려면 그 agent가 스스로 판단한다. 따라서 기본 `dev-loop`에는 아래의 기준선이 적용되지 않고, 테스트 명령을 알려 준 뒤부터 적용된다.
- 알아 둘 한계: 불안정한 테스트, 이름이 바뀐 테스트, 수집 오류(많은 테스트가 한꺼번에 빠짐)에 약하다. 시작할 때 작업 트리에 이미 있던 변경도 기준선에 들어간다.

채택하지 않은 선택지:

| 선택지 | 채택하지 않은 이유 |
|---|---|
| B. 알려진 실패를 명령에서 제외(`--deselect` 등) | 사람이 목록을 관리하고, 제외한 테스트가 더 나빠져도 모른다. 목록을 읽을 수 없을 때의 방법으로 안내한다 |
| C. 기준선과 비교해 exit code를 내는 프로젝트 스크립트를 `run`에 적기 | 스크립트를 만들어야 해 "쉽게 설정"과 거리가 있다. 목록을 읽을 수 없을 때의 방법으로 안내한다 |
| D. tester(agent)가 비교해 판정 | LLM에 의존해, 잘못된 PASS를 막자는 목적에 어긋난다 |

### 3.2 문법

| 키 | 위치 | 뜻 |
|---|---|---|
| `fail_to: <agent 이름>` | 단계 | 이 단계를 판정 단계로 만들고, FAIL이면 그 agent의 단계로 되돌아감 |
| `rounds: N` | flow, 선택 | 최대 회차(첫 번째 실행 포함). 생략하면 **3**, 최댓값 **10**(**확정**) |

`fail_to` 하나면 loop가 동작한다(**확정**). `fail_to`의 값은 agent 이름이다(**확정**).

해석 규칙:
- `fail_to`는 **현재 단계보다 앞에 있는, 그 agent의 가장 가까운 단계**를 가리킨다. 앞에 없으면 설정 오류. (**확정**)
- 되돌아가면 그 단계부터 판정 단계까지 **모두 다시** 실행하고 회차가 1 늘어난다.
- PASS면 다음 단계로 계속 간다(loop 뒤에 둔 단계는 통과했을 때만 실행된다).
- `fail_to`와 `on_fail: continue`를 함께 쓰면 설정 오류. (**확정**)
- `fail_to`가 있는 flow(= **loop flow**)에는 orchestrator 단계를 둘 수 없다. 설정 오류(**확정**, §3.5).

#### dev-loop 예시 (첫 버전)

**기본: tester가 판정한다**(**확정**).

```yaml
flows:
  dev-loop:
    tab: "@tab"          # 템플릿 표기. 프로젝트 config.yaml에서는 탭 이름
    steps:               # rounds를 생략하면 3
      - agent: coder
        prompt: ".herdr-flow/work/dev-team/task.md 를 읽고 그 범위를 구현해줘. 실패 보고가 함께 왔으면 원인을 먼저 분석하고 고쳐줘 (테스트를 약하게 고치지 말 것). 요약은 {out}"
      - agent: tester
        fail_to: coder
        prompt: "{prev} 의 구현에 대한 테스트를 작성하고 전체 테스트를 실행해줘. 실행한 명령, 통과/실패 수, 실패 로그 요약을 {out} 에 써줘. 새로 생긴 실패가 없을 때만 PASS"
```

**사용자가 테스트 명령을 알려 주면: shell이 판정한다**(**확정**). 아래처럼 tester는 테스트 작성만 하고 shell 단계가 `fail_to`를 갖는 모양이다(**제안**).

```yaml
flows:
  dev-loop:
    tab: "@tab"
    steps:
      - agent: coder
        prompt: ".herdr-flow/work/dev-team/task.md 를 읽고 그 범위를 구현해줘. 실패 보고가 함께 왔으면 원인을 먼저 분석하고 고쳐줘 (테스트를 약하게 고치지 말 것). 요약은 {out}"
      - agent: tester
        prompt: "{prev} 의 구현에 대한 테스트를 작성해줘. 작성한 테스트와 확인한 것을 {out} 에 써줘"
      - shell: build
        run: "python -m pytest -q"     # 사용자가 알려 준 테스트 명령
        fail_to: coder
```

- `dev-team` 템플릿에는 shell 멤버 `build`가 이미 있다(**확인**, `builtin_templates/dev-team.yaml:18-19`). 명령을 알려 주는 방법은 §6.2.
- shell 출력은 `pipefail`로 `step-N.log`에 남는다(**확인**, `runner.py:1530` 부근). 되돌아간 coder는 이 로그를 피드백으로 받는다.
- 테스트 자체가 틀렸으면 coder가 정당하게 고칠 수 없다. 이때는 `결정 필요:`로 멈춘다.
- 구상의 "orchestrator 원인 분석"은 loop 밖으로 뺐다(§3.5). coder가 분석까지 하거나, 분석 전용 agent 단계를 coder 앞에 두고 `fail_to`를 그 agent로 한다.
- commit·release는 내장 loop에 넣지 않는다(**확정**). 원하는 사용자는 판정 단계 뒤에 commit 단계를 추가하면 통과했을 때만 실행된다.

#### doc-loop 예시 (다음 버전)

```yaml
flows:
  doc-loop:
    tab: "@tab"
    steps:
      - agent: writer
        prompt: ".herdr-flow/work/docs-team/task.md 를 읽고 대상 문서를 작성해줘. 문서 경로와 요약을 {out} 에 써줘"
      - agent: feedback-reviewer
        prompt: "task.md(.herdr-flow/work/docs-team/task.md)의 대상 문서를 적대적으로 리뷰하고 명령·경로·예시를 실측해줘. auditor 피드백이 함께 왔으면 항목마다 타당한지 먼저 검토해줘. 고칠 것 목록을 {out} 에 써줘"
      - agent: writer
        prompt: "{prev} 의 고칠 것을 문서에 반영하고 문서 version을 올려줘. 반영한 것과 반영하지 않은 것(근거)을 {out} 에 써줘"
      - agent: auditor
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
- 되돌아간 첫 단계의 `{prev}`는 FAIL한 단계의 결과 파일로 한다(직전에 실행된 단계, **확정**). 문서 경로처럼 매 회차 필요한 것은 `{prev}`에 기대지 말고 `task.md`에서 읽게 한다.
- 그래서 되돌아간 단계는 그 앞 단계의 결과(예: 조사 → 작성에서 조사 결과)를 `{prev}`로 받지 못한다. hctrl이 **자동 줄에 그 결과의 경로를 붙인다**(**확정**). `{prev}` 규칙은 그대로다. 붙이는 것은 바로 앞 단계가 마지막으로 낸 결과이며, 첫 단계로 되돌아가면 붙일 것이 없다(**제안**).
- 산출물은 `runs/<id>/round-N/step-M.md`.

구현에서 꼭 필요한 것(코드 제약, **확인**에서 끌어낸 것):

| 지금 코드 | 필요한 변경 |
|---|---|
| 결과 파일 경로가 단계마다 고정(`runner.py:366-368`) | 회차별 경로. 지난 회차 파일이 남아 있으면 `_nonempty` 검사가 **이전 결과를 이번 성공으로** 본다 |
| `ok`인 단계는 건너뜀(`runner.py:1602-1605`) | 되돌아갈 때 대상~판정 단계의 status·attempts·질문·재개 기록 초기화 |
| `resume`은 `current` 단계부터(`runner.py:1773`), `prev`는 앞 번호 단계에서 계산(`runner.py:1597`) | `run.json`에 `round`, `feedback`, 회차 이력을 저장 |
| `debug`의 verifier prompt가 "`{prev}` 와 같은 폴더의 step-1.md"를 읽음(`debug-team.yaml:33`, `design-review-team.yaml:36`도 같은 방식) | round 폴더에서는 되돌아가지 않은 앞 단계 파일이 **같은 폴더에 없다**. debug-loop(다음 버전)는 재현 명령을 `task.md`에 적게 하는 식으로 prompt를 바꿔야 한다 |

### 3.4 종료 조건과 상한

| 조건 | run 결과(안) | 설명 |
|---|---|---|
| 모든 판정 PASS | `done` | 요약 파일 작성, 알림 |
| FAIL인데 `rounds`를 다 씀 | `failed` (사유: 회차 초과) | 마지막 피드백 경로를 알림. `--continue`로 이어 갈 수 있음(§4.3) |
| loop 안 결과 파일의 `결정 필요:` 또는 `## QUESTION` | **일시정지** | 답을 받은 뒤 이어 감 |

**정체 감지("같은 실패 2회 연속")는 첫 버전에서 제외한다(확정).** 첫 버전의 제동은 회차 상한뿐이므로, 고쳐도 변화가 없는 loop는 남은 회차를 다 쓴다. 다시 볼 때의 후보는 다음과 같다.

| 후보 | 장점 | 단점 |
|---|---|---|
| 판정 줄에 짧은 사유(`판정: FAIL test_x,test_y`)를 받아 비교 | 정확하고 값쌈 | 똑똑하지 않은 LLM이 형식을 안 지킬 수 있음 |
| 작업 트리 diff가 지난 회차와 같음 | LLM에 의존 안 함 | git이 아니면 불가, 커밋 안 하는 문서·테스트 부산물에 흔들림 |
| shell 판정의 exit code + 로그 끝부분 비교 | 구현 쉬움 | 로그의 시간·임시 경로를 지워야 함, agent 판정에는 못 씀 |

**상한**: loop 전체를 orchestrator의 **지시 1회**로 센다(**확정**). 작업 시간도 빠지므로(§1.5) orchestrator 상한은 loop 안의 회차를 막지 못한다. `rounds`가 유일한 제동이며 최댓값은 10이다(**확정**). 무인 구간(`hctrl auto on`)에서도 loop 하나를 지시 1회로 센다(**확정**). 지금도 `hctrl run` 한 번은 무인 구간의 지시 1회다(`orchestrator.py:437-441`, **확인**).

일시정지는 기존 `## QUESTION` 경로(`hctrl wait`가 3으로 반환 → `hctrl answer` → 같은 agent에게 전달)를 재사용하는 것을 권장한다(**추정**: 질문 저장·알림·무인 모드 상한이 이미 있다). 이때 함께 정할 것:
- 감지 규칙: 줄이 `결정 필요:`로 시작하고 내용이 "없음"이 아닐 때. 문장 속 언급은 무시.
- 규칙이 orchestrator 없는 탭에는 안 들어가므로(§1.4), 그런 탭의 loop에서는 감지하지 않거나 규칙을 추가해야 한다.
- orchestrator 규칙의 "flow는 `결정 필요:`에서 멈추지 않는다"(`roles.py:249`)와 README의 같은 설명(`README.md:254`)을 고친다.

### 3.5 orchestrator는 loop 단계에 넣지 않는다 (**확정**)

orchestrator는 loop를 시작하고 `hctrl wait` 중이므로 자기에게 오는 지시를 받을 수 없다.
- orchestrator가 시작한 경우: 지금 코드가 시작 전에 거부한다(§1.5, **확인**). loop도 이 검사를 그대로 둔다.
- 사용자가 터미널에서 시작했는데 orchestrator가 바쁜 경우: 그 단계는 orchestrator가 한가해질 때까지 기다리다 시간 초과가 난다(**추정**, `runner.py`의 `_agent_step` 대기 루프). 그래서 누가 시작하든 설정 오류로 막는다.

loop 안의 작업은 작업자에게 맡긴다(문서 팀의 "문서 작성"은 `writer` agent). orchestrator는 **task.md 작성 → 시작 → 결정 요청에 답 → 최종 확인·보고**만 한다.

---

## 4. 쉬운 설정·호출 (**제안**, **확정** 표시한 것은 승인됨)

### 4.1 내장 템플릿의 loop flow

| 템플릿 | loop flow | 구성(판정 단계 → 되돌아갈 곳) | 버전 |
|---|---|---|---|
| dev-team | `dev-loop` | coder → tester(판정 → coder). 테스트 명령을 알려 주면 build가 판정(§3.2) | 첫 버전 |
| docs-team | `doc-loop` | writer → feedback-reviewer → writer → auditor(판정 → feedback-reviewer) | 다음 |
| debug-team | `debug-loop` | investigator → fixer → verifier(판정 → fixer) | 다음 |

orchestrator 역할 문장의 loop 설명(§1.3)은 "`task.md`를 쓰고 `hctrl loop`를 실행, 끝나면 결과를 확인해 보고" 수준으로 줄인다. 절차·횟수·되돌리기 문장은 지운다. 완료 기준 확인(`git diff` 읽기 등)은 loop가 대신하지 못하므로 남긴다. 첫 버전에서는 `dev-team`만 해당한다.

#### 이미 만든 탭 (**확정**)

템플릿을 새로 적용하지 않은 탭에는 loop flow가 없다.

- 그 탭에서 `hctrl loop`를 처음 실행하면 **"이 탭에 loop를 추가할까요?"**라고 묻고, 동의하면 `config.yaml`에 추가한다.
- 사용자가 orchestrator에게 "loop로 해줘"라고 하면, orchestrator가 **대화로 동의를 받아 추가**한다. 동의 없이 추가하지 않는다.
- 터미널이 아니라 물을 수 없는 `hctrl loop` 실행은 **추가하지 않고** 추가하는 방법을 안내하고 끝낸다.
- 어떤 loop를 넣을지 정하는 방법과 추가하는 명령은 새 loop 만들기(§4.6)와 같다(**확정**).

구현할 때 걸리는 것:
- 기존 탭의 멤버 이름은 `coder`/`tester`가 아닐 수 있다. 그래서 순서·판정자·되돌릴 곳을 정해야 한다(§4.6). 테스트 명령을 알려 주는 방법은 §6.2.
- config 쓰기는 `tabops._edit_config`(`tabops.py:243`)를 쓰면 `config_lock`(`state.py:122`)으로 직렬화되고 검증도 한다(**확인**).
- hctrl이 config를 다시 쓰면 파일 전체를 YAML로 새로 만들므로(`init_cmd.py:125-128`) **사용자가 적은 주석은 사라진다**(**확인**). 추가 전에 알려야 한다.
- 실행 중인 orchestrator는 새 flow와 `hctrl loop` 명령을 모른다. orchestrator 규칙은 hctrl이 만드는 파일이므로(`roles.py:294`부터의 `render_orchestrator_rules`) **모든** orchestrator에게 loop를 만드는 방법(§4.6)을, loop flow가 있는 탭에는 `hctrl loop` 설명도 넣고(**제안**), 다시 읽으라고 알려야 한다. 예전 반복 문장(§1.3)이 사용자 역할 파일에 남아 있을 수 있다.

### 4.2 `hctrl ui`: loop 표시·추가(첫 버전)와 고치기(다음 버전)

> **구현됨**(4단계). 생성 규칙은 `loopgen.py` 한 곳(`build_flow`, 테스트 명령 등록은 `set_test_command`)이고, 화면은 서버 API(`POST /api/project/<이름>/loop`, `/loop-test`)에 **저장하지 않은 화면 데이터**를 보내 받은 flow를 화면 데이터에 넣는다. 서버는 `config.yaml`을 쓰지 않는다. 표시는 `ui_page.html`의 `renderNav`·`loopCard`(탭 화면)·`loopHead`와 `renderFlows`(flow 화면)이고, "탭의 flow"는 `templates.tab_flows`와 같은 규칙의 `tabFlowNames`를 쓴다(테스트가 둘을 맞춰 본다).

#### 표시 (첫 버전, 읽기 전용, **확정**)

| 어디 | 보이는 것 |
|---|---|
| 왼쪽 flow 목록 | loop flow에 `↻ 최대 N회` |
| flow 화면 | "↻ loop · 통과할 때까지 반복 (최대 N회)", 판정 단계에 [판정], 돌아갈 단계까지의 표시 |
| 탭 화면 | `loop: <flow 이름>`(여럿이면 모두). 없으면 "loop 없음 · 통과할 때까지 자동으로 고치고 다시 확인합니다 [+ loop 추가]" |

- N은 flow의 `rounds`, 없으면 3이다. "탭의 flow"를 정하는 규칙은 §4.5와 같다.
- tester가 판정하는 개발 loop에는 테스트 명령을 등록하라고 안내한다(**확정**). 문구 예(**제안**): "tester가 판정합니다 · 테스트 명령을 등록하면 더 정확합니다". 입력 칸의 위치는 §6.2.
- 표시는 읽기 전용이다. 진행 중인 회차는 `hctrl status`가 보여 준다(§4.4).
- 고칠 곳(**확인**): `ui_page.html`의 `renderNav`(`:2323`), `renderTabView`(`:2523`), `renderFlows`(`:2871`).

#### 추가 (첫 버전, **확정**)

추가에는 **LLM이 필요 없다.** 세 질문(§4.6)은 탭의 멤버 중에서 고르는 것이고, 단계 지시문은 hctrl의 고정 틀로 만든다. orchestrator가 없는 탭에서도 같다. [+ loop 추가]를 누르면 다음처럼 묻는다(모양은 예시).

```
탭 blog · loop 추가
  1. 일하는 순서   [researcher ▾] → [writer ▾] → [reviewer ▾]  [+]
  2. 합격 판정     [reviewer ▾]
  3. 불합격이면    [writer ▾] 에게 돌려보냄 · 최대 [3] 회
                                                      [만들기]
```

- 멤버 순서를 짐작해 미리 채운다(**확정**). 짐작 규칙(**제안**): 순서는 탭의 agent 순서, 판정은 마지막 agent, 돌려보낼 곳은 판정자 바로 앞 agent. 테스트 명령을 넣으면 shell을 판정으로 더하고 첫 agent에게 돌려보낸다.
- 판정이 shell이면 테스트 명령 입력 칸이 필요하다(**제안**).
- orchestrator는 고를 수 없다(§3.5).

지금 화면의 저장 방식과 맞추기:

| 지금 (**확인**) | loop 추가에서 |
|---|---|
| 화면에서 고친 것은 화면의 데이터에만 있고 바뀔 때마다 검사한다(`ui_page.html:621`). `config.yaml`은 [저장]할 때 쓴다(`ui_page.html:767`, `ui.py:719`). 오류가 있으면 저장하지 않고 임시 저장한다 | [만들기]는 flow를 화면에 넣기만 하고 [저장]해야 적용된다고 알린다(**제안**). 지금의 flow 예제 카드가 같은 방식이다(`ui_page.html:2822`) |
| 저장은 `config.yaml` 전체를 새로 써서 주석이 사라진다(`init_cmd.py:125`) | §4.1과 같이 알려야 한다 |
| 세션 실행 중에는 저장 뒤 "flow 변경 (다음 hctrl run부터 적용)"만 알리고(`watch.py:93-94`), 반영해도 기록만 한다(`watch.py:548-551`). orchestrator 규칙 파일에는 flow 목록이 있다(`roles.py:317-318`) | 실행 중인 orchestrator는 새 loop를 모를 수 있으므로 규칙을 다시 읽게 해야 한다(**제안**) |

대화(`hctrl loop add`), 터미널, 설정 화면의 세 경로가 같은 flow를 만들도록 **생성 규칙은 한 곳**에 둔다(**제안**): Python 함수 하나를 두고, 화면은 서버에 물어 받은 flow를 화면의 데이터에 넣는다.

**구현 중 정한 것**(설계와 다르거나 설계에 없던 것)
- 아직 저장하지 않은 agent와 역할 문장도 반영한다(화면의 역할 상세 텍스트를 함께 보낸다). 만든 flow의 이름은 화면의 flow와도 겹치지 않는다(`dev-loop-2`). 그 사이 같은 이름이 생기면 덮어쓰지 않고 다시 누르게 한다.
- 만들 수 없는 경우(agent 2개 미만이고 명령 없음, 쉘 없이 명령, 회차 범위 밖 등)는 [만들기]를 막고 이유를 보이며, 서버가 거절하면 대화창에 그대로 보인다.
- **테스트 명령 등록**(§6.2의 추천을 따른 예외): agent가 판정하는 loop에 입력 칸을 둔다. 등록하면 판정 agent 단계는 `fail_to`를 잃고 테스트 작성 단계로 남으며, 바로 뒤에 쉘 판정 단계가 붙는다. 비우면 agent 판정으로 되돌린다. 판정 문장이 hctrl이 만든 그대로(또는 내장 `dev-loop`의 문장)일 때만 문장을 바꾸고, 사용자가 고친 지시문은 왕복해도 그대로다. `fail_to`가 여럿이거나 모양이 다르면 입력 칸 대신 flow 화면에서 고치라고 안내한다.
- 저장은 `config.yaml`을 새로 써서 주석이 사라진다는 것을 대화창에 알린다.
- **실행 중인 세션**: 저장하면서 flow가 바뀌었으면, 실행 중인 orchestrator의 규칙 파일(flow 목록)을 다시 쓴다(인수인계 절은 그대로 둔다). agent 창에는 아무 프롬프트도 보내지 않으며, 지금 알리려면 `hctrl role <orch> --apply`를 안내한다. "변경 반영"의 flow 항목([확인])도 같은 파일을 다시 쓴다. `hctrl loop add`가 규칙을 다시 쓸 때도 실행 중이면 인수인계 절을 지우지 않는다.

#### 이미 있는 loop 고치기 (다음 버전)

순서·판정·돌려보낼 곳·최대 회차를 화면에서 바꾸는 기능이다. 지시문은 지금의 flow 화면 입력 칸에서 고칠 수 있다.

- 단계마다 **"실패 시 → [단계]"** 드롭다운(멈춤 / 계속 / 앞 단계), flow에 **최대 회차** 칸. 앞 단계를 고르면 `fail_to`가 저장된다.
- 지금 "실패 시" 선택은 **shell 단계에만** 있고 값은 `stop`/`continue`다(**확인**, `ui_page.html:2985`).
- 순서도에 되돌아가는 화살표를 그리면 설정이 한눈에 보인다.

loop 고치기는 다음 버전이지만, 지금 있는 편집 기능이 `fail_to`를 깨지 않게 하는 것은 **첫 버전에 필요하다**(**제안**).

| 지금 동작 | `fail_to`에 생기는 일 |
|---|---|
| 단계 종류 변경이 객체를 새로 만듦(`ui_page.html:2978`) | `fail_to`가 사라짐 |
| 단계 이동·삭제 | 가리키는 agent 단계가 앞에 없게 됨(설정 오류) |
| 멤버 이름 변경이 단계의 `agent`/`shell`만 바꿈(`ui_page.html:1062-1063`, `1381-1383`) | `fail_to`가 옛 이름으로 남음 |
| 탭·멤버 삭제로 단계가 빠짐(`tabops.py:300`) | `fail_to`의 대상이 없어짐 |

### 4.3 호출

기본은 **orchestrator에게 자연어로 말하는 것**이다(**확정**). 예: "로그인 오류 고쳐줘, loop로". orchestrator가 완료 기준까지 `task.md`에 정리한 뒤 시작한다. CLI는 보조다.

```
hctrl loop <탭>                     # task.md로 탭의 loop flow 실행
hctrl loop <탭> --flow dev-loop     # loop flow를 지정
hctrl loop --continue "의견"        # 회차 초과로 끝난 loop를 이어서
hctrl loop add <탭> ...             # 새 loop 만들기 (§4.6)
```

- 탭의 loop flow가 하나면 자동으로 고른다(**확정**). 기본 flow를 지정하는 키는 두지 않는다. 처음 안의 `default_flow` 키는 폐기했다. 둘 이상일 때는 §4.5.
- 입력 파일은 `.herdr-flow/work/<탭>/task.md`다. 지금은 템플릿마다 이름이 다르다(`task.md`, `brief.md`, `issue.md`, `target.md`, **확인**). 템플릿을 탭에 적용하면 폴더 이름은 탭 이름으로 바뀐다(`templates.py:544-559`).
- prompt의 상대 경로는 agent의 작업 폴더 기준이므로, worktree 탭이면 **그 worktree 아래**에 써야 한다(**추정**).
- orchestrator가 부를 때는 `--detach` + `hctrl wait`를 쓴다.
- 처음 안의 `hctrl loop <탭> "목표"`(목표 한 줄로 시작)는 **넣지 않는다**(**확정**). 목표 한 줄에는 완료 기준이 없어 아래 시작 전 검사에 걸린다.
- `/hctrl:loop`(orchestrator 창의 슬래시 명령)는 승인된 첫 버전 항목에 없어 다음 버전 후보로 둔다. 지금 hctrl이 만드는 claude plugin에 `/hctrl:auto`가 있으므로 같은 곳에 더하면 된다(`unattended.py:926-936`). opencode는 1.x에만 명령이 있고 2.x에는 없다(`README.md:1009`, **확인**).

#### 시작 전 검사 (**확정**)

`task.md`가 없거나 **완료 기준 항목이 비었으면 시작하지 않는다.**
근거: 2026-12-11의 r0001은 `task.md` 없이 시작돼 첫 실행을 버렸다.

검사 형식(**제안**): `## 완료 기준` 제목 아래에 빈 줄이 아닌 내용이 한 줄 이상. hctrl은 내용의 좋고 나쁨은 보지 않는다. 거부할 때는 기대하는 파일 경로와 형식을 알려 준다.

shell 판정 loop는 이어서 테스트 기준선을 잡으며, 실패 목록을 읽을 수 없으면 여기서도 시작하지 않는다(§3.1).

#### 멈춘 뒤 이어 하기 (**확정**)

`hctrl loop --continue "의견"`: 회차 초과로 끝난 loop에 의견을 주고 회차를 더 돌린다.

- 더 도는 회차는 flow의 `rounds`만큼이다(기본 3, **확정**).
- 그 사이 `task.md`가 바뀌었으면 **알리고 계속**한다(**확정**). 바뀐 것은 `runs/<id>/`의 사본(§4.5)과 비교하면 알 수 있다(**추정**).

나머지 세부(**제안**, §6.3):
- 대상은 가장 최근에 회차 초과로 끝난 loop. 후보 탭이 여럿이면 `hctrl loop <탭> --continue`로 지정하게 한다.
- 같은 run id를 이어 쓰고 회차 번호를 계속 센다. 마지막 FAIL의 `fail_to` 단계부터 시작한다.
- 의견은 `runs/<id>/`에 남기고, 마지막 실패 결과와 함께 첫 지시에 붙인다. 의견은 사용자의 지시이므로 "참고 자료" 문구와 구분한다.
- orchestrator가 실행하면 `hctrl resume`처럼 지시 1회를 더 센다.
- 질문 대기·`blocked`·`stopped`로 멈춘 것은 지금의 `hctrl answer`/`hctrl resume`을 쓴다.

### 4.4 진행 표시 (첫 버전)

- `hctrl status`: `2/3회차 · 지난 판정: tester FAIL · 지금: coder 진행 중`(판정이 없으면 `1/3회차 · 지금: coder 진행 중`). 지금은 `실행 중: <id> (<flow>) 단계 i/n`이다(`up.py:1464`). `summary()`(`runner.py:1904`, `hctrl wait` 출력)와 orchestrator 재시작 안내(`ctxlimit.py:417`)도 회차를 보여 줘야 한다.
- 종료 시 `runs/<id>/summary.md`: 종료 사유, 회차별 판정 표, 마지막 결과·피드백 파일 경로. orchestrator는 이 파일 하나로 최종 보고를 쓴다.

### 4.5 loop가 2개 이상일 때 (**확정**)

동작은 확정이다. 구현 방법("새로 필요한 것" 등)은 **제안**이다.

#### 한 탭에 loop flow가 여러 개

"탭의 flow"는 지금 규칙을 쓴다: `tab:`으로 묶였거나, `tab:` 없이 모든 단계가 그 탭 멤버인 flow(`templates.py:131-149`, **확인**). 그중 `fail_to`가 있는 것이 loop flow다.

| 상황 | 동작 |
|---|---|
| `--flow`로 이름을 줌 | 그것 |
| 안 줬고 loop flow가 1개 | 자동 선택 |
| 2개 이상, 터미널 | 번호로 고르게 함 |
| 2개 이상, 물을 수 없는 실행 | 목록을 보여 주고 **시작하지 않음** |
| orchestrator에게 말한 경우 | 목표에 맞는 것을 고르고 무엇을 골랐는지 알림. 애매하면 사용자에게 물음 |

어느 경우에도 **조용히 첫 번째를 고르지 않는다.**

#### 동시에 실행

- 같은 탭은 **한 번에 하나**(agent를 함께 쓰므로). 실행 중이면 새 loop를 거부하고 실행 중인 id를 알린다.
- 다른 탭은 동시에 가능. 단 **같은 작업 폴더**면 파일이 충돌하므로 경고하고 확인을 받으며 worktree를 권한다.
- 물을 수 없는 실행(orchestrator가 부르는 기본 경로)이면 **시작하지 않고**, orchestrator가 사용자에게 확인한다(**확정**). 확인받은 뒤 시작하는 옵션은 §6.2.
- loop가 도는 탭에는 다른 지시(`hctrl send`/`hctrl run`)를 **거부**한다.
- loop 자신의 단계 지시, loop의 질문에 답하기(`hctrl answer`), `hctrl stop`은 되어야 한다.

지금 코드로 되는 것과 새로 필요한 것:

| 항목 | 지금 | 근거 (**확인**) | 새로 필요한 것 |
|---|---|---|---|
| 같은 agent에 동시에 지시 | **막힌다.** 단, 단계를 실행하는 동안만 | 단계 시작 때 잠그고 끝나면 풂: agent `runner.py:440-444`·`496`, shell `1514`·`1550`; 잠금 `state.py:160` | — |
| 같은 탭에서 flow 두 개(또는 loop 중 `send`/`run`) | **안 막힌다.** 시작 때 실행 중인 run을 보지 않는다. 단계 사이에는 잠금이 없어 다른 run이 끼어들 수 있고, 겹치면 그 단계가 "잠금 사용 중"으로 **재시도 없이 실패**한다 | `cli.py:748-762`, `runner.py:442-444` | loop가 끝날 때까지 유지하는 탭 단위 잠금, 새 loop와 `send`/`run`을 시작 전에 거부(loop 자신의 단계, `answer`, `stop`은 제외) |
| 같은 run을 두 프로세스가 실행 | 막힌다 | `runner.py:1576-1580` | — |
| run id 충돌 | 없다 (폴더를 원자적으로 생성) | `runner.py:328-337` | — |
| 실행 중인 run 찾기 | 부품이 있다 | `list_runs`(`runner.py:317-325`); "상태가 pending/running/question이고 worker가 살아 있음" 판별을 탭 이름 변경이 이미 쓴다(`tabrename.py:53-59`) | loop 시작 검사에 재사용 |
| 다른 탭의 작업 폴더 비교 | 비교하는 곳이 없다. 폴더 계산 함수는 있다 | `member_cwd`(`up.py:96-105`) | 실행 중인 run의 멤버 폴더와 비교, 경고·확인 |

탭 잠금은 agent 잠금과 이름이 겹치지 않게 두어야 한다(`var/locks/`의 파일 이름이 멤버 이름이다). 같은 탭의 다른 run을 `hctrl resume`하는 것도 같은 이유로 거부해야 한다(**제안**).

#### 한 flow에 `fail_to`가 여러 개

```yaml
steps:
  - agent: coder
    prompt: "task.md를 구현해줘. 실패 보고가 함께 왔으면 먼저 고쳐줘. 요약은 {out}"
  - agent: tester
    fail_to: coder
    prompt: "{prev} 의 구현을 테스트해줘. 결과는 {out}"
  - agent: reviewer
    fail_to: coder
    prompt: "변경 내용을 review해줘. 결과는 {out}"
```

- 허용한다.
- 회차는 **flow 전체에서 하나**로 센다.
- 되돌아가면 그 단계부터 다시 하므로 뒤의 판정도 모두 다시 통과해야 한다.

#### 같은 탭에서 이어 돌릴 때의 `task.md`

실행한 `task.md`의 사본을 `runs/<id>/`에 남긴다. 다음 loop가 `task.md`를 고쳐 써도 지난 실행의 목표와 완료 기준을 알 수 있다.
한계: 사본은 기록이다. agent는 원래 경로를 읽으므로 실행 중에 `task.md`를 고치면 그 회차부터 영향을 받는다.

### 4.6 새 loop 만들기 (첫 버전, **확정**)

loop는 템플릿 전용이 아니라 **flow의 기능**이다. `fail_to`가 있으면 어떤 시나리오든 loop flow다. 내장 `doc-loop`·`debug-loop`가 다음 버전이어도, 직접 만드는 loop는 첫 버전에서 된다.

정해야 하는 것은 **세 가지**다: (a) 어떤 순서로 일하나 (b) 누가 합격을 판정하나 (c) 불합격이면 누구에게 돌려보내나.

| 상황 | 묻는 방법 (**확정**) |
|---|---|
| orchestrator가 있는 탭(기본) | orchestrator가 대화창에서 확인한다. 말에서 알 수 있는 것은 채우고, 초안(순서 / 합격 판정 / 불합격이면 돌려보낼 곳 / 최대 회차)을 보여 주며 **모르는 것만** 묻는다. 동의를 받은 뒤 추가한다 |
| 터미널에서 직접 실행 | hctrl이 탭의 agent 목록을 보여 주고 번호로 고르게 한다 |
| 설정 화면 | 드롭다운으로 고른다(§4.2) |
| 필요한 agent가 탭에 없음 | 무엇이 필요한지 알리고, 추가할지 **먼저 묻는다** |

- flow를 `config.yaml`에 쓰는 것은 **hctrl**이다.
- LLM이 빠뜨리지 않게, orchestrator는 세 답을 명령 옵션으로 넘긴다. 하나라도 없으면 hctrl은 **만들지 않고** 빠진 질문을 알려 준다(**확정**).
- 단계 지시문은 **hctrl의 고정 틀**에 agent 이름·역할을 채우고 `task.md`를 읽게 해 만든다. LLM이 쓰지 않으며, 만든 뒤 사용자가 고칠 수 있다(**확정**).
- 만든 탭을 템플릿으로 저장하면 다른 프로젝트에서도 쓴다.
- 기존 탭에 loop를 추가할 때(§4.1)도 같은 방법이다.
- **한계**: 사용자가 실제로 동의했는지는 hctrl이 확인할 수 없다. 그래서 orchestrator 규칙에 "초안을 보여 주고 동의를 받은 뒤 실행"을 적는다.

명령과 옵션 이름은 **제안**이다.

```
hctrl loop add <탭> --steps researcher,writer,reviewer --judge reviewer --fail-to writer
```

`--steps`는 (a), `--judge`는 (b), `--fail-to`는 (c)다. 최대 회차는 생략하면 3이다. 이 명령으로 표현하기 어려운 경우는 §6.2.

대화 예(문장은 예시):

```
사용자      : 블로그 글 쓰는 것도 loop로 돌려줘. 검토에서 떨어지면 다시 쓰게.
orchestrator: 초안입니다.
              순서 researcher → writer → reviewer / 합격 판정 reviewer
              / 불합격이면 writer / 최대 3회
              이대로 추가할까요?
사용자      : 좋아
orchestrator: (hctrl loop add 실행) blog 탭에 추가했습니다.
```

예: 블로그 = 조사 → 작성 → 검토(판정, 불합격이면 작성으로). 아래의 이름과 prompt 문장(고정 틀의 모양)은 예시(**제안**)이고, 판정 줄 안내는 hctrl이 붙인다(§2).

```yaml
flows:
  blog-loop:
    tab: blog
    steps:
      - agent: researcher
        prompt: ".herdr-flow/work/blog/task.md 를 읽고 필요한 자료를 조사해줘. 결과는 {out}"
      - agent: writer
        prompt: ".herdr-flow/work/blog/task.md 를 읽고 글을 써줘. 지적이 함께 왔으면 먼저 고쳐줘. 글 경로와 요약은 {out}"
      - agent: reviewer
        fail_to: writer
        prompt: "{prev} 의 글을 task.md(.herdr-flow/work/blog/task.md)의 완료 기준으로 검토해줘. 결과는 {out}"
```

템플릿으로 재사용할 때 지금 코드의 상태:

| 항목 | 지금 (**확인**) | 필요한 것 |
|---|---|---|
| 저장 | 탭의 flow를 통째로 복사하므로 새 키가 남는다(`templates.py:166-171`). 가져오기는 단계 키를 검사하지 않는다(`templates.py:439-445`) | — |
| 적용·실행 | 설정 검사가 모르는 키를 거부한다(§1.1) | `fail_to`, `rounds`를 허용 키와 검사에 추가 |
| 저장하는 곳 | 설정 화면의 [☆ 템플릿으로 저장](`ui.py:445`). agent 창은 `hctrl template`을 쓸 수 없다(`cli.py:577-578`) | 저장은 사용자가 한다 |
| 작업 폴더 경로 | 적용할 때 `.herdr-flow/work/<템플릿 이름>/`만 새 탭 이름으로 바꾼다(`templates.py:548`, `ui_page.html:1057`). 저장할 때는 바꾸지 않는다(`templates.py:152-172`) | 템플릿 이름이 원래 탭 이름과 다르면 `task.md` 경로가 옛 탭을 가리킨다. **저장할 때** 원래 탭의 `.herdr-flow/work/<탭>/`도 템플릿 이름으로 바꾼다(**확정**) |
| 기존 설정에 적용하며 멤버 이름이 바뀜 | 단계의 `agent`/`shell`만 바꾼다(`ui_page.html:1062-1063`) | `fail_to`도 함께 바꾼다(§4.2) |

shell 판정 단계의 `run`(테스트 명령)은 그대로 저장되므로, 다른 프로젝트에서는 고쳐야 할 수 있다.

### 4.7 사용자가 loop를 알게 되는 곳 (첫 버전, **확정**)

| 언제 | 어떻게 |
|---|---|
| `dev-team` 템플릿이나 `hctrl init`으로 개발용 탭을 만들 때 | `dev-loop`가 처음부터 들어 있음(tester 판정, §3.2) |
| 설정 화면에서 탭을 볼 때 | 설명과 [+ loop 추가](§4.2) |
| "될 때까지 해줘"처럼 말할 때 | "loop"라는 말이 없어도 orchestrator가 알아듣고 제안 |
| 같은 문제로 두 번째 수정을 시킬 때 | orchestrator가 "통과할 때까지 자동으로 반복하게 할까요?"라고 **한 번만** 제안. 거절하면 그 작업에서는 다시 묻지 않음 |

- **제안은 시작 동의가 아니다.** 사용자가 좋다고 해야 시작하고, loop가 없는 탭이면 §4.6의 초안·동의를 거친다.
- **한계**: 마지막 두 가지는 orchestrator 규칙 문장에 의존한다. hctrl은 "같은 문제"인지, 이미 거절했는지 판별하지 못하므로 LLM이 빠뜨리거나 다시 물을 수 있다.
- 설정 화면에서 만든 빈 탭에는 `dev-loop`를 넣지 않고 [+ loop 추가]를 쓴다(**확정**).
- 지금과 달라지는 것(**확인**): `dev-team`의 `dev`는 한 번 지나가는 flow이고(`builtin_templates/dev-team.yaml:21-29`), `hctrl init`은 `build-review-<탭>` flow를 만든다(`init_cmd.py:96-107`). 둘에 `dev-loop`를 넣는다. `hctrl init`의 세부는 §6.2.

---

## 5. 우선순위

### 첫 버전 (한 번에 낸다, **확정**)

| 묶음 | 내용 |
|---|---|
| `fail_to` | 판정(shell exit code와 테스트 기준선, agent 판정 줄 + 한 번 되묻기), flow 안의 여러 `fail_to`, `rounds` 기본 3, 피드백 전달, 회차별 산출물, 상태 저장, resume, 설정 검사 |
| 개발용 loop | `dev-team`과 `hctrl init`의 `dev-loop`(기본 tester 판정, 명령을 알려 주면 shell), 역할 문장 축소, 기존 탭에 추가(§4.1) |
| `hctrl loop` | loop flow 선택, 시작 전 `task.md` 검사, `--continue`, orchestrator 규칙에 사용법. 목표 한 줄 인자는 없음 |
| 새 loop 만들기 | `hctrl loop add`(orchestrator 대화·터미널 번호 선택, 빠진 답이 있으면 만들지 않음), 고정 틀의 단계 지시문, 템플릿 저장으로 재사용(§4.6) |
| 설정 화면 | loop 표시(읽기 전용)와 [+ loop 추가](§4.2) |
| loop 알리기 | 처음부터 든 `dev-loop`, orchestrator의 제안 규칙(§4.7) |
| 여러 loop | 탭당 하나, 도는 탭의 `send`/`run` 거부, 같은 작업 폴더 경고, `task.md` 사본 |
| 회차 표시 | `status`, `hctrl wait` 요약, 재시작 안내, `summary.md` |
| 멈춤 장치 | 회차 상한, `결정 필요:`·`## QUESTION` 일시정지 |

**멈춤 장치 없는 loop를 먼저 내보내지 않는다.**

함께 필요한 것: 기존 UI 편집 기능이 `fail_to`를 깨지 않게 하기(§4.2). 구현됨(2~3단계).

### 다음 버전

- `doc-loop`(docs-team agent 추가 포함), `debug-loop`
- `hctrl ui`에서 이미 있는 loop 고치기(§4.2)
- 정체 감지, `/hctrl:loop` (후보)

---

## 6. 열린 질문

아래의 "추천"은 모두 **제안**이다.

### 6.1 JUnit XML 기준선의 세부 (첫 버전 구현 전에 필요)

- hctrl이 XML 파일의 위치를 아는 방법. `run`에 출력 옵션을 더해야 한다. 추천: hctrl이 경로를 정해 치환값으로 주고 `run`에 적게 한다(예: `--junitxml={junit}`).
- 기준선에 실패가 있는데 이후 회차에서 XML이 생기지 않으면(수집·빌드 오류): 판정 FAIL(추천, 코드 때문일 수 있다) / 실행 실패. 지난 회차의 XML은 실행 전에 지워야 한다.

### 6.2 loop를 만들 때, 그리고 물을 수 없을 때

> **정해진 것(구현)**: 같은 agent가 두 번 나오면 `--judge`는 그 agent의 마지막 단계, `--fail-to`는 가장 가까운 앞 단계다. 판정 단계가 여럿인 flow는 하나만 받고 나머지는 직접 고친다. 쉘 판정의 명령은 `--run`(터미널에서는 입력받음)이고, 판정 쉘은 `--steps`에 없으면 맨 끝에 붙는다. 필요한 agent·쉘이 없으면 무엇이 필요한지 알리고 만들지 않는다(설정 화면에서 추가). 고정 틀의 문장은 `loopgen.py`의 `_prompt`다(`{out}`은 넣지 않는다, hctrl이 붙인다). 테스트 명령 등록은 추천대로 첫 버전의 예외로 구현했다(설정 화면, §4.2). `hctrl init`은 테스트 명령을 따로 묻고 비우면 tester 판정, agent 1개 + 명령이면 쉘 판정, 그 밖에는 만들지 않는다. 한 번 지나가는 flow는 `dev-loop`로 대체했다. [+ loop 추가]는 loop가 있어도 항상 둔다. 같은 폴더 확인 뒤 시작하는 옵션은 `--same-folder`다. `hctrl loop add`는 첫 낱말이 `add`면 새 loop 만들기로 읽고, 이름이 `add`인 탭은 탭 지정 옵션(`args.tab`)으로 가리킨다(`cli.py` `cmd_loop`). 아래 목록은 설계 당시의 질문이다.

- `hctrl loop add`로 표현하기 어려운 경우(§4.6):
  - 같은 agent가 순서에 두 번 나오면(doc-loop의 writer) 이름만으로는 어느 단계가 판정인지 애매할 수 있다. 추천: `--judge`는 그 agent의 마지막 단계, `--fail-to`는 §3.2의 규칙(가장 가까운 앞 단계). 다른 단계를 원하면 만든 뒤 고친다.
  - 판정 단계가 여럿(§4.5)일 때: `--judge`/`--fail-to`를 반복 / 하나만 받고 나머지는 직접 고침(추천).
  - 판정자가 테스트 명령(shell)일 때 명령을 넘기는 옵션. 추천: `--run "<명령>"`. 터미널에서는 입력받는다.
- 필요한 agent를 추가하기로 했을 때 kind·모델·권한을 정하는 방법. 추천: 첫 버전은 설정 화면에서 추가하도록 안내한다. 판정에 쓸 shell이 없을 때도 같은 방식으로 묻는 것을 추천한다.
- 단계 지시문 고정 틀의 문장(첫 단계, 되돌아갈 단계, 판정 단계). 추천: §4.6의 블로그 예처럼 짧게.
- **첫 버전에서 나중에 테스트 명령을 등록하는 방법**(§3.2). 설정 화면에서 등록하도록 안내하는 것은 확정인데, 이미 있는 loop를 화면에서 고치는 것은 다음 버전이다. 아래를 정하기 전에는 `config.yaml`을 직접 고치는 방법뿐이다.
  - 추천: loop 고치기 중 **테스트 명령 등록 하나만** 첫 버전의 예외로 둔다. 탭 화면의 loop 표시 옆에 입력 칸을 두고, 저장하면 §3.2의 shell 판정 모양으로 바꾼다. 비우면 tester 판정으로 되돌린다.
  - 대안: `hctrl loop add`로 shell 판정 loop를 하나 더 만든다(loop가 둘이 되어 실행 때 골라야 한다) / `config.yaml`을 직접 고치도록 안내만 한다(확정한 "화면에서 등록"과 맞지 않는다).
- `hctrl init`의 `dev-loop`(§4.7):
  - 테스트 명령을 물을지. 지금 묻는 것은 빌드 명령이다(`init_cmd.py:90`). 추천: 테스트 명령을 따로 묻고, 비우면 tester 판정.
  - 작업 agent가 1개 이하일 때. 추천: 테스트 명령이 있고 agent가 1개면 shell 판정 loop, 그 밖에는 loop를 만들지 않음.
- 지금의 한 번 지나가는 flow(`dev-team`의 `dev`, `init`의 `build-review`)를 남길지. 추천: `dev-loop`로 대체한다.
- loop가 이미 있는 탭에도 화면에서 하나 더 추가하게 할지. 추천: [+ loop 추가]를 항상 둔다.
- 같은 폴더 확인(§4.5)을 받은 뒤 시작하는 옵션 이름.
- `hctrl loop add`는 이름이 `add`인 탭의 `hctrl loop <탭>`과 겹친다. 추천: `add`를 탭 이름으로 쓰지 못하게 하거나, 그런 탭이 있으면 `--flow`처럼 옵션으로 지정하게 한다.

### 6.3 `--continue`

§4.3의 "나머지 세부": 대상 고르기, 같은 run id를 쓸지, 시작 단계, 의견 저장 위치, 지시 횟수.

---

## 7. 검토 결과와 결정 이력

### 7.1 orchestrator 검토 (2026-12-10)

- 직접 열어 일치를 확인한 근거 줄: orchestrator의 자기 지시 거부(`orchestrator.py:417-418`), `builtin_templates/debug-team.yaml:33`("`{prev}` 와 같은 폴더의 step-1.md").
- 나머지 파일:줄 근거는 **전수 대조하지 않았다**.
- 2026-12-11 개정에서 §1과 본문의 줄 번호를 v2.35.1에 맞게 옮겼다. 옛 줄의 내용이 지금 어느 줄에 있는지 기계적으로 대조한 것이며, 동작 설명을 다시 검증한 것은 아니다.

### 7.2 사용자 구상과 다르게 둔 것

1. 내장 dev-loop에서 **commit·release를 뺀다**: **확정**(§3.2).
2. "orchestrator 원인 분석"은 loop 밖이다: orchestrator 단계 금지(**확정**, §3.5)에 따른다. 분석은 coder 또는 분석 전용 agent가 맡는다.

### 7.3 task에 없어 작성자가 제안한 기본 규칙 (**확정**, 2026-12-12)

| 규칙 | 본문 |
|---|---|
| `fail_to`는 가장 가까운 앞 단계를 가리킨다 | §3.2 |
| 실행 실패는 판정 FAIL이 아니다 | §3.1 |
| `fail_to` + `on_fail: continue`는 설정 오류 | §3.2 |
| 되돌아간 단계의 `{prev}`는 실패 결과 | §3.3 |

### 7.4 결정

#### 2026-12-11

| 항목 | 결정 |
|---|---|
| 첫 버전 범위 | `fail_to` + 개발용 loop + `hctrl loop` + 회차 표시를 한 번에. 문서·디버그 loop와 `hctrl ui` 화면은 다음 (화면의 표시와 추가는 2026-12-12에 첫 버전으로) |
| 기존 탭 | 처음 실행 때 물어보고 추가. 동의 없이 물을 수 없으면 안내만 |
| 키 | `fail_to`만 필수, `rounds` 선택(기본 3). `verdict`, `default_flow` 폐기. 판정만 하고 멈추는 관문 규칙 삭제 |
| 잘못된 PASS 방지 | 가능하면 shell exit code. 원래 실패가 있으면 "새로 생긴 실패 없음" (기준선 방식은 아래) |
| 시작 전 검사 | `task.md`와 완료 기준이 없으면 시작하지 않음 |
| 이어 하기 | `hctrl loop --continue "의견"` |
| 호출 | 기본은 orchestrator에게 자연어, CLI는 보조 |
| `fail_to` 값 | agent 이름 |
| 정체 감지 | 첫 버전에서 제외 |
| orchestrator 단계 | 설정 오류로 금지 |
| 판정 줄 누락 | 한 번 되묻고 FAIL |
| 상한 | loop = 지시 1회 |
| loop가 2개 이상 (§4.5) | 문서의 제안대로: 선택 방법, 같은 탭은 한 번에 하나, 다른 탭은 동시 가능(같은 폴더면 경고·확인·worktree 권장), `fail_to` 여러 개 허용·회차 합산. loop가 도는 탭의 `send`/`run`은 거부(loop 자신의 단계, `answer`, `stop`은 허용) |
| 테스트 기준선 (shell 판정, §3.1) | 시작 때 1회 실행. 전부 통과면 exit code, 실패가 있으면 새로 생긴 실패만 FAIL. 목록을 읽을 수 없으면 시작하지 않고 안내 |
| 목표 한 줄 인자 (§4.3) | `hctrl loop <탭> "목표"`는 넣지 않음(완료 기준이 없음). `--continue "의견"`은 유지 |
| loop 없는 탭 (§4.1) | orchestrator가 대화로 동의를 받아 추가. 동의 없이는 추가하지 않음 |

#### 2026-12-12

| 항목 | 결정 |
|---|---|
| 내장 `dev-loop`의 판정 (§3.1, §3.2) | 기본은 tester 판정, 사용자가 테스트 명령을 알려 주면 shell exit code. "가능하면 shell" 원칙은 그대로이고 기본값만 다름. 설정 화면에서 명령 등록을 안내 |
| `dev-loop`가 처음부터 들어가는 곳 (§4.7) | `dev-team` 템플릿과 `hctrl init`. 설정 화면의 빈 탭에는 넣지 않고 [+ loop 추가] |
| 템플릿의 작업 폴더 경로 (§4.6) | 저장할 때 `.herdr-flow/work/<탭>/`도 템플릿 이름으로 바꿈 |
| 되돌아간 단계의 앞 단계 결과 (§3.3) | hctrl이 자동 줄에 경로를 붙임. `{prev}` 규칙은 그대로 |
| 새 loop 만들기 (§4.6) | `fail_to`가 있으면 어떤 시나리오든 loop. orchestrator가 순서·판정자·되돌릴 곳만 확인 → 초안 → 동의 → hctrl이 추가. 지시문은 hctrl의 고정 틀에 agent 이름·역할을 채워 만듦(`task.md`를 읽게 함, 수정 가능), 템플릿 저장으로 재사용. 기존 탭도 같은 방법. 첫 버전 포함 |
| 세 질문을 묻는 방법 (§4.6) | orchestrator는 아는 것은 채워 초안을 보여 주고 모르는 것만 물음. 터미널은 번호 선택. 없는 agent는 추가할지 먼저 물음. 세 답은 명령 옵션으로 넘기고 빠지면 만들지 않음. 동의 여부는 hctrl이 확인할 수 없어 orchestrator 규칙에 적음. 명령 이름은 제안 |
| 설정 화면의 loop (§4.2) | flow 목록·flow 화면·탭 화면의 읽기 전용 표시와 [+ loop 추가](LLM 불필요)를 첫 버전에. 이미 있는 loop 고치기는 다음 |
| loop를 알게 되는 곳 (§4.7) | 처음부터 든 `dev-loop`, 설정 화면, "될 때까지" 요청, 같은 문제의 두 번째 수정(한 번만 제안). 제안은 시작 동의가 아님 |
| 실패 목록 형식 (§3.1) | JUnit XML. 원래 실패가 있을 때만 필요 |
| 같은 작업 폴더 + 물을 수 없는 실행 (§4.5) | 시작하지 않고 orchestrator가 사용자에게 확인 |
| agent 판정의 기준선 (§3.1) | 첫 버전에는 없음 |
| `--continue` 회차 (§4.3) | flow의 `rounds`만큼(기본 3) |
| `--continue` 전에 바뀐 `task.md` (§4.3) | 알리고 계속 |
| shell 판정의 exit ≠ 0 (§3.1) | `max_retries` 없이 바로 `fail_to`. `max_retries`는 실행 실패에만 |
| `rounds` 최댓값 (§3.2, §3.4) | 10. 무인 구간에서도 loop 하나는 지시 1회 |
| 판정 줄 위치 (§3.1) | 항상 맨 마지막 줄. `역할 조정 제안:`은 그 앞이라고 자동 안내에 명시 |
| 작성자 제안 기본 규칙 4개 (§7.3) | 그대로 승인 |

### 7.5 다음 단계

첫 버전(1~4단계)은 구현되었다. 남은 일: 이미 있는 loop 고치기(§4.2), `doc-loop`·`debug-loop`, `/hctrl:loop`, 정체 감지(§5 다음 버전). 실제 herdr·LLM과 실제 브라우저에서의 확인은 아직 하지 않았다(테스트는 가짜 herdr와 node로 화면 함수를 돌렸다). 처음 문서는 `1b93957`로 commit됐다. `aa34cac`에는 `fail_to`, `hctrl loop add`, 기준선, 설정 화면 표시까지의 설계 확정이 들어 있다.
