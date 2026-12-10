# 네이티브 Windows herdr 지원 검토

작성일: 2026-12-01. 환경: herdr 0.9.5(Linux 빌드), WSL2. 코드(`src/`, `tests/`)는 수정하지 않았다.
네이티브 Windows에서 직접 실행해 보지 않았다. 아래 내용은 herdr 문서·CHANGELOG와 hctrl 코드를 읽고 정리한 것이다.

표기: **문서** = herdr 공식 문서·CHANGELOG에 적힌 내용, **코드** = hctrl 소스를 읽고 확인한 것, **확인 못 함** = 근거를 찾지 못한 것.

## 결론

- hctrl은 **현재 네이티브 Windows용 herdr를 지원하지 않는다.** Windows에서는 WSL 안에서 Linux용 herdr와 hctrl을 쓰는 방법만 된다(README의 지원 범위).
- 네이티브 지원은 가능하지만 셸 단계, agent 실행 준비, 잠금, 프로세스 관리, 설치·업데이트를 모두 고쳐야 해서 작업량이 크다.
- 당분간 WSL을 권장 경로로 유지한다.

## 1. Windows용 herdr 현황 (문서)

출처: https://herdr.dev/docs/windows-beta/ , https://herdr.dev/docs/socket-api/ , https://herdr.dev/docs/integrations/ ,
https://github.com/herdrdev/herdr/blob/master/CHANGELOG.md

- **0.8.2(2026-08-19)부터 정식 지원**이다. x86_64만 된다. 0.7.x부터 미리보기 판이 있었다.
- 설치: `powershell -ExecutionPolicy Bypass -c "irm https://herdr.dev/install.ps1 | iex"`
- **창의 기본 셸은 PowerShell이다.** pwsh 7이 있으면 pwsh, 없으면 Windows PowerShell을 쓴다(0.9.2). `default_shell`로 바꿀 수 있고 `cmd.exe`도 지원한다.
- 제어 통로는 Unix 소켓 대신 **named pipe**다. 문서는 Windows에서도 쓸 수 있게 하려면 CLI(`HERDR_BIN_PATH`)를 호출하라고 권한다.
  hctrl은 이미 CLI만 호출하므로 이 점은 문제가 되지 않는다.
- 이름 있는 세션(`--session`, `HERDR_SESSION`)은 Windows에서도 된다.
- Windows에서 설치할 수 있는 연동에 Claude Code와 OpenCode가 들어 있다. 훅은 `.sh` 대신 `.ps1`로 설치되는 경우가 있다.
- 문서에 적힌 Windows 미지원·제한:
  - 미지원: 터미널 직접 연결(`herdr terminal attach`), 서버 실시간 인계, Unix 프로세스 그룹
  - 일부만 동작: PowerShell에서 `cd`한 뒤 현재 폴더 추적, CJK 입력기 조합 위치
- Windows 클라이언트에서 `herdr --remote <호스트>`로 Linux·macOS 서버에 접속할 수 있다(0.8.2).
- **확인 못 함**:
  - `herdr session list` / `session stop`의 Windows 출력 형식
  - Windows에서 opencode 설정 폴더 경로
  - `--remote`로 WSL 안의 herdr 서버에 접속할 수 있는지

## 2. hctrl에서 막히는 곳 (코드)

| 부분 | 위치 | 문제 |
|---|---|---|
| 파일 잠금 | `state.py:112`, `oc2bridge.py:19` | `fcntl`이 Windows에 없다. 모듈을 불러오는 순간 오류가 난다 |
| 사용자 홈 경로 | `project.py:32` | `pwd`, `os.getuid`가 Windows에 없다 |
| 셸 단계 실행 | `runner.py:768` | `bash -c`, `\| tee`, `$?`로 종료 코드를 잡는다. PowerShell 창에서는 동작하지 않는다 |
| agent 실행 준비 | `up.py:364-408` | `export ...`, bash 함수로 claude를 감싼다. POSIX 셸만 가정한다 (`POSIX_SHELLS`) |
| 권한 훅 | `unattended.py:948` | `PYTHONPATH=... cmd`처럼 POSIX 셸 문법으로 환경 변수를 넘긴다 |
| 명령 따옴표 | `up.py:136`, `runner.py`, `unattended.py` 등 | `shlex.quote`는 bash 규칙이다. PowerShell 따옴표 규칙과 다르다 |
| 프로세스 종료 | `runner.py:959-1073`, `oc2bridge.py:135,395` | SIGTERM, SIGKILL, `start_new_session`이 Windows에서는 다르게 동작한다 |
| 실행 중 확인 | `state.py:77` | `os.kill(pid, 0)`이 Windows에서는 "확인"이 아니라 프로세스를 종료시킨다 |
| 설치·업데이트 | `install.sh`, `update.py:220` | `sh`, `~/.local/bin`, `chmod`을 쓴다. `install.ps1`이 새로 필요하다 |
| 저장 경로 | `oc2.py:55`, `orchestrator.py:246`, `project.py:33` | `~/.local/state` 같은 XDG 경로다. `%LOCALAPPDATA%`로 옮겨야 한다 |
| 세션 목록 읽기 | `herdr.py:144` | `session list` 출력을 공백으로 나눈다. Windows 경로나 named pipe 형식에서 깨질 수 있다 |
| opencode 권한 플러그인 | `ocadapter.py:595-670` | bash 명령을 해석하는 규칙이다. Windows의 opencode가 PowerShell로 명령을 실행하면 판단이 맞지 않을 수 있다 (**확인 못 함**) |
| 테스트용 가짜 herdr | `fake.py:167` | 셸 창을 `bash -c`로 흉내 낸다 |

이미 Windows를 고려한 부분: 브라우저 열기(`ui.py:103-122`)는 WSL에서 Windows 기본 브라우저를 연다. 네이티브 Windows용 분기는 없다.

## 3. 선택지

### A. WSL 유지 (권장)
- WSL에 Linux용 herdr와 hctrl을 함께 설치한다. 지금 바로 되는 방법이다.
- 화면만 Windows 쪽에서 보고 싶으면 Windows herdr의 `herdr --remote` 사용을 검토한다. WSL 서버에 붙는지는 확인해야 한다.

### B. 네이티브 지원 추가
아래 순서로 진행한다.
1. **플랫폼 계층**: 잠금(`msvcrt.locking` 또는 lock 파일), 홈과 저장 경로, 프로세스 확인·종료를 한 모듈로 모은다. 이 단계가 끝나면 `import`부터 막히는 문제가 사라진다.
2. **셸 단계와 agent 실행 준비의 PowerShell 버전**: 종료 코드 표시(`$LASTEXITCODE`), 출력 저장(`Tee-Object`), 환경 변수 설정(`$env:X=`), 따옴표 규칙. `PLAN.md`의 미정 항목 "쉘 단계의 powershell 지원 범위"와 같은 작업이다.
3. **설치·업데이트**: `install.ps1`을 만들고 `hctrl update`가 `.pyz` 교체와 실행 파일 연결을 Windows 방식으로 하게 한다.
4. **검증**: GitHub Actions에 Windows 러너를 추가하고, 실제 Windows PC에서 herdr 세션 하나로 실측한다.
   지금 개발 환경은 WSL2라서 여기서는 네이티브 동작을 확인할 수 없다.

## 4. 열린 질문

- Windows herdr의 `session list` 출력 형식과 `pane_shell_name` 값(pwsh / powershell / cmd)
- Windows Claude Code·opencode 연동 훅이 hctrl의 권한 훅·브리지와 함께 동작하는지
- cmd.exe 창까지 지원할지, PowerShell만 지원할지
