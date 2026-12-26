# 팀 loop v0.2 검토: orchestrator 검토 단계와 팀별 loop 설계

> **구현 spec: [hctrl_loop_v02_spec.md](hctrl_loop_v02_spec.md)** ([리뷰](hctrl_loop_v02_review.md) 반영). 이 문서는 방향과 고민한 과정이고, 세부가 다르면 spec을 따릅니다.

작성일: 2026-12-12. 개정일: 2026-12-25.
참고 문서: `docs/hctrl_loop.md`.
근거: 저장소 코드 확인(`4fc7982` 기준) + 설계 논의 정리. 경로는 따로 적지 않으면 `src/herdr_ctl/` 아래다.
상태 표시: **방향 합의(2026-12-25)**는 사용자가 동의해 문서 반영을 요청한 방향, **결정(2026-12-25)**은 사용자가 정한 것, **제안**은 아직 정하지 않은 세부(명령 이름, 횟수, 화면 등)다. 여기서 말하는 새 기능은 작성 당시에는 없었고, 지금은 **구현됐다**(v2.40.0~v2.42.0, 확정된 이름·동작은 spec). 아래 본문은 당시의 검토 기록이다.

---

## 요약

- **orchestrator 최종 검토를 loop의 마지막 판정 단계로 넣는다**(`orch_turn`, **방향 합의**). 절차를 LLM의 기억에 맡기지 않고 hctrl이 강제하며, 사람이 볼 때와 무인일 때 같은 관문을 거친다(§4).
- orchestrator는 **판정 단계로만** 허용한다. 쓰기 단계와 `fail_to` 대상은 계속 금지(§4.2).
- 판정은 `hctrl verdict`(이름 가칭, **제안**) 명령으로 받는다(§4.3). 재지시는 최대 3번이고, 그래도 답이 없으면 승인 대기다(**결정**, §4.4).
- 무인일 때는 무인을 켜기 전에 사용자가 task.md를 승인하고, 승인된 작업만 loop로 시작한다(**결정**, §4.6). 첫 버전의 무인 작업은 탭마다 하나다.
- orchestrator의 변경 검토는 `hctrl diff`(이름 가칭)로 한다. 안 본 파일이 있으면 PASS를 거부한다(**방향 합의**, §4.3). 이 거부도 재지시 3번에 포함한다(**결정**).
- 5개 팀 모두 마지막에 `orch★`를 둔 loop로 바꾼다(§5).
- 팀 정의(§5): 입력은 task.md로 통일. dev·docs·debug는 loop 끝까지 무인 가능, design-review·review는 사용자 승인 지점에서 멈춘다.
- task.md는 `hctrl task`(이름 가칭, **제안**)로 저장한다. 다시 실행하면 덮어쓰고 `--add`로 덧붙인다(**결정**, §7).
- 내장 팀 loop는 `rounds: 5`, `docs-team`에 `auditor`는 넣지 않는다. 설계 후 사용자 승인은 유지한다(**결정**, §5).
- 순서: `hctrl task` → `orch_turn` → 5개 팀 전환(§9).
- 검토했다가 바꾼 안(`--continue`를 done에도 허용 등)은 §10.

---

## 1. 배경 / 문제 제기

`hctrl loop add`, 설정 화면(`hctrl ui`)의 `[+ loop 추가]`, 또는 `config.yaml`의 `fail_to` 설정으로 loop를 구성할 때 **orchestrator는 단계나 `fail_to` 대상으로 지정할 수 없다.**

실제 팀 운영 구상(`docs/hctrl_loop.md` §0)에서는 다음처럼 orchestrator가 loop 안의 일부 역할을 맡고 싶은 요구가 나온다.

- **문서 팀**: orchestrator가 문서 초안 작성·개정을 맡고 reviewer·auditor와 반복
- **개발 팀**: orchestrator가 설계·코드리뷰·실패 원인 분석을 맡고 `coder`·`tester`와 반복

이 문서는 v1에서 orchestrator 단계를 금지한 이유와 코드 근거를 정리하고, 데드락을 기술적으로 피할 수 있는지 검토한 뒤, v0.2의 방향을 정리한다. 결론은 orchestrator를 **마지막 판정 단계로만** 허용하는 것이다(§4).

---

## 2. v1에서 orchestrator 단계를 금지한 이유와 코드 근거

이 절은 **v1의 기록**이다. v0.2에서 푸는 범위는 §4.2.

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
| `ui_page.html:3229-3232, 3250` | `loopMembers()`가 탭의 `agents`와 `shells` 키만 반환해 선택지에 orchestrator를 노출하지 않음. `[+ loop 추가]` 대화창에 `"위에서부터 차례로 일합니다. orchestrator는 넣지 않습니다."` 안내 문구 표시 |
| `orchestrator.py:439-452` (특히 `:451-452`) | `check_scope`에서 `actor.name in targets`이면 `ScopeError("orchestrator 자신에게는 지시할 수 없습니다")`로 사전 거부 |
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
hctrl worker : orchestrator 판정 단계 도달 → 단계에 review_wait 표시 (run 상태는 running 그대로)
hctrl wait   : 검토 대기 감지 → 검토할 것과 답할 명령을 출력하고 반환
orchestrator : 깨어난 자기 턴 안에서 검토
               → hctrl verdict <run-id> pass | fail "고칠 점"
               → 다시 `hctrl wait`
```

이 방식이면 orchestrator가 `hctrl wait`로 막혀 있는 동안 자기 창에 프롬프트를 밀어 넣지 않으므로 자기 지시 데드락이 발생하지 않는다. 처음에는 orchestrator가 결과 파일을 직접 쓰고 재개 명령을 호출하는 안이었으나, `readonly`에서도 되도록 판정 명령 하나로 바꿨다.

#### 사용자가 CLI에서 시작한 loop

- orchestrator가 `ready` 상태이면 hctrl이 검토 지시를 보낸다(답은 같은 `hctrl verdict`).
- orchestrator가 `working` 상태이면 사용자가 대화 중일 수 있으므로, `Esc`로 강제 중단하기보다 현재 턴이 끝날 때까지 대기하는 편이 안전하다.

### 3.2 데드락을 없애도 남는 실제 트레이드오프

기술적 데드락을 해결하더라도 다음 세 가지 구조적 비용이 남는다.

1. **권한(`readonly` vs `edit`)**: 코드리뷰·원인 분석·승인 판정 같은 읽기 위주 작업은 orchestrator의 기본 `readonly` 권한(`config.py:331`)을 유지할 수 있다. 반면 문서 작성·편집이나 코드 수정까지 맡기려면 `edit` 이상 권한이 필요해 orchestrator 가드레일이 약해진다.
2. **컨텍스트 비대화·혼선**: orchestrator 창은 사용자와 직접 대화하는 창이다. loop의 반복 회차 작업이 이 창에 누적되면 컨텍스트가 빠르게 차고 사용자 대화 맥락과 loop 작업 맥락이 섞인다. context 한도로 대화가 망가지면 claude·opencode orchestrator는 watcher가 새 대화로 재시작하므로(`orchctx.py`, agy는 제외) 검토 대기를 새 대화에 다시 알려야 한다(spec §3.4).
3. **절차 준수 의존**: 깨어난 orchestrator가 판정을 빠뜨릴 수 있다. v1 loop의 핵심 원칙("LLM이 절차를 기억할 필요가 없어야 한다", `docs/hctrl_loop.md` §2)에 맞추려면 hctrl이 판정 없이는 완료로 치지 않고 다시 지시해야 한다(§4.4).

1·3은 판정 명령과 재지시로 줄이고, 2는 남는 단점이다(§9).

---

## 4. 결론: `orch_turn` (orchestrator 검토 단계)

### 4.1 원칙 (**방향 합의**)

- LLM의 성능은 모델마다 다르다. 절차를 LLM의 기억에 맡기지 않고 **hctrl이 강제**한다.
- 사람이 볼 때와 무인일 때 **같은 관문**을 거쳐 비슷한 품질을 낸다.
- 그래서 orchestrator의 최종 검토를 loop의 마지막 판정 단계로 넣는다.

### 4.2 허용 범위와 고칠 위치

orchestrator는 **판정 단계(`fail_to`를 가진 단계)로만** 허용한다(**방향 합의**). 쓰기 단계와 `fail_to` 대상은 계속 금지한다.

| 위치 | 지금 | 바꿀 것 (**제안**) |
|---|---|---|
| `config.py:734-735` | loop flow의 orchestrator 단계는 모두 오류 | `fail_to`가 있는 단계면 허용. `fail_to`가 orchestrator를 가리키면 오류 |
| `loopgen.py:69-71` | `steps`·판정자·`fail_to`에 있으면 `LoopError` | 마지막 판정 단계만 허용. 판정이 둘인 flow를 만들 수 있어야 함(§6) |
| `ui_page.html:3229-3232, 3250` | 선택지에 없고 "넣지 않습니다" 안내 | 검토 단계를 켜고 끄는 항목, 안내 문구 변경 |
| `orchestrator.py:451-452` (`check_scope`) | 대상에 자신이 있으면 거부 | 그대로 둠. loop 쪽에서 검토 단계의 orchestrator를 뺀 작업 대상만 넘김. `send`/`run`의 자기 지시는 계속 거부 |
| 위 검사를 타는 곳: `loopcmd.py:244, 253, 326`, `cli.py:1212` | 시작·`--continue`·`resume`이 단계의 모든 대상을 검사 | 작업 대상만 검사 (안 빼면 orchestrator가 자기 loop를 시작·재개하지 못함). `stop`(`cli.py:1186`)은 상한 없이 다른 탭만 검사해 지금도 거부되지 않음 |
| `templates.py:184-205, 580-600` | `@orch`는 `roles`의 키만 치환 | flow 단계의 agent도 `@orch`로 저장·복원 (지금은 템플릿에 orchestrator 단계를 적을 방법이 없음) |

### 4.3 동작

1. 앞의 판정이 **모두 PASS**면 hctrl이 그 단계를 **orchestrator 검토 대기**(`review_wait`)로 둔다. run 상태는 `running` 그대로다.
2. orchestrator가 `hctrl wait` 중이면 wait가 끝나며 검토할 것(완료 기준, 앞 단계 결과 경로, 변경을 보는 `hctrl diff`)과 답할 명령을 출력한다.
3. orchestrator가 `hctrl verdict <run-id> pass` 또는 `hctrl verdict <run-id> fail "고칠 점"`으로 답한다(이름 가칭, **제안**).
4. `pass`면 종료(안 본 파일이 있으면 거부, 아래). `fail`이면 의견과 함께 `fail_to` 단계로 되돌아가고 회차를 센다.

구현 메모 (**제안**):

- 판정을 `hctrl` 명령으로 받으므로 `readonly`여도 되고 결과 파일을 직접 쓰지 않아도 된다(claude `config.py:866-867`, agy `agy.py:25`, opencode 2.x `oc2.py:179-180`). 여러 orchestrator 종류에 같은 방식을 쓴다. opencode 1.x는 사용자 설정을 따른다(확인 못 함).
- 판정은 `secure_dir`에 저장하고 `_judge`(`runner.py:508-546`)가 검토 단계면 거기서 읽는다. 결과 파일은 작업자도 고칠 수 있어 사본으로만 쓴다(spec §1, §3.1).
- "고칠 점"은 참고 자료가 아니라 **지시**로 전달해야 한다. 지금 실패 결과 줄에는 참고 자료라는 문구가 붙고, 지시로 전달하는 것은 `opinions`뿐이다(`runner.py:480, 487-490`).
- `verdict`는 그 탭의 orchestrator와 사용자만 받는다. 작업 agent는 거부한다.

#### 변경 검토: `hctrl diff` (**방향 합의**, 2026-12-25)

`git diff`는 `hctrl` 명령이 아니라서 agy·opencode 2.x의 `readonly`에서는 승인 창이 뜬다(`agy.py:5-6`, `oc2.py:179-180`, claude도 `touch` 대조군에서 승인 창: spec §10 0단계). 그래서 새 명령을 둔다. 이름·옵션은 작성 당시의 **제안**이며 `hctrl diff`로 구현됐다.

| 명령 | 출력 |
|---|---|
| `hctrl diff <run-id>` | 바뀐 파일 목록과 줄 수만. 자동 생성 파일(lock 등)은 표시 |
| `hctrl diff <run-id> <파일>` | 그 파일의 변경만 |
| `hctrl diff <run-id> <파일> --since-last` | 지난 orchestrator 판정 뒤에 바뀐 것만 |

이유: `hctrl` 명령이라 `readonly`에서 이미 허용되고(opencode 1.x는 사용자 설정을 따름) orchestrator 종류와 상관없이 같으며, 필요한 만큼만 읽어 token을 줄인다.

비교 기준:

- **loop 시작 시점과 비교한** 변경이고, 새로 만든(untracked) 파일도 포함한다(gitignore된 파일과 `.herdr-flow/work/`는 제외). 지금은 시작 시점의 작업 폴더 상태를 남기지 않으므로 시작 때 기록해야 한다.
- 시작 전에 이미 있던 변경과, 같은 폴더를 쓰는 다른 탭의 변경이 섞일 수 있다.
- git이 아닌 폴더에서는 만들 수 없다. 이때는 열람 검사 없이 PASS를 허용하고 그 사실을 안내와 `summary.md`에 적는다.

안 본 파일이 있으면 PASS 거부 (**방향 합의**):

- hctrl이 orchestrator가 회차별로 열어 본 파일을 기록한다.
- `hctrl verdict <run-id> pass` 때 안 본 파일이 있으면 거부하고 목록을 알려 준다. `fail`은 안 본 파일이 있어도 받는다.
- 자동 생성 파일(lock 파일)은 제외한다. 목록은 spec §2.2.
- 앞 회차에 봤고 그 뒤 안 바뀐 파일은 본 것으로 친다(**결정**, 2026-12-25). 본 뒤에 다시 바뀐 파일은 안 본 것으로 친다(**제안**).
- 안 본 파일 때문에 PASS가 거부된 것도 재지시 3번에 포함한다(끝없는 반복 방지, **결정**, 2026-12-25).
- 한계: 열어 봤는지만 알고 제대로 읽었는지는 모른다.

긴 출력은 orchestrator 종류별 셸 도구에서 잘릴 수 있다(실측: claude 약 30,000바이트, opencode 2.x 약 50KB·2,000줄, agy 미확인). hctrl이 쪽으로 나눠 내고, 한 파일의 **모든 쪽**을 출력해야 본 것으로 친다(spec §2).

### 4.4 멈춤 방지

- 판정 없이 턴을 끝내면 hctrl이 **다시 지시**한다. orchestrator가 쉬는 상태라 데드락이 없다.
- 재지시는 **최대 3번**이다(안 본 파일 때문에 PASS가 거부된 것, 새로 읽은 것 없이 `hctrl wait`만 다시 부른 것 포함, §4.3, spec §3.2). 그래도 답이 없으면 **통과시키지 않고** 승인 대기로 두고 사용자에게 알린다(**결정**, 2026-12-25). 재지시 간격은 60초(spec §3).
- 터미널에서 시작한 loop는 orchestrator가 쉬는 상태면 지시하고, 바쁘면 턴이 끝날 때까지 기다린다.
- `hctrl loop --detach` 직후 `hctrl wait`를 부르기 전의 짧은 순간을 '쉰다'로 보지 않도록 유예가 필요하다(**추정**).
- orchestrator의 셸 도구 시간 제한으로 `hctrl wait`가 끊기는 경우도 재지시로 이어진다(실측: claude는 끊지 않고 120초에 백그라운드로 넘긴 뒤 끝나면 다시 깨움. agy·opencode 2.x 미확인).

기존 질문 대기(`QUESTION`) 구조의 재사용:

| 부분 | 판단 |
|---|---|
| 끝나지 않는 상태로 두고 `hctrl wait`가 먼저 반환 (`runner.py:938-949, 2089-2091`, `cli.py:1007-1017`) | 같은 구조를 쓰되 **새 run 상태는 만들지 않음**. `approval_wait`처럼 상태는 `running`이고 step에 `review_wait`를 둠. 상태를 검사하는 곳은 그대로 동작(spec §3) |
| worker가 답을 폴링하며 대기 | 같은 방식을 씀 |
| 질문 저장소와 `hctrl answer` | 그대로 쓰기 어려움. `wait`는 질문 id의 상태를 보고(`runner.py:2107-2113`), 답은 **물은 agent에게 다시 입력**되며(`runner.py:1186-1208`), orchestrator의 답변 상한을 쓴다(`orchestrator.py:486-504`) |
| 답이 없을 때 `blocked`로 멈추고 `resume` | 그대로 씀 |
| 지시 보내기 | `orchestrator.ask`는 상한을 새로 시작하므로(`orchestrator.py:565`) 쓰지 않는다. `[hctrl]`로 시작하는 지시는 사용자 입력으로 세지 않는다(`orchestrator.py:214-218`) |

### 4.5 보장 수준

| hctrl이 코드로 보장 | 보장할 수 없음 |
|---|---|
| 테스트 명령을 통과했다 | LLM의 판단이 맞다 |
| 모든 판정 단계가 실행됐다 | 대충 PASS하지 않았다 |
| 회차 초과는 성공이 아니다 | |
| 판정 없이는 완료가 아니다 | |
| 안 본 파일이 있으면 PASS되지 않는다 (orchestrator 검토 단계) | |

그래서 **테스트 명령을 앞에 두고**, 완료 기준은 되도록 명령으로 확인할 수 있게 쓴다. 선택 후보(**미정**): 완료 기준별 PASS/FAIL과 근거를 쓰게 하고, 빠지면 FAIL로 본다.

### 4.6 사람/무인 동일 (**방향 합의**)

- 무인이라고 테스트나 검토를 생략하지 않는다.
- 사용자만 정할 일(설계 승인 등)은 통과시키지 않고 승인 대기로 남긴다.
- 시작 전 완료 기준 확인: 사람이 있으면 사용자 동의를 받는다.

무인일 때의 완료 기준 (**결정**, 2026-12-25):

- 무인을 켜기 **전에** 사용자가 task.md를 승인한다.
- 무인 중에는 **승인된 작업만** loop로 시작한다.
- 무인 중 새로 생긴 작업은 사용자가 돌아올 때까지 기다린다.
- 이유: 약한 LLM이 자기 기준을 스스로 승인하는 것을 막는다.

구현 메모 (**제안**):

- 승인은 **사용자만** 할 수 있어야 한다. orchestrator와 작업 agent의 승인은 거부한다.
- 승인한 task.md 내용을 기록해(예: 해시), 뒤에 내용이 바뀌면 승인이 풀리게 한다.

무인 중 작업의 범위 (첫 버전, **결정**, 2026-12-25):

- **탭마다 작업 하나**(승인된 task.md 하나)다. 그 작업 안에서는 회차 상한(`rounds`) 안에서 통과할 때까지 반복하고, 끝나면 멈춘다.
- 탭이 다르면 각각 하나씩 동시에 돌 수 있다. 작업 폴더가 겹치면 지금의 경고·확인 규칙이 적용된다(`loopcmd.py:123-156`, 확인 없이는 시작 거부). worktree를 권장한다.
- 여러 작업을 미리 승인해 차례로 돌리는 **작업 목록**은 다음 버전 후보다. 그때 정할 것: 앞 작업이 실패했을 때 계속할지, 작업 사이의 의존.
- `review-team`의 **규칙 사전 승인**도 다음 버전 후보다. 개별 지적 대신 규칙을 미리 승인한다. 예: "blocker와 major 지적을 모두 해결하거나, 틀린 지적이면 근거를 남긴다".
  - 장점: 리뷰에서 수정까지 무인으로 이어진다.
  - 단점: 사용자가 지적 목록을 보기 전에 코드가 수정되고, 약한 LLM이 잘못된 지적까지 고칠 수 있다(commit은 하지 않으므로 돌아와 확인할 수 있다).
  - 정할 것: 1회 flow(`review`) 뒤에 loop를 자동으로 잇는 방법.
- `design-review-team`은 설계가 틀리면 spec이 헛일이 되므로 멈추는 것을 유지한다.

---

## 5. 팀별 loop: 팀마다 어떻게 바뀌는가

이 방식을 적용한 팀의 정의다. 마지막 `orch★`(**방향 합의**)와 `rounds: 5`(**결정**)를 뺀 모델·prompt·역할 문장 등 세부는 **제안**이다. **템플릿은 v2.42.0에서 바꿨다.** ★은 판정 단계.

### 5.1 모든 팀 공통 변경

| 항목 | 내용 |
|---|---|
| 입력 | 모두 `.herdr-flow/work/<팀>/task.md`. orchestrator가 `hctrl task`로 저장. `brief.md`/`issue.md`/`target.md`는 폐기 |
| loop flow | `rounds: 5`, 마지막 단계 `orch★` |
| orchestrator 역할 | "최대 3회", 재지시 절차, 결과 파일 검토 절차를 지우고 아래 순서로 통일. 직접 쓰지 않는다. 권한은 기본 `readonly` 유지 |
| 판정 agent 역할 | 완료 기준을 하나씩 확인하고 근거를 쓴다. 고치지 않는다 |
| 작업 agent 역할 | 되돌아왔으면 지적을 먼저 처리하고 지적별로 반영/반박(근거)을 남긴다. 판단이 필요하면 `결정 필요:` |

orchestrator의 순서:

```
요구 정리 → hctrl task → 사용자 확인 → hctrl loop → 질문 답변(결정 필요:) → hctrl diff로 검토하고 hctrl verdict → 보고
```

- 실패 원인 분석은 loop 안에서는 되돌아간 작업 agent가 한다. 회차를 다 쓰면 orchestrator가 `summary.md`와 실패 로그를 분석해, 사용자 의견을 받아 `hctrl loop <탭> --continue "<원인과 방향>"`으로 넘긴다(지금 있는 기능).
- 아래 YAML과 역할 요약은 방향을 보이는 것이고 **최종본(prompt·역할 전문)은 spec §9.2와 부록 B**다.
- 아래 YAML의 `agent: "@orch"`는 **지금 지원하지 않는다**(§4.2). `"@tab"`은 지금도 쓴다.
- 결과 파일 지시 줄, 판정 줄 안내, `hctrl diff`/`verdict` 사용법은 hctrl이 붙인다(뒤의 둘 중 `diff`/`verdict`는 새로 구현). prompt에는 적지 않고, `{out}`·`{prev}`를 쓰는 지금 템플릿의 관례만 따른다.
- 테스트 명령 예시 `pytest -q --junitxml={junit}`은 프로젝트의 명령으로 바꾼다.

### 5.2 한눈에 보기

| 팀 | 구성원 변경 | flow 변경 (지금 → 바뀜) | 무인으로 갈 수 있는 곳 |
|---|---|---|---|
| `dev-team` | 없음 | `dev-loop`: `coder → tester★` → `… → orch★` | loop 끝까지 (commit 제외) |
| `docs-team` | `checker` sonnet (권장) | `docs`(1회) → `docs-loop` | 끝까지 |
| `debug-team` | `verifier` sonnet (권장) | `debug`(1회) → `debug-loop` | 끝까지 |
| `design-review-team` | 없음 | `design-draft`, `design-review`, `design-spec` → `design-draft`, `design-loop`, `spec-loop` | `design-loop`까지 |
| `review-team` | 쉘 `test` 추가 | `review` + `hctrl send` → `review` + `fix-loop` | `review`, 또는 이미 승인된 `fix-loop` |

- 첫 버전에서 `design-review-team`·`review-team`은 무인일 때 위 정의대로 중간에 멈춰 사용자 승인을 기다린다(**결정**, 2026-12-25). **의도한 동작**이다.
- 템플릿은 복사본이라(`templates.py:3-5`) **이미 만든 탭에는 자동 적용되지 않는다**. 옮기려면 템플릿으로 새로 만들거나, 탭의 flow와 역할 파일을 직접 고친다.
- orchestrator 없는 탭의 loop는 지금처럼 `orch★` 없이 동작한다.

#### 왜 멈추는가

진행 중인 기준이 달라져서가 아니다. **뒤 단계의 완료 기준은 앞 단계가 끝나야 쓸 수 있기 때문**이다. 새로 쓴 기준은 사용자가 승인해야 무인에서 loop로 시작할 수 있다(§4.6).

- `review-team`: 사용자가 승인한 것은 "리뷰해줘"까지다. 어떤 지적이 나올지 모르므로 수정 loop의 기준("수용한 지적 해결")은 리뷰 뒤에야 쓸 수 있다. 예: 지적 5개 중 3개를 수용하면 "지적 1·2·4 해결"이 새 기준이 된다.
- `design-review-team`: 멈추는 곳이 둘이다. ① 초안 확인 뒤 고칠 점을 task.md에 추가하면 승인한 내용과 달라진다. ② 설계 loop 뒤에 사용자 승인을 받고, 기준이 spec용으로 바뀐다.
- `dev-team`·`docs-team`·`debug-team`: 처음 정한 기준이 끝까지 같아 멈추지 않는다.

### 5.3 dev-team

**(1) 구성원** (그대로, 쉘 `build`)

| 이름 | 모델 | 지금 하는 일 → 바뀐 일 |
|---|---|---|
| orch | opus | 설계·분배, `git diff` 확인 → 바꿀 위치·방법·꼭 테스트할 경우를 task.md에 미리 적음(`coder`·`tester` 모델이 싸서), 코드리뷰는 `orch★` |
| `coder` | sonnet | 구현 → 같음. 테스트를 약하게 고치지 않음 |
| `tester` | haiku | 테스트 작성·실행, git → task.md의 테스트할 경우를 빠짐없이 테스트로 옮김. git은 loop 뒤 지시받았을 때만 |

**(2) 순서**: `hctrl task` → 사용자 확인 → `dev-loop` → 보고 (commit은 사용자가 원할 때)

**(3) flow**

내장 기본(테스트 명령을 모름):

```yaml
flows:
  dev-loop:
    tab: "@tab"
    rounds: 5
    steps:
      - agent: coder
        prompt: ".herdr-flow/work/dev-team/task.md 를 읽고 그 범위만 구현해줘. 실패나 지적이 함께 왔으면 원인을 먼저 고치고 지적별로 반영/반박(근거)을 남겨줘 (테스트를 약하게 고치지 말 것). 바뀐 파일, 구현 요약, 남은 일을 {out} 에 써줘"
      - agent: tester
        fail_to: coder
        prompt: "{prev} 의 구현에 대해 .herdr-flow/work/dev-team/task.md 의 테스트할 경우를 빠짐없이 테스트로 작성하고, 새 테스트와 기존 테스트를 모두 실행해줘. 실행한 명령, 통과/실패 수, 실패 로그 요약을 {out} 에 써줘. 완료 기준을 하나씩 확인해 근거를 쓰고, 모두 채웠고 새로 생긴 실패가 없을 때만 PASS"
      - agent: "@orch"
        fail_to: coder
        prompt: "완료 기준을 채웠는지, 구조·중복·빠진 예외, task.md의 테스트할 경우가 실제로 테스트됐는지, 기존 테스트를 약하게 고치지 않았는지, 범위 밖 변경이 없는지 검토해줘"
```

테스트 명령 등록 후 (`tester`는 작성만, 판정은 명령):

```yaml
flows:
  dev-loop:
    tab: "@tab"
    rounds: 5
    steps:
      - agent: coder
        prompt: ".herdr-flow/work/dev-team/task.md 를 읽고 그 범위만 구현해줘. 실패나 지적이 함께 왔으면 원인을 먼저 고치고 지적별로 반영/반박(근거)을 남겨줘 (테스트를 약하게 고치지 말 것). 바뀐 파일, 구현 요약, 남은 일을 {out} 에 써줘"
      - agent: tester
        prompt: "{prev} 의 구현에 대해 .herdr-flow/work/dev-team/task.md 의 테스트할 경우를 빠짐없이 테스트로 작성해줘 (기존 테스트를 약하게 고치지 말 것). 작성한 테스트를 {out} 에 써줘"
      - shell: build
        run: "pytest -q --junitxml={junit}"
        fail_to: coder
      - agent: "@orch"
        fail_to: coder
        prompt: "완료 기준을 채웠는지, 구조·중복·빠진 예외, task.md의 테스트할 경우가 실제로 테스트됐는지, 기존 테스트를 약하게 고치지 않았는지, 범위 밖 변경이 없는지 검토해줘"
```

**(4) `orch★`가 볼 것**: 완료 기준, 구조·중복·빠진 예외, 테스트할 경우의 실제 테스트 여부, 약해진 테스트, 범위 밖 변경.

**(5) 무인**: loop 끝까지 가능. commit은 하지 않는다.

### 5.4 docs-team

**(1) 구성원**

| 이름 | 모델 | 지금 하는 일 → 바뀐 일 |
|---|---|---|
| orch | sonnet | brief 작성, 결과 검토와 수정 지시 → 독자·범위를 task.md로, 검토는 `orch★` |
| `writer` | sonnet | 작성 후 지적 반영(고정 2회) → 판정이 PASS할 때까지 반영 |
| `checker` | haiku → **sonnet 권장** | 틀린 것 목록 → 같은 확인을 하고 **판정** |

`auditor`는 넣지 않는다(**결정**).

**(2) 순서**: `hctrl task`(대상 문서 경로, 독자, 범위, 완료 기준) → 사용자 확인 → `docs-loop` → 보고(`checker`가 확인 못 한 것 포함)

**(3) flow** (기존 `docs` flow를 대체)

```yaml
flows:
  docs-loop:
    tab: "@tab"
    rounds: 5
    steps:
      - agent: writer
        prompt: ".herdr-flow/work/docs-team/task.md 를 읽고 대상 문서를 작성하거나 고쳐줘. 지적이 함께 왔으면 먼저 처리하고 지적별로 반영/반박(근거)을 남겨줘. 문서 경로와 요약을 {out} 에 써줘"
      - agent: checker
        fail_to: writer
        prompt: "{prev} 의 문서에 적힌 명령·옵션·경로·코드 예시를 실제로 실행하거나 코드와 대조해줘 (위험한 명령은 대조만). .herdr-flow/work/docs-team/task.md 의 완료 기준을 하나씩 확인해 근거와 함께 {out} 에 써줘. 틀린 것이 0개이고 완료 기준을 채우면 PASS. 확인 못 한 것은 따로 적되 그것만으로 FAIL하지 마"
      - agent: "@orch"
        fail_to: writer
        prompt: "독자와 범위에 맞는지, 사용자가 강조한 점이 반영됐는지, checker가 확인 못 한 항목을 그대로 둬도 되는지 검토해줘"
```

**(4) `orch★`가 볼 것**: 독자·범위, 사용자가 강조한 점, 확인 못 한 항목의 처리.

**(5) 무인**: 끝까지 가능.

### 5.5 debug-team

**(1) 구성원** (쉘 `test`)

| 이름 | 모델 | 지금 하는 일 → 바뀐 일 |
|---|---|---|
| orch | opus | issue.md 작성, 단계별 판정·되돌리기 → 증상과 완료 기준을 task.md로, 원인 타당성은 `orch★` |
| `investigator` | opus | 원인 분석·재현 테스트 → 재현 방법·수정 전 실패 결과·원인 요약을 `repro.md`에 기록 |
| `fixer` | sonnet | 최소 수정 → 같음. 원인이 틀렸다고 보면 `결정 필요:` |
| `verifier` | haiku → **sonnet 권장** | 테스트 실행 기록 → 재현·기존 테스트를 확인하고 **판정** |

**(2) 순서**: `hctrl task` → 사용자 확인 → `debug-loop` → 보고(원인, 수정, 재현 테스트, 결과, 비슷한 곳)

- task.md: 증상, 발생 조건, 기대 동작, 환경 + 완료 기준(재현 테스트 통과, 기존 테스트에 새 실패 없음).
- `repro.md`는 `.herdr-flow/work/debug-team/repro.md`. 지난 작업의 것이 남아 있으면 새로 쓴다. 뒤 단계는 이것을 읽는다.
- 원인이 틀린 경우: `fixer`는 `결정 필요:`. `orch★`는 바른 원인을 알면 `fail` 의견으로 `fixer`에게 알려 준다. 다시 조사해야 하면 `orch★`가 `hctrl verdict <run-id> fail '…' --to investigator`로 첫 단계부터 다시 돌린다(task.md를 바꾸지 않아 무인 승인 유지).

**(3) flow** (기존 `debug` flow를 대체)

```yaml
flows:
  debug-loop:
    tab: "@tab"
    rounds: 5
    steps:
      - agent: investigator
        prompt: ".herdr-flow/work/debug-team/task.md 의 증상을 분석해 root cause를 확인하고, 수정 전에 실패하는 재현 테스트(또는 스크립트)를 만들어줘. 재현 방법(명령), 수정 전 실패 결과, 원인 요약을 .herdr-flow/work/debug-team/repro.md 에 새로 쓰고, 한 일을 {out} 에 써줘"
      - agent: fixer
        prompt: ".herdr-flow/work/debug-team/task.md 와 repro.md(같은 폴더)를 읽고 root cause를 최소한으로 고쳐줘. 재현 테스트는 고치지 말 것. 지적이 함께 왔으면 먼저 처리하고 반영/반박(근거)을 남겨줘. 원인 분석이 틀렸으면 `결정 필요:`로 알려줘. 수정한 파일과 이유를 {out} 에 써줘"
      - agent: verifier
        fail_to: fixer
        prompt: ".herdr-flow/work/debug-team/repro.md 의 재현 방법과 기존 전체 테스트를 실행해줘. task.md(같은 폴더)의 완료 기준을 하나씩 확인해 명령, 통과/실패 수, 근거를 {out} 에 써줘. 코드는 고치지 마"
      - agent: "@orch"
        fail_to: fixer
        prompt: "원인 설명이 증상을 다 설명하는지, 증상만 가린 수정이 아닌지, 재현 테스트가 약해지지 않았는지, 같은 원인이 다른 곳에 없는지 검토해줘"
```

테스트 명령 등록 시에는 `fixer`와 `verifier` 사이에 아래 단계를 넣는다(`investigator → fixer → test★ → verifier★ → orch★`). `dev-team`과 달리 **`verifier`의 판정을 없애지 않는다**. 재현 확인과 원인 확인이 남기 때문이다.

```yaml
      - shell: test
        run: "pytest -q --junitxml={junit}"
        fail_to: fixer
```

**(4) `orch★`가 볼 것**: 원인이 증상을 다 설명하는지, 증상만 가린 수정, 약해진 재현 테스트, 같은 원인의 다른 곳.

**(5) 무인**: 끝까지 가능.

### 5.6 design-review-team

**(1) 구성원** (그대로)

| 이름 | 모델 | 지금 하는 일 → 바뀐 일 |
|---|---|---|
| orch | opus | brief 작성, 회차 관리·blocker 판정 → 초안의 의도 확인, 쟁점 조율, `orch★`, 사용자 승인 받기 |
| `designer` | opus | 설계 문서·spec 작성 → 같음 |
| `reviewer` | sonnet | 일반 리뷰 → `design-loop`에서는 지적만, `spec-loop`에서는 **판정** |
| `critic` | opus | 적대적 리뷰 → 설계의 **판정**. `reviewer`의 미해결 blocker를 자기 결과에 합침 |

**(2) 순서**

1. `hctrl task`: 주제, 설계 문서 경로 `docs/design/<주제>.md`, spec 경로 `docs/design/<주제>-spec.md`, 완료 기준
2. `design-draft` (1회)
3. orchestrator가 의도 확인, 고칠 점을 `hctrl task --add`
4. `design-loop` (`--flow design-loop`)
5. 사용자 승인
6. `hctrl task`로 spec 기준을 덮어쓰기(`--ref` 설계 문서)
7. `spec-loop` → 보고

**(3) flow** (기존 `design-review`, `design-spec`을 대체)

```yaml
flows:
  design-draft:
    tab: "@tab"
    steps:
      - agent: designer
        prompt: ".herdr-flow/work/design-review-team/task.md 를 읽고 설계 문서 초안을 거기 적힌 경로에 써줘. 문서 경로, 핵심 결정, 열린 질문을 {out} 에 써줘"
  design-loop:
    tab: "@tab"
    rounds: 5
    steps:
      - agent: designer
        prompt: ".herdr-flow/work/design-review-team/task.md 와 설계 문서를 읽고, task.md에 추가된 고칠 점과 함께 온 지적을 반영해 문서를 고쳐줘. 지적마다 반영/반박(근거)을 남기고 {out} 에 써줘"
      - agent: reviewer
        prompt: ".herdr-flow/work/design-review-team/task.md 와 설계 문서를 리뷰해줘 (처리 내역: {prev}). 지적은 blocker/major/minor로 나눠 {out} 에 써줘"
      - agent: critic
        fail_to: designer
        prompt: ".herdr-flow/work/design-review-team/task.md 와 설계 문서를 적대적으로 리뷰해줘. 일반 리뷰 {prev} 의 미해결 blocker를 합치고 겹치는 지적은 한 번만 써. 지적은 blocker/major/minor로 나눠 {out} 에 써줘. 근거 있는 blocker가 0개일 때만 PASS. 같은 쟁점이 되풀이되면 `결정 필요:`"
      - agent: "@orch"
        fail_to: designer
        prompt: "설계가 사용자 의도·제약·버린 안과 어긋나지 않는지, 반박된 지적의 근거가 타당한지 검토해줘"
  spec-loop:
    tab: "@tab"
    rounds: 5
    steps:
      - agent: designer
        prompt: ".herdr-flow/work/design-review-team/task.md 와 승인된 설계 문서로 구현 spec을 거기 적힌 경로에 써줘. 지적이 함께 왔으면 먼저 처리하고 반영/반박(근거)을 남겨줘. spec 경로와 요약을 {out} 에 써줘"
      - agent: reviewer
        fail_to: designer
        prompt: "{prev} 의 구현 spec이 설계 문서와 일치하는지, 그대로 구현할 수 있는지 확인해줘. task.md(.herdr-flow/work/design-review-team/)의 완료 기준을 하나씩 확인해 근거를 쓰고, 빠진 것·모순은 blocker/major/minor로 {out} 에 써줘. blocker가 0개이고 완료 기준을 채우면 PASS"
      - agent: "@orch"
        fail_to: designer
        prompt: "spec이 승인된 설계와 일치하는지, 그대로 구현할 수 있는지 검토해줘"
```

**(4) `orch★`가 볼 것**: 설계는 사용자 의도·제약·버린 안, 반박의 타당성. spec은 승인된 설계와의 일치, 구현 가능성.

**(5) 무인**: `design-loop`만 가능하다. **초안과 의도 확인까지는 사용자가 있을 때** 하고 무인을 켠다. 설계가 끝나면 멈춘다(이유는 §5.2).

### 5.7 review-team

**(1) 구성원**

| 이름 | 모델 | 지금 하는 일 → 바뀐 일 |
|---|---|---|
| orch | opus | 지적 판정, `hctrl send`로 수정 지시 → 판정표를 사용자에게 확인, 수용한 지적을 task.md로, `orch★` |
| `reviewer` | sonnet | 정확성·스타일 리뷰 → 리뷰 + 수정 결과의 **판정** |
| `critic` | opus | 반례·보안 리뷰 → 같음. `fix-loop`에는 넣지 않음(비용) |
| `fixer` | sonnet | 수용된 지적 수정 → 같음 |
| 쉘 `test` | — | **추가**. LLM 창은 늘지 않고, 테스트 명령 등록에 필요 |

```yaml
tab:
  shells:
    test: {}   # 추가하는 부분
```

**(2) 순서**

1. `hctrl task`(리뷰 대상, 관심사, 리뷰의 완료 기준)
2. `review` (1회)
3. 지적마다 수용/기각(근거)을 정하고 판정표를 사용자에게 확인
4. 수용한 지적이 없으면 보고하고 끝
5. `hctrl task`로 수용한 지적을 완료 기준으로 덮어쓰기(`--ref`로 리뷰 결과 `step-1.md`·`step-2.md`, 기각한 것은 `--rejected`)
6. `fix-loop` → 보고

**(3) flow**

```yaml
flows:
  review:
    tab: "@tab"
    steps:
      - agent: reviewer
        prompt: ".herdr-flow/work/review-team/task.md 의 리뷰 대상을 읽고 정확성·스타일을 리뷰해줘. 지적은 blocker/major/minor로 나눠서 {out} 에 써줘"
      - agent: critic
        prompt: ".herdr-flow/work/review-team/task.md 의 리뷰 대상을 반례·보안 관점에서 리뷰해줘 (앞선 리뷰 결과 {prev} 와 겹치는 지적은 빼고). blocker/major/minor로 나눠서 {out} 에 써줘"
  fix-loop:
    tab: "@tab"
    rounds: 5
    steps:
      - agent: fixer
        prompt: ".herdr-flow/work/review-team/task.md 의 완료 기준(수용한 지적)만 최소한으로 고쳐줘. 함께 온 지적은 먼저 처리하고 반영/반박(근거)을 남겨줘. 테스트를 실행하고 지적별 변경을 {out} 에 써줘"
      - agent: reviewer
        fail_to: fixer
        prompt: ".herdr-flow/work/review-team/task.md 의 수용한 지적마다 해결됐는지, 고치면서 새 문제가 생기지 않았는지 확인해 근거를 {out} 에 써줘. 기각한 지적을 이유로 FAIL하지 마. 코드는 고치지 마"
      - agent: "@orch"
        fail_to: fixer
        prompt: "수용한 지적이 모두 해결됐는지, 범위 밖 변경이 없는지 검토해줘"
```

테스트 명령 등록 시에는 `debug-team`과 같이 `fixer`와 `reviewer` 사이에 쉘 판정을 넣고 `reviewer` 판정은 유지한다.

```yaml
      - shell: test
        run: "pytest -q --junitxml={junit}"
        fail_to: fixer
```

**(4) `orch★`가 볼 것**: 수용한 지적이 모두 해결됐는지, 범위 밖 변경.

**(5) 무인**: `review`까지, 또는 이미 승인된 `fix-loop`. `review`에서 `fix-loop`로 이어 돌지 않는다(이유는 §5.2, 다음 버전 후보는 §4.6).

### 5.8 `fail_to`만 붙이면 깨지는 곳

위 정의는 아래를 반영한 것이다.

| | 문제 | 해결 |
|---|---|---|
| (a) | loop는 `.herdr-flow/work/<탭>/task.md`와 `완료 기준` 제목·내용이 없으면 시작이 거부된다(`loopcmd.py:217-236`). 4개 템플릿은 `brief.md`/`issue.md`/`target.md`를 쓴다 | task.md로 통일 (§5.1) |
| (b) | "`{prev}` 와 같은 폴더의 `step-1.md`" 문구(`debug-team.yaml:33`, `design-review-team.yaml:36`). loop의 결과는 `round-N/`에 쌓이고(`runner.py:388-391`), 중간 단계로 되돌아가면 새 회차 폴더에는 앞 단계 파일이 없다 | debug는 `repro.md`, design은 문구 제거 |
| (c) | 첫 단계로 되돌아가면 실패한 판정의 결과만 자동 전달된다(`runner.py:476-492, 508-546`). `reviewer` 결과는 유실된다 | `critic`이 합침 (§5.6) |
| (d) | 적대적 리뷰는 지적이 끝없이 나올 수 있다 | `critic`의 PASS 기준 (§5.6) |
| (e) | 원인 분석이 틀리면 `fixer`로 되돌려도 못 고친다 | `결정 필요:` 또는 재시작 (§5.5) |

지금 `fail_to`가 있는 내장 flow는 `dev-loop`뿐이다(`builtin_templates/dev-team.yaml:21-28`). `debug-team`(`:49`)과 `docs-team`(`:39`)의 "최대 3회", `design-review-team`(`:59`)의 "3회"는 역할 문장일 뿐 hctrl이 세지 않는다. `review-team`에는 반복 문장이 없다. 회차는 판정 단계가 여럿이어도 함께 센다(`runner.py:528-545`). 기본값 `DEFAULT_ROUNDS` 3(`config.py:38`, 최대 10)은 바꾸지 않는다.

---

## 6. 같이 고칠 것 (**제안**)

| 대상 | 내용 |
|---|---|
| `hctrl loop add`, `hctrl init` | `build_flow`는 판정을 하나만 만든다(`loopgen.py:55-109`, `init_cmd.py:98-109`). `orch★`를 더하는 방법이 필요 |
| 테스트 명령 등록 | `set_test_command`는 판정이 하나인 loop만 다룬다(`loopgen.py:132-135`). 화면도 판정이 여럿이면 바꿀 수 없다(`ui_page.html`의 `loopHead`). `orch★`가 붙은 loop도 다뤄야 함 |
| debug·review의 테스트 명령 등록 | agent 판정을 **남기고** 그 앞에 쉘 판정을 더해야 한다(§5.5, §5.7). 지금 `set_test_command`는 agent의 `fail_to`를 지우고 쉘로 옮긴다(`loopgen.py:162-171`) |
| dev `tester` prompt 상수 | 테스트 명령 등록·해제 때의 prompt 전환은 지금 내장 prompt와 글자가 같아야 동작한다(`loopgen.py:24-27, 176-189`). §5.3의 새 prompt에 맞춰 상수도 같이 고쳐야 함 |
| 테스트 명령 없는 dev loop | 등록을 강하게 안내 |
| 표시 | `hctrl status`(`runner.py:2224-2235`), `hctrl wait`(`cli.py:1001-1017`), `summary.md`(`runner.py:2238-2270`), 설정 화면. 종료 사유 "모든 판정 PASS"에 검토 포함 |
| 중단 후 재개 | 검토 대기 중 worker가 죽으면 `hctrl resume`이 일반 agent 단계처럼 다시 보내지 않고 대기로 돌아가야 함(`runner.py:1881-1884`). 그 사이에 온 판정은 보존. 재지시를 포기한 검토는 사용자가 판정을 저장하거나 재개하기 전에는 orchestrator가 재개하거나 새 loop를 시작할 수 없음 |
| orchestrator 재시작 | 새 대화에도 검토 대기를 알림. context 한도로 망가진 동안에는 보내지 않고 재시작을 기다림 |
| 규칙 문장 | orchestrator 규칙의 loop 절(`roles.py:263-272`)에 `verdict`와 `hctrl task` 반영. 작업자가 task.md를 받아쓰는 안내(`:266`) 제거 |
| 상한 | 판정·`diff`·`task`는 예산에 세지 않음 |
| 변경 검토 | `hctrl diff` 추가, loop 시작 시점 기록, 열어 본 파일 기록, `verdict pass`의 거부 검사(§4.3). orchestrator 규칙에 사용법 반영 |

---

## 7. readonly orchestrator와 task.md (**제안**)

내장 템플릿의 orchestrator는 `permission`을 적지 않아 기본값 `readonly`다(`config.py:331`). claude의 `readonly`는 읽기와 `hctrl` 명령만 미리 허용하므로(`config.py:866-867`) task.md를 쓸 때마다 사용자 승인이 필요하다. 지금 orchestrator 규칙은 "파일을 쓸 수 없으면 작업 agent에게 `hctrl send`로 쓰게 합니다"라고 안내한다(`roles.py:266`).

| 방법 | 평가 |
|---|---|
| 매번 사용자 승인 | 안전하지만 loop를 시작할 때마다 끊긴다 |
| 작업자가 받아쓰기 (지금 안내) | 작업자가 자기 합격 기준을 바꿔 적을 위험 |
| 작업 폴더만 쓰기 허용 | claude에는 맞음(handoff 파일 한 개를 여는 규칙이 이미 있음, `config.py:901-905`). opencode 2.x는 별도 구현(`oc2.py:167-192`), agy는 거부 규칙이 우선이라 불가(`agy.py:55-61`) |
| `hctrl` 명령으로 저장 (**추천**) | `readonly`가 이미 `hctrl` 명령을 허용 |

추천안은 `hctrl task` (작성 당시 가칭, 지금은 구현됨):

```
hctrl task <탭> --goal '…' --done '…' [--scope '…'] [--ref <경로>] [--decision '…'] [--rejected '…'] [--note '…']
# --goal만 한 번, 나머지는 반복 가능. 덧붙이기는 --add
```

- 내용은 orchestrator(LLM)가 만든다. hctrl은 요약·판단 없이 정해진 양식으로 저장만 한다.
- hctrl이 하는 것: 완료 기준이 비면 거부, 경로 계산(worktree 포함, `loopcmd.py:217-224`의 규칙 재사용), loop 실행 중 변경 거부.
- hctrl은 **완료 기준의 질은 알 수 없다**. 그래서 loop 시작 전에, 사람이 있으면 사용자에게 보여 주고 동의를 받는다. 무인일 때도 확인을 생략하지 않는다. 무인을 켜기 전에 사용자가 task.md를 승인하고, 무인 중에는 승인된 작업만 loop로 시작한다(**결정**, §4.6). 승인 뒤 `hctrl task`로 내용을 바꾸면 승인이 풀린다(**제안**).
- 다시 실행하면 기본은 덮어쓰고, `--add`로 덧붙인다(**결정**, 2026-12-25).
- 옵션은 한 줄씩 반복하는 형식이다. 긴 내용은 문서로 써서 `--ref`로 연결한다. 문서는 `writer`·`designer` 같은 작업자가 쓴다.

예시:

```
hctrl task dev-team --goal 'hctrl status에 loop 회차 표시' \
  --scope 'status 출력만. 설정 화면은 고치지 않음' \
  --done '회차와 지난 판정이 한 줄에 보인다' --done 'pytest tests 통과' \
  --ref docs/hctrl_loop.md --decision '기존 한 줄 형식에 덧붙인다' \
  --rejected '별도 하위 명령: 명령이 늘어남' --note '기존 출력 문구를 쓰는 테스트 확인'
```

생성되는 task.md:

```markdown
## 목표
- hctrl status에 loop 회차 표시

## 범위
- status 출력만. 설정 화면은 고치지 않음

## 완료 기준
- 회차와 지난 판정이 한 줄에 보인다
- pytest tests 통과

## 참고
- docs/hctrl_loop.md

## 결정
- 기존 한 줄 형식에 덧붙인다

## 버린 안
- 별도 하위 명령: 명령이 늘어남

## 메모
- 기존 출력 문구를 쓰는 테스트 확인
```

orchestrator 종류별 적용:

| 종류 | `readonly`에서 `hctrl task` 승인 창 |
|---|---|
| claude | `Bash(hctrl:*)` 허용. 실측: 긴 인자·작은따옴표 통과, 따옴표 안 줄바꿈 뒤 `#`는 승인 창 |
| agy | `command(hctrl)` 허용(`agy.py:25`). 확인 못 함(폴더 신뢰 창) |
| opencode 2.x | `hctrl *` 허용 규칙(`oc2.py:179-180`). 실측: 단순 명령 통과, 파이프는 승인 창, `wait` 미확인 |
| opencode 1.x | hctrl의 `readonly`가 적용되지 않고 사용자 설정을 따른다(`config.py:353-356`). 확인 못 함 |

---

## 8. orchestrator가 직접 쓰지 않을 때의 품질 (**제안**, 실측이 아닌 판단)

직접 쓸 때와의 차이는 원인이 둘이다.

| 원인 | 성격 | 대응 |
|---|---|---|
| (a) 맥락 손실 | 같은 모델이어도 생김 | task.md에 결정·버린 안·강조점을 담는다. 초안은 orchestrator가 먼저 확인한다. 빠진 정보는 작업자가 `결정 필요:`로 묻게 한다. 마지막 `orch★`가 대화 맥락으로 확인한다 |
| (b) 모델 차이 | `dev-team`처럼 비용 때문에 능력을 나눈 팀 | 모델 교체가 답이 아니다. 비싼 판단은 opus가 짧게, 양 많은 작업은 싼 모델이 |

`dev-team` 보완 4가지:

1. opus(orchestrator)가 바꿀 위치·방법·테스트할 경우를 task.md에 정한다.
2. 판정은 테스트 명령으로 한다. haiku `tester`가 테스트 작성과 판정을 다 맡는 것이 약점이다.
3. 막힐 때(회차 초과)만 opus가 `--continue`로 개입한다.
4. 끝에 opus가 변경을 리뷰한다. 지금은 `git diff`를 읽으라는 역할 문장일 뿐이고(`dev-team.yaml:43`), `orch★`와 `hctrl diff`로 강제하고 반려를 loop로 되돌린다.

- loop로 메워지는 것: 테스트 실패, 완료 기준 누락.
- 테스트만으로 안 메워지는 것: 구조, 중복, 테스트에 없는 예외. `orch★`가 보지만 질은 모델에 달렸다.
- 설계와 구현을 나누기 어려운 일은 그 작업만 `coder`를 opus로 하거나 `debug-team`으로 한다.

---

## 9. 구현 순서와 남는 단점

순서 (**제안**, 단계별 파일·테스트는 spec §10):

1. `hctrl task`
2. `orch_turn` (`hctrl diff`와 안 본 파일 거부 포함, §4, §6)
3. 5개 팀 전환 (§5)
4. 이후: `hctrl ui`에서 이미 있는 loop 고치기, 정체 감지(`docs/hctrl_loop.md` §5의 다음 버전 항목), 무인 작업 목록과 `review-team`의 규칙 사전 승인(후보, §4.6)

`--continue`의 done 확장은 `orch_turn`이 있으면 필요 없어져 뺀다. 회차 초과에 쓰는 기존 `--continue`는 그대로 쓴다.

남는 단점:

- 구현이 크다.
- orchestrator 대화가 길어진다(§3.2).
- 검토의 질은 모델에 달렸다(§4.5).

---

## 10. 고민한 과정

| 안 | 장점 | 채택하지 않은 이유 |
|---|---|---|
| A. `--continue "의견"`을 done으로 끝난 loop에도 허용 (orchestrator는 loop 밖, 이전 개정의 추천) | 새 상태가 필요 없음 | PASS 순간 done이라 orchestrator가 검토를 잊어도 hctrl이 모름. 코드상으로도 FAIL 기록이 없는 run을 되돌리는 규칙이 필요(`loopcmd.py:335`) |
| A + 알림: `hctrl wait` 출력에 '다음 할 일' 표시 | 누락을 줄임 | 강제가 아님. 모델마다 성능이 달라 제외 |
| 전용 reviewer 추가 (LLM 4개) | 엔진이 이미 지원하고 hctrl이 강제 | 창이 4개로 늘어 가독성이 떨어짐 |
| tester를 reviewer로 교체 (LLM 3개, coder가 테스트까지 작성) | 창 수 유지, 엔진 변경 거의 없음 | 역할이 겹치고, 싼 자리가 비싼 모델로 바뀌며, 이미 opus인 orchestrator와 중복이고, 대화 맥락을 모름 |
| **`orch_turn` (채택)** | 구성·비용 그대로, 역할이 분명, 대화 맥락을 앎, 강제됨 | (단점: 구현이 큼) |

orchestrator가 변경을 검토하는 방법:

| 안 | 장점 | 채택하지 않은 이유 |
|---|---|---|
| orchestrator를 `auto`로 | 새 명령이 필요 없음 | 코드 수정까지 가능해져 자기가 고친 것을 자기가 통과시킬 수 있음. 종류마다 동작이 다름. 무인 모드 켜기도 제한됨: `bypass`는 누가 켜든 거부, `auto`는 orchestrator 창에서 켜면 거부(`unattended.py:417-438, 466-474`) |
| `git diff`만 추가 허용 | 익숙한 명령 그대로 | 종류마다 설정과 실측이 필요 |
| diff를 파일로 저장 (이전 개정의 권장) | 저장은 프로그램이 해서 token이 안 듦 | 큰 diff를 통째로 읽기 쉬움 |
| **`hctrl diff` (채택)** | 이미 허용된 명령, 종류와 무관, 필요한 만큼만 읽음, 열어 본 파일을 기록할 수 있음 | (단점: 새로 구현) |

함께 판단한 것:

- **멈춤 걱정**: `orch_turn`에서 orchestrator가 헤매 멈추는 것을 걱정했으나 hctrl의 재지시로 풀 수 있다고 봤다(**추정**, §4.4).
- **task.md 저장**: 작업 폴더 쓰기 허용은 claude에만 맞아 `hctrl task`로 바꿨다(§7).
- **설계 초안**: loop에 합치려 했으나, 사용자 의도 확인이 리뷰 반복보다 먼저여야 해서 분리했다(§5).
- **품질**: 차이를 맥락 손실과 비용에 따른 모델 차이로 나눠 대응을 정했다(§8).

---

## 11. 열린 질문

이전의 8개 항목(명령 이름·옵션, 재지시 간격, 예산, 자동 생성 파일, sonnet, 무인 1회 flow)은 spec에서 기본값을 정했고, **사용자 확인 완료(2026-12-25)**: [spec의 기본값 표](hctrl_loop_v02_spec.md#사용자-확인-완료2026-12-25).

작업 목록을 다음 버전에서 다룰 때 정할 것은 §4.6.

### 결정됨 (2026-12-25)

- 첫 버전에서 `design-review-team`·`review-team`은 무인일 때 중간에 멈춰 사용자 승인을 기다린다(§5.2).
- 재지시는 최대 3번. 안 본 파일 때문에 PASS가 거부된 것도 포함한다(§4.3, §4.4).
- 무인 전에 사용자가 task.md를 승인하고, 무인 중에는 승인된 작업만 시작한다(§4.6).
- 첫 버전의 무인 작업은 탭마다 하나. 작업 목록은 다음 버전 후보(§4.6).
- 설계 후 사용자 승인 유지. 무인이어도 spec loop는 이어 돌지 않는다(§5).
- 내장 팀 loop는 `rounds: 5`. hctrl 기본값 3은 그대로(§5).
- `docs-team`에 `auditor`를 넣지 않는다(§5).
- `hctrl task` 재실행은 기본 덮어쓰기, `--add`로 추가(§7).
- 앞 회차에 봤고 그 뒤 안 바뀐 파일은 본 것으로 친다(§4.3).

orchestrator 없는 탭의 loop는 지금처럼 `orch★` 없이 동작한다.
