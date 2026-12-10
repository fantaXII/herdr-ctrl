# agent 창 스크롤과 hctrl의 주기적 창 읽기

측정일: 2026-12-10. 환경: herdr 0.9.5, hctrl 2.34.0(감시 프로세스) / 2.34.1(저장소), WSL2.

- 측정은 사용자의 `herdr-ctrl` 세션에서 읽기 명령(`pane list`, `pane read`)과 `ps`로만 했다. 창에 입력하거나 프로세스를 종료하지 않았다.
- 코드 위치는 v2.34.1 기준이다.

## 1. 문제

**보고된 증상:** dev-team6 orchestrator 창(`w4:p1`)이 계속 스크롤된다.

**다른 세션의 추정:** 어떤 프로세스가 이 창을 아래 명령으로 반복해서 읽고 있다.

```
herdr --session herdr-ctrl pane read w4:p1 --source recent-unwrapped --lines 80
```

그 세션은 이 읽기가 스크롤의 원인이라고 추정했다. 같은 PID가 계속 보였다는 이유로 읽기 한 번이 오래 붙잡혀 있다고도 보았다.

## 2. 확인된 것

### 2.1 읽는 쪽은 hctrl 자신의 감시 프로세스

20초 동안 `ps`로 `pane read` 프로세스와 그 부모를 관찰했다.

```
20:05:08 pid=1505146 ppid=9243 age=0s :: herdr --session herdr-ctrl pane read w1:p1A --source recent-unwrapped --lines 80
20:05:13 pid=1505534 ppid=9243 age=0s :: (같은 명령)
20:05:20 pid=1506115 ppid=9243 age=0s :: (같은 명령)
```

- 부모 pid 9243은 `hctrl --project … watch --interval 2.0`, 즉 `_hc` 탭의 감시 프로세스다.
- 관찰 시점에 읽힌 창은 idle 상태의 dev-team orchestrator(`w1:p1A`)였다. `w4:p1`은 그때 working이었다.

### 2.2 호출 위치와 주기

`herdr.Herdr.pane_read`의 기본값은 `source="recent-unwrapped"`, `lines=80`이다(`src/herdr_ctl/herdr.py:271`). 이 기본값 그대로 claude 창을 읽는 곳은 아래와 같다.

| 위치 | 언제 | 무엇을 | 줄 수 |
|---|---|---|---|
| `orchresume.py:308` `OrchResumer._hit` | 감시 프로세스, **5초마다**(`ORCH_CHECK_S`, `HC_ORCH_LLM_S`) | idle/done인 orchestrator 전부 (claude, agy) | 80 |
| `progress.py:167` `sample` | 감시 프로세스, 30초마다(`HC_PROGRESS_S`) | working인 agent 전부 | 120 |
| `progress.py:127` `_release_claude_wait` | 위와 같은 주기 | LLM 재시도 대기 기록이 있던 agent가 idle/done이 된 경우 | 120 |
| `runner.py:857` `_background` | flow 실행 중, 결과 파일을 기다릴 때 | 해당 claude agent | 80 |
| `runner.py:1190` `_llm_recover` | flow 실행 중, 결과 없이 턴이 끝났을 때 | 해당 agent | 80 |

보고된 명령(`recent-unwrapped`, 80줄, orchestrator 창)과 반복 패턴에 맞는 것은 `orchresume`이다. orchestrator는 턴 사이마다 idle이 되므로, dev-team6가 팀 루프를 도는 동안 `w4:p1`도 idle일 때마다 5초 간격으로 읽힌다.

### 2.3 읽기 한 번은 바로 끝난다

- 관찰한 읽기는 매번 새 PID였고, 관찰 시점의 경과 시간은 0초였다.
- 직접 잰 소요 시간: `visible` 0.17초, `recent` 0.78초, `recent-unwrapped` 0.14초.
- 따라서 "읽기 한 번이 오래 붙잡혀 있다"는 추정은 이번 관찰과 맞지 않는다. 5초마다 새 읽기가 뜨기 때문에, 짧은 간격으로 보면 비슷한 명령이 계속 떠 있는 것처럼 보일 수 있다.

## 3. 확인하지 못한 것: 이 읽기가 스크롤을 일으키는지

| 시험 | 결과 |
|---|---|
| idle 창(`w1:p1A`)에서 `visible` 화면을 저장하고 `recent-unwrapped`로 5번 읽은 뒤 다시 저장 | 화면 동일 |
| working 창(`w4:p1`)의 `scroll` 값을 10초씩 비교 (읽지 않을 때, 2초마다 `recent-unwrapped`로 읽을 때) | 두 경우 모두 `offset_from_bottom 0`, `max_offset_from_bottom 0` |
| herdr 0.9.5 문서(CLI reference, Socket API, Integrations, Troubleshooting) | 읽기가 스크롤 위치를 바꾼다는 내용 없음 |

herdr 문서의 관련 내용은 다음과 같다.

- 스크롤은 별도 제어 명령(`terminal.scroll`)이다. 관찰 모드는 "scroll … authority 없이" 읽기만 한다고 되어 있다.
- `recent-unwrapped`는 "Recent scrollback without soft wrapping. Best for logs"라고만 설명한다.

**이 시험으로는 원인을 배제할 수 없다.**

- claude 창은 `max_offset_from_bottom`이 0이라 스크롤백이 없다. 그래서 위치가 움직여도 이 값에는 나타나지 않는다.
- `visible` 비교는 서버 쪽 스냅샷이다. 사용자가 보는 클라이언트 화면이 아니다.
- herdr CLI에는 창을 스크롤시키는 명령이 없다. 그래서 "위로 올려 둔 상태에서 읽으면 내려가는가"를 자동으로 재현하지 못했다.

## 4. 원인 판정을 위한 확인 방법 (사용자)

1. dev-team orchestrator(`w1:p1A`)가 idle인 동안 그 창을 마우스나 키로 위로 스크롤해 둔다. 이 창은 지금 5초마다 읽히고 있다.
2. 약 5초 간격으로 화면이 아래로 튀거나 움직이는지 본다.
3. 비교를 위해 감시 간격을 크게 늘려 같은 시험을 한다. `HC_ORCH_LLM_S=3600`을 준 채 `_hc` 감시를 다시 시작하면 된다.
   - 이 경우에만 움직임이 사라지면 `orchresume`의 읽기가 원인이다.
   - 두 경우 모두 움직이면 다른 원인이다. 예를 들어 claude 자체의 다시 그리기나 상태 표시줄 갱신일 수 있다.

## 5. 해결책 후보

원인이 4번 시험으로 확인된 뒤에 적용한다. 효과가 크고 위험이 작은 순서다.

1. **읽기 횟수 줄이기 (위험 작음):** `orchresume`이 같은 idle 구간을 5초마다 다시 읽지 않게 한다.
   - 상태가 idle/done으로 바뀐 직후 한 번 읽는다.
   - 그 뒤에는 화면이 바뀌었을 때만 다시 읽는다. herdr `pane list`의 `revision`이나 상태 변화를 기준으로 삼는다.
   - 오류 감지 시점은 그대로이고, 읽기 횟수는 크게 준다.
2. **주기 늘리기 (위험 작음, 효과 제한):** `ORCH_CHECK_S`를 5초에서 늘린다. 반응이 그만큼 늦어진다.
3. **`--source visible`로 바꾸기 (위험 있음):**
   - `visible`은 지금 보이는 행만 준다(orchestrator 창 37~39행, coder/tester 창 17행 안팎). 80줄을 주지 않는다.
   - soft wrap된 긴 줄도 잘린 채로 온다. coder/tester 창은 57열 폭이라 긴 오류 줄이 여러 줄로 나뉜다.
   - 이 화면을 받는 파서들은 한 줄 단위 정규식이라 놓칠 수 있다: `claude_screen_error`(`orchresume.py:84`), `classify_llm_error`(`runner.py:195`), `claude_background`(`runner.py:243`), `claude_retry`(`progress.py:51`).
   - 바꾸려면 파서 쪽에서 줄을 이어 붙여 맞추는 처리와 그에 맞는 테스트가 먼저 필요하다.
4. **Claude Code 쪽 설정:** claude 창에서 `/tui default`를 쓰라는 제안이 있었다. 하지만 fullscreen 모드와 이 증상의 관계는 이번에 확인하지 않았다.

## 6. 참고

- 다른 세션이 띄운 백그라운드 루프(`bgl8ik1nm`)는 그 세션의 작업이다. 이 저장소나 hctrl과는 무관하므로 그 세션의 `/tasks`에서 정리한다.
- 같은 날 고친 `_hc` 메뉴의 "실행 중" 오판(v2.34.1)과는 별개 문제다.
