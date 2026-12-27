# `docs/hctrl_nonstop.md` 설계 검토 리뷰

검토 대상: [`docs/hctrl_nonstop.md`](hctrl_nonstop.md) (작성일 2026-12-27)
리뷰 작성일: 2026-12-27
기준 커밋: `be5de02` (`v2.43.1`)
경로 기준: 따로 적지 않으면 `src/herdr_ctl/` 아래다.

> 이 문서는 원본 설계 문서를 수정하지 않고, 현재 저장소 코드(`be5de02`)와 대조해 발견한 **사실 오류·문서 내부 모순**, **설계·보안 결함(Blocker)**, **구현 전 꼭 추가해야 할 누락 사항(Major)**, **세부 보완 항목(Minor)**을 정리한 별도 리뷰 문서다.

---

## 1. 총평 및 요약

### 총평

- `deny` 규칙 대신 hctrl이 요청을 직접 받아 판단(`PreToolUse` 훅 / opencode `ask`+bridge)하게 함으로써 보류 목록 기록과 모델 안내를 함께 달성하려는 핵심 방향, 실측(§9)을 바탕으로 claude의 불필요한 읽기 허용 규칙을 과감히 뺀 판단, 위험 명령 거절을 작업 agent 기본 `auto`보다 먼저 배포하는 순서 원칙은 매우 탄탄하다.
- 다만 현재 코드(`be5de02`)와 대조한 결과, **사실 오류 4건 및 문서 내부 모순 2건**, 그리고 실제 구현 시 보안 경계가 뚫리거나 동작이 멈추게 되는 **Blocker 5건**, 구현 전 반드시 보강해야 할 **Major 5건**, 세부 보완 **Minor 3건**이 확인되었다.
- 가장 시급한 지점은 다음 다섯 가지다.
  1. **push 명시 판단의 신뢰 경계 붕괴(B1)**: `runner.py:724`의 `hctrl send` 지시는 `[hctrl]`로 시작하지 않아 작업 agent 대화에서 "사람이 친 글"로 오인될 수 있고, 반대로 `orchestrator.ask`의 첫 요청(`pending_brief_path`)은 `[hctrl]`로 감싸져 누락된다. 또한 `approval.py`는 텍스트가 아니라 시각만 합치고, `ctxlimit.human_texts`는 시각을 반환하지 않는다.
  2. **opencode 2.x `OpenCodeV2.to_common` 차단 결함(B2)**: 복합 명령(`len(resources) > 1`)과 `read` 도구를 현재 코드가 `None`으로 버려 그대로 승인 창에 멈춘다. 또한 `oc2bridge.py`의 `questions` 모드 무시 조건과 `pending()`의 대상 세션 누락을 함께 고쳐야 한다.
  3. **Claude `PreToolUse` 훅의 주입 범위·도구 커버리지 누락(B3)**: 현재 훅은 orchestrator가 있는 탭의 작업 agent에만 붙고(`hook_wanted`), `Bash` 외 도구(`Read`/`Grep`/`Edit`/`Write`)의 `.env`·설정 파일 보호와 C1 사전 필터의 A2 사내 배포 명령 누락이 있다.
  4. **권한별 적용 범위(`edit`/`ask`/`bypass`) 및 기존 세션 동기화 누락(B4)**: 기존 탭의 `edit`/`bypass` agent에 대한 규칙 적용 여부와 opencode 2.x `permissions_for`/`sync_session`/`fingerprint` 변경 범위가 빠져 있다.
  5. **`blocked_by: <hold id>` 실행 모델 부재(B5)**: 현재 `runner.py`는 선형 flow이며 단계 간 의존성(DAG) 개념이나 도구 거절과 후속 단계를 연결하는 메커니즘이 없다.

### 심각도별 요약

| ID | 심각도 | 영역 | 핵심 문제 | 원본 절 |
|---|---|---|---|---|
| **F1** | 사실 오류 | `agy` 입력 읽기 | `agy`는 이미 `user_text(row)`로 텍스트 원문을 추출함(`agy.py:83-94`). "시각만 읽을 수 있다"는 설명 오류 | §2, §3.6, §6 |
| **F2** | 사실 오류 | `approval.py` / `human_texts` | `approval.py:82-83`은 텍스트가 아니라 시각만 합산. `hctrl ask` 원문은 미저장, `human_texts`는 시각 미반환 | §3.6 |
| **F3** | 사실 오류 | `oc2bridge.py` 필터·`pending` | `off`뿐 아니라 `questions` 모드에서도 permission 무시(`oc2bridge.py:231`). `pending()`도 `work_agents`만 조회(`390`) | §2, §3.4.1, §4 |
| **F4** | 내부 모순 | `permissions.deny` / 단계 순서 | §3.4.1·C1("이중 방어 안 둠") vs §9.8("2중 방어선 가능") 충돌. §6의 단계 1+4 동시 배포와 단계 2·3 순서 충돌 | §3.4.1, §6, §8, §9.8 |
| **B1** | Blocker | push 명시 신뢰 경계 | `hctrl send`가 `[hctrl]`로 시작하지 않아 오인 위험, `hctrl ask` 첫 요청은 `[hctrl]`로 감싸져 누락, `orchctx` 재시작 후 공백 | §3.6 |
| **B2** | Blocker | opencode 2.x 어댑터·bridge | `to_common`이 `len(res) != 1`과 `read`/기타 action을 버려 멈춤. 매 요청 Python 재기동 지연 및 `self.threads` 누적 | §3.1, §3.4.1, §9.3 |
| **B3** | Blocker | Claude `PreToolUse` 범위 | orchestrator 없는 탭·orchestrator 세션 누락, `Read`/`Edit`/`Write` 미검사, C1 사전 필터에서 A2 사내 배포·설정 보호 누락 | §3.1, §3.4.1, §8 C1 |
| **B4** | Blocker | 권한 범위·기존 세션 동기화 | `edit`/`ask`/`bypass` 작업 agent 규칙 미정, opencode 2.x `sync_session`/`permissions_for`/`fingerprint` 변경 누락 | §3.1, §3.2, §6 |
| **B5** | Blocker | `blocked_by` 실행 모델 | 선형 `runner.py`에 DAG·의존 단계 판별 구조 없음. 도구 거절→후속 단계 차단·재개 상태 머신 부재 | §3.5 |
| **M1** | Major | `hctrl hold` 상세 명세 | 저장 스키마(`cwd`/`git_head` 등), 보류 vs 단순 거절 경계, 중복/알림 폭주 억제, 동시성 잠금, `hold run` UX, `tabops` 정리 누락 | §3.5 |
| **M2** | Major | 삭제 판정·파괴 명령 누락 | `work_roots`에 메인 루트 포함(worktree 격리 침해), `cd && rm`/심볼릭 링크/비-git, `restore`/`branch -D`/`--force-with-lease` 등 누락 | §3.4.3, §8 A3 |
| **M3** | Major | bridge 수명·무인 우선순위 | 업그레이드 자진 종료 후 재시작 공백, 스트림 단절 미감지, 무인 `approve`·`unattended_policy.deny`와의 우선순위 미정 | §3.4.1, §4, §5 |
| **M4** | Major | 기본 `auto`·A2 설정·문구 | 5개 탭 생성 경로 및 `opencode 1.x` UI 감지 누락, A2 사내 배포 명령 `config.yaml` 스키마 누락, `roles.py`·`README` 정합성 | §2, §6, §8 A2·A4 |
| **M5** | Major | `herdr` CLI 우회 보안 | `auto` 작업 agent가 `herdr pane run`으로 쉘 창(`user`)을 통해 `hctrl hold run`·`hctrl auto on` 우회 가능. 차단 목록 누락 | §3.1, §5, §9.6 |
| **m1** | Minor | opencode 읽기/제외 패턴 | `git branch -D` 누수, `sed` 제외 패턴 허점(`w/f`, `W`, `sed *e*` 과매칭), `.env` 읽기 명령(`diff`/`sort`/`cut`) 점검 | §3.3, §9.4 |
| **m2** | Minor | claude 추가 실측 필요 | `Read`/`Edit` `PreToolUse`, `bypassPermissions` 훅, C1 래퍼(`\|\| exit 2`·자체 timeout) 실측 누락 | §6, §9.1 |
| **m3** | Minor | 코드 줄 번호 오기 | `oc2bridge.py`, `unattended.py`, `approval.py`, `watch.py`, `ctxlimit.py` 일부 줄 번호 어긋남 | §2, §3.6, §4 |

---

## 2. 사실 오류 및 문서 내부 모순

### F1. `agy`가 사용자 입력 원문을 읽지 못한다는 기술은 사실과 다름 (§2, §3.6, §6 단계 5)

- 원본 §2 표: "사용자 직접 입력 읽기 ... **agy는 `None`(읽지 못함)**" / "마지막 입력 시각 ... agy는 시각만 읽을 수 있다(`agy.py:83-100`)"
- 실제 코드(`agy.py:83-118`): `agy.user_text(row)`가 `transcript.jsonl`에서 `source == "USER_EXPLICIT"` & `type == "USER_INPUT"` 행을 찾아 `<USER_REQUEST>...</USER_REQUEST>` 사이의 **사용자 입력 텍스트 원문을 이미 추출**하고 있다. `agy.last_user_prompt`가 이를 읽어 `[hctrl]` 접두사를 제외한 뒤 타임스탬프만 돌려줄 뿐이다.
- `ctxlimit.human_texts`(`ctxlimit.py:350-372`)가 `claude`와 `opencode` 분기만 구현해 두어 `agy`에서 `None`을 반환하는 것일 뿐, `agy` 데이터 소스의 제약이 아니다. `_agy_human()` 분기를 추가하면 `agy`도 push 명시 판단(A)의 사용자 글 읽기를 동일하게 지원할 수 있다.

### F2. `approval.py:85-86` 인용 오류 및 `human_texts`의 시각 미반환 (§3.6)

- 원본 §3.6: "`hctrl ask`로 받은 글은 hctrl이 직접 아는 경로도 있다(`approval.py:85-86`가 두 경로를 합쳐 쓴다)"
- 실제 코드(`approval.py:82-83`, `orchestrator.py:150-153`):
  - `approval.py:82-83`은 `max(last_user_prompt(...), ask-<tab>.json["asked"])`로 **시각(epoch float)만** 합산한다.
  - `orchestrator.start_ask`(`orchestrator.py:150-153`)는 `{"started": now, "steps": 0, "repeats": {}, "asked": now}`만 저장하고 **`hctrl ask`로 보낸 글 본문은 어디에도 저장하지 않는다.**
- 또한 원본 §3.6은 "`ctxlimit.human_texts`로 ... 사람이 친 글을 읽는다 ... 허용은 '그 사람 글'(시각·해시)에 묶이고"라고 적었으나, `ctxlimit.human_texts`(`ctxlimit.py:350-372`)는 `list[str] | None`만 반환하며 **각 글의 시각(timestamp)은 반환하지 않는다.** 같은 문장을 나중에 다시 보냈는지, 더 새로운 글이 왔는지 판별하려면 `(timestamp, text)` 쌍을 돌려주는 새 함수(예: `human_messages`)가 필요하다.

### F3. `oc2bridge.py`의 요청 무시 조건(`questions` 모드) 및 `pending()` 누락 (§2, §3.4.1, §4)

- 원본은 `oc2bridge.py:228-232`에 대해 "모드가 `off`면 돌아간다"고만 기술했다.
- 실제 코드(`oc2bridge.py:231`):
  ```python
  if mode == "off" or (kind == "permission" and mode != "approve"):
      return
  ```
  **무인 모드가 `questions`일 때도** 모든 `permission` 요청에서 조기 반환한다. 새 분기는 `mode == "off"`뿐 아니라 `mode == "questions"`에서도 위험 패턴 `ask`와 readonly orchestrator 요청을 가로채야 한다.
- 또한 `oc2bridge.py:390`의 `pending()`은 `session_map(self.project, cfg)`(`work_agents`만)만 순회한다. `_request`만 넓히고 `pending()`을 `llm_session_map`으로 넓히지 않으면, bridge 재시작/재연결 시 `orch_agents`와 `plain_agents`에 이미 열려 있던 요청을 회수하지 못해 승인 창에서 영구히 멈춘다.

### F4. 문서 내부 모순 2건

1. **`permissions.deny` 이중 방어 여부 (§3.4.1·§8 C1 vs §9.8)**
   - §3.4.1과 §8 C1은 "`permissions.deny`를 이중 방어로 **함께 두지 않는다**(명시된 push까지 막힘). 강제 push·`git reset --hard`처럼 늘 보류하는 것에만 쓸 수 있다"고 명시했다.
   - 반면 §9.8(2) 요약은 "`permissions.deny`는 auto에서 적용되고 훅 없이도 동작하므로 **대안·2중 방어선으로 쓸 수 있으나**..."라고 상반되게 적었다. "항상 보류하는 명령(`push --force`, `reset --hard`)에 한해 이중 방어선으로 선택 가능, 조건부 허용 명령(일반 `git push`·되돌릴 수 있는 `rm`)에는 사용 불가"로 통일해야 한다.
2. **구현 순서 §6의 단계 1+4 동시 릴리스 vs 순차 배포 원칙**
   - §6은 단계 1(읽기 허용)과 단계 4(opencode 2.x readonly orchestrator 거절 / bridge 파싱)를 "같은 릴리스로 낸다"고 제안하면서도, 여전히 단계 2(보류 목록) → 단계 3(위험 명령 거절) → 단계 4 순서를 유지하고 "각 단계는 앞 단계 없이 배포해도 안전해야 한다"고 적었다.
   - opencode 2.x 읽기 허용(단계 1)이 bridge 파싱(단계 4) 없이는 무해한 읽기(`2>/dev/null`, `.env.example`, `sed`)가 승인 창으로 남아 배포할 수 없다면, **bridge의 명령 파싱 기반을 단계 1과 묶거나 단계 1을 단계 4 시점으로 통합**하는 것이 논리적으로 맞다.

---

## 3. Blocker — 구현 전 반드시 해결해야 할 설계·보안 결함

### B1. push 명시 판단의 신뢰 경계 붕괴 — `hctrl send` 오염과 `hctrl ask` 누락 (§3.6)

1. **`hctrl send` / `hctrl run`이 작업 agent 대화에 남기는 글은 `[hctrl]`로 시작하지 않음**
   - `runner.py:724`: `parts = [text, "", f"[hctrl] 작업이 끝나면 결과 요약을 이 파일에 쓰세요: {out}"]`
   - 즉 orchestrator가 보낸 `hctrl send <agent> "push까지 해줘"`나 flow의 정적 `prompt`는 작업 agent의 대화 기록에 `[hctrl]` 접두사 없이 기록된다.
   - 따라서 `ctxlimit.human_texts(ctx, work_agent)`는 **`hctrl send`·`hctrl run` 지시를 "사용자가 직접 친 글"로 그대로 읽어 버린다.**
   - §3.6은 "탭 orchestrator(없으면 그 작업 agent)의 대화에서 사람이 친 글을 읽는다"고 설계했는데:
     - orchestrator가 있는 탭에서 orchestrator 대화를 읽지 못할 때 작업 agent 대화로 폴백하면, orchestrator가 보낸 `hctrl send`가 사용자 입력으로 둔갑해 §3.6의 원칙("orchestrator가 전한 말만으로는 허용하지 않는다")이 정면으로 깨진다.
     - orchestrator가 없는 탭에서도 `hctrl run <flow>`의 정적 prompt나 외부 자동화가 넣은 지시와 사용자가 창에 직접 친 글을 `human_texts`만으로는 구분할 수 없다.
2. **`hctrl ask`의 최초 요청이 `[hctrl]`로 감싸져 누락됨**
   - `orchestrator.ask`(`orchestrator.py:566-570`)는 `pending_brief_path`가 있을 때 사용자 글 앞에 `"[hctrl] 먼저 {pb} 파일을 읽고 그 역할과 규칙을 따르세요.\n\n"`를 붙인다.
   - 이 문자열은 `[hctrl]`로 시작하므로 `_typed_by_user` / `_typed_into_opencode`가 이를 **hctrl 자동 메시지로 간주해 통째로 버린다.** 사용자가 `hctrl ask X "작업하고 push해줘"`로 첫 지시를 내렸는데 push가 보류되는 버그가 발생한다.
3. **orchestrator context 한도 재시작(`orchctx`) 후의 공백**
   - `orchctx`로 orchestrator가 새 대화로 재시작되면, 직전 사용자 요청은 `[hctrl] 사용자가 마지막으로 한 요청 ...` 형태로 인용되어 전달된다(`ctxlimit.py:375-393`). 새 대화에는 사용자가 직접 친 글이 없으므로 진행 중이던 요청의 push 명시가 사라져 보류된다. 보수적으로 보류하는 것이 안전하지만, 이 동작과 사용자 안내를 명시해야 한다.
4. **권고**:
   - `orchestrator.start_ask` 시점에 `hctrl ask` 원문·시각·해시를 `secure_dir`에 저장하고, `human_messages`(시각+텍스트 반환, `agy` 포함)와 시각 기준으로 비교해 최신 사용자 지시를 결정한다.
   - orchestrator가 있는 탭에서는 **오직 orchestrator 대화 + `secure_dir`의 `hctrl ask` 기록**만 신뢰하고, 작업 agent 대화로 절대 폴백하지 않는다.
   - orchestrator가 없는 탭의 작업 agent에 대해서는 `runner.py:724`가 `[hctrl]`로 시작하도록 통일하거나(또는 `hctrl send` 시 user actor 원문을 `secure_dir`에 별도 기록), flow 정적 prompt를 사용자 직접 입력으로 오인하지 않도록 분리해야 한다.

### B2. opencode 2.x `OpenCodeV2.to_common`의 2가지 차단 결함 및 bridge 성능 병목 (§3.1, §3.4.1, §9.3)

1. **복합 명령(`len(resources) > 1`)에서 bridge가 응답하지 않고 멈춤**
   - §9.3 실측에 따르면 opencode 2.4.3은 `echo x; git push` 같은 복합 명령을 `resources: ["echo x", "git push ..."]`로 보낸다.
   - 그러나 현재 `ocadapter.py:528-534`의 `OpenCodeV2.to_common`은 `len(res) != 1`이면 `None`을 반환해 **bridge가 응답을 포기하고 사용자 승인 창으로 넘겨 버린다.**
   - 위험 패턴 판정과 readonly orchestrator 거절 경로는 `resources` 리스트의 모든 원소를 순회·판정해야 한다(하나라도 위험/비허용이면 거절·보류, 모두 무해할 때만 `once`).
2. **`read` 도구 및 기타 action 미지원**
   - §3.1은 opencode 2.x의 `read` 도구 `.env` 요청(`PROTECTED_DEFAULTS`)을 bridge가 받아 거절+안내한다고 설계했지만, `ocadapter.py:446`의 `OpenCodeV2.TOOLS`는 `{"shell": ("Bash", "command"), "edit": ("Edit", "file_path")}`만 있고 **`read`가 없다.**
   - 또한 readonly orchestrator 세션에서 `webfetch`, `websearch`, `external_directory`, `skill`, `doom_loop` 등 `TOOLS`에 없는 action이 `permission.asked`로 올라왔을 때도 `None`이 되면 승인 창에서 멈춘다. readonly orchestrator는 예외(`hctrl auto on`, 인수인계 파일, 무해한 읽기)를 제외한 **모든 action**을 거절+안내하도록 action 포괄 규칙을 명시해야 한다.
3. **요청당 Python 프로세스 기동 및 `self.threads` 메모리 누적**
   - `oc2bridge.py:242-255`는 매 요청마다 `subprocess.Popen([..., "_oc-hook", name])`로 새 Python 인터프리터를 띄운다.
   - 거친 패턴(`*push*`, `*rm *`, `*>*`, `*.env*`, `sed *e*` 등)과 readonly orchestrator 요청이 모두 bridge를 거치게 되면, 무해한 명령(`ls 2>/dev/null`, `git log --grep=push`)마다 Python 기동 지연(수백 ms)이 발생하고 `self.threads.append(t)`(`oc2bridge.py:239`)에 종료된 스레드 객체가 정리 없이 무한 누적된다.
   - 결정론적 빠른 판정(위험 패턴 파싱·제외 ask 판정·`.env` 거절·readonly 거절)은 subprocess 없이 bridge 프로세스 내부에서 직접 처리하고, `self.threads`를 정리하는 구조로 설계해야 한다.

### B3. Claude `PreToolUse` 훅의 주입 범위·도구 커버리지·사전 필터 누락 (§3.1, §3.4.1, §8 C1)

1. **orchestrator 없는 탭과 orchestrator 세션이 훅 주입 대상에서 빠져 있음**
   - 현재 `unattended.hook_wanted`(`unattended.py:977`)는 `tab.orchestrator is not None`인 작업 agent에만 훅을 주입하고, `config.py:663`도 `m.hooked = orch is not None`으로 설정한다.
   - 결정 5("모든 agent에 같은 규칙")와 A5("`.env` 읽기는 묻지 않고 거절+안내")를 지키려면:
     - **orchestrator가 없는 탭의 claude 작업 agent**에도 `PreToolUse` 훅을 주입해야 한다.
     - **claude orchestrator(readonly)**에도 `.env` 거절(A5)을 위해 `PreToolUse` 훅을 주입해야 한다(현재 `unattended.py:955-961`의 `orch_settings`는 `permissions.ask`만 작성).
   - 기존에 떠 있는 claude agent에 새 훅을 반영하려면 `HOOK_VERSION` 범프(`unattended.py:921`), `up.py:72`의 `m.hooked` 조건 확대, orchestrator의 `fp["auto"]` 범프(`up.py:76`)가 함께 필요하다.
2. **`Bash` 외 도구(`Read`, `Grep`, `Glob`, `Edit`, `Write`, `MultiEdit`) 보호 누락**
   - §9.1 실측과 §8 C1 사전 필터는 `Bash` 도구(`tool_input.command`)만 다루고 있다.
   - 그러나 A5(`.env` 읽기 거절)는 `cat .env`뿐 아니라 **`Read` / `Grep` / `Glob` 도구로 `.env`를 읽는 경우**도 막아야 하고, §5("agent의 hctrl 설정 수정")는 **`Edit` / `Write` / `MultiEdit` 도구로 `.herdr-flow/config.yaml`, `secure_dir`, `.claude/settings*.json`을 고치는 경우**도 막아야 한다.
   - `PreToolUse` 훅 matcher를 `Bash`만 둘지 `*`로 두고 도구별 검사를 할지 명시해야 한다.
3. **`settings` 파일 병합 규칙 누락**
   - `up.py:745-755`와 `statusline.py:128-139`는 `<secure_dir>/hooks/<m.name>.json` 한 파일에 `PermissionRequest` 훅, `permissions.ask`, `statusLine`, `fallbackModel`을 차례로 합친다. `PreToolUse` 훅을 추가할 때 기존 `hooks.PermissionRequest`와 `permissions.ask`가 덮어쓰이지 않도록 병합 구조를 명시해야 한다.
4. **C1 독립 사전 필터의 치명적 누락**
   - §8 C1의 추천안은 정규식으로 `push`, `reset`, `rm`, `clean`, `.env`만 골라 hctrl 판정으로 넘기고 나머지는 즉시 통과시킨다.
   - 이 상태라면 **A2의 배포 명령(`npm publish`, `docker`, `gh release`, 그리고 사용자가 설정에 추가한 사내 배포 명령)**과 **§3.1의 권한/설정 수정(`.herdr-flow`, `config.yaml`, `herdr`, `.claude`)**, **`git restore` / `git branch -D` 등 기타 파괴적 명령**이 사전 필터에서 걸리지 않고 **무조건 통과**한다.
   - 특히 사용자 정의 사내 배포 명령은 프로젝트별 설정(`config.yaml`)에서 오므로, 독립 사전 필터가 이를 읽지 못하면 설정을 추가해도 claude에서는 아예 동작하지 않는다. 훅 설정 파일 생성 시점에 사용자 정의 패턴을 사전 필터 인자/환경이나 생성 스크립트에 함께 반영하는 구조가 필요하다.

### B4. 작업 agent 권한별 적용 범위(`edit`/`ask`/`bypass`) 및 opencode 2.x 기존 세션 동기화 누락 (§3.1, §3.2, §6)

1. **`edit` / `ask` / `bypass` 작업 agent의 규칙 적용 미정**
   - 결정 3에 따라 기존 탭의 작업 agent는 `edit` 그대로 남는다. 또한 사용자가 수동으로 `ask`나 `bypass`를 지정한 작업 agent도 존재한다.
   - 결정 5는 "모든 agent에 같은 규칙"이라고 정했으나, §3.1~§3.2는 작업 agent가 `auto`일 때만 기술되어 있다.
     - **기존 탭 `edit` agent**: opencode 2.x `edit`은 `shell * ask`라 모든 셸 명령이 승인 창으로 간다. 유인 모드(`off`)에서 `edit` agent의 `git push`·`rm -rf`를 기존처럼 승인 창으로 둘지, 새 경로로 보류 목록에 적고 거절할지 정해야 한다. claude `edit`(`acceptEdits`)에서도 `PreToolUse` 훅을 적용할지 정해야 한다.
     - **`bypass` agent**: `oc2.py:181`은 `elif perm in ("auto", "bypass"):`로 `auto`와 `bypass`를 한 분기에서 처리한다. `bypass`에도 위험 패턴 `ask`를 붙일지 제외할지(claude `bypassPermissions`에서 `PreToolUse` 훅이 불리는지도 미실측) 결정해야 한다.
2. **opencode 2.x `permissions_for`·`sync_session`·`fingerprint` 수정 범위 누락**
   - §9.5에서 opencode 2.x readonly orchestrator의 인수인계 예외는 "폴더 안은 상대 경로, 폴더 밖(worktree 등)은 절대 경로" 두 형태를 다 넣어야 한다고 결론 내렸다.
   - 그러나 현재 `oc2.permissions_for(m)`(`oc2.py:167`)는 `m`만 받고, `oc2.sync_session(svc, session_id, m, brief_text, warn)`(`oc2.py:251`)는 `directory`와 `handoff_file`을 아예 받지 않는다. 두 함수의 시그니처와 `up.py:520-545` 호출부 변경이 필요하다.
   - 또한 `up.py:64-95`의 `fingerprint()`에는 opencode 2.x 작업 agent의 세션 규칙 버전을 추적하는 키가 없다(`oc`는 1.x plugin 전용, `ocask`는 `m.type == "orch"` 전용). 기존에 실행 중인 opencode 2.x 세션에 새 규칙(위험 패턴 `ask`, 읽기 허용+제외 ask, 인수인계 예외)을 자동 반영하려면 작업 agent·orchestrator 모두에 새 fingerprint 버전 키(예: `ocperm`)를 두고 `PATCH /api/session/<id>`(`sync_session`)가 실제로 권한 규칙을 교체하는지 실측 확인해야 한다.

### B5. `blocked_by: <hold id>`의 실행 모델 부재 (§3.5)

- §3.5는 "거절된 일 뒤에 이어질 단계는 실패가 아니라 `blocked_by: <hold id>`로 표시한다. 독립 단계는 계속하고 의존 단계만 대기로 둔다"고 제안했다.
- 그러나 현재 `herdr-ctrl`의 `Flow`·`runner.py` 구조와 세 가지 점에서 맞지 않는다.
  1. `Flow`는 순차적 단계 목록(`steps: [0, 1, ...]`)이며 단계 간 의존성(DAG)을 선언하거나 "독립 단계 vs 의존 단계"를 구별하는 메커니즘이 없다.
  2. 보류 거절은 작업 agent 턴 도중 도구 호출 하나가 거절되는 사건이고, 턴은 계속 진행되어 결과 파일(`step-N.md`)을 남기고 끝난다. bridge/훅은 거절된 명령이 현재 `run`/`loop`의 어느 후속 단계를 막는지 알 수 없다.
  3. `blocked_by` 상태가 `run.json`에 도입될 경우 `hctrl wait`의 exit code, `hctrl resume` 동작, `hctrl hold run <id>` 완료 시 자동 재개 여부, `tabrename._busy`·`ctxlimit.job_lines`·`loopcmd.ACTIVE` 등 전체 상태 머신 영향이 전혀 설계되어 있지 않다.
- **권고**: 1차 구현에서는 단계 단위 `blocked_by` 대기 모델 대신 **실현 가능한 단순 모델**로 축소하는 것을 권장한다. 예: 거절 문구에 `<hold-id>`를 포함해 agent가 보류된 일을 건너뛰고 결과 파일에 `보류됨: <hold-id>`를 기록하게 하며, `hold` 레코드에 당시 `lock_holder`의 `run_id`를 연결해 작업 완료 요약·알림에 열린 보류 목록과 `hctrl hold run <id>`를 함께 표시한다. 만약 `blocked_by` 상태 머신을 실제로 구현한다면 상태 전이·감지·재개 규격을 별도 절로 확정해야 한다.

---

## 4. Major — 꼭 추가해야 하는데 빠진 명세 및 엣지 케이스

### M1. `hctrl hold`의 상세 명세 누락 (§3.5)

§3.5는 명령 이름 4개와 개략적 필드만 제시했고, 구현에 필수적인 다음 항목이 비어 있다.

1. **보류 대상 vs 단순 거절의 경계**:
   - A5(`.env` 읽기 거절)와 §3.4.2(readonly orchestrator의 일반 명령/쓰기 거절)는 사용자가 나중에 대신 실행할 일이 아니므로 **보류 목록에 적지 않고 거절+안내(및 감사 로그)만 남겨야** 한다. 반대로 보류 목록에 적는 것은 되돌릴 수 없는 삭제, 강제 push, `git reset --hard`, 미명시 push·배포 등으로 명확히 경계를 나눠야 한다.
2. **레코드 스키마와 실행 환경(`cwd`, 브랜치/HEAD 검증)**:
   - `hctrl hold run <id>` 실행 시 필요한 **`cwd`(worktree 경로 포함)**, `tab`, `run_id`, 당시 `git_head`/브랜치, `tool_name` 필드가 빠져 있다.
   - 사용자가 몇 시간 뒤에 `hctrl hold run <id>`를 눌렀을 때 **작업 폴더(worktree)가 삭제되었거나, 브랜치/HEAD가 바뀌어 명령 의미가 달라졌을 때** 어떻게 경고·중단할지 규칙이 필요하다.
3. **저장 형식과 동시성**:
   - 여러 agent의 훅·bridge가 동시에 기록하고 `hctrl hold run/drop`이 상태를 갱신한다. 단일 `<탭>.jsonl`을 in-place 수정하면 잠금 경합과 파일 손상 위험이 크다. 기존 `unattended.py`의 `questions/q0001.json`처럼 **항목별 JSON 파일 + `file_lock`** 또는 append-only JSONL + 상태 전이 이벤트 방식 중 하나로 확정해야 한다.
4. **중복 보류 및 알림 폭주 방지**:
   - 작업 agent가 거절 문구를 받고도 같은 명령을 여러 번 재시도하면 동일 보류가 반복 생성되고 `ctx.h.notify`가 폭주한다. 동일 `(tab, agent, command)`의 열린 보류가 이미 있으면 기존 `hold_id`를 재사용하고 알림을 중복 발송하지 않는 규칙과, 거절 문구에 "이미 `<hold-id>`로 보류 목록에 등록됐으니 재시도하지 말고 다른 작업을 계속하라"는 안내가 필요하다.
5. **`hctrl hold run <id>`의 UX와 후처리, 탭 정리 연동**:
   - 실행 전 명령 전문·`cwd`·이유를 출력하고 `[y/N]` 확인을 받을지(`--yes` 옵션), 실행이 실패(non-zero exit)하면 상태를 `open`으로 유지할지 `failed`로 둘지 정해야 한다.
   - `tabops.py`(`clean_plan`, `clean`, `reset_tab`, `delete_plan`)에서 탭 종료/초기화 시 해당 탭의 보류 목록(`secure_dir/hold/...`)을 함께 정리하거나 안내하는 항목이 빠져 있다.

### M2. 되돌릴 수 있는 삭제 판정의 엣지 케이스 및 누락된 파괴적 명령 (§3.4.3, §8 A3)

1. **`work_roots` 사용 시 worktree 격리 침해 위험**:
   - §3.4.3은 작업 폴더 안 판정에 `unattended.work_roots`(`unattended.py:725-730`)를 인용했다. 그러나 `work_roots`는 `[ctx.project.root, worktree_cwd]` **둘 다** 반환한다.
   - worktree 탭의 작업 agent가 실수로 메인 프로젝트 루트(`ctx.project.root`)의 파일을 삭제하려 할 때 `work_roots`를 쓰면 허용되어 worktree 격리가 깨진다. 삭제 허용 범위는 해당 agent의 실제 루트(`worktree_cwd`가 있으면 그 경로만, 없으면 `project.root`)로 제한해야 한다.
2. **경로·환경 엣지 케이스**:
   - **비-git 폴더**: git 저장소가 아닌 프로젝트에서는 모든 삭제가 "추적되지 않음 → 보류"가 되는지(A1 재생성 폴더 목록만 예외 허용인지) 명시해야 한다.
   - **심볼릭 링크**: 작업 폴더 안의 심볼릭 링크를 경유해 밖의 파일(`link_to_etc/foo`)을 지우는 경우와 심볼릭 링크 자체를 지우는 경우의 `resolve()` 처리 기준이 필요하다.
   - **`cd`가 포함된 복합 명령**: `cd sub && rm a.txt`에서 `rm`의 인자 `a.txt`를 원래 `cwd` 기준으로 git 조회하면 오판한다. 앞에 `cd`/`pushd`가 있는 명령은 보류로 보내야 안전하다.
   - **상대 경로/디렉토리 삭제**: `rm -rf dir`에서 `dir` 안에 git 추적 파일과 **추적되지 않은 파일(untracked/ignored)**이 섞여 있을 때 `git status --porcelain -- dir`은 `--ignored` 없이는 ignored 파일(`.env`, `*.db`)을 보여주지 않는다! `git ls-files --others --ignored --exclude-standard -- dir`까지 확인하지 않으면 디렉토리 안의 `.env`·로컬 DB가 삭제되는 치명적 구멍이 생긴다.
3. **누락된 되돌릴 수 없는 명령들**:
   - A3 "강제 push는 명시돼도 보류"에 `--force`, `-f`, `--force-with-lease`, `--force-if-includes`, `+refspec`(`git push origin +main`), 원격 브랜치 삭제(`git push --delete`, `git push origin :branch`)가 모두 포함되는지 명시해야 한다.
   - 그 밖에 실무에서 되돌릴 수 없는 `git checkout -- <path>` / `git restore <path>`(미커밋 수정 손실), `git stash drop`/`clear`, `git branch -D`(미병합 브랜치 삭제), `truncate`/`unlink`/`shred` 등을 1차 보류 대상에 넣을지, 한계(§5)로 둘지 표로 확정해야 한다.

### M3. opencode 2.x bridge 수명 공백 및 무인 모드(`approve`)와의 우선순위 (§3.4.1, §4, §5)

1. **버전 업그레이드·비-watch 환경의 bridge 공백**:
   - `oc2bridge.py:424`는 `hctrl` 버전이 바뀌면 bridge가 스스로 종료한다. `hctrl watch`가 떠 있지 않으면(또는 다음 60초 틱 전까지) 새 bridge가 뜨지 않아, 그사이 모든 opencode 2.x 위험 패턴 `ask`·제외 ask·readonly orchestrator 요청이 승인 창에서 멈춘다.
   - 버전 교체 시 기존 bridge가 종료 직전 새 `hctrl _oc2-bridge`를 직접 spawn하거나(lock 해제 후), `ensure_bridge` 호출 지점을 넓히는 보완이 필요하다.
2. **스트림 단절/서비스 중단 알림 누락**:
   - §6 단계 6은 `watch.py:1441-1450`의 `ensure_bridge` 실패 시 알림을 제안했지만, bridge 프로세스가 살아있는 상태에서 `opencode service`가 죽었거나 이벤트 스트림이 계속 끊기는 상황은 `ensure_bridge`가 `"running"`을 반환해 감지하지 못한다. bridge가 자체적으로 연속 연결 실패 임계값(예: 3회) 초과 시 `ctx.h.notify`를 보내는 보완이 필요하다.
3. **무인 모드 `approve` 및 `unattended_policy.deny`와의 우선순위 미명시**:
   - 무인 모드가 `approve`일 때 위험 명령(예: `git push`, `rm -rf`)이 들어오면:
     - **새 보류/거절 경로가 먼저 가로채** 보류 목록에 적고 거절할지(추천: CLAUDE.md 기준에 부합),
     - 기존 `unattended.run_hook`의 `policy_escalation`으로 가서 사용자 승인 창을 띄울지 우선순위를 명시해야 한다.
   - 기존 `unattended_policy.deny` 목록(사용자가 config에 직접 넣은 항목)도 새 보류 경로에서 함께 처리할지, 무인 `approve`의 사용자 에스컬레이션 용도로만 남길지 정리해야 한다.

### M4. 새 탭 기본 `auto`·A2 설정 스키마·기존 프롬프트/문서 정합성 누락 (§2, §6, §8 A2·A4)

1. **새 탭 생성 경로 5곳 및 `opencode 1.x` 예외(A4) 처리 누락**:
   - 결정 3(새 탭 기본 `auto`)과 A4(`opencode` 무인 탭·`opencode 1.x`는 `edit`)를 일관되게 적용하려면 아래 5곳을 모두 수정 대상으로 명시해야 한다:
     1. `init_cmd.py:ask_tab` (`hctrl init`, `hctrl tab add`)
     2. `init_cmd.py:run_init_template` (`hctrl init --template`)
     3. `templates.py:instantiate` 및 `builtin_templates/*.yaml` 5종(현재 모두 `permission` 생략)
     4. `ui.py:default_config` (최초 config 생성)
     5. `ui_page.html:newAutoDefault`(`396-400`) — 현재 `unattended`만 체크하고 **`opencode 1.x` 여부와 `agy` 보류(C3)를 체크하지 않는다.** (`ui.py`가 캐시된 `opencode_major`를 내려주어 프론트엔드에서도 1.x를 `edit`으로 유지해야 하며, CLI에서 `opencode_major() is None`일 때도 안전하게 `edit`으로 떨어뜨려야 한다.)
2. **A2 사내 배포 명령의 `config.yaml` 스키마 미정의**:
   - A2에서 "사내 명령은 사용자가 설정에 추가"로 확정했으나, `config.yaml`의 키 위치·형식(예: 탭별 vs 최상위, 문자열 접두사 vs 정규식, `config.py` `TAB_KEYS`/`POLICY_KEYS` 검증, UI 편집 항목)이 전혀 정의되지 않았다.
3. **기존 프롬프트·템플릿·README 정합성 누락**:
   - `roles.py:345`("`hctrl` 출력을 `| head`·`| grep`으로 잇지 않습니다(승인 창)"), `roles.py:391-392`(무인 모드에서 삭제·배포는 deny 후 보고), `builtin_templates/dev-team.yaml`의 `## 무인 모드` 안내가 새 보류 목록·push 규칙·읽기 허용과 충돌하거나 구식이 되므로 함께 갱신할 목록에 넣어야 한다.
   - §2에서 지적한 `README.md:855`의 `deny: ["git push"]` 불일치도 처리 방향을 명시하는 것이 좋다.

### M5. `auto` 작업 agent의 `herdr` CLI 호출을 통한 `current_actor` 우회 차단 누락 (§3.1, §5, §9.6)

- §9.6에서 쉘 창이 `current_actor == "user"`로 취급된다는 한계를 짚었지만, 이것이 **결정 3(작업 agent 기본 `auto`)과 결합할 때의 위험**이 설계에 반영되지 않았다.
- 기존 `edit` 모드에서는 작업 agent가 `herdr pane run ...`을 실행하려 하면 승인 창에 걸렸고, 무인 `approve` 모드에서는 `unattended.py:36`의 `SENSITIVE` 목록에 `"herdr"`가 있어 차단됐다.
- 그러나 작업 agent가 기본 `auto`가 되면, 새 위험 패턴(opencode `ask`)과 `PreToolUse` 훅(claude)에 **`herdr` 명령 호출 차단**이 들어있지 않을 경우, 작업 agent가 `herdr pane run <shell-pane> "hctrl hold run h0001"`이나 `"hctrl auto on approve --for 24h"`를 실행해 **`user` 권한으로 보류 목록과 무인 모드 승인 장치를 우회**할 수 있다.
- **권고**: §3.1의 "권한 변경, hctrl 설정 수정: 거절" 항목에 **`herdr` CLI 직접 호출, `.herdr-flow/config.yaml`, `secure_dir`, `.claude/settings*.json`, `~/.local/state/herdr_ctl`** 차단을 명시하고, opencode 위험 패턴(`*herdr*`, `*.herdr-flow*`, `*config.yaml*` 등)과 claude `PreToolUse` 훅(C1 사전 필터 포함)에 반드시 포함해야 한다.

---

## 5. Minor — 세부 패턴·실측·문서 정정 항목

### m1. opencode 2.x 읽기 허용 및 제외 ask 패턴의 허점 보완 (§3.3, §9.4)

- **`git branch` 쓰기 누수**: §3.3에 `git branch`(목록만)라고 적혀 있으나 opencode 허용 규칙에 `git branch *`를 넣으면 `git branch -D main`·`git branch -m`·`git branch new-branch`가 허용된다. `git branch`는 인자 없는 형태와 `--list`/`-a`/`-r`/`-v`/`--show-current` 등 명시적 조회 옵션만 허용하거나 제외 ask 규칙에 삭제·변경 옵션을 추가해야 한다. (`git remote`도 `git remote -v` / `git remote show *`만 허용)
- **`sed` 제외 패턴 허점과 과매칭**: `sed *w *`는 공백 없는 `sed -n 'w/tmp/f'`나 GNU `sed`의 `W` 플래그를 놓칠 수 있고, `sed *e*`는 `e`가 들어간 거의 모든 `sed` 명령을 잡아 bridge로 보낸다. `sed`는 아예 허용 목록에 넣지 말고 `sed *` 전체를 bridge 파싱에 맡기거나(읽기 전용 형태만 `once`), `sort *-o*`의 결합 옵션(`sort -uo f`)까지 감안해 bridge 파싱 기준을 명확히 해야 한다.
- **`.env` 읽기 명령 범위**: `cat`/`head`/`tail`/`grep`/`rg` 외에도 허용 목록에 있는 **`diff .env /dev/null`**, **`sort .env`**, **`uniq .env`**, **`cut -f1 .env`**로 `.env` 내용을 읽을 수 있다. opencode는 `*.env*` 제외 규칙이 모든 명령에 걸려 이를 잡지만, claude `PreToolUse` 훅에서도 특정 명령 이름에 한정하지 않고 **`.env` 파일 경로 언급 전반**을 검사해야 한다.

### m2. 구현 전 추가 claude 실측 항목 (§6 단계 0, §9.1)

§6 단계 0과 §9.1에 "시험하지 않은 것"으로 남아 있거나 빠진 항목 중 구현 전 확인이 필요한 4건:

| # | 실측 항목 | 목적 |
|---|---|---|
| 1 | claude `auto` / `default`에서 `Read`·`Grep`·`Glob`으로 `.env` 접근 시 동작 및 `PreToolUse` 훅 호출·거절 여부 | A5(`.env` 거절)가 `Bash` 외 파일 도구에서도 보장되는지 확인 |
| 2 | claude `auto`에서 `Edit`·`Write` 도구에 대한 `PreToolUse` 훅 거절+문구 전달 여부 | `.herdr-flow/config.yaml`·`.claude` 수정 차단(B3·M5) 검증 |
| 3 | claude `bypassPermissions` 모드에서 `PreToolUse` 훅 호출 여부 | 결정 5의 `bypass` 적용 범위(B4) 확정 |
| 4 | C1 사전 필터 래퍼(`… \|\| exit 2` 및 자체 timeout 초과 시 `exit 2`) 실측 | C1 fail-closed 동작 검증 |

### m3. 원본 문서 코드 줄 번호 정정 (`be5de02` 기준)

| 원본 인용 | 실제 위치 (`be5de02`) | 비고 |
|---|---|---|
| `oc2bridge.py:39` (`IDLE_EXIT_S`) | `oc2bridge.py:31` | |
| `watch.py:1443-1451` | `watch.py:1441-1450` | |
| `unattended.py:737-772` | `unattended.py:731-767` | `policy_escalation` |
| `unattended.py:1040-1056` / `1040-1067` | `unattended.py:1022-1068` | `run_hook` 본문 (모드 체크 `1034-1036`, `.herdr-flow` `1051-1057`) |
| `approval.py:85-86` | `approval.py:82-83` | 텍스트가 아니라 시각만 합산 (F2) |
| `ctxlimit.py:260-282` | `ctxlimit.py:263-286` | `_claude_human` |
| `config.py:895-905` | `config.py:896-906` | `PERMISSION_ARGS` |

---

## 6. 구현 전 추가 결정 체크리스트 (기존 §8 C 보완)

기존 §8 C의 4건(C1~C4)에 더해, 구현 전에 아래 항목을 함께 확정할 것을 권고한다.

- [ ] **B1**: `hctrl ask` 원문의 `secure_dir` 저장 도입, `human_messages`(시각+텍스트, `agy` 포함) 신설, orchestrator 없는 탭의 `hctrl send`/`flow` prompt 구분 방식
- [ ] **B2**: opencode 2.x `OpenCodeV2.to_common`의 다중 `resources`·`read`·기타 action 처리 및 bridge 내 빠른 결정론적 판정(in-process) 전환 여부
- [ ] **B3/M5**: claude `PreToolUse` 훅을 orchestrator 없는 탭·orchestrator 세션·`Read`/`Edit`/`Write` 도구·`herdr` CLI·설정 보호까지 확대할지 여부 및 C1 사전 필터에 A2 사용자 배포 명령을 반영하는 방식
- [ ] **B4**: 기존 탭 `edit` 및 `bypass` 작업 agent에 위험 명령 보류 규칙을 적용할지 여부
- [ ] **B5**: `blocked_by: <hold id>`를 1차에서 단순 모델(hold와 run 연결 + 완료 요약 표시)로 줄일지, 별도 `runner.py` 상태 머신으로 설계할지
- [ ] **M1**: `hctrl hold` 저장 형식(항목별 JSON vs JSONL), 보류 vs 단순 거절 경계, 중복 보류/알림 억제, `hold run` 확인·실패 처리, `tabops` 정리 연동
- [ ] **M2**: 삭제 판정 시 `worktree` 단독 경계 제한, 디렉토리 내 ignored 파일(`.env`/`*.db`) 보호, `git restore`/`branch -D`/`--force-with-lease`/원격 브랜치 삭제 포함 범위
- [ ] **M3**: 무인 모드 `approve`에서 새 보류 경로 vs 기존 `policy_escalation` 우선순위 및 `unattended_policy.deny`와의 관계
- [ ] **M4**: A2 사내 배포 명령의 `config.yaml` 키 위치·스키마, 단계 1과 단계 4의 배포 순서 정리
