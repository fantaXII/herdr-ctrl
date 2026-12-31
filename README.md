# herdr_ctl

> 구현 완료 (herdr 0.9.1에서 확인). 버전은 `hctrl --version` 또는 GitHub Releases 참고. 설계 상세와 구현 메모는 [PLAN.md](PLAN.md)를 참고하세요.

[herdr](https://herdr.dev) 위에서 동작하는 보조 도구입니다.

명령은 **`hctrl`** 하나입니다(긴 이름 `herdr_ctl`도 같은 명령).

- **`hctrl`** (인자 없음): 프로젝트 폴더에서 실행하면 그 프로젝트의 herdr 세션만 바로 엽니다.
- **`hctrl <하위 명령>`**: YAML 설정에 따라 다음을 처리합니다.
  - 탭과 화면 분할을 만들고 agent를 실행합니다.
  - claude → opencode → bash → claude처럼 앞 단계의 결과를 다음 단계로 자동으로 넘기며 실행합니다.

## 요구 사항

- herdr 0.9.1 이상
- Python 3.10 이상
- 사용할 agent의 herdr 연동이 설치돼 있어야 합니다. 확인 방법은 다음과 같습니다.
  ```bash
  herdr integration status        # claude, opencode가 current인지 확인
  herdr integration install <kind> # 필요하면 설치
  ```

## 설치

Linux, macOS, Windows(WSL 안에서)에서 동작합니다. hctrl은 herdr를 제어하는 도구라서 **herdr를 먼저 설치**합니다. herdr가 없으면 `hctrl init`이 설치 방법을 안내하고 종료합니다.

```bash
curl -fsSL https://herdr.dev/install.sh | sh   # 또는 brew install herdr / mise use -g herdr
herdr --version                                # 0.9.1 이상
```

그다음 hctrl을 아래 세 가지 방법 중 하나로 설치합니다. 모두 `python3` 3.10 이상이 필요합니다(`python3 --version`으로 확인).

| 방법 | 이런 경우 | 필요한 것 |
|---|---|---|
| [A. 명령 한 줄 (추천)](#a-명령-한-줄로-설치-추천) | 대부분 | curl 또는 wget |
| [B. 직접 다운로드](#b-직접-다운로드해서-설치) | 스크립트를 실행하기 싫거나, 인터넷이 막힌 PC에 옮겨 설치 | 브라우저 |
| [C. 개발용 설치](#c-개발용-설치-소스-수정) | hctrl 소스를 고치면서 사용 | git, pipx |

### A. 명령 한 줄로 설치 (추천)

```bash
curl -fsSL https://raw.githubusercontent.com/fantaXII/herdr-ctrl/main/install.sh | sh
```

설치 스크립트가 하는 일:
1. `python3`가 3.10 이상인지 확인합니다.
2. [GitHub Releases](https://github.com/fantaXII/herdr-ctrl/releases)의 최신 `hctrl.pyz`를 받습니다. PyYAML까지 들어 있는 실행 파일 하나라서 pip, git이 필요 없습니다.
3. 받은 파일이 실제로 실행되는지 확인한 뒤 `~/.local/bin/hctrl`에 설치하고, `herdr_ctl`도 같은 명령으로 연결합니다.
4. `~/.local/bin`이 PATH에 없으면 추가할 줄을 알려 줍니다. herdr가 없으면 설치 명령도 알려 줍니다.

설치 확인:
```bash
hctrl --version        # hctrl (herdr_ctl) 2.1.0
```

`hctrl: command not found`가 나오면 `~/.local/bin`이 PATH에 없는 것입니다. 다음을 실행한 뒤 새 터미널을 엽니다.
```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc    # zsh면 ~/.zshrc
```

| 하고 싶은 것 | 명령 |
|---|---|
| 업데이트 | `hctrl update` (v2.2.0 다음 버전부터) 또는 설치 명령을 다시 실행 |
| 새 버전 확인만 | `hctrl update --check` |
| 특정 버전 설치 | `curl -fsSL .../install.sh \| HCTRL_VERSION=v2.1.0 sh` |
| 다른 위치에 설치 | `curl -fsSL .../install.sh \| HCTRL_BIN_DIR=~/bin sh` |
| 삭제 | `rm ~/.local/bin/hctrl ~/.local/bin/herdr_ctl` |

**업데이트와 새 버전 알림**
- 업데이트해도 설정은 그대로입니다. 바뀌는 것은 `~/.local/bin/hctrl` 파일 하나뿐이고, 프로젝트의 `.herdr-flow/`, 프로젝트 목록(`~/.config/herdr_ctl/`), 상태(`~/.local/state/herdr_ctl/`)는 건드리지 않습니다. 이미 떠 있는 세션의 `_hc` 탭은 설치된 파일이 바뀐 것을 알아채고 새 버전으로 스스로 다시 시작합니다. 설정 화면에 저장하지 않은 변경이 있으면 편집 내용을 지키려고 저장하거나 닫을 때까지 기다리고(변경이 없으면 열린 화면은 새 버전으로 다시 열립니다), 설정 화면의 `지금 적용`으로 바로 바꿀 수도 있습니다.
- hctrl은 하루 한 번 GitHub에 최신 릴리스를 백그라운드로 확인합니다(실패하면 조용히 넘어가고 1시간 뒤 재시도). 새 버전이 있으면 다음 위치에 알려 줍니다: `hctrl` / `hctrl ui`를 실행한 터미널, 설정 화면 상단 배지(`⬆ v현재 → v최신 업데이트 가능`. 누르면 `지금 업데이트` / `지금 확인` 버튼이 있습니다), 세션의 `_hc` 탭(herdr 알림 포함), `hctrl --version`. agent 창에서는 확인하지 않습니다.
- `hctrl update`는 릴리스의 `hctrl.pyz.sha256` 체크섬과 받은 파일의 버전이 맞을 때만 교체합니다. [C. 개발용 설치](#c-개발용-설치-소스-수정)라면 소스 폴더에서 `git pull`을 하면 됩니다(`-e` 설치라 바로 반영).
- 확인을 끄려면 `HCTRL_NO_UPDATE_CHECK=1`을 설정합니다.

> 예전에 `pipx install -e .`로 설치했다면 설치 스크립트가 덮어쓰지 않고 멈춥니다. `pipx uninstall herdr-ctl`을 먼저 실행하세요.

### B. 직접 다운로드해서 설치

1. [Releases 페이지](https://github.com/fantaXII/herdr-ctrl/releases/latest)의 **Assets**에서 `hctrl.pyz`를 받습니다.
   터미널에서 받으려면:
   ```bash
   curl -fLO https://github.com/fantaXII/herdr-ctrl/releases/latest/download/hctrl.pyz
   ```
   Windows 브라우저로 받았다면 WSL에서 `/mnt/c/Users/<사용자>/Downloads/hctrl.pyz` 경로로 보입니다.
2. PATH에 있는 폴더로 옮기고 실행 권한을 줍니다.
   ```bash
   mkdir -p ~/.local/bin
   mv hctrl.pyz ~/.local/bin/hctrl
   chmod +x ~/.local/bin/hctrl
   ln -sf hctrl ~/.local/bin/herdr_ctl     # 긴 이름도 쓰려면 (선택)
   ```
3. 확인합니다. 안 되면 A의 PATH 안내를 보세요.
   ```bash
   hctrl --version
   ```

설치하지 않고 받은 자리에서 바로 써도 됩니다: `python3 hctrl.pyz --version`.

### C. 개발용 설치 (소스 수정)

```bash
git clone https://github.com/fantaXII/herdr-ctrl.git && cd herdr-ctrl
pipx install -e .       # hctrl(=herdr_ctl) 명령 등록, 소스 수정이 바로 반영됨 (의존성: PyYAML)
# 테스트: python3 -m pytest -q   (실제 claude까지: HC_LIVE_AGENT=1 python3 -m pytest -q)
# 단일 파일 빌드: python3 scripts/build_pyz.py  → dist/hctrl.pyz
#   (같은 e2e를 pyz로: HC_TEST_PYZ=dist/hctrl.pyz python3 -m pytest -q tests/test_live.py)
```

릴리스(`npm run release`)는 태그를 push하고 GitHub Release를 **draft**(비공개)로 만듭니다. 태그 push로 `.github/workflows/release-pyz.yml`이 돌아 테스트·빌드·확인을 마치고 `hctrl.pyz`(와 `.sha256`)를 draft에 첨부한 **뒤에야** Release를 공개합니다(최신 release가 됨). 테스트가 실패하면 draft로 남아 공개되지 않고, `hctrl update`는 이전 정상 release를 계속 봅니다. 원인을 고친 뒤 Actions → release-pyz → Run workflow에 태그(예: v2.37.2)를 넣어 다시 돌립니다. 테스트가 실패하면 실패한 것만 한 번 다시 실행하고, 그때 통과해도 경고(`::warning::`)로 남깁니다.

### 설치 후: agent 연동 확인

```bash
herdr integration status          # 쓸 agent(claude, opencode)가 current인지 확인
herdr integration install claude  # 필요하면 설치
```

이제 [처음 사용하기 (UI)](#처음-사용하기-ui)로 넘어가세요.

## 처음 사용하기 (UI)

yaml을 직접 쓰지 않고 브라우저 화면에서 프로젝트를 등록하고 설정해서 여는 방법입니다. **herdr 화면 밖의 일반 터미널**에서 진행합니다.

**1. 프로젝트 폴더에서 `hctrl` 실행**

```bash
cd ~/work/my-app
hctrl
```

- 처음 보는 폴더라서 브라우저에 **런처** 화면이 열립니다. 터미널에는 `✔ hctrl UI: 브라우저를 열었습니다 (...)`가 출력됩니다.
- 브라우저가 자동으로 열리지 않으면 터미널에 나온 주소를 **2분 안에** 브라우저에 붙여 넣습니다. 이 주소는 한 번만 쓸 수 있습니다. 자세한 동작은 아래 [브라우저 열기](#11-설정-화면-hctrl-ui) 표를 보세요.
- 언제든 `Ctrl+C`로 끝낼 수 있습니다.

**2. 프로젝트 추가**

- 등록되지 않은 폴더라면 화면 맨 위에 "현재 폴더 my-app는 아직 등록되지 않았습니다" 안내와 전체 경로가 보입니다. **[이 폴더를 추가하고 설정]**을 누르면 폴더 이름(`my-app`)으로 등록하고 설정 화면으로 넘어갑니다.
- 목록의 **[<프로젝트 이름> 열기]**는 그 프로젝트의 세션을 여는 버튼입니다. 지금 폴더에서 새 세션을 만드는 것이 아닙니다.
- 이름을 바꾸거나 다른 폴더를 등록하려면 런처 아래쪽 **[+ 프로젝트 추가]**를 씁니다. "폴더 경로"에 지금 폴더가 이미 들어 있고, 이름을 비우면 폴더 이름으로 등록됩니다. 그 이름이 이미 쓰이고 있거나 쓸 수 없는 이름이면 여기서 다른 이름을 적습니다.

**3. 설정 만들기**

화면 왼쪽의 **단계 메뉴**(① 프로젝트 → ② 탭 구성 → ③ flow)를 따라가며 오른쪽에서 고칩니다. 대상마다 색이 정해져 있어서 메뉴, 카드, 미리보기, flow 그림에서 같은 색으로 보입니다: 🟣 orchestrator · 🔵 작업 agent · 🟢 쉘 창 · 🟠 flow.

| 단계 | 할 일 |
|---|---|
| ① 프로젝트 | 세션 이름을 정하고, **구성 한눈에 보기**에서 탭마다 어떤 창이 있는지 확인합니다. 카드를 누르면 그 탭으로 이동합니다. |
| ② 탭 구성 | 왼쪽 메뉴에서 탭을 고르거나 **[+ 탭 추가]**로 만듭니다(orchestrator + agent 2 + 쉘로 시작, `hctrl init`과 같은 기본값). 메뉴의 탭 이름 옆 색 점이 그 탭의 창 구성입니다. |
| └ 빠른 구성 | 탭 화면 맨 위 띠에서 agent 수 **[1] [2] [3] [4]**, orchestrator, 쉘 창을 켜고 끕니다. 늘리면 coder → tester → reviewer → helper 순으로 추가되고, 줄이면 뒤에서부터 지웁니다(고친 내용이 있을 때만 확인). 한 화면은 orchestrator 포함 4칸입니다. |
| └ 기본 정보 | 탭 ID(명령용, 기본 `work1`, `work2`…, 영문 또는 숫자로 시작하므로 `1`, `2`도 됨), 표시 이름(herdr 탭에 보이는 이름, 예: `로그인 작업`), 작업 위치(프로젝트 폴더의 현재 브랜치 또는 별도 worktree). |
| └ 🟣 orchestrator | 탭을 지휘할 LLM입니다. "사용"을 체크하면 켜지고(기본 claude/opus), 끄면 `hctrl run` / `send`로만 지시합니다. 권한과 (opencode면) 주 agent는 카드 위쪽 기본 칸에 있고, 역할 정책·무인 모드 시작값과 정책만 **고급 설정**에 접혀 있으며, 기본값이 아니면 접힌 줄에 요약이 보입니다. 실행 중 무인 모드를 켜고 끄는 것은 탭 화면의 **"무인 모드" 카드**에서 합니다([6장](#6-무인-모드-unattended)). |
| └ 🔵 작업 agent | agent마다 카드 하나입니다. 기본 이름은 `coder`, `tester`, `reviewer`, `helper`이고(다른 탭과 겹치면 `coder2`…), 카드의 이름 칸에서 자유롭게 바꿀 수 있습니다(flow에도 자동 반영). 역할, 종류 → (opencode면 제공자 →) 모델, (opencode면) 주 agent, 권한을 고르고, 긴 지시는 **[상세]**에서 씁니다([상세]는 한 번 저장한 뒤 사용). 왼쪽 메뉴의 **"새 agent 기본 권한 auto"** 체크박스(기본 켜짐, 이 브라우저에만 저장, 켤 때 확인창)를 켜 두면, agent 추가·템플릿이나 탭 복사로 새 탭 추가·새 프로젝트의 시작 탭에서 권한이 비어 있는 새 작업 agent에 [새 탭의 기본값](#권한-permission)을 적습니다(claude와 opencode 2.x는 `auto`, 그 밖은 `edit`). 화면이 적은 값은 종류나 무인 모드를 바꾸면 다시 정하고, 직접 고른 값·저장된 agent·orchestrator는 바꾸지 않습니다. |
| └ 🟢 쉘 창 | 빌드나 테스트 명령을 돌릴 bash 창입니다(선택). flow의 쉘 단계가 여기서 실행됩니다. |
| ③ flow | 여러 단계를 정해진 순서로 실행하는 작업 흐름입니다(선택, `hctrl run <이름>`). **예제로 시작하기** 카드에는 고른 탭의 agent 수에 맞춘 예제가 보입니다(예: agent 2개 → 구현→테스트, 구현→테스트→빌드). 각 agent는 한 번씩만 쓰이고, 쉘 창이 있으면 빌드 단계가 들어간 예제도 나옵니다. 추가된 flow는 단계 편집, 순서 변경(↑↓), 단계 삭제(✕), [flow 삭제]가 되고, 순서도의 단계를 누르면 편집 줄로 이동합니다. |

- 고칠 때마다 검사가 돌고, 오른쪽 위에 `검사 ✔` 또는 `오류 N`이 보입니다. 오류가 있으면 [저장] 대신 **[임시 저장]**이 나타나고(아래 참고), 문제가 있는 단계에는 왼쪽 메뉴에 ✘/⚠ 표시가 붙습니다. 아래 **검사 결과**의 항목을 누르면 그 위치로 이동합니다.
- 문제가 있는 입력칸 옆과 왼쪽 메뉴에 ⚠/✘가 붙고, 마우스를 올리면 내용이 보입니다. 탭 화면 맨 위에도 그 탭의 검사 결과가 나옵니다. 새 경고가 있는 채로 저장하면 경고 목록을 보여 주고 한 번 더 묻습니다.
- 권한은 claude agent와 opencode 2.x에서 모두 고를 수 있습니다. opencode 1.x는 `auto`(`--auto`)만 고를 수 있고, 그 밖의 종류는 각자의 설정 파일을 따르므로 선택칸이 꺼집니다.
- 처음 설정할 때(config.yaml이 없을 때)는 화면 아래에 **[← 이전] [다음 탭 →] / [③ flow (선택) →] [만들고 세션 열기]**가 나옵니다. 이미 설정이 있으면 아래 막대 없이 오른쪽 위 **[저장]**과 **[저장하고 세션 열기]**를 씁니다(세션 안에서 연 화면이면 저장 후 반영 창).
- 저장하지 않은 변경이 있으면 오른쪽 위에 `● 저장 안 됨`이 보입니다.
- 설정이 아직 완성되지 않아 오류가 남아 있어도 **[임시 저장]**으로 지금 상태를 보관할 수 있습니다. 임시 저장본은 `config.yaml`이 아니라 프로젝트 밖 상태 폴더(`~/.local/state/herdr_ctl/<프로젝트>-<digest>/config.draft.json`)에 저장되므로, 실행 중인 세션이나 `hctrl up`에는 영향이 없습니다. 다음에 설정 화면을 열면 임시 저장본을 이어서 불러오고(`● 임시 저장됨`), 오류를 모두 고치면 버튼이 **[저장]**으로 바뀝니다. 저장하면 임시 저장본은 지워집니다. **[임시본 버리기]**로 `config.yaml` 내용으로 돌아갈 수 있습니다.
- 설명 글이 길게 느껴지면 왼쪽 아래 **? 설명 숨기기**로 접을 수 있습니다(브라우저에 기억).
- 오른쪽 위 **[만들기]**를 누르면 `.herdr-flow/config.yaml`이 생깁니다. 처음 이후로는 이 버튼이 **[저장]**입니다.

**4. 세션 열기**

- 오른쪽 위 **[세션 열기]**를 누르거나, 런처 목록에서 **[<프로젝트 이름> 열기]**를 누릅니다. `hctrl`을 실행한 폴더와 다른 프로젝트면 먼저 확인을 받습니다([1.1](#11-설정-화면-hctrl-ui)).
- 브라우저 화면 서버가 끝나고, `hctrl`을 실행했던 **그 터미널**에 herdr 세션이 열립니다. 설정한 탭, 창, agent가 자동으로 뜹니다.

**5. 다음부터는**

```bash
cd ~/work/my-app && hctrl     # 설정이 있으니 UI 없이 바로 세션이 열림
hctrl my-app                  # 다른 폴더에서 이름으로 열기
hctrl ui                      # 설정을 다시 고치고 싶을 때 (런처)
```

세션 안에서 설정을 고치려면 `_hc` 탭에서 `s` 키를 누릅니다. 실행 중인 세션에 저장하면 **반영 창**이 떠서 바꾼 항목을 골라 **[지금 반영]**할 수 있습니다. 나중에 반영하려면 **[나중에]**를 누르고, 이후 `_hc` 탭의 `c`로 반영합니다.

터미널에서 질문에 답하며 설정하는 방식을 원하면 UI 대신 `hctrl init`을 씁니다([2장](#2-화면-배치-설정-herdr-flowconfigyaml)). UI 화면 각 부분의 자세한 동작은 [1.1 설정 화면](#11-설정-화면-hctrl-ui)에 있습니다.

> 명령 이름이 `hc`가 아니라 `hctrl`인 이유: herdr 설치 스크립트가 `~/.local/bin/hc`(herdr-core)를 함께 설치하므로 이름이 겹칩니다. 그 `hc`는 이 도구와 무관합니다.

## 1. 프로젝트 열기 (`hctrl`)

### 가장 간단한 사용법

```bash
cd ~/study/BackEnd/projA     # 하위 폴더여도 됨
hctrl                           # = herdr_ctl
```

→ projA 전용 herdr 세션이 바로 열리고, **projA의 창만 보입니다.**
- 처음 열 때 `.herdr-flow/config.yaml`이 있으면 탭, 분할, agent까지 자동으로 구성됩니다.
- 창을 닫아도 세션은 유지됩니다. 다음에 `hctrl`을 실행하면 하던 화면 그대로 이어집니다.
- 컴퓨터를 다시 켠 뒤처럼 herdr 서버가 새로 뜨면, herdr가 claude agent를 직접 같은 대화로 다시 띄웁니다(herdr 설정 `[session] resume_agents_on_restore`, 기본 켜짐). 이때는 hctrl이 넘기던 권한 모드(`bypass` 등)·역할·모델·훅이 빠진 채 계정 기본값으로 실행되므로, `hctrl`(또는 `hctrl up`)이 이런 agent를 찾아 **같은 대화를 유지한 채** hctrl 설정으로 다시 시작합니다(`a1 (hctrl 설정 다시 적용, 대화 유지)`). 작업 중인 agent는 멈추지 않고 알려 줍니다. 그 뒤에는 `_hc` 탭의 `hctrl watch`가 30초마다 확인해, 두 번 연속 쉬는 상태(idle/done, 그 사이 턴 없음)이면 같은 대화로 다시 시작합니다. 작업·승인 대기 중이거나, 실행(run/job)이 잠금을 잡고 있거나, 입력창에 쓰던 글이나 claude의 백그라운드 작업이 있으면 기다립니다. 반영하지 않은 설정 변경이 있거나(`hctrl changes`) 이어 갈 대화를 찾지 못하면 다시 시작하지 않고 한 번 알립니다. 자동 재시작은 한 번만 시도합니다. CLI가 30초 안에 뜨지 않으면 `확인 못 함`으로 알립니다.
  - opencode 1.x도 같습니다. herdr는 **새 쉘**에서 `opencode --session <id>`만 실행하므로 역할과 hctrl plugin(LLM 오류 기록, 자동 재개)이 빠집니다. hctrl은 실행 중인 opencode의 환경변수 `OPENCODE_CONFIG`로 이를 알아보고 다시 시작합니다. 환경변수를 읽을 수 없거나 POSIX 계열이 아닌 쉘이면 건드리지 않습니다. opencode 2.x는 설정이 대화(세션)에 있어 대상이 아닙니다.
  - herdr가 복원하거나 컴퓨터를 다시 켠 뒤에는 **`hctrl`(또는 `hctrl up`)을 실행해야** LLM 오류 자동 재개와 무인 모드가 다시 동작합니다. herdr는 agent만 되살리고 hctrl의 `_hc` 탭(`hctrl watch`)과 bridge는 띄우지 않습니다.

### 프로젝트 등록

설정 화면(런처)에서는 **[이 폴더를 추가하고 설정]**이나 **[+ 프로젝트 추가]**를 누를 때 등록됩니다. 프로젝트를 찾는 기준은 두 가지입니다.

1. `~/.config/herdr_ctl/projects.yaml`에 등록된 경로
2. 그렇지 않으면 `.herdr-flow/config.yaml`이 있는 폴더

```bash
cd ~/study/BackEnd/projA
hctrl --add projA        # 현재 폴더를 projA로 등록
```

```yaml
# ~/.config/herdr_ctl/projects.yaml
projects:
  projA: ~/study/BackEnd/projA
  herdr_ctl: ~/study/BackEnd/herdr_ctl
```

### 그 밖의 명령

```bash
hctrl projA      # 어디서든 이름으로 열기
hctrl --list     # 등록된 프로젝트와 세션 상태
hctrl loop X     # 탭 X의 loop 실행 (4.2)
hctrl task X     # 탭 X의 task.md 보기 (4.2, 승인은 6장)
```

- 등록되지 않은 폴더(또는 설정이 없는 프로젝트)에서 실행하면 **브라우저 설정 화면(런처)**이 뜹니다. 거기서 프로젝트를 추가하고 설정한 뒤 [세션 열기]나 [<프로젝트 이름> 열기]를 누르면, `hctrl`을 실행한 **같은 터미널**에서 그 프로젝트 세션이 열립니다. 자세한 내용은 [1.1 설정 화면](#11-설정-화면-hctrl-ui)을 보세요. 섞여 있는 default 세션으로 대신 열지 않습니다.
- 터미널이 아닌 곳(파이프, 스크립트)에서 실행하면 화면을 띄우지 않고 `hctrl --add` / `hctrl init` 안내만 합니다.
- herdr 화면 안에서는 실행하지 않습니다. herdr 안에 herdr가 겹쳐 뜨기 때문입니다. 일반 터미널에서 실행하세요.

## 1.1 설정 화면 (`hctrl ui`)

질문에 차례로 답하는 `hctrl init` 대신, 브라우저에서 설정을 보고 고칠 수 있습니다.

| 여는 방법 | 화면 |
|---|---|
| 등록되지 않은 폴더에서 `hctrl` | 런처: 미등록 안내, 프로젝트 목록, 추가, [<프로젝트 이름> 열기] |
| 어디서든 `hctrl ui` (프로젝트 폴더면 그 설정부터) | 런처 |
| 세션 안 `_hc` 탭에서 `s` 키 | 그 프로젝트의 설정 화면 (다른 프로젝트 열기는 불가) |

**런처**
- 프로젝트마다 세션 실행 여부와 설정 유무가 보입니다.
- [+ 프로젝트 추가]의 경로는 `hctrl`을 실행한 폴더가 기본값입니다. 추가하면 바로 설정 화면으로 넘어갑니다.
- `hctrl`을 실행한 폴더가 어느 프로젝트에도 속하지 않으면 맨 위에 안내와 **[이 폴더를 추가하고 설정]**이 보입니다. 이때 화면의 주 버튼(파란색)은 이것 하나입니다. 지금 폴더가 프로젝트에 속하면 그 프로젝트의 [<프로젝트 이름> 열기]만 파란색입니다.
- [<프로젝트 이름> 열기]를 누르면 화면 서버가 끝나고, 같은 터미널에서 그 프로젝트 폴더로 이동한 것처럼 세션이 열립니다.
- 지금 폴더와 다른 프로젝트의 세션을 열 때는([<프로젝트 이름> 열기], 설정 화면의 [세션 열기]·[저장하고 세션 열기]) 두 폴더 경로를 보여 주고 먼저 확인을 받습니다. 취소하면 저장도 하지 않습니다. `hctrl ui <이름>`으로 지정해 시작한 프로젝트와, 이 화면에서 처음 설정을 만든 프로젝트는 묻지 않습니다.

**설정 화면**
- 탭, orchestrator, 작업 agent, 쉘 창, flow를 화면에서 고칩니다.
- 모델은 종류 → (opencode면 제공자 →) 모델 순서로 고릅니다. opencode 목록은 `opencode models`에서 가져옵니다. 이 명령은 10~20초 걸릴 수 있어 설정 화면이 뜰 때 백그라운드로 받고(그동안 "모델 목록 불러오는 중…"), 받은 목록은 하루 동안 저장해 두어 다음에는 바로 보입니다. 모델 옆 **↻**로 새로 받을 수 있습니다. 목록에 없으면 "직접 입력…"을 고릅니다.
- 그 종류(claude·opencode·agy)의 실행 파일이 PATH에 없거나 모델 목록을 받지 못하면(opencode·agy) 모델 아래에 이유가 나옵니다. 설치·로그인한 뒤 **[다시 확인]** / **[다시 시도]**를 누르면 설정 서버를 다시 시작하지 않고 그 종류만 새로 받습니다(저장하지 않은 편집은 그대로). 화면을 새로고침해도 실패한 목록은 한 번 더 받습니다.
- 고칠 때마다 `hctrl check`와 같은 검사가 돌고 아래에 결과가 나옵니다. 오류가 있으면 [저장] 대신 [임시 저장]이 나타납니다 (config.yaml에는 쓰지 않고 프로젝트 밖에 보관).
- 오른쪽에 실제 창 배치(탭당 4개, 넘치면 `-2` 탭)가 미리 보입니다.
- agent와 orchestrator 카드의 **[✎ 역할 상세 (prompt)]**로 그 멤버에게 그대로 전달되는 지시문(`roles/<이름>.md`)을 편집합니다. 버튼에 작성된 줄 수가 보이고, 변경 이력이 남습니다.
- 역할에는 **그 멤버 자신의 일만** 적습니다. orchestrator가 보는 작업자 분담표는 각 agent의 한 줄 역할로 자동으로 만들어지고, 결과 보고·결정 요청 방식은 hctrl이 자동으로 넣습니다(편집 창의 "hctrl이 자동으로 넣는 규칙"에서 확인).
- **결정 요청**: orchestrator가 있는 탭의 agent는 설계·방향 같은 결정을 임의로 내리지 않고, 결과 파일에 `결정 필요:` 항목(선택지와 장단점)을 적고 턴을 끝냅니다. orchestrator가 결정해 다음 지시로 보냅니다. flow는 중간의 `결정 필요:`에서 멈추지 않으므로, orchestrator는 결정이 생길 만한 일을 `hctrl send`로 맡깁니다. 단 **loop flow**(단계에 `fail_to`가 있어 FAIL이면 앞 단계로 되돌아가는 flow)는 `결정 필요:`에서 질문으로 멈추고, `hctrl answer`의 답을 같은 agent에게 전달해 결과를 다시 쓰게 합니다.
- 화면이 다루지 않는 키(`limits`, `args` 등)는 그대로 보존됩니다. 단, yaml의 주석은 저장할 때 사라집니다.
- 그 사이 누가 파일을 고쳤으면 저장하지 않고 다시 불러올지 묻습니다.
- 세션이 실행 중일 때 저장하면 탭 표시 이름은 바로 바뀌고, 창/agent 변경(창 닫기·추가, 재시작, 역할 알리기)은 **반영 창**이 떠서 항목별로 고른 뒤 [지금 반영]으로 적용합니다. [나중에]를 누르면 상단의 "변경 반영 (N)" 버튼이나 `_hc` 탭의 `c`(= `hctrl changes`)로 반영합니다. 반영에 실패한 변경은 대기 목록에 "지난 반영 실패 (HH:MM): 이유"로 남고(`pending_changes.json`의 `error`·`error_at`), `.herdr-flow/var/hc.log`에도 기록됩니다.

**loop**: flow에 `fail_to`가 있으면(통과할 때까지 반복, [4.2](#42-loop-통과할-때까지-자동-반복)) 화면에 표시됩니다. 왼쪽 flow 목록에 `↻ 최대 N회`, flow 화면에 "↻ loop · 통과할 때까지 반복 (최대 N회)"와 판정 단계의 [판정]·"불합격이면 N단계 ○○(으)로", 탭 화면에 `loop: <flow 이름>`(누르면 그 flow로)이 나옵니다. 탭 화면의 **[+ loop 추가]**는 일하는 순서, 합격 판정, 불합격이면 돌려보낼 agent, 최대 회차(1~10), 테스트 명령(선택)을 고르면 탭 멤버 순서로 미리 채워 flow를 만들어 줍니다(`hctrl loop add`와 같은 규칙, orchestrator는 고를 수 없음). 만든 flow는 화면에만 들어가므로 **[저장]**해야 적용되고, 저장하지 않은 다른 편집은 그대로입니다. agent가 판정하는 loop에는 테스트 명령 입력 칸이 있어, 등록하면 쉘이 exit code로 판정하고(기준선을 쓰려면 `pytest -q --junitxml={junit}`처럼 `{junit}` 포함) 비우면 agent 판정으로 돌아갑니다. 이미 있는 loop의 순서·판정·회차 고치기는 아직 flow 화면의 단계 편집으로 합니다. orchestrator가 있는 탭의 loop에는 **orchestrator 검토** 체크가 있습니다. 세션이 실행 중일 때 flow를 바꿔 저장하면 orchestrator의 규칙 파일(flow 목록)도 새로 써지고, 창에는 아무것도 보내지 않습니다(바로 알리려면 `hctrl role <orchestrator> --apply`).

**탭 복사**: 탭 화면의 **[⧉ 탭 복사]**로 같은 구성의 팀을 하나 더 만듭니다(예: 기능별 팀). 새 탭 이름을 정하면 멤버 이름에 붙어 바뀌고(`coder` → `coder-login`, orchestrator는 `login-orch`), 이 탭의 flow(`tab:`이 이 탭이거나 모든 단계가 이 탭 멤버인 flow)도 새 이름으로 복사됩니다. 역할 상세(prompt)는 복사 직후부터 각 멤버의 **[✎ 역할 상세]**에서 보고 고칠 수 있고, [저장]할 때 새 멤버의 파일로 만들어집니다(같은 이름의 파일이 이미 있으면 그대로 두고 저장 결과에 알려 줍니다). 저장 전에 새로 추가한 멤버도 같은 방식으로 prompt를 쓸 수 있습니다. 대화 기록과 상태는 복사하지 않습니다. 두 팀이 같은 폴더에서 같은 파일을 고치지 않도록 **별도 worktree**(새 브랜치)가 기본으로 켜져 있습니다(git 저장소일 때).

**팀 템플릿**: 왼쪽 메뉴의 **4 템플릿**에서 팀 구성(멤버·모델·역할 상세 prompt·flow)을 골라 **[+ 이 프로젝트에 추가 →]**로 탭을 만듭니다. 템플릿이 몇 개든 메뉴는 한 줄이고, 템플릿 화면에서 검색과 [전체 | 기본 | 내 템플릿] 필터, 멤버별 역할 상세·flow 미리보기를 볼 수 있습니다.

| 기본 템플릿 | 멤버 (모두 claude) | 하는 일 |
|---|---|---|
| `dev-team` | orchestrator(opus), coder(sonnet), tester(haiku), 쉘 build | 설계·분배 → 구현 → 테스트 → orchestrator 검토. loop `dev-loop` |
| `design-review-team` | orchestrator(opus), designer(opus), reviewer(sonnet), critic(opus) | 요구 → 설계 문서 → 일반 리뷰 + **적대적 리뷰** loop → 사용자 승인 → 구현 spec loop. flow `design-draft`, loop `design-loop`, `spec-loop` |
| `debug-team` | orchestrator(opus), investigator(opus), fixer(sonnet), verifier(sonnet), 쉘 test | 증상 → root cause 확인 → 실패하는 재현 테스트 → 최소 수정 → 재현 테스트 + 기존 전체 테스트 → orchestrator 검토. loop `debug-loop` |
| `review-team` | orchestrator(opus), reviewer(sonnet), critic(opus), fixer(sonnet), 쉘 test | 일반 리뷰 + **반례·보안 리뷰**(flow `review`) → orchestrator가 판정하고 사용자가 확인 → 수용한 지적만 수정하는 loop `fix-loop` |
| `docs-team` | orchestrator(sonnet), writer(sonnet), checker(sonnet) | 문서 작성 → 명령·옵션·경로·코드 예시를 실제로 실행하거나 코드와 대조 → orchestrator 검토. loop `docs-loop` |

- 작업 내용은 orchestrator 창에 말로 주면 됩니다. orchestrator가 `.herdr-flow/work/<탭 ID>/` 아래 `task.md`에 정리한 뒤(`hctrl task`) 팀의 loop를 돌리고 마지막에 검토합니다. 내장 팀은 "loop"라고 말하지 않아도 정해진 loop(최대 5회)로 진행합니다. 이미 만들어 둔 탭과 같은 이름의 내 템플릿은 바뀌지 않습니다. 같은 템플릿을 두 번 추가하면(기능별 팀) 두 번째 팀의 멤버·flow 이름과 작업 폴더가 바뀌고, 역할 상세와 flow prompt 속 이름도 함께 바뀝니다.
- 기본 템플릿은 hctrl에 들어 있어 고칠 수 없습니다. 탭으로 추가해 고친 뒤 **[＋ 템플릿 만들기]**(템플릿 화면 위쪽)하면 내 템플릿이 됩니다. 같은 이름으로 저장하면 기본 템플릿을 덮어쓰고, 그 내 템플릿을 지우면(**[기본값으로 되돌리기]**) 기본 템플릿이 돌아옵니다.
- 내 템플릿은 프로젝트 밖(`~/.config/herdr_ctl/templates/`)에 저장됩니다. 담기는 것은 탭 구성(모델·역할·권한·limits 등), 그 탭의 flow, 멤버별 역할 상세(prompt) 전문이고, 작업 폴더(`cwd`)·`worktree`·표시 이름은 빠집니다. 저장된 설정으로 만들어지므로 먼저 [저장]하세요. 템플릿 화면의 **[편집]**(멤버·역할 상세·flow·이름 바꾸기)과 삭제로 고칩니다. 기본 템플릿은 [편집]을 누르면 내 템플릿이나 프로젝트 템플릿으로 복사한 사본을 편집합니다.
- 내 템플릿이 생기면 목록에서 내 템플릿이 위에 펼쳐지고 기본 템플릿은 접힙니다(펼침 상태는 브라우저가 기억합니다).
- 추가할 때 멤버 이름은 겹치지 않으면 그대로, 겹치면 탭 이름이 붙습니다. 추가 창의 **멤버 이름** 칸에서 직접 바꿀 수도 있고, 바꾼 이름은 flow 단계·flow prompt·역할 상세에 함께 반영됩니다. 추가한 뒤에는 프로젝트의 파일이라 템플릿을 고쳐도 바뀌지 않습니다.
- 새 프로젝트(config.yaml이 없을 때)에서 추가하면 **기본 탭(work1) 대신 사용**이 켜져 있어 템플릿으로 시작합니다. 명령으로는 `hctrl init --template <이름>`(예: `hctrl init --template debug-team`, 탭 ID = 템플릿 이름). 템플릿에 `permission`이 없는 작업 agent에는 [새 탭의 기본값](#권한-permission)이 적힙니다.

**탭 이름 바꾸기**: 탭에는 **ID**(`X`, 명령에서 사용: `hctrl ask X ...`)와 **표시 이름**(`title`, herdr 탭에 보이는 이름)이 있습니다. 둘 다 세션이 실행 중이어도 저장 즉시 바뀌고, 창과 agent는 그대로입니다. ID를 바꾸면 orchestrator 이름(`x-orch` → `login-orch`), flow의 `tab`과 orchestrator 단계, 상태 파일, orchestrator 역할 파일이 함께 옮겨지고, orchestrator에게 새 이름을 알립니다. 작업 폴더 `.herdr-flow/work/<탭>/`도 새 이름으로 옮기고(worktree 탭이면 그 worktree에서도), 그 탭의 flow 지시문·명령과 역할 상세에 적힌 경로를 함께 바꿉니다. 새 이름의 폴더가 이미 있으면 덮어쓰거나 합치지 않고 알려 줍니다. 탭의 agent가 실행 중인 작업(`hctrl send/run`)이나 답을 기다리는 질문이 있으면 끝난 뒤에 바꿀 수 있습니다. 명령으로는 `hctrl tab rename X login`입니다.

```yaml
tabs:
  X:
    title: 로그인 작업     # herdr 탭: '로그인 작업', 넘치면 '로그인 작업-2'
```

herdr 화면에서 탭 이름을 직접 바꿔도 표시 이름으로 저장됩니다. `_hc` 탭이 몇 초 안에 `config.yaml`의 `title`에 쓰고(`X-build` 탭도 따라 바뀜), `_hc`가 없을 때도 `hctrl up`·탭 닫기·다시 열기 전에 먼저 가져오므로 탭을 닫았다 열어도 바꾼 이름이 유지됩니다. 세션이 실행 중이면 설정 화면을 (다시) 불러올 때(F5)도 herdr의 현재 이름을 먼저 가져옵니다. 탭 ID와 같은 이름으로 바꾸면 `title`이 지워집니다. 설정 화면이나 파일에서 표시 이름을 바꾼 경우에는 설정이 우선해 herdr 탭 이름이 그쪽으로 바뀝니다. 다른 탭과 겹치는 이름처럼 설정에 쓸 수 없는 이름이면 한 번 알리고 저장하지 않습니다.

**agent 이름 바꾸기**: 설정 화면의 agent 카드에서 이름을 바꾸면 flow 단계의 대상뿐 아니라 flow prompt·명령, 다른 멤버의 한 줄 역할, 역할 상세(prompt)에 나오는 그 이름도 함께 바뀝니다. 저장하면 역할 상세 파일(`.herdr-flow/roles/<이름>.md`)도 새 이름으로 옮겨지고(새 이름의 파일이 이미 있으면 둘 다 그대로 두고 알림), 다른 멤버 역할 상세 속 이름도 바뀐 뒤 이력에 남습니다. 이름은 단어 단위로만 바꿉니다: `coder에게`, `` `coder` ``는 바뀌고 `coder2`, `my-coder`는 그대로입니다. 쉘 이름은 flow 단계의 대상만 바뀝니다.

**`_hc` 탭 메뉴**: 세션 안의 `_hc` 탭은 설정 감시와 함께 키 메뉴를 보여 줍니다.

```
[s] 설정 열기(브라우저)   [c] 변경 반영   [t] 상태   [p] 답을 기다리는 질문
```

**브라우저 열기**

| 환경 | 동작 |
|---|---|
| WSL | `wslview`, 없으면 `rundll32.exe url.dll,FileProtocolHandler`로 Windows 기본 브라우저를 엽니다 (WSL2는 `127.0.0.1`을 Windows와 공유) |
| Linux 데스크톱 | 기본 브라우저 |
| SSH, 화면 없는 서버 | 주소만 출력합니다. `ssh -L <포트>:127.0.0.1:<포트>`로 연결해 내 PC 브라우저에서 엽니다 |
| 직접 지정 | `HC_BROWSER="firefox --new-tab"`, 열지 않으려면 `HC_BROWSER=none` |

**보안**: 화면에서 agent 권한까지 바꿀 수 있으므로 사용자 전용입니다.
- `127.0.0.1`에만 열립니다.
- 접속 링크의 토큰은 2분 안에 한 번만 쓸 수 있고, 쓰는 순간 브라우저 쿠키로 바뀝니다. 브라우저가 자동으로 열리면 터미널에는 토큰을 출력하지 않습니다.
- 다른 사이트에서 오는 요청(Origin, Host 불일치)은 거부합니다.
- agent나 orchestrator 창에서 `hctrl ui`를 실행하면 거부됩니다.

**세션을 나온 뒤에도 프로젝트 폴더에 머물기 (선택)**: 프로그램은 자기를 실행한 쉘의 폴더를 바꿀 수 없습니다. 아래 한 줄을 `~/.bashrc`(또는 `~/.zshrc`)에 넣으면, `hctrl`로 연 세션에서 빠져나왔을 때 쉘도 그 프로젝트 폴더로 이동합니다.

```bash
eval "$(hctrl shell-init bash)"
```

## 2. 화면 배치 설정 (`.herdr-flow/config.yaml`)

### 만들기: `hctrl ui` 또는 `hctrl init`

직접 쓰지 않아도 됩니다. 브라우저 화면([1.1](#11-설정-화면-hctrl-ui))에서 만들거나, 터미널에서 질문에 답해 만듭니다.

```
$ hctrl init
탭 이름? [work1] >
orchestrator? [claude/opus] / none
  프로젝트 목표 한 줄? (선택) > 로그인/결제 모듈 개발
작업 agent 수? 2
  agent 1 이름? [coder] >
  coder 종류/모델? claude / sonnet
  coder 역할? [구현] >
  agent 2 이름? [tester] >
  tester 종류/모델? opencode / (기본)
  tester 역할? [테스트 작성] >
빌드 쉘 추가? y → 쉘 이름? [build] → 테스트 명령? (비우면 tester가 판정) >
기본 loop flow(통과할 때까지 반복) 만들까요? y
✔ .herdr-flow/config.yaml 생성
검사 중... ✔ 오류 0, 경고 0
```

[팀 템플릿](#11-설정-화면-hctrl-ui)(기본 `dev-team`, `design-review-team`, `debug-team`, `review-team`, `docs-team` 또는 내 템플릿)으로 바로 시작하려면 `hctrl init --template <이름>`을 씁니다(묻는 것 없이 템플릿 탭·flow·역할 상세로 config.yaml을 만듭니다). `hctrl init`의 기본 flow는 [loop](#42-loop-통과할-때까지-자동-반복)입니다: 테스트 명령을 적으면 그 명령이 판정해 첫 agent로 되돌리고, 비우면 마지막 agent가 판정해 바로 앞 agent로 되돌립니다(agent가 1개이고 명령이 없으면 만들지 않습니다). orchestrator가 있는 탭에는 orchestrator 검토가 마지막 단계로 붙습니다. 탭을 추가할 때는 `hctrl init --tab work2`를 씁니다. 기본 이름은 탭이 `work1`, `work2`…, agent가 역할에 맞춘 `coder`, `tester`, `reviewer`, `helper`(이미 있으면 `coder2`…), 쉘이 `build`입니다.

### 검사: `hctrl check` (자동)

- `hctrl init`이 끝나면 **자동으로** 검사합니다. 오류가 있으면 해당 항목만 다시 물어봅니다.
- `hctrl`, `hctrl up`, `hctrl run`, `hctrl ask`를 실행하기 직전에도 **자동으로** 검사합니다. yaml을 직접 고친 경우도 여기서 잡힙니다.
- 오류가 있으면 실행하지 않고, 경고는 보여주고 계속합니다.
- 언제든 `hctrl check`로 수동 검사할 수 있습니다.

```
$ hctrl check
✘ tabs.X.agents.x2.modle: 알 수 없는 키 → 'model'인가요?
✘ flows.x-pipeline.steps[2].agent: 'x3' 없음 (탭 X의 agent: x1, x2)
⚠ tabs.Y: pane 5개 → 'Y-2' 탭으로 1개 넘어감
오류 2, 경고 1
```

검사 항목은 다음과 같습니다.
- 문법, 오타, 필수 항목
- 이름 규칙과 중복
- 지원하지 않는 agent 종류
- flow가 없는 agent를 참조하는지
- 탭당 4개 초과
- herdr 연동이나 실행 파일 미설치
- 모델 이름 형식

모델 이름이 실제로 존재하는지는 agent를 띄울 때(`hctrl up`) 확인됩니다.

### 파일 구조 예시

프로젝트 루트에 둡니다.

```yaml
session: projA
deploy_commands: ["make deploy"]   # 선택: 배포로 볼 사내 명령 (5.1)
tabs:
  X:                       # 기능 X 작업 탭
    orchestrator: { kind: claude, model: opus, goal: "로그인/결제 모듈 개발" }   # 큰 창 (none이면 없음)
    role_update: confirm   # LLM의 역할 갱신: confirm | auto | off
    worktree: { branch: feat/x }   # 선택: 이 탭은 별도 폴더/브랜치에서 작업
    limits: { max_steps_per_ask: 20, max_minutes_per_ask: 120, max_retries_per_agent: 3 }
    agents:
      x1: { kind: claude,   model: sonnet, role: "구현", permission: auto }   # 새 탭에 hctrl이 적어 주는 값
      x2: { kind: opencode, model: anthropic/claude-sonnet-5-5, role: "테스트" }   # 생략 = edit
    shells:
      xbuild: {}           # 빌드용 bash 창
  Y:                       # 기능 Y 작업 탭 (orchestrator 없이 hctrl만 사용)
    orchestrator: none
    agents:
      y1: { kind: claude, model: opus }
      y2: { kind: opencode }                     # model 생략 시 agent 기본값
      y3: { kind: claude, model: haiku, permission: auto }
```

### 권한 (`permission`)

agent가 파일을 고치거나 명령을 실행할 때마다 승인을 요청하면 자동화가 멈춥니다. 그래서 agent별로 권한을 정합니다. 권한과 별개로 위험한 명령은 [거절·보류](#51-위험한-명령-거절과-보류)합니다(`ask` 제외).

| 값 | 의미 |
|---|---|
| `ask` | 모든 작업에서 승인 요청 (계정 기본 모드가 auto여도 ask로 시작) |
| `edit` (작업 agent에서 생략했을 때) | 파일 수정과 흔한 파일 명령(`echo > 파일` 등)은 자동, 그 밖의 명령 실행은 승인 요청 |
| `auto` (새 탭의 작업 agent, 아래) | 대부분 자동 |
| `readonly` (orchestrator 기본) | 읽기와 `hctrl` 명령만 자동, 그 밖은 사용자 승인. **claude orchestrator**는 승인을 묻지 않고 수정·실행은 거절, 웹 조사 같은 나머지는 claude auto 모드가 판단합니다([자세히](#claude의-readonly-orchestrator)) |
| `bypass` | 모든 권한 확인을 건너뜀 (claude `--permission-mode bypassPermissions`). 시작 모드가 켜진 탭(`unattended: questions`/`approve`)에서는 오류입니다. orchestrator가 있는 탭에서 실행 중에 무인 모드를 켜면 이 agent의 승인은 처리되지 않습니다(경고). `hctrl check`가 항상 경고하고, orchestrator가 bypass이면 `hctrl auto on`이 거부됩니다. orchestrator에 쓰면 승인 없이 코드를 고치고, 프로젝트 밖 상태 폴더도 고칠 수 있어 작업 상한(`limits`)이 우회될 수 있습니다 |

**새로 만드는 탭의 작업 agent**에는 hctrl이 `permission`을 설정 파일에 적어 둡니다(`hctrl init`, `hctrl tab add`, 템플릿, 설정 화면). [위험한 명령 거절](#51-위험한-명령-거절과-보류)이 동작하는 agent만 `auto`이고 나머지는 `edit`입니다.

| 새 작업 agent | 적는 값 |
|---|---|
| claude, opencode 2.x | `auto` |
| 무인 탭(`unattended: questions`/`approve`)의 opencode, opencode 1.x 또는 버전을 모를 때, agy, 그 밖의 kind | `edit` |

이미 적힌 값과 orchestrator(`readonly`)는 바꾸지 않고, 기존 설정에서 `permission`을 생략한 agent는 계속 `edit`입니다. 설정 화면의 "새 agent 기본 권한 auto"를 끄면 화면은 적지 않습니다(`edit`). **기존 탭을 `auto`로 바꾸려면** 그 agent에 `permission: auto`를 적거나 화면에서 권한을 고른 뒤 재시작하세요(`hctrl changes`).

`bypass`는 작업 폴더 밖 파일 수정이나 위험한 명령도 묻지 않고 실행하므로, 격리된 환경(컨테이너, 전용 worktree 등)에서만 쓰세요. `args`에 우회 옵션(`--dangerously-skip-permissions`, `bypassPermissions` 등)을 직접 넣는 것은 여전히 `hctrl check`에서 오류입니다. `permission: bypass`로 명시하세요.

opencode 1.x는 시작 옵션으로 `auto`(`--auto`: 명시적으로 거부되지 않은 모든 권한 요청을 자동 승인)만 지정할 수 있습니다(2.x는 아래). 나머지 값은 적용되지 않고 opencode 설정 파일을 따릅니다. `ask`(설정 파일에 맡김)와 `edit`(생략한 것과 같음)는 경고하지 않고, `readonly`/`bypass`는 `hctrl check`가 경고합니다. 승인 창이 뜨지 않으므로 시작 모드가 켜진 탭(`unattended: questions`/`approve`)에서 opencode `auto`는 오류입니다(무인 모드의 opencode 지원은 [1.x만](#6-무인-모드-unattended)입니다). `args`에 `--auto`나 `--agent`를 직접 넣으면 `permission`/`primary_agent`와 충돌하므로 `hctrl check`가 경고합니다.

#### opencode 1.x와 2.x

hctrl은 PATH의 `opencode`(`opencode --version`)를 보고 1.x(1.19.4에서 확인)와 2.x(2.4.3에서 확인)를 자동으로 구분합니다. 사용법(`hctrl up`/`send`/`ask`/`run`/`restart`/`down`, 설정 파일)은 같고, 안에서 하는 일이 다릅니다.

| | 1.x | 2.x |
|---|---|---|
| 시작 방식 | 창의 쉘에 `OPENCODE_CONFIG`를 걸어 역할(brief)과 plugin을 넣고 `opencode -m <모델> --agent <주 agent>` | hctrl이 서비스 API로 **대화(세션)를 먼저 만들고**(주 agent, 모델, 권한, 작업 폴더, brief) `opencode -s <세션 ID>`로 붙음 |
| 권한 `permission` | `auto`(`--auto`)만 적용, 나머지는 opencode 설정 파일을 따름(`readonly`/`bypass`는 `hctrl check`가 경고) | 모두 적용(세션 권한 규칙, 아래 표). `--auto` 플래그는 쓰지 않음 |
| 이어가기·재시작 | `--session <ID>` | 저장된 세션 ID로 같은 대화에 다시 붙고 권한·brief·agent·모델을 새 설정으로 바꿈 |
| 무인 모드 통로 | agent별 plugin (`hctrl _oc-hook`) | 프로젝트별 bridge 프로세스 ([무인 모드](#opencode-2x에서의-차이)) |
| orchestrator가 `hctrl auto on` 켜는 법 | `/hctrl:auto` 명령(확인창) | `hctrl auto on approve --for 6h`를 직접 한 번 실행(세션 ask 규칙이 확인창을 띄움) |
| 무인 모드를 쓰려면 agent 재시작 | 한 번 필요(plugin 설치) | 필요 없음 |

**2.x 사용 준비**
- **실행 파일**: hctrl과 herdr가 모두 PATH의 `opencode`를 실행하므로, 2.x를 쓰려면 PATH에서 `opencode`가 2.x를 가리켜야 합니다(다른 이름의 실행 파일을 고르는 설정은 없습니다). 확인: `hctrl check`/`hctrl status`에 `opencode 2.4.3: 무인 모드 지원 (2.x)`.
- **서비스**: 2.x는 모든 창이 백그라운드 서비스 하나(`opencode serve --service`, 고정 포트)를 함께 씁니다. hctrl은 agent를 띄우기 전에 서비스를 확인하고 없으면 `opencode service start`로 띄웁니다(2~4초). **hctrl은 서비스를 끄지 않습니다**(다른 opencode와 공유). 끄려면 직접 `opencode service stop`을 실행하세요.
- **1.x와 2.x 병행은 지원하지 않습니다.** 둘이 같은 `opencode.db`를 씁니다. 2.x가 한 번 옛 대화를 이전한 뒤에는 2.x에서 만든 대화가 1.x에 보이지 않을 수 있습니다. 개발·시험에는 `XDG_CONFIG_HOME`/`XDG_DATA_HOME`/`XDG_STATE_HOME`를 따로 지정한 환경을 권합니다.
- `args`에 `-m`·`--agent`·`--auto`를 직접 넣지 마세요(2.x TUI가 거부하거나 위 방식과 충돌합니다). 모델은 `model`, 주 agent는 `primary_agent`로 지정합니다.
- 역할(brief)이 262144바이트를 넘으면 경고하고 파일을 먼저 읽으라는 짧은 지시로 대체합니다.
- 설정 화면의 주 agent 목록은 서비스가 떠 있으면 `/api/agent`, 아니면 `opencode debug agents`(10~20초)에서 받아 숨김이 아닌 primary만 보여 줍니다. 모델 목록은 1.x와 같은 `opencode models`입니다.

**2.x 권한 매핑** (세션에 규칙으로 들어가고, 2.x는 기본이 모두 허용이라 아래 규칙이 승인을 요구합니다)

| `permission` | 세션 규칙 |
|---|---|
| `ask` | 명령 실행 ask, 파일 수정 ask |
| `edit` (작업 agent 기본) | 파일 수정 allow, 명령 실행 ask |
| `readonly` (orchestrator 기본) | 파일 수정 ask, 명령 실행 ask, `hctrl *` 명령 allow. **orchestrator**는 읽기 명령(`ls`, `cat`, `grep`, `git status`/`log`/`diff` 등)과 자기 인수인계 파일 쓰기도 allow이고, 나머지 요청은 bridge가 승인 창 없이 거절합니다([5.1](#51-위험한-명령-거절과-보류)) |
| `auto`, `bypass` | 모두 allow. 단 opencode 기본 보호 규칙(`.env` 읽기 ask, browser deny, 서명 없는 skill ask)은 유지 |

orchestrator에는 마지막에 `hctrl auto on *`(`herdr_ctl` 형태 포함) ask 규칙 하나(접두사)가 붙어, `hctrl auto on …`을 실행하면 확인창이 뜨고 사용자가 허용해야 켜집니다. orchestrator가 그 밖의 형태(`--project P` 앞붙임, `auto`와 `on` 사이에 옵션: `hctrl auto --tab X on …`)로 켜려는 것은 규칙이 아니라 CLI가 거부합니다("--project 없이"). agent·orchestrator의 창은 `--project` 없이도 프로젝트를 찾으므로(아래 worktree 탭 참고) 쓸 일이 없습니다. `hctrl send x "… auto on …"`처럼 지시문에 글자만 들어 있는 명령은 확인창이 뜨지 않습니다.

**문제 해결 (2.x)**
- `시작 실패: opencode 서비스를 시작하지 못했습니다 …`: `opencode service start`를 직접 실행해 보세요. 포트를 다른 프로세스(다른 환경의 opencode 서비스 포함)가 쓰고 있으면 메시지에 포트와 PID가 나옵니다. `opencode service status`에는 보이지 않을 수 있으니 `ps -p <PID> -o pid,lstart,args`로 확인하고, 필요 없으면 종료한 뒤 `hctrl restart <agent>`를 실행하세요. hctrl은 남의 프로세스를 종료하지 않습니다.
- agent 창이 `-m`/`--agent` 도움말만 보이고 시작되지 않음: `args`에 `-m`/`--agent`가 들어 있거나 PATH의 `opencode`가 다른 버전입니다(`opencode --version`).
- 설정을 바꿨는데 이어 가는 대화에 반영되지 않았다는 경고(`이어 가는 대화의 … 바꾸지 못했습니다`): 서비스가 거절한 것입니다. `hctrl restart <agent> --fresh`로 새 대화로 시작하면 설정이 처음부터 적용됩니다.
- 무인 모드에서 승인이 처리되지 않음: [bridge 문제 해결](#opencode-2x에서의-차이).
- 일은 끝났는데 agent가 `blocked`로 남아 `herdr agent prompt`가 `agent_blocked`로 거부함 (`hctrl status`에 `blocked (멈춤: 열린 요청 없음)`): 열린 권한·질문이 없는데 herdr 상태만 남은 것입니다(2.x는 400 같은 재개 대상이 아닌 LLM 오류 뒤 다음 입력까지 유지). `hctrl run`/`send`는 이 경우 지시를 창에 입력해서 보냅니다([자동 재개 표](#llm-오류-자동-재개-무인-모드와-관계없이-항상)). 직접 풀려면 그 창에 아무 글자나 입력하고 Enter를 누르세요.

claude는 bypass 모드를 처음 켤 때 확인 창을 띄웁니다. 이 창이 떠 있으면 hctrl이 보내는 첫 지시가 막히므로, 처음 쓰는 PC에서는 터미널에서 `claude --permission-mode bypassPermissions`를 한 번 실행해 수락해 두세요. 수락하면 이후로는 묻지 않습니다. `args`에 `--permission-mode`, `--allowedTools`, `--settings`를 직접 넣으면 hctrl이 넣는 값과 충돌하므로 `hctrl check`가 경고합니다.

### 작업 폴더 분리 (`worktree`, 선택)

탭 X와 Y가 같은 폴더에서 동시에 작업하면 파일이 충돌합니다. 탭에 `worktree: { branch: feat/x }`를 주면 그 탭은 별도 폴더와 브랜치에서 작업합니다. 설정 UI에서는 탭의 **기본 정보 → 작업 위치**에서 "프로젝트 폴더(현재 브랜치 그대로)"와 "별도 worktree(새 브랜치)" 중에 고릅니다(첫 탭 포함). 이때 그 탭은 herdr에서 별도 workspace로 열립니다. worktree 폴더(`~/.herdr/worktrees/…`)는 프로젝트 밖이지만, 그 탭의 창(orchestrator·agent)에서는 `--project` 없이 `hctrl send`, `hctrl status` 등을 쓸 수 있습니다: 프로젝트 폴더를 못 찾으면 hctrl이 그 창이 속한 프로젝트를 창 등록 정보(프로젝트 밖)에서 찾습니다(`--project` → `HC_PROJECT` → 현재 폴더 → 이 창 순서). 사용자가 worktree 폴더에서 직접 치는 hctrl은 등록된 창이 아니므로 `--project`를 주세요. 병합은 직접 하거나 orchestrator에게 시킵니다.

**작업 위치 바꾸기 (실행 중인 탭)**: 세션이 열린 상태에서 작업 위치를 바꿔 저장하면 반영 창에 "옮기기"가 나옵니다. hctrl은 안전하게 할 수 있는 경우에만 자동으로 옮기고, 그렇지 않으면 **아무것도 바꾸지 않고** 이유를 알려 줍니다. 대화는 폴더를 건너 이어지지 않으므로, 모든 agent가 인수인계 파일을 쓴 뒤 새 위치에서 새로 시작합니다.

| 방향 | hctrl이 하는 일 | 멈추는 경우 (직접 정리 후 다시 반영) |
|---|---|---|
| worktree → 프로젝트 폴더 | 인수인계 받기 → worktree 브랜치를 기준 브랜치에 병합(가능하면 fast-forward, 아니면 병합 커밋) → 탭을 프로젝트 폴더에 다시 배치 → git에 없는 작업 파일(`.herdr-flow/work/<탭>/`)을 옮김 → worktree 폴더와 (병합된) 브랜치 정리. worktree에 git이 무시하는 파일(`.env` 등)이 있으면 함께 지워지므로 worktree는 남기고 알려 줍니다 | 진행 중인 작업(실행·지시·질문, 작업 중인 agent), worktree의 커밋 안 된 변경이나 git에 없는 파일, 프로젝트 폴더의 커밋 안 된 변경, 프로젝트 폴더가 기준 브랜치가 아니거나 기준 브랜치 기록이 없음, 내용이 다른 같은 작업 파일, 프로젝트 폴더에서 작업 중인 다른 탭의 agent, agent가 인수인계를 쓰지 못함, **병합 충돌**(병합을 되돌리고 탭은 worktree에 그대로) |
| 프로젝트 폴더 → worktree | 인수인계 받기 → 현재 브랜치에서 새 worktree를 만들고 작업 파일을 옮긴 뒤 탭을 다시 배치 | 진행 중인 작업, 프로젝트 폴더의 커밋 안 된 변경(누구의 변경인지 알 수 없어 가져가지 않음), 이 탭의 이전 worktree가 남아 있음. git에 없는 파일은 프로젝트 폴더에 남기고 결과에 알려 줍니다 |

멈추는 경우는 모두 아무것도 바꾸기 전에 멈춥니다. 탭을 닫은 뒤에 실패하면(예: herdr 오류) 다시 반영할 때 같은 인수인계로 이어서 끝냅니다. 옮기는 동안에는 탭 멤버에게 `hctrl send/run`을 할 수 없습니다. hctrl이 대신 커밋하거나, git에 없는 파일을 지우거나, 충돌을 풀지는 않습니다. worktree 브랜치를 다른 이름으로 바로 바꾸는 것은 지원하지 않습니다(프로젝트 폴더로 옮긴 뒤 다시 worktree로).

### agy (Google Antigravity CLI)

작업 agent와 orchestrator 모두 `kind: agy`를 쓸 수 있습니다 (agy 1.5.25에서 확인). 설치와 연동은 `herdr integration install antigravity-cli`입니다 (`herdr integration status`가 `agy`를 current로 보여야 대화 id가 보고됩니다).

| `permission` | agy 시작 옵션 |
|---|---|
| `edit` (작업 agent 기본) | `--mode accept-edits`: 파일 수정은 자동, 그 밖의 명령은 승인 화면 |
| `auto` | `--mode auto` |
| `bypass` | `--dangerously-skip-permissions` (모든 확인을 건너뜀) |
| `readonly` (orchestrator 기본) | `--mode accept-edits --settings '{"permissions":{"allow":["command(hctrl)"],"deny":["write_file(*)"]}}'`: `hctrl` 명령은 승인 없이, 파일 쓰기는 거부, 그 밖의 쉘 명령은 승인 화면 (실측: `hctrl … | cat`처럼 다른 명령이 붙으면 그 부분에서 승인 화면) |
| `ask` | **설정할 수 없습니다.** agy에는 모든 작업을 묻는 시작 모드가 없어 설정 검사가 오류로 막고, UI 권한 목록에도 나오지 않습니다 (작업 agent의 `readonly`도 같음) |

- `model`은 `agy models`에 나오는 id입니다 (예: `gemini-4-neon-high`, `claude-sonnet-5-5-low`). UI의 모델 목록은 이 명령으로 받고, 실패하면 이유와 [다시 시도]가 나오며 직접 입력할 수 있습니다. `effort`는 `--effort`(`low`~`max`)로 전달됩니다. `args`에 `--mode`, `--settings`, `--model`, `--effort`, `--conversation`을 넣으면 hctrl의 값과 충돌한다고 경고합니다.
- **폴더 신뢰 화면**: 처음 쓰는 폴더(worktree 포함)에서 agy는 "Do you trust the contents of this project?"를 물으며 멈춥니다. hctrl은 이 창을 대신 누르지 않습니다 (사용자 전역 신뢰 목록을 바꾸는 일입니다). `hctrl up`이 "agy가 이 폴더를 신뢰할지 묻고 있습니다 …"라고 알리면 창에서 `Yes, I trust this folder`를 고른 뒤 `hctrl restart <이름>`으로 역할을 전달하세요.
- **역할**: agy에는 시스템 프롬프트 옵션이 없어서, 시작한 뒤 첫 지시(`[hctrl] … 파일을 읽고 …`)로 전달합니다 (claude와 달리 대화 기록에 남는 일반 메시지입니다).
- **이어가기**: `hctrl restart`와 탭 다시 열기는 `--conversation=<id>`로 같은 대화를 이어 갑니다. 대화 id는 첫 지시를 보낸 뒤에야 herdr가 알려 주므로, 한 번도 지시하지 않은 agent는 새 대화로 시작합니다. agy가 아는 대화가 아니면(삭제됨) 새로 시작합니다.
- **orchestrator 재시작**: agy orchestrator(`readonly`)는 파일 쓰기가 막혀 있어 재시작 때 인수인계 파일을 쓸 수 없습니다 (허용 규칙으로 한 파일만 여는 것도 안 됩니다: 거부 규칙이 허용 규칙보다 앞서고, 질문 규칙을 쓰면 승인 화면에서 멈춥니다). 그래서 인수인계를 요청하지 않고 "인수인계 없이 시작합니다 …" 안내와 함께 새 대화로 시작합니다. 대화를 잇고 싶으면 옵션 없는 `hctrl restart <이름>`이나 hc 탭 `[c]`를 쓰세요. 작업 agent와 `edit`/`auto` orchestrator는 평소처럼 인수인계를 합니다.
- **시작 직후 확인 화면**: agy가 시작되자마자 신뢰 화면에서 멈추면 역할 첫 지시를 보내지 않고 위 안내를 띄웁니다 (시작 뒤 몇 초 동안 상태를 봅니다).
- **무인 모드**: agy **작업 agent**의 승인과 질문은 hc 탭이 화면을 보고 대신 응답합니다 (hc 탭이 실행 중일 때만, 약 2초 간격). agy에는 승인 hook이 없어서 화면의 대화 상자를 읽고(쉘 명령 `Requesting permission for:`, 파일 만들기·고치기, 질문 `Question i/n`) claude의 승인 hook과 **같은 판단**(정책 deny 목록, 작업 폴더 밖, hctrl 상태 저장소, 안전장치, answer/approve 구분)을 거친 뒤 결정의 **번호 키**를 누릅니다: 승인은 "Yes" 선택지(쉘은 `1`), 거절은 "No" 선택지(쉘 `4`, 파일은 `2`), 질문은 고른 선택지의 번호입니다. `always allow`·`in this conversation`·`Persist to settings.json` 선택지는 **절대 누르지 않습니다** (사용자 설정에 규칙이 남음). 사용자에게 넘기는 경우(정책·밖 경로·시간 초과·알 수 없는 대화 상자·answer 모드의 승인)에는 키를 누르지 않고 알림만 보냅니다. 키를 누르기 직전에 화면을 다시 읽어 같은 대화 상자가 아니면 아무것도 보내지 않고, 같은 화면에는 요청을 한 번만 만듭니다. 한계: 좁은 pane에서 파일 경로가 잘려 보이면(경로 뒤 `+N`까지 사라짐) 대상을 알 수 없어 사용자에게 넘깁니다. 질문의 자유 입력(`Write-in…`)과 복수 선택은 지원하지 않습니다(사용자가 처리). herdr는 파일 대화 상자를 blocked가 아닌 idle로 보고하므로 hctrl은 화면으로 판단합니다(`hctrl send`도 같은 화면 판단을 씁니다). 단 **agy orchestrator는 `hctrl auto on`이 거부됩니다** (확인창을 둘 장치가 없음): 무인 모드는 UI의 탭 화면이나 터미널에서 켜세요.
- **5시간·주간 한도(상태줄 래퍼)**: claude(구독 로그인)와 agy는 상태줄 명령에 한도 사용량을 넘겨 줍니다. hctrl은 `hctrl up`·`restart`로 시작하는 claude·agy agent의 상태줄 자리에 가벼운 sh 래퍼를 넣어 그 입력을 저장하고(`<프로젝트 상태 폴더>/statusline/<agent>.json`), 사용자의 원래 상태줄 명령(claude: `.claude/settings.local.json` → `.claude/settings.json` → `~/.claude/settings.json` 순서, agy: `~/.gemini/antigravity-cli/settings.json`)을 같은 입력으로 그대로 실행하므로 상태줄 모양은 변하지 않습니다(원래 명령이 없으면 claude는 상태줄이 비고, agy는 기본 하단 줄을 `stack_with_default`로 유지). 사용자 설정 파일은 읽기만 합니다. 5시간 또는 주간 창이 다 쓰였고(기록 10분 이내) 턴이 결과 없이 끝나면 화면 문구가 없어도 "LLM 사용 한도"로 알리고 재개하지 않습니다(리셋 시각 포함, 화면 문구 판정은 그대로 유지). `hctrl status`의 agent 줄에는 한도를 90% 이상 썼을 때만 `5h 한도 95% · 15:01 리셋`처럼 나옵니다. claude API 키 모드는 한도 정보가 오지 않아 화면 문구 판정만 씁니다. 이미 떠 있는 agent는 강제로 재시작하지 않으며, `hctrl changes`에 재시작 필요(`sl`)로 나타납니다.
- **claude 자동 이어가기 한도**: `● Usage limit reached · continuing automatically at 3:33pm · esc to cancel`처럼 claude가 한도가 풀리면 스스로 이어 가는 화면이면, 작업 agent의 단계는 실패시키지 않고 계속 기다리며(단계 시간 제한까지) orchestrator는 재개하지 않습니다. 알림("LLM 사용 한도")은 한 번만 보냅니다.
- **LLM 오류**: agy는 일시적 오류를 스스로 재시도합니다. 재시도해도 풀리지 않는 `You have exhausted your quota on this model.`, `prepaid balance is insufficient`, `5-hour usage limit reached`가 화면 끝에 보이면 hctrl은 자동 재개 없이 알림("LLM 사용 한도")을 보내고 그 단계를 실패로 끝냅니다 (다른 kind에도 같은 문구는 같게 적용). agy의 자체 재시도 상태 표시는 아직 없습니다.
- orchestrator의 입력창에 쓰다 만 글이 있으면 자동 재개가 그 글에 덧붙지 않도록 멈춥니다 (agy 입력창 `> …` 판별, 모드 안내문은 빈 칸으로 봅니다). 사용자의 직접 입력 시각은 agy 대화 기록(`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl`)에서 읽으며 `[hctrl]`로 시작하는 입력은 사용자 입력으로 세지 않습니다.

### 모델 지정

- `model`: agent의 모델을 지정합니다. claude는 `opus`, `sonnet`, `haiku` 또는 전체 모델 ID를 쓰고, opencode는 `제공자/모델` 형식, agy는 `agy models`의 id입니다.
- `fallback_model` (작업 agent·orchestrator, 선택): LLM 오류·한도로 멈추면 **같은 대화**를 이어 갈 다른 모델입니다. claude와 opencode 2.x만 지원합니다([아래](#llm-fallback-fallback_model)). 비우면 쓰지 않습니다.
- `primary_agent` (opencode 전용): opencode의 주 agent를 `--agent`로 지정합니다. 표시 이름(`Sisyphus - ultraworker`)과 키(`sisyphus`) 모두 대소문자 구분 없이 쓸 수 있습니다. OMO가 있으면 Sisyphus 등, 없으면 build/plan이 주 agent입니다. subagent나 없는 이름을 주면 opencode가 경고만 내고 기본 agent로 대체합니다. 설정 화면의 'agent' 목록은 `opencode agent list`(12~20초)를 백그라운드로 받아 하루 동안 저장합니다(↻로 새로 받음). `hctrl check`는 저장된 목록에 없는 이름을 경고합니다(목록이 없으면 검사 생략). claude 등 다른 종류에 쓰면 경고하고 적용하지 않습니다.
- `effort` (claude, agy): 추론 노력 수준을 `--effort`로 지정합니다. `low`, `medium`, `high`, `xhigh`, `max` 중 하나이고, 비우면 claude 설정을 따릅니다. 높을수록 깊게 생각하지만 느리고 사용량이 늘어납니다. 설정 화면에서는 claude 카드의 모델 아래에서 고릅니다. 바꾸면 재시작해야 적용됩니다(반영 창에서 "재시작"). 다른 값은 오류이고, opencode 등 다른 종류에 쓰면 경고하고 적용하지 않습니다.
- `args`: 그 밖의 agent 실행 옵션입니다. agent 프로그램에 그대로 전달됩니다.

### orchestrator와 작업 agent

| 역할 | 하는 일 |
|---|---|
| orchestrator (큰 창) | 흐름을 시작하고(`hctrl run`, `hctrl loop`), 결과를 검토하고, 실패하면 작업 agent에게 수정을 지시합니다. 직접 코딩은 하지 않습니다. |
| 작업 agent (작은 창) | 구현, 테스트 등 지시받은 일을 하고 결과를 파일로 남깁니다. |
| `hctrl` (화면 밖) | 정해진 순서를 확실하게 실행하고 결과 파일을 넘깁니다. |

- orchestrator는 자기 탭의 agent에게만 지시하고, 승인 요청(`blocked`)은 사용자에게 넘깁니다.
- 운영 규칙은 `hctrl up`이 `.herdr-flow/orchestrator-<tab>.md`로 만들어 줍니다. 내용을 직접 고쳐도 됩니다.

### 역할 설정

| 단계 | 언제 / 누가 | 방법 |
|---|---|---|
| 한 줄 역할 | `hctrl init` 때 | agent마다 "구현", "테스트 작성" 같은 한 줄 (Enter를 치면 기본값) |
| 상세 프롬프트 | 나중에, 사람이 | `hctrl role x1 --edit` (직접 작성) 또는 `hctrl role x1 --draft` (LLM이 초안 작성 → 검토 후 저장) |
| 진행 중 갱신 | 프로젝트 진행 중, orchestrator가 | 상황을 보고 자기 탭 agent의 역할을 조정 |

```bash
hctrl role                         # 역할 목록
hctrl role x1 "결제 모듈 구현"      # 한 줄 역할 변경
hctrl role x1 --edit               # 상세 프롬프트 편집 (.herdr-flow/roles/x1.md)
hctrl role x1 --draft              # LLM(claude -p, HC_DRAFT_CMD로 변경 가능)이 초안 작성
hctrl role x1 --apply              # 실행 중인 agent에게 바뀐 역할 알리기
hctrl role --review                # orchestrator가 제안한 변경 승인/거절
hctrl role x1 --history            # 변경 이력 / --revert <n>으로 되돌리기
```

LLM이 역할을 바꾸는 범위는 탭 설정 `role_update`로 정합니다.

| 값 | 동작 |
|---|---|
| `confirm` (기본) | orchestrator가 바꾸려 하면 **제안**으로 저장되고 알림이 뜹니다. `hctrl role --review`에서 승인해야 반영됩니다. |
| `auto` | 바로 반영하고 알림만 띄웁니다. |
| `off` | LLM은 역할을 바꿀 수 없습니다. |

- orchestrator는 자기 탭 agent의 역할만 바꿀 수 있고, 자기 자신의 기본 규칙은 바꿀 수 없습니다.
- 작업 agent는 역할을 직접 고치지 않고, 결과 파일에 제안만 남깁니다.
- 모든 변경은 이력으로 남습니다.

**역할이 유지되는 범위**: claude와 opencode는 역할(brief)을 시스템 프롬프트로 받습니다. 그래서 대화를 비워도(claude `/clear`, opencode `/new`) 역할이 남습니다. hctrl은 agent를 띄우기 전에 그 창의 쉘에도 역할을 걸어 둡니다. 그래서 agent를 종료한 뒤 **같은 창에서 직접** `claude`나 `opencode`를 다시 실행해도 역할이 유지됩니다.

| agent | 창 쉘에 걸리는 것 |
|---|---|
| claude | `claude` 함수. `--append-system-prompt-file <brief>`가 없을 때만 붙여 실행합니다. `claude` alias가 있어도 함께 동작하고, 원래 명령은 `command claude`로 쓸 수 있습니다. |
| opencode | `OPENCODE_CONFIG` 환경변수. `~/.local/state/herdr_ctl/<프로젝트>/opencode/<이름>.json`(`instructions`에 brief)을 가리키며, 사용자 opencode 설정과 합쳐집니다. |

- 여기서 쓰는 brief는 `~/.local/state/herdr_ctl/<프로젝트>/briefs/<이름>.md`에 둔 사본입니다. 프로젝트 안의 brief는 agent가 고칠 수 있기 때문입니다. 재시작 때의 인수인계 내용은 그 시작에만 쓰고, 사본에는 넣지 않습니다(opencode에는 인수인계 파일을 첫 지시로 한 번 알립니다).
- hctrl은 쉘에 건 줄이 실제로 실행됐는지 확인합니다. 확인되지 않으면 opencode에는 brief를 첫 지시로 보냅니다.

- 쉘이 bash·zsh 같은 POSIX 계열일 때만 걸어 둡니다. 다른 쉘(fish 등)에서는 쉘에 걸지 않고, opencode에는 첫 지시로 brief를 보냅니다.
- 다른 창이나 새 쉘에서 띄운 agent에는 역할이 없습니다. herdr 서버가 다시 뜨며 새 쉘에 되살린 agent는 `hctrl`(또는 `hctrl up`)이 다시 시작해 설정을 돌려놓습니다.
- 이미 `OPENCODE_CONFIG`를 쓰고 있었다면 그 창에서는 hctrl의 값으로 바뀝니다.

### 진행 중 설정 변경 (사용자가 yaml이나 역할 파일을 수정한 경우)

세션이 열려 있는 동안 `config.yaml`이나 `roles/*.md`를 고치면 **자동으로 감지해서 알려줍니다.**

```
🔔 herdr 알림: 설정 변경 감지 — x1 역할, x2 모델. 'hctrl changes'로 확인하세요.

$ hctrl changes
x1: 역할 변경 (roles/x1.md, +12 -3)
  [a] 알리기  [r] 재시작  [s] 건너뛰기  [d] diff 보기 > r
x2: model sonnet → opus  (재시작 필요)
  [r] 재시작  [s] 나중에 > r
```

| 변경 | 처리 |
|---|---|
| 역할 / 상세 프롬프트 | 실행 중인 agent에게 **알리기** 또는 **재시작** 중 선택 |
| model / kind / args | **재시작 필요** |
| agent 추가 / 삭제 | 창 추가 / 확인 후 종료 |
| flow만 변경 | 다음 `hctrl run`부터 적용 (알림만) |
| 쉘 창, 탭 `cwd`/`worktree`(작업 위치), 소속 탭 변경 | 탭을 다시 배치해야 함. `[m] 옮기기`(UI 기본값)는 인수인계를 받은 뒤 탭을 새 위치에 다시 띄웁니다(아래 "작업 위치 바꾸기"). `[k] 확인`은 창을 옮기지 않고 알림만 지웁니다 |

변경 반영의 재시작(`[r]`)은 다음 순서로 진행됩니다.

1. 작업 중이면 끝날 때까지 기다립니다.
2. 기존 agent가 지금까지의 작업을 `handoff/x1.md`에 요약합니다.
3. 같은 창, 같은 이름으로 새 설정의 agent를 띄웁니다.
4. 새 agent에게 새 역할과 인수인계 파일을 전달합니다.

재시작하면 대화 맥락은 사라지지만, 인수인계 파일 덕분에 이어서 작업할 수 있습니다. 인수인계를 생략하려면 `[f]`(명령으로는 `--no-handoff`)를 고릅니다. orchestrator에게도 재시작 사실이 자동으로 전달됩니다.

opencode agent가 `blocked`여도 **열린 권한·질문이 확실히 없으면**(6초 동안 계속, 판단 기준은 [LLM 오류 자동 재개](#llm-오류-자동-재개-무인-모드와-관계없이-항상)의 멈춤 `blocked`) 재시작합니다. 이때 `/exit`는 창에 입력하고, 인수인계는 요청할 수 없어서 대화를 이어 가지 못하는 재시작은 `--no-handoff`가 필요합니다. 확실하지 않으면 승인 대기로 보고 거절합니다.

**직접 재시작 (skill·MCP를 바꿨을 때 등)**: `hctrl restart x1`은 기본으로 **같은 대화를 이어서** 다시 시작합니다(claude `--resume`, opencode `--session`). 설정·skill·MCP를 다시 불러오면서 지금까지의 대화가 그대로 남습니다. 이어 갈 대화를 찾지 못하면 인수인계 후 새로 시작합니다.

```bash
hctrl restart x1               # 같은 대화로 이어서 (기본)
hctrl restart x1 --fresh       # 인수인계 파일을 남기고 새 대화로
hctrl restart x1 --no-handoff  # 복구: 인수인계 없이 새 대화로 (기존 작업 기록 유지, LLM 오류·context 한도로 대화가 망가졌을 때)
hctrl restart --tab X          # 탭 X 전체 (작업 agent 먼저, orchestrator 마지막. orchestrator도 같이 다시 시작하면 작업 agent별 재시작 알림은 보내지 않고, orchestrator 재시작이 실패했을 때만 한 번에 묶어 보냅니다)
hctrl restart --tab X --reset  # 다른 주제로 새로 시작: 탭 X의 이전 히스토리 초기화 후 새 대화 (창·worktree·설정·prompt·LLM 원본 유지)
hctrl restart x1 --stop-holder # x1을 잡고 있는 작업(run/job)을 중단한 뒤 재시작
```

- **`agent 'x1' is locked by j0046`**: 작업(run/job)은 단계가 끝날 때까지 agent를 잠그므로 그동안은 재시작이 실패합니다. `--stop-holder`를 주면 그 작업을 `hctrl stop`처럼 중단하고(flow라면 **flow 전체**), 잠금이 풀리길 최대 10초 기다린 뒤 재시작합니다. 잠근 쪽이 다른 재시작·역할 알림·창 이동이면 중단하지 않고 거절합니다. agent 하나를 재시작할 때만 쓸 수 있고(`--tab`과 함께 못 씀), orchestrator는 자기 탭 안의 작업만 중단할 수 있습니다. `_hc` 탭 `[r]`이 이 잠금 때문에 실패하면 `[s] 작업 중단 후 재시작`이 나옵니다.

- **대화가 망가졌을 때**(LLM 오류, context 한도를 넘어 compact도 안 될 때): 같은 대화로 이어서 시작하면 같은 상태로 돌아가고, `--fresh`는 그 agent에게 인수인계를 쓰게 해서 역시 실패합니다. `--no-handoff`(`_hc` 탭 `[r]` → `[n]`)로 새 대화를 시작하세요. 이어 갈 대화를 불러오다 agent가 바로 종료되면 hctrl이 새 대화로 다시 시작하고 그렇게 알려 줍니다. 시작 직후 agent가 사라지면 "재시작 완료" 대신 실패로 알립니다.
- **창에서 직접 다시 띄운 agent**: agent를 종료하고 그 창에서 `opencode`/`claude`를 손으로 다시 실행하면 herdr는 그것을 이름 없는 agent로 봅니다. hctrl은 그 창의 같은 종류 agent에 이름을 다시 붙여(`send`·`ask`·`restart`·`up`·`status` 때) 원래 agent로 다룹니다. 단, **opencode 2.x**는 역할·권한이 대화에 저장돼 있어, hctrl이 그 agent에게 만든 대화에 붙은 경우(`opencode -s <id>`)만 이름을 다시 붙입니다. 그냥 `opencode`로 띄운 새 대화는 권한 제한이 없으므로 쓰지 않고 `확인 필요`로 알리며, `hctrl restart <agent>`가 그 창을 hctrl의 대화로 바꿉니다. orchestrator도 `hctrl restart <agent>`로 자기 탭 agent를 다시 시작할 수 있습니다(`hctrl up`은 사용자 전용).

설정에 오류가 있으면 반영하지 않고 오류만 알립니다.

### 탭당 창 개수 규칙

| 개수 | 배치 |
|---|---|
| 1 | 전체 화면 |
| 2 | 좌우 분할 |
| 3 (권장) | 왼쪽 큰 창 + 오른쪽 위/아래 |
| 4 (최대) | 2×2 격자 |
| 5 이상 | 남는 창은 자동으로 `X-2`, `X-3` … 탭으로 넘어감 |

orchestrator는 개수에 포함되며 항상 1번(큰 창) 자리에 옵니다. **쉘 창은 agent 탭에 넣지 않고 별도의 `X-build` 탭**에 모입니다(같은 규칙으로 4개씩, 넘치면 `X-build-2`). 표시 이름이 있으면 `<표시 이름>-build`입니다.

```
탭 X (위 예시)                    탭 X-build
┌──────────────┬─────────┐       ┌──────────────────────┐
│              │   x1    │       │                      │
│ orchestrator ├─────────┤       │        xbuild        │
│              │   x2    │       │                      │
└──────────────┴─────────┘       └──────────────────────┘
```

예전 배치(쉘 창이 agent 탭 안에 분할)로 떠 있는 세션은 다음 `hctrl up` 때 쉘 창이 `X-build` 탭으로 옮겨집니다. 그 창에서 명령이 실행 중이면 옮기지 않고, 끝난 뒤 다시 `hctrl up X`를 실행하라고 알려 줍니다.

## 3. 창 띄우기와 보기

```bash
hctrl up           # 설정된 모든 탭/창/agent 생성 (이미 있으면 건너뜀)
hctrl up X         # 탭 X만
hctrl status       # 탭별 agent 상태: idle / working / blocked / done / unknown
hctrl zoom x2      # x2 창만 크게 보기 (한 번 더 실행하면 분할 화면으로 복귀)
hctrl down X       # 탭 X의 agent와 창 닫기 (설정은 그대로, 다시 열기: hctrl tab reopen X)
hctrl tab rename X login   # 탭 ID 변경 (창과 agent는 그대로)
```

### 탭 끝내기: 잠시 닫기 / 탭 종료 / 탭 설정 삭제

| | 창·agent | hctrl 세션 산출물 (작업 폴더 `work/<탭>/`, 인수인계, 실행 기록, brief, 대화 기록) | 탭 설정 · prompt(역할 상세) | 다시 열면 |
|---|---|---|---|---|
| 잠시 닫기 `hctrl down X` | 닫음 | 남김 | 남김 | 이전 대화 이어서 |
| **탭 종료** `hctrl tab end X` | 닫음 | **지움** | 남김 (`closed: true`) | 같은 구성으로 새 세션 |
| 탭 설정 삭제 `hctrl tab delete X` | 닫음 | 남김 | 탭과 그 flow를 config에서 삭제 (prompt 파일은 남음) | — |

- **탭 종료**는 그 탭의 hctrl 세션을 끝내는 것입니다. 지우기 전에 지울 산출물과 남는 것을 보여 주고 확인합니다. 종료된 탭은 `hctrl up`과 변경 감시에서 빠지고(알림 없음, 다시 생기지 않음), `hctrl tab reopen X`로 새로 시작합니다.
- **worktree 폴더는 기준 브랜치(`worktree.base`, 없으면 만들 때의 브랜치)에 모두 병합됐을 때만** 정리합니다(병합된 브랜치도 삭제). 커밋 안 된 파일이나 병합 안 된 커밋이 있으면(squash·rebase 병합도 인정) 목록을 보여 주고 worktree는 남깁니다. 그래도 지우려면 `--force-worktree` (브랜치는 남김).
- claude·opencode의 **LLM 대화 원본은 어떤 경우에도 지우지 않습니다**(`claude --resume`, `opencode session list`로 찾을 수 있습니다). hctrl이 지우는 "대화 기록"은 어느 agent가 어느 대화였는지 적은 hctrl의 메모뿐입니다.
- 설정 화면에서는 탭 화면 맨 위 **실행 제어** 카드의 [↻ 재시작 ▾] / [■ 탭 종료 ▾] / [🗑 탭 설정 삭제]로 같은 일을 합니다. 종료된 탭은 왼쪽 메뉴 **종료된 탭** 묶음에 있고, [▶ 다시 시작]으로 엽니다.

### _hc 탭 메뉴 (대상 탭)

`_hc` 탭 맨 위에는 지금 고른 **대상 탭**이 항상 보입니다. 첫 줄 끝에는 지금 실행 중인 hctrl 버전이 보입니다(새 버전이 설치되어 다시 실행되면 새 버전으로 바뀝니다). 키는 그 탭에만 적용되고, worktree 탭(별도 workspace)도 여기서 고릅니다. 표시 이름이 ID와 다른 탭은 메뉴에 `표시 이름 (ID)`(예: `로그인 작업 (login)`)로 보이며, 명령에는 ID를 씁니다.

```
대상: ◀ [2/3] login ▶  ● 실행 중 · worktree feat/login · 변경 1건  ·  hctrl v2.21.2
[Tab] 대상 탭 바꾸기  [s] 설정  [c] 변경 반영  [t] 상태  [p] 질문
[r] 재시작  [x] 탭 종료  [o] 탭 열기  [D] 탭 설정 삭제  [?] 도움말
```

- `[Tab]`, `←`/`→`, 숫자 키로 대상을 바꿉니다(`0` = 전체). `[?]`를 누르면 키 설명이 나옵니다.
- `[r]`은 `재시작: [a] 탭 'X' 전체  [1] dev-team-orch  [2] coder4 …`처럼 목록이 나오면 `[a]` 탭 전체 또는 번호(agent 이름은 입력하지 않습니다)로 고릅니다. agent가 9개 이하면 키 하나, 10개 이상이면 번호를 치고 Enter입니다. 이어서 `[c]` 같은 대화로 이어서 / `[f]` 새 대화(인수인계) / `[n]` 새 대화 — 복구(인수인계 없이, 작업 기록 유지 · 대화가 망가졌을 때) / `[t]` 다른 주제로 새로 시작(탭 전체만: 이전 히스토리 초기화 후 새 대화) 중에서 고릅니다.
- LLM 오류로 재시도를 기다리는 agent는 그 창 이름이 `hctrl:coder4 ⏳ LLM 재시도 42초 후 (3/10)`(Claude Code 자체 재시도는 `Claude 자체 재시도`)로 바뀌고, 이 헤더 아래에 `⏳ 탭/agent  LLM 재시도 42초 후 (3/10) · 오류 문구` 줄이 생깁니다. `hctrl status`의 해당 agent 줄에도 같은 문구가 붙습니다. 표시만 하며 재시도 간격·횟수는 그대로입니다. 연속 오류의 첫 대기에만 알림이 한 번 옵니다. Claude Code 자체 재시도 표시는 진행 신호 샘플링 주기(`HC_PROGRESS_S`, 기본 30초)로 갱신됩니다.
- `[x]`는 1) 잠시 닫기 / 2) 탭 종료 중에서 고릅니다. 탭 설정 삭제는 실수로 누르지 않도록 대문자 `[D]`입니다.

## 4. 파이프라인 정의와 실행

같은 `config.yaml`에 `flows`를 추가합니다.

```yaml
flows:
  x-pipeline:
    steps:
      - agent: x1
        prompt: "기능 X 구현. 결과 요약을 {out} 에 써줘"
      - agent: x2
        prompt: "{prev} 를 읽고 테스트 추가. 요약은 {out}"
      - shell: xbuild
        run: "npm run build"
        on_fail: continue      # 실패해도 다음 단계로 (stop이면 중단)
        max_retries: 0         # 실패 시 같은 단계 재시도 횟수
      - agent: x1
        prompt: "빌드 로그 {prev} 를 검토하고 문제 있으면 수정"
        timeout: 1800s
```

| 치환자 | 의미 |
|---|---|
| `{out}` | 이번 단계 결과 파일 경로 (`.herdr-flow/runs/<run-id>/step-N.md`, 쉘은 `.log`) |
| `{prev}` | 직전 단계 결과 파일 경로 |
| `{feedback}` | (loop) 마지막으로 FAIL을 낸 결과 파일 경로 |
| `{round}` | (loop) 지금 회차 |
| `{junit}` | (loop의 shell 단계) hctrl이 정하는 JUnit XML 경로 |

| 설정 키 | 위치 | 의미 |
|---|---|---|
| `tab` | flow | 이 flow가 속한 탭 |
| `rounds` | flow | (loop) 최대 회차, 첫 실행 포함. 기본 3, 최대 10 |
| `fail_to` | 단계 | 이 단계를 판정 단계로 만듭니다. FAIL이면 그 agent의 단계로 되돌아갑니다 |
| `on_fail`, `max_retries`, `timeout` | 단계 | 실패 시 계속/중단, 재시도 횟수, 시간 제한 |

실행은 다음과 같이 합니다.

```bash
hctrl run x-pipeline
```

```
[1/4] x1 (claude)    ▶ 작업 중...  ✔ 완료  step-1.md
[2/4] x2 (opencode)  ▶ 작업 중...  ✔ 완료  step-2.md
[3/4] xbuild (bash)  ▶ npm run build  ✘ exit 1  step-3.log
[4/4] x1 (claude)    ▶ 작업 중...  ✔ 완료  step-4.md
```

- 실행 중에도 각 창에서 agent가 일하는 모습을 볼 수 있습니다.
- **직접 입력은 해당 agent가 잠겨 있지 않을 때만** 하세요. `hctrl status`에 "잠금: run 0042 사용 중"으로 표시됩니다. 실행 중에 직접 입력하면 완료 판단이 틀어질 수 있습니다.
- agent가 `done`이 돼도 결과 파일(`{out}`)을 쓰지 않았으면 그 단계는 실패로 처리됩니다.
- 서로 다른 탭의 flow는 동시에 실행할 수 있습니다. 예: `hctrl run x-pipeline`와 `hctrl run y-pipeline`
- orchestrator가 있는 탭에서는 orchestrator 창에 "x-pipeline 돌리고 결과 검토해줘"라고 말로 시켜도 됩니다. orchestrator는 내부적으로 `hctrl run --detach`와 `hctrl wait <run-id>`를 사용합니다.

## 4.1 A / B 실행 구분

**어떤 명령으로 시작하느냐**로 나뉩니다.

| | A. 정해진 순서 | B. orchestrator 지휘 |
|---|---|---|
| 시작 | `hctrl run <flow>` | `hctrl ask <tab> "<지시>"` 또는 orchestrator 창에 직접 입력 |
| 동작 | YAML 순서대로 기계적으로 실행 | orchestrator가 판단해서 flow를 돌리거나 agent에게 직접 지시, 결과 검토와 재시도까지 |
| 적합한 일 | 빌드 → 검토 같은 반복 작업 | "X 기능 완성해줘"처럼 판단이 필요한 일 |
| 조건 | 항상 가능 | 탭에 orchestrator가 있어야 함 (`none`이면 오류) |

```bash
hctrl run x-pipeline               # A
hctrl ask X "로그인 기능 완성하고 빌드까지 통과시켜줘"   # B
```

orchestrator가 있는 탭에서 `hctrl run`을 써도 됩니다. 이때 orchestrator는 개입하지 않습니다.

### agent 하나에 직접 지시 / 중단

```bash
hctrl send x1 "로그인 버튼 스타일 수정"           # 잠금 확인 후 지시하고, 끝날 때까지 대기
hctrl send x1 "..." --detach                     # 바로 job-id 반환 (orchestrator가 주로 사용)
hctrl wait <job-id>
hctrl stop <run-id|job-id>                       # 실행 중인 flow나 지시 중단
```

orchestrator에는 상한(`limits`)이 걸립니다. 사용자의 지시 한 번(`hctrl ask` 또는 orchestrator 창에 직접 입력한 새 메시지)마다 지시할 수 있는 횟수와 시간이 정해져 있고, 넘으면 `hctrl`이 멈추고 알려줍니다. 시간 상한(`max_minutes_per_ask`)은 orchestrator 자신이 쓴 시간만 셉니다. orchestrator가 `hctrl send/run`으로 맡긴 작업이 실행 중인 동안(작업 agent를 기다리는 시간)은 빠집니다. orchestrator가 아무것도 하지 않고 쉬는 시간(idle·done)도 빠집니다(hc 탭이 실행 중일 때 기록하며, hc 탭이 없으면 빠지지 않습니다). 120분·20회를 넘는 긴 반복(/loop)은 무인 구간(`/hctrl:auto`, `hctrl auto on`)으로 돌리면 구간 예산이 적용됩니다. 새 지시를 입력하면 상한이 다시 시작됩니다. 직접 입력은 orchestrator의 대화 기록에서 확인합니다(claude는 대화 기록 파일, opencode는 opencode DB `~/.local/share/opencode/opencode.db`를 읽기 전용으로). `[hctrl]`로 시작하는 hctrl의 알림이나 도구 결과로는 초기화되지 않으므로 LLM이 이 상한을 무시할 수 없습니다. opencode는 플러그인(예: oh-my-opencode의 반복 실행)이 표시 없이 사용자 메시지를 넣을 수 있어서, `[`나 `<`로 시작하는 메시지는 직접 입력으로 보지 않습니다. 그런 메시지로 시작하는 지시라면 `hctrl ask`를 쓰세요.

## 4.2 loop: 통과할 때까지 자동 반복

판정 단계가 FAIL이면 앞의 agent로 되돌아가 다시 하는 flow입니다. 예: 구현 → 테스트, 실패하면 다시 구현. 개발이 아닌 일(작성 → 검토)에도 씁니다.

**말로 시키기**: orchestrator 창에 "loop로 해줘"라고 하면 됩니다. loop가 없는 탭이면 orchestrator가 초안을 보여 주고 동의를 받은 뒤 만듭니다.

**명령으로 하기**

```bash
hctrl loop X                          # 탭 X의 loop 실행 (여러 개면 --flow 이름)
hctrl loop add X --steps x1,x2 --judge x2 --fail-to x1        # loop 만들기
hctrl loop add X --steps x1 --judge xbuild --fail-to x1 --run "python -m pytest --junitxml={junit}"
hctrl loop X --continue "세션 만료부터 고쳐"   # 회차를 다 쓴 loop를 의견과 함께 더 돌리기
hctrl loop review X on                 # 마지막에 orchestrator 검토 켜기/끄기 (off)
```

- 시작하기 전에 `.herdr-flow/work/<탭>/task.md`에 `## 완료 기준`이 있어야 합니다(worktree 탭이면 그 worktree 아래). 판정자는 이것을 기준으로 봅니다. 직접 써도 되고 아래 `hctrl task`로 써도 됩니다.
- `loop add`는 터미널에서 빠진 것을 번호로 묻고 초안을 보여 줍니다. 터미널이 아니면 `--steps`, `--judge`, `--fail-to`(쉘 판정이면 `--run`도)를 모두 줘야 합니다. `config.yaml`을 새로 쓰므로 직접 적어 둔 주석은 사라집니다. 만든 지시문은 고쳐 써도 됩니다.
- **판정**: agent는 결과 파일 마지막 줄에 `판정: PASS` 또는 `판정: FAIL`을 씁니다(안내는 hctrl이 지시에 붙입니다). 줄이 없으면 한 번 더 묻고, 그래도 없으면 FAIL입니다. 쉘은 exit code로 판정합니다.
- **기준선**: 쉘 판정이면 시작할 때 명령을 한 번 실행해 둡니다. 원래 실패하던 테스트가 있으면, 명령에 `{junit}`을 넣은 경우에만 "새로 생긴 실패"를 가려 판정합니다. 수집 오류가 있거나 실패 목록을 읽을 수 없으면 시작하지 않고 알려 줍니다.
- agent가 `결정 필요:`를 쓰면 질문으로 멈춥니다. `hctrl answer`로 답합니다.
- **동시 실행**: 한 탭에서는 loop가 도는 동안 그 탭의 `send`/`run`을 거부합니다. 다른 탭은 동시에 돌 수 있지만 작업 폴더가 겹치면 확인을 묻습니다(`--same-folder`). 겹치지 않게 하려면 `worktree`를 쓰세요.
- 끝나면 `.herdr-flow/runs/<run-id>/summary.md`에 종료 사유와 회차별 판정이 남습니다. 진행 상황은 `hctrl status`에 `2/3회차 · 지난 판정: x2 FAIL · 지금: x1 진행 중`처럼 보입니다.
- loop 전체가 orchestrator의 지시 1회로 셉니다.

### orchestrator 검토

loop의 **마지막** 단계를 그 탭의 orchestrator 판정으로 두면, orchestrator가 바뀐 내용을 직접 읽고 통과시킵니다.

- orchestrator가 있는 탭에 새로 만드는 loop(`hctrl loop add`, `hctrl init`, 화면의 [+ loop 추가])에는 기본으로 들어갑니다. 빼려면 `--no-review`(화면은 체크 해제). `rounds`를 적지 않았으면 5가 됩니다. 이미 있는 loop는 바뀌지 않습니다.
- 있는 loop는 `hctrl loop review <탭> [--flow 이름] on|off`나 flow 화면의 **orchestrator 검토** 체크로 바꿉니다. 켜는 것은 orchestrator도 할 수 있지만 **끄는 것은 사용자만** 합니다.
- 화면에서 테스트 명령을 등록할 때 **agent 판정도 유지**를 켜면 명령이 먼저 판정하고 agent가 이어서 판정합니다. 검토가 있는 loop의 agent 판정 지시가 hctrl이 만든 문장이 아니면(`debug-team`, `review-team` 등) 기본으로 켜지고, `dev-team`처럼 테스트 작성 지시로 바꿀 수 있으면 꺼집니다.
- 이전 버전의 hctrl은 orchestrator 단계가 있는 `config.yaml`을 오류로 거부합니다. 같은 프로젝트를 함께 쓰는 PC는 모두 업데이트하세요.

```yaml
flows:
  dev-loop:
    tab: dev
    rounds: 5
    steps:
      - { agent: coder, prompt: "구현" }
      - { agent: tester, fail_to: coder, prompt: "테스트" }
      - { agent: dev-orch, fail_to: coder, prompt: "완료 기준과 범위 밖 변경을 검토" }   # 마지막, 하나만
```

```bash
hctrl diff r0007                       # loop 시작 뒤의 변경 목록 (안 본 것 먼저)
hctrl diff r0007 src/a.py --page 2     # 한 파일의 본문. --since-last: 지난 검토 뒤의 차이
hctrl verdict r0007 pass
hctrl verdict r0007 fail '빈 입력에서 죽습니다' --to tester   # --to: 되돌아갈 작업 agent (기본 fail_to)
```

- 검토를 기다리는 동안 orchestrator의 `hctrl wait`는 안내를 내고 **exit 4**로 끝납니다. orchestrator가 쉬면 hctrl이 안내를 보내고, 3번 다시 보내도 답이 없으면 run은 `blocked`가 되어 사용자에게 넘어옵니다(`hctrl verdict` 뒤 `hctrl resume`). 사용자는 언제든 `verdict`로 직접 판정할 수 있습니다.
- orchestrator는 **안 읽은 변경이 있으면 pass할 수 없습니다**. 바이너리(NUL이 든 파일. 소스·설정·문서 확장자, `Dockerfile`·`Makefile` 같은 이름, `#!` 스크립트는 NUL이 있어도 읽어야 함), 모드·이름만 바뀐 파일, lock 파일과 도구 상태 폴더(`.omc/`, `.omo/`: 그 안의 파일은 읽지 않고 지나갈 수 있음) 같은 제외 대상(`unattended_policy.review_ignore`로 추가)은 목록에 나온 것으로 봅니다. gitignore된 파일은 보이지 않고, git 저장소가 아니면 열람 검사를 하지 않습니다.
- orchestrator는 이런 loop를 `--detach`로 시작합니다. 검토는 저장소 하나만 지원합니다.
- 이 config는 이전 버전의 hctrl이 거부합니다.

### 작업 적기: `hctrl task`

```bash
hctrl task X --goal 'status에 회차 표시' --done 'pytest 통과' --scope 'status 출력만'
hctrl task X --add --done 'ruff 통과' --note '문구는 그대로'   # 기존 절에 덧붙이기
hctrl task X                                              # 내용, 경로, 승인 상태
hctrl task X --stdin < task.md                            # markdown 그대로 저장 (`완료 기준` 필요)
```

- `--goal`(한 번)과 `--done`이 필수이고 `--scope`, `--done`, `--ref <경로>`, `--decision`, `--rejected`, `--note`는 여러 번 쓸 수 있습니다. 값은 모두 목록 항목(`- `)이 되고 줄바꿈은 공백이 됩니다. 값은 작은따옴표로 감싸세요(큰따옴표 안의 `$`는 셸이 펼칩니다).
- `--add` 없이 쓰면 파일을 **덮어씁니다.** `--add`는 직접 고친 내용을 그대로 두고 절 끝에만 더합니다. 파일은 16,000바이트까지이고, 긴 내용은 문서로 써서 `--ref`로 연결합니다.
- 사용자와 그 탭의 orchestrator만 쓸 수 있고(`--stdin`은 사용자와 claude·opencode orchestrator), 그 탭의 loop가 도는 동안에는 바꿀 수 없습니다. 탭의 loop flow마다 경로가 다르면 `--flow <이름>`을 붙입니다.

## 5. 멈췄을 때

| 상황 | 동작 | 대응 |
|---|---|---|
| agent가 승인을 요청함 (`blocked`) | 실행과 agent 잠금을 **유지한 채 기다리고**, herdr 알림(누가 무엇을 기다리는지)을 한 번 보냄. `hctrl wait`는 `승인 대기(사용자 처리 필요)`를 보여 주고 계속 기다림 | 해당 창에서 직접 처리하면 그대로 이어짐. 단계 시간 제한을 넘기면 `timeout`(그 뒤 처리하고 `hctrl resume <run-id>`) |
| opencode agent가 `blocked`인데 화면에 대화상자가 없음 (`hctrl status`: `blocked (멈춤: 열린 요청 없음)`) | 승인 대기가 아니라 멈춘 상태로 보고 hctrl이 창 입력으로 자동 재개(최대 3회). 안 풀리면 `failed` | 창에서 아무 글자나 입력하거나 `hctrl restart <agent>` |
| 쉘 명령 실패 | `on_fail` 설정에 따라 계속하거나 중단 | 로그 확인 후 `hctrl resume <run-id>` |
| 시간 초과 | 실행이 멈춤. 프롬프트를 자동으로 재전송하지 **않음** | `hctrl status`로 상태 확인 |
| 중단하고 싶을 때 | `hctrl stop <run-id>` (agent에게 중단 신호, 잠금 해제. opencode는 Esc 두 번이 필요해 두 번 보내고, 2.x가 입력창에 되돌린 hctrl의 지시는 지웁니다. 사용자가 쓴 글은 남깁니다) | 필요하면 `hctrl resume <run-id>` |
| 실행 프로세스가 죽음 (재부팅, 강제 종료. `hctrl status`: `중단됨(실행 프로세스 없음)`) | 지시를 자동으로 다시 보내지 않음 | `hctrl resume <run-id>`: agent가 끝나기를 기다려 결과 파일이 있으면 성공. 없으면 `failed`이고, 같은 지시를 다시 보내려면 `--resend` |
| orchestrator 상한 도달 | 추가 지시를 거부하고 알림 | 확인 후 orchestrator 창에 새 지시를 입력하거나 `hctrl ask`로 다시 지시 |
| agent가 질문함 (`question`) | 실행은 살아서 답을 기다림, 알림. 무인 모드가 켜져 있으면 orchestrator가 먼저 처리하고, 시간 안에 못 하면 사용자에게 넘어감 | `hctrl pending`으로 보고 `hctrl answer <qid> ...` ([6장](#6-무인-모드-unattended)) |

실행 기록은 `.herdr-flow/runs/<run-id>/`에 단계별 결과 파일과 `run.json`으로 남습니다.

## 5.1 위험한 명령: 거절과 보류

agent를 켜 두고 자리를 비워도 되도록, hctrl은 위험한 도구 호출을 **실행 전에** 판정합니다. 무인 모드와 상관없이, orchestrator가 없는 탭에서도 동작합니다. 승인 창을 띄워 기다리지 않고, 거절한 이유를 agent에게 알려 다른 일을 계속하게 합니다. 사람이 처리해야 하는 일은 **보류 목록**에 남습니다.

| 판정 | 대상 | 그 뒤 |
|---|---|---|
| 실행 | 위험하지 않은 명령. 작업 폴더 안에서 git으로 되돌릴 수 있는 삭제(커밋 안 된 수정이 없는 추적 파일), 다시 만들 수 있는 폴더(`node_modules`, `build`, `dist`, `__pycache__`, `.venv`, `target` 등) 삭제. **요청에서 명시한** push·배포 | 다시 묻지 않습니다. 그 밖의 승인은 agent의 `permission`대로입니다 |
| 거절 (안내만) | `.env` 읽기(`.env.example`·`.env.sample`·`.env.template`은 허용. 배포를 위해 [불러오기](#배포할-때-env-불러오기)는 읽기가 아닙니다), hctrl·claude 설정과 상태 파일 고치기, `herdr` 직접 호출, 대상을 확정할 수 없는 삭제(와일드카드·변수·`cd` 뒤 상대 경로·`find -delete` 등), 작업 agent가 있는 탭의 orchestrator가 실행한 위험 명령 | 이유와 대안을 agent에게 알려 줍니다. 목록에 남지 않습니다 |
| 거절 + 보류 | 명시하지 않은 push·배포, 강제 push, 원격 브랜치·태그 삭제, `git reset --hard`, `git clean`, `git stash drop`/`clear`, `git branch -D`, 수정이 있는 파일의 `git restore`/`checkout`, `git worktree remove --force`, 되돌릴 수 없는 삭제(추적하지 않거나 수정한 파일, 작업 폴더 밖), 뜻을 해석할 수 없는데 위험한 낱말이 있는 명령 | 보류 목록에 적고 알림을 한 번 보냅니다. 강제 push처럼 명시해도 보류되는 것이 있습니다 |

`unattended_policy.deny`에 걸리는 push·배포는 명시해도 보류합니다.

### claude의 readonly orchestrator

claude orchestrator(`readonly`, 기본값)는 승인 창을 기다리지 않습니다. 무인 모드와 상관없습니다. claude의 `auto` 모드로 시작하고, hctrl의 훅이 모든 도구 호출(하위 agent 포함)을 먼저 봅니다.

- **그냥 실행**: 읽기 명령(파일 목록·검색·내용, `git` 조회), `hctrl` 명령, 파일 읽기, 자기 인수인계 파일 쓰기. `Monitor` 도구의 명령도 같은 규칙입니다.
- **거절(안내만)**: 그 밖의 파일 쓰기, 쓰거나 다른 프로그램을 실행하는 셸 명령(`>`, `sed -i`, `find -exec`, `npm test` 등), 계획 모드·worktree 도구. `hctrl send`로 작업 agent에게 맡기라고 알려 줍니다. 보류 목록에는 적지 않습니다.
- **claude가 판단**: 웹 검색·웹 페이지 읽기, MCP 도구, 스킬, 하위 agent. claude `auto` 모드의 분류기가 정하고, 그래도 확인창이 뜨려 하면 hctrl이 거절합니다.
- **사람에게 남는 것**: `hctrl auto on`의 확인창(`/hctrl:auto`)과 orchestrator의 질문. `hctrl auto on`은 다른 명령 없이 `hctrl auto on …` 한 줄이어야 합니다.
- `hctrl` 명령의 하위 명령과 인자에는 변수·`{}`·와일드카드를 쓸 수 없습니다.
- 판정기가 고장 나거나(설정 파일 문법 오류 포함) 50초를 넘기면 orchestrator의 **모든 도구**가 막힙니다. 원인을 고치면 다시 동작합니다.
- `auto` 모드를 못 쓰는 환경(모델, `disableAutoMode` 설정)에서는 claude가 manual 모드로 시작합니다. 멈추지는 않지만 웹·MCP 등은 모두 거절됩니다.
- 직접 승인하며 쓰려면 `permission: ask`로 바꾸세요.
- 업데이트 뒤 orchestrator를 한 번 재시작(`hctrl changes`)해야 적용됩니다.

한계:

- **셸과 파일 도구가 아닌 도구의 바깥 작업은 막지 않습니다.** 메일 전송이나 DB를 지우는 MCP 도구는 claude 분류기가 허용하면 실행됩니다. 분류기는 방어선이 아닙니다.
- `hctrl`로 시작하는 부분은 묻지 않으므로 `hctrl status > 파일` 같은 리다이렉션은 막지 못합니다.
- 훅을 끄는 claude 설정에서는 파일 쓰기가 확인창에서 멈추고, 셸 명령은 claude 분류기만 판단합니다.

### opencode 2.x의 readonly orchestrator

opencode 2.x의 orchestrator(`readonly`, 기본값)는 승인 창을 기다리지 않습니다. 무인 모드와 상관없습니다.

- **그냥 실행**: 읽기 명령(파일 목록·검색·내용, `git` 조회), `hctrl` 명령, 파일 읽기, 자기 인수인계 파일 쓰기. `cd 폴더 && git status`, `git diff | head`, `2>/dev/null`처럼 섞어 써도 됩니다.
- **거절(안내만)**: 파일 수정, 쓰거나 다른 프로그램을 실행하는 형태(`>`, `sed -i`, `find -exec`, `npm test` 등), `webfetch` 같은 그 밖의 요청. `hctrl send`로 작업 agent에게 맡기라고 알려 줍니다. 보류 목록에는 적지 않습니다.
- **확인창**: `hctrl auto on`. 다른 명령과 한 번에 실행하면 거절하고 따로 실행하라고 합니다.
- 직접 승인하며 쓰려면 `permission: ask`로 바꾸세요.
- `hctrl`로 시작하는 부분은 묻지 않으므로 `hctrl status > 파일` 같은 리다이렉션은 막지 못합니다.
- 업데이트 뒤 orchestrator를 한 번 재시작(`hctrl changes`)해야 적용됩니다.

### orchestrator 창에서 답하기

claude·opencode·agy orchestrator 탭에서는 작업 agent의 질문과 승인 요청을 orchestrator 창에서 답할 수 있습니다. 목록은 hctrl이 창에 보여 주고, 사용자가 친 답을 hctrl이 모델을 거치지 않고 전달합니다. 메시지 전체가 아래 형식일 때만 답으로 봅니다.

| 창에 쓰는 글 | 하는 일 |
|---|---|
| `q0012 1번` / `q0012 2번: 이유` | 승인·선택 (2번 거절에는 이유를 붙일 수 있음) |
| `q0012 1+3번`, `q0012 1번 3번` | 여러 개 고르기, 질문 여러 개 |
| `q0012: 답` | 글로 답하는 질문 |
| `q0012 1번, q0013 2번` | 여러 건 |
| `1번` | 목록이 방금 보였고 요청이 하나일 때 |
| `h0001 실행` / `h0001 버리기` / `보류` | 보류한 명령 처리, 목록 보기 |

- **되는 범위**: claude·opencode(1.x·2.x)·agy orchestrator + claude·opencode(1.x·2.x)·agy 작업 agent. agent 창에서 직접 답하는 것은 어디서나 됩니다.
- **agy 작업 agent**: 무인 모드가 꺼져 있을 때 셸·파일 승인 창과 선택 질문이 올라옵니다(무인 모드의 agy 처리는 그대로입니다). agy 화면은 긴 명령을 줄 바꿈해 원문과 구별되지 않으므로, hctrl이 `--add-dir` 폴더의 hook(`PreToolUse`·`PostToolUse`)으로 원문을 받아 화면의 창과 맞을 때만 올립니다. 계속 허용하는 선택지는 내지 않습니다. 원문을 모두 보일 수 없는 긴 명령, 모르는 형태의 창, 폴더 신뢰 화면은 "그 창에서 답해 주세요"로 알립니다. 긴 파일 내용은 경로와 함께 내용이 보이지 않는다고 적습니다. 직접 입력(write-in) 답은 agy 창에서 하세요. 거절 이유를 넣지 못하면 거절만 전달하고 그렇다고 알립니다.
- **opencode orchestrator**: hctrl이 TUI plugin을 함께 띄웁니다. 답 형식의 글은 Enter 때 plugin이 가져가 모델에 가지 않고, 목록과 결과는 모델 호출 없이 창에 보입니다. 2.x는 `cli.json`의 plugin을 함께 불러옵니다(시작할 때 읽으므로 바꾸면 재시작해야 반영됩니다). `cli.json`을 읽을 수 없거나 모르는 형태이거나, `OPENCODE_TUI_CONFIG`(1.x)·`OPENCODE_CLI_CONFIG_CONTENT`(2.x)를 직접 쓰고 있으면 창구를 켜지 않고 각 창에서 답합니다.
- **opencode orchestrator의 한계**: 긴 붙여넣기(`[Pasted ~N lines]`)는 답으로도 push·배포 허락으로도 보지 않으니 짧게 쓰세요. 제출 키를 Enter가 아닌 것으로 바꾸면 답을 가져가지 못합니다. herdr가 pane을 복원하면 `hctrl restart <orchestrator>` 전까지 창구가 꺼집니다. `oh-my-openagent`처럼 TUI를 바꾸는 다른 plugin과의 조합은 확인하지 못했습니다. opencode 2.x의 push·배포 허락은 창에 직접 친 글만 근거로 씁니다.
- **agy orchestrator**: hctrl이 agy를 `--no-server`로 띄우고 hook만 든 폴더를 `--add-dir`로 더합니다(전역 설정은 바꾸지 않습니다). 답은 모델 호출 없이 전달하고 결과를 `⚠` 줄로 보여 줍니다. 이 pane의 agy에서 직접 친 글만 받고, `agy -p --conversation`처럼 밖에서 넣은 글은 답으로도 push·배포 허락으로도 보지 않습니다. 창을 띄운 뒤 첫 글(시작 안내)이 전송돼야 창구가 켜집니다. agy의 설문 팝업(`How's the CLI experience…`)이 알림을 가로막으면 hctrl이 `0`(Skip)으로 닫습니다. orchestrator의 작업 폴더는 agy가 신뢰한 폴더여야 합니다(처음 보는 폴더는 agy가 묻습니다).
- 무인 모드가 꺼져 있으면 orchestrator는 답하지 않고 전달만 합니다.
- 되돌릴 수 없거나 판정할 수 없는 보류 명령은 `h0001 실행`을 한 번 더 받습니다.
- 무인 작업 시작 승인, 역할 제안 승인, 사용자에게 넘어온 검토, 적용 대기 설정의 재시작도 orchestrator가 그 명령을 실행하면 `q…` 요청으로 올라옵니다. 역할 편집, 검토 끄기, `up`·`down`·`tab`은 터미널이나 UI에서 합니다.
- **업데이트 뒤**: orchestrator와 작업 agent를 한 번 재시작해야 합니다(`hctrl changes`). 그 전에는 지금처럼 각 창에서 답합니다.

### 보류 목록: `hctrl hold`

```bash
hctrl hold                  # 열린 목록 (--all: 처리한 것까지)
hctrl hold show h0001       # 명령 전문, 폴더, 브랜치/HEAD, 이유
hctrl hold run h0001        # 확인하고 그 폴더에서 hctrl이 직접 실행 (--yes: 확인 생략)
hctrl hold drop h0001       # 버리기
```

`run`·`drop`은 **사용자만** 할 수 있습니다(agent·orchestrator는 거부). claude orchestrator 탭에서는 터미널 대신 [orchestrator 창에서](#orchestrator-창에서-답하기) `h0001 실행`이라고 답해도 됩니다. 기록한 뒤 브랜치·HEAD가 바뀌었거나 실행 폴더를 확인하지 못한 항목은 경고를 보여 주고 `--yes`만으로는 실행하지 않습니다. 같은 명령을 다시 시도하면 새 항목 없이 횟수만 늘어납니다. 열린 개수는 `hctrl status`, `hctrl wait` 결과, 설정 화면의 탭 배지에 보입니다.

### push·배포를 명시하는 말

hctrl은 **사용자가 직접 친 글 가운데 push·배포를 언급한 마지막 글**을 읽어 시켰는지 판단합니다. 시켰으면 다시 묻지 않고 **2시간** 동안 유효합니다(성공해도 유지). 거두려면 `멈춰`·`취소`·`하지 마`·`stop` 같은 말을 쓰거나 Esc로 턴을 중단합니다. 언급 없는 글은 허락을 바꾸지 않습니다. `작업은 하지 마`처럼 push와 무관한 부정도 취소로 봅니다. 허락은 말한 탭에만 적용됩니다.

| 인정 | 인정하지 않음 (보류) |
|---|---|
| `commit하고 push까지 해줘` | `push 판정 기능 구현해줘` (낱말이 명사로 쓰임) |
| `테스트 통과하면 push 해줘` | `push 했어?`, `push할까?` (질문) |
| `commit and push it` | `push는 하지 마`, `don't push yet` (부정) |
| `release까지 진행해줘`, `배포해줘` (배포) | `commit까지만 해줘` (대상 낱말 없음) |
| `push 해줄래?` (부탁) | 백틱·코드 블록·붙여 넣은 글 안의 `push` |

- push 요청으로 배포까지 되지는 않습니다. push라는 말은 `git push`와, 이름에 `push`가 든 배포 명령(`docker push`, `gem push` 등)만 허용합니다. 그 밖의 배포는 배포·release라고 해야 합니다.
- **orchestrator가 있는 탭**: orchestrator 창에 친 글, `hctrl ask`, 그 agent에게 직접 보낸 `hctrl send`를 봅니다. orchestrator가 전한 말은 근거가 아닙니다.
- **orchestrator가 없는 탭**: 그 작업 agent와의 대화와 `hctrl send`를 봅니다.
- 규칙에 없는 표현은 보류됩니다. `hctrl hold run`으로 처리하거나 위처럼 다시 말하세요.

### 배포 명령 더하기: `deploy_commands`

`npm publish`, `yarn publish`, `pnpm publish`, `release-it`, `semantic-release`, `docker push`, `docker compose push`, `gh release create`/`upload`/`edit`/`delete`, `twine upload`, `cargo publish`, `gem push`는 이미 배포로 봅니다. 사내 명령은 `config.yaml` 최상위(또는 설정 화면의 프로젝트 → 배포 명령)에 적습니다. 명령 앞 낱말이 같으면 일치합니다.

```yaml
deploy_commands: ["make deploy", "./scripts/release.sh"]
```

`release-it`·`semantic-release`는 `yarn`/`npx`/`pnpm`/`pnpm exec`/`npm exec`/`yarn run` 뒤에 붙여도 배포로 봅니다. `--release-version`, `--changelog`, `--dry-run`, `--help`, `--version`처럼 알려 주기만 하는 실행은 시키지 않아도 보류하지 않습니다(`npm exec`는 `--` 뒤에 적은 것만 인정). `npm run release`·`yarn release` 같은 프로젝트 스크립트는 안을 들여다보지 않으므로 `deploy_commands`에 적으세요.

### 배포할 때 `.env` 불러오기

`.env`의 값을 **보는 것**은 거절하지만, 시킨 push·배포를 위해 환경 변수로 **불러오는 것**은 허용합니다 (2026-12-30 변경: 시킨 release를 agent가 `.env` 거절 때문에 끝내지 못했고, 보류 목록에도 남지 않아 사용자가 직접 입력해야 했습니다).

```bash
set -a && . ./.env && set +a && yarn release-it --ci
```

- 같은 줄에는 `set -a`/`set +a`/`set -o allexport`, 작업 폴더 안으로의 `cd`, 작업 폴더 안 `.env`의 `source`/`.`, push·배포 명령만 있어야 합니다.
- push·배포를 시키지 않았으면 거절이 아니라 **보류**하므로 `hctrl hold run`으로 실행할 수 있습니다. 알려 주기만 하는 실행(`--dry-run` 등)에 불러오는 것도 배포를 시켰을 때만 됩니다.
- 값이 보일 수 있는 형태는 거절합니다: `echo`·`env`·`printenv`가 섞인 줄, `set -x`·`bash -x`·`bash -c`, 파일이나 파이프로 내보내기(`2>&1`, `> /dev/null`은 됨), 변수가 든 인자, 다른 프로그램을 실행시키는 인자(`release-it`은 버전·스위치만, `make`는 `이름=값`만).
- `.env`에 `이름=값`이 아닌 줄(따옴표 없는 공백 값, `$( )` 등)이 있으면 셸이 오류 메시지에 값을 출력하므로 보류합니다.
- **한계:** 실행한 도구 자체(release 도구의 설정 파일 훅, 배포 스크립트, git 훅)가 환경 변수를 출력하면 막지 못합니다.
- 필요한 변수가 이미 환경에 있으면 `.env` 없이 실행하면 됩니다(`[ -n "$GITHUB_TOKEN" ] && echo 있음`).

### 적용 범위

| agent | 적용 |
|---|---|
| claude 작업 agent `edit`·`auto`·`readonly`·`bypass`, claude orchestrator | `PreToolUse` 훅 (`Bash`·`Monitor`·파일 도구. `readonly` orchestrator는 [모든 도구](#claude의-readonly-orchestrator)) |
| opencode 2.x 작업 agent `edit`·`auto`·`readonly`·`bypass` (하위 agent 포함) | [bridge](#opencode-2x에서의-차이) |
| `permission: ask` | 적용 안 함 (사용자가 직접 승인) |
| opencode 2.x orchestrator `readonly`·`edit`·`auto`·`bypass` (하위 agent 포함) | [bridge](#opencode-2x에서의-차이). 위험 명령은 작업 agent에게 맡기라고 거절하고, 작업 agent가 없는 탭이면 작업 agent처럼 보류 |
| opencode 1.x, agy, 그 밖의 kind | 아직 적용 안 함 |

`edit` 권한에서 위험하지 않은 명령은 지금처럼 승인 창이 뜹니다. 업데이트 뒤 agent를 한 번 재시작(`hctrl changes`)해야 적용됩니다. claude 훅은 위험할 수 있는 낱말이 없는 호출은 바로 통과시키고, 판정기가 고장 나거나 45초를 넘기면 위험할 수 있는 명령만 막습니다([`readonly` orchestrator](#claude의-readonly-orchestrator)는 반대로 모든 호출을 판정하고, 고장 나면 모두 막습니다).

### 한계

사고를 막는 장치이지 보안 경계가 아닙니다.

- 변수·인코딩으로 만든 명령, `python -c` 같은 다른 언어 안의 동작, `mv`나 `>`로 덮어쓰는 것은 잡지 못합니다.
- 스크립트 안의 push·배포·삭제(`npm run release`, `yarn release`, `./release.sh`)는 보이지 않습니다. 그런 명령은 `deploy_commands`에 넣으세요.
- `grep -r` 같은 재귀 검색이 `.env`를 함께 읽는 것은 막지 못합니다.
- orchestrator가 있는 탭에서 **작업 agent 창에 직접 친 글**은 push·배포의 근거가 아닙니다(orchestrator가 보낸 글과 구분할 수 없습니다).

## 6. 무인 모드 (`unattended`)

orchestrator가 있는 탭에서 작업 agent의 **질문과 승인 요청에 orchestrator가 대신 답하게** 합니다. **기본은 off**입니다. 켜지 않으면 지금까지처럼 모두 사용자가 처리합니다. 무인 모드는 **실행 중에 켜고 끕니다**(재시작 없이). 설정 파일의 `unattended`는 "시작 기본 모드"일 뿐입니다.

> **opencode 무인 모드는 1.x(1.19.4에서 확인)와 2.x(2.4.3에서 확인)를 지원합니다.** `opencode --version`으로 버전을 확인해 지원하지 않는 버전이거나 확인할 수 없으면 무인 모드를 적용하지 않고 질문과 승인이 사용자에게 넘어갑니다(`hctrl check`·`hctrl status`가 경고). opencode는 claude와 처리 방식이 조금 다릅니다: [1.x는 plugin](#opencode-1x에서의-차이), [2.x는 프로젝트별 bridge 프로세스](#opencode-2x에서의-차이).

```yaml
tabs:
  X:
    orchestrator: { kind: claude, model: opus }
    unattended: off              # 시작 기본 모드: off(기본) | questions | approve
    unattended_policy:           # 선택 (아래는 기본값)
      answer_timeout: 10m        # 확인 대기: 질문이 생긴 뒤 orchestrator가 질문을 확인하기까지 (넘기면 사용자에게 알리고 계속 기다림)
      answer_work_timeout: 30m   # 답변 작성: 확인한 뒤 답을 쓰기까지
      max_answers_per_ask: 30    # 구간이 아닐 때 hctrl ask 1회당 orchestrator 답변 상한
      deny: []                   # 적은 글자가 든 요청은 무조건 사용자에게 (예: ["git push"])
      flood_guard: { window: 10m, max: 20 }   # 폭주 감지. off로 끌 수 있음
      llm_retry_max: 10          # LLM 오류 자동 재개 최대 연속 횟수 (무인 모드와 무관)
      llm_retry_interval: 1m     # LLM 오류를 본 뒤 재개하기까지 기다리는 고정 간격 (10초~1시간)
      llm_error_patterns: []     # 회사 LLM 고유의 오류 문구를 추가 (예: "접속자 폭주")
      llm_context_restart: true  # context 한도로 대화가 망가진 작업 agent·orchestrator를 새 대화로 다시 시작 (false면 작업 agent는 실패 처리, orchestrator는 알림만)
      stall_notice: 10m          # working인데 화면이 이 시간 그대로면 멈춤 의심 알림
```

| 값 | 작업 agent의 질문 | 권한 승인 (명령 실행, 파일 쓰기 등) |
|---|---|---|
| `off` | 사용자 | 사용자 |
| `questions` (`hctrl auto`에서는 `answer`) | orchestrator | 사용자 |
| `approve` | orchestrator | orchestrator (아래 안전장치 통과 시) |

`approve`에서 작업 agent의 셸 명령이 `.herdr-flow/work/`·`.herdr-flow/runs/` 아래 경로만 언급해 걸리면, 사용자에게 올려 기다리지 않고 hctrl이 **자동 거절**하며 Read 도구를 쓰라고 알려 줍니다(기록 `auto_denied`, 알림 없음). 같은 agent가 10분 안에 3번 받으면 그다음부터는 사용자에게 올립니다. `config.yaml`·`roles/`·맨 `.herdr-flow`·hctrl 명령·deny 목록 등이 섞이면 기존처럼 사용자에게 올립니다. 거절 문구는 claude와 opencode 2.x에 전해집니다(opencode 1.x는 reject만, agy는 거절 키만).

### 켜고 끄기: `hctrl auto` / `/hctrl:auto` / UI

```bash
hctrl auto                                   # 현재 모드, 남은 시간·예산, 대기 질문, agent 진행 신호
hctrl auto on approve --for 6h               # 시간 기준 (기본 1시간, 최대 24시간)
hctrl auto on answer --answers 50 --steps 40 # 횟수 기준: 답변 N회 또는 지시 N회 중 먼저 소진되면 끝
hctrl auto on approve --for 3h --no-flood-guard
hctrl auto off                               # 끄고 무인 구간 요약을 출력
```

- **끝나는 기준은 하나만** 고릅니다(둘을 같이 주면 오류). 시간 기준은 시간이 끝날 때까지 답변·지시 횟수에 제한이 없고, 횟수 기준은 시간 제한 없이 안전 상한 24시간만 둡니다. 구간 중에는 이 기준이 `max_answers_per_ask`, 지시 횟수, 120분 상한을 **대신**합니다. 같은 agent에게 같은 지시를 3번 반복하는 상한은 그대로입니다.
- **폭주 감지**: 구간 안에서 10분 동안 답변 20회 또는 지시 20회를 넘기면 구간이 **종료**되고(off) 알림이 옵니다. 다시 켜려면 `hctrl auto on`을 다시 실행하세요. 끄려면 `--no-flood-guard` 또는 정책 `flood_guard: off`.
- 구간이 끝나면(시간, 횟수, 폭주, `auto off`) 모드는 off가 되고, 대기 중이던 권한·선택 질문은 사용자에게 넘어갑니다. 텍스트 질문은 계속 대기하며 `hctrl answer` + `hctrl resume`으로 이어갑니다. 끝날 때 진행 중이던 작업 agent의 단계는 끊지 않습니다.
- **누가 켤 수 있나**: 사용자(터미널, UI)는 언제든 켜고 끕니다. orchestrator는 자기 탭에서 켜고 끌 수 있고, 작업 agent는 쓸 수 없습니다. 단, orchestrator의 권한이 **bypass**이면 누구도 켤 수 없고, **auto**이면 orchestrator 창에서는 켤 수 없습니다(UI나 터미널에서 켜세요).
- **orchestrator 창에서**: `/hctrl:auto`를 입력합니다. 모드(answer/approve)와 끝나는 기준(1시간 추천/3시간/6시간/직접 입력)을 한 번에 묻고, 인자를 주면 묻지 않습니다(예: `/hctrl:auto approve 6h`, `/hctrl:auto answer 답변 50회 지시 40회`). `hctrl auto on`을 실행하면 **화면에 확인창**이 뜨고, 사용자가 허용해야 켜집니다(`permissions.ask` 규칙, 모든 권한 모드에서 동작). 이 명령은 모델이 스스로 호출할 수 없습니다. orchestrator에게 "무인 모드로 해줘"라고 하면 직접 켜지 않고 `/hctrl:auto`를 안내합니다. "꺼줘"는 `hctrl auto off`를 실행하고 요약을 보고합니다.
- **무인에서 일을 시작하려면 작업 승인이 필요합니다.** 아래 [작업 승인](#작업-승인-무인에서-loop를-시작할-때)을 보세요.
- **UI**: 탭 화면의 "무인 모드" 카드에서 현재 상태(모드, 남은 시간·횟수, 폭주 감지, 대기 질문, 진행 신호)를 보고 [켜기…]/[끄기]를 누릅니다. 켜기 폼은 모드와 끝나는 기준(시간 또는 횟수)을 고릅니다. 설정 화면의 "시작 기본 모드"를 저장하면 런타임 모드에 바로 반영됩니다(`hctrl auto`로 정한 구간이나 `auto off` 뒤에는 덮어쓰지 않습니다).
- **켜져 있는지 보는 곳**:
  - **herdr 탭 제목**: orchestrator가 있는 탭(`-build` 등 다른 탭 제외) 제목 뒤에 ` [무인 approve]` 또는 ` [무인 answer]`가 붙고, 꺼지면 사라집니다. 남은 시간은 넣지 않습니다(제목이 자주 바뀌지 않게). `hctrl auto on/off`와 UI는 즉시 바꾸고, 시간·횟수·폭주로 자동 종료될 때는 `_hc`의 watch가 30초 안에 맞춥니다. 이 꼬리표는 설정의 탭 제목(`title`)에 들어가지 않으며, herdr에서 제목을 직접 바꿔도 중복되지 않습니다. herdr를 쓸 수 없거나 탭이 닫혀 있으면 조용히 넘어갑니다.
  - **`hctrl status`**: 탭 줄에 `[dev-team3] 무인 approve · 남은 42분`(횟수 기준이면 `남은 답변 12 · 지시 8`)이 붙습니다. off이면 아무것도 붙지 않습니다.
  - **herdr 알림**: 켤 때 `hctrl: dev-team3 무인 모드 켜짐 (approve, 1시간)`, 꺼질 때 `hctrl: dev-team3 무인 모드 꺼짐 (사유)` + "요약: hctrl auto off"가 옵니다(자동 종료 포함).
- 끌 때 나오는 **구간 요약**: orchestrator가 답한 질문(허용/거절 목록), 사용자에게 넘긴 요청과 사유, 시간 초과로 넘어간 질문, 아직 대기 중인 질문, LLM 오류 자동 재개, 멈춤 의심 알림, 진행 중인 run.

### 작업 승인 (무인에서 loop를 시작할 때)

자리를 비운 동안 orchestrator가 **스스로 정한 일**을 시작하지 못하게, 무인 중의 `hctrl loop`(과 `.herdr-flow/work/<탭>/task.md`를 읽는 flow의 `hctrl run`)는 사용자가 그 `task.md`를 승인해야 시작합니다. 사용자가 직접 시작할 때는 필요 없습니다.

```bash
hctrl task X --approve      # 내용을 보여 주고 y/N (사용자가 터미널에서만)
```

- UI: 탭 화면의 "작업 (task.md)" 카드 → [작업 보기·승인] → [작업 승인].
- 승인은 **보여 준 그 내용**에만 적용됩니다. 내용이나 경로가 바뀌면 다시 승인해야 합니다.
- loop 하나를 시작하면 승인을 씁니다(다시 시작하려면 다시 승인). loop가 아닌 flow는 승인을 확인만 합니다. `resume`은 승인 없이 됩니다. 무인 중 orchestrator의 `--continue`는 거부됩니다.
- "무인"에는 지금 켜진 무인 모드(시작 기본 모드 포함)뿐 아니라, **무인 구간이 끝난 뒤 사용자가 아직 orchestrator에게 말하지 않은 상태**도 들어갑니다(orchestrator 창에 직접 입력하거나 `hctrl ask`).
- `hctrl auto on`은 승인 상태(`승인됨`/`없음`/`이미 씀`/`바뀜`)를 알려 줄 뿐 승인하지 않습니다.
- 이전 버전에서 무인 중 orchestrator가 loop를 시작하게 쓰던 경우, 이제는 승인이 필요합니다.

### 사용 예

**① 업그레이드 직후 한 번** (이 기능이 들어간 버전으로 올린 뒤)

```bash
hctrl up           # 설정의 시작 모드·정책을 런타임에 복사합니다. 시작 모드가 올라가면 ⚠⚠ 줄로 알려 줍니다
hctrl changes      # claude 작업 agent·orchestrator, opencode 1.x agent·orchestrator가 "재시작 필요"로 뜹니다
#  x1: hook None → 2 (재시작 필요)
#  x-orch: auto None → 1 (재시작 필요)
#  o1: oc None → 1 (재시작 필요)          ← opencode 1.x 작업 agent·orchestrator
#    [r] 재시작 [f] 인수인계 없이 재시작 [s] 건너뛰기 >      ← r (또는 hctrl changes --yes)
```

상시 훅(claude)과 plugin(opencode)이 들어가려면 agent를 한 번 재시작해야 합니다. opencode는 `hctrl check`/`hctrl status`에 `opencode 1.19.4: 무인 모드 지원 (1.x)`가 보이는지 확인하세요(2.x는 `opencode 2.4.3: 무인 모드 지원 (2.x)`이고 재시작 없이 바로 됩니다. 미지원 버전이면 `⚠ … 미지원`). 그 뒤로는 모드를 바꿔도 재시작이 필요 없습니다. `permission: bypass`인 작업 agent는 승인 대화상자가 뜨지 않아 무인 모드가 승인을 대신 처리하지 못합니다(`hctrl check`가 경고). 무인 모드를 쓸 agent는 `edit`나 `ask`를 권장합니다.

**② 회의로 1시간 비울 때** (orchestrator 창에서)

```
/hctrl:auto
```

질문 2개가 한 번에 나옵니다: 모드(`answer` 질문만 / `approve` 질문+승인)와 끝나는 기준(1시간 추천 / 3시간 / 6시간 / 직접 입력). 고르면 `hctrl auto on approve --for 1h`를 실행하려 하고, **화면에 확인창**이 뜹니다. 사용자가 허용해야 켜집니다. 켜졌는지는 세 곳에서 보입니다.

- herdr 탭 제목: `dev-team3 [무인 approve]`
- herdr 알림: `hctrl: dev-team3 무인 모드 켜짐 (approve, 1시간)`
- `hctrl auto`의 "무인 모드 approve"

인자를 주면 질문 없이 확인창만 뜹니다: `/hctrl:auto approve 1h`, `/hctrl:auto answer 3h`, `/hctrl:auto approve 답변 50회 지시 40회`.

**③ 돌아와서**

orchestrator에게 "무인 모드 꺼줘"라고 하거나 터미널에서 직접 끕니다.

```bash
hctrl auto off
# 탭 dev-team3: 무인 모드를 껐습니다
# 무인 구간 요약 (탭 dev-team3)
# - orchestrator가 답한 질문: 14개 (허용/선택 12, 거절 2, 텍스트 0)
#     · q0001 allow: Bash: npm test
#     · q0007 deny: Bash: make deploy
# - 사용자에게 넘긴 요청: 1개
#     · coder3 Bash: 정책 deny 목록 'git push'
# - 시간 초과로 넘어간 질문: 0개
# - 아직 대기 중인 질문: 1개
#     · q0015 [choice] coder3: 색을 고르세요: 1. 빨강 / 2. 파랑
# - LLM 오류 자동 재개: 2회
# - 멈춤 의심 알림: 0회   (해당할 때만 줄이 나옵니다)
```

"사용자에게 넘긴 요청"과 "아직 대기 중인 질문"은 해당 agent의 화면에 대화상자가 그대로 남아 있으니, 그 창에서 직접 처리하세요(끄면 대기 중이던 권한·선택 질문은 사용자에게 넘어갑니다). 텍스트 질문은 `hctrl answer <qid> "…"` 뒤 `hctrl resume <run-id>`입니다.

**④ 밤새 맡길 때**

```bash
hctrl auto on approve --for 8h                          # 시간 기준 (최대 24h)
hctrl auto on answer --answers 100 --steps 60           # 횟수 기준: 먼저 소진되는 쪽에서 끝, 시간 제한은 안전 상한 24h뿐
hctrl auto on approve --for 8h --no-flood-guard         # 폭주 감지(10분에 20회)를 이번 구간만 끔
```

- **단계 timeout은 따로 늘려야 합니다.** 무인 구간이 8시간이어도 작업 agent 한 단계의 총 상한은 기본 1시간입니다. flow 단계에 `timeout: 4h`를 쓰거나, `hctrl send coder "…" --timeout 4h`로 지시하세요(orchestrator에게도 긴 작업에는 `--timeout`을 주도록 지시하세요). LLM 오류 재개를 기다린 시간도 이 상한에 포함됩니다.
- orchestrator 권한이 `auto`이면 orchestrator 창의 `/hctrl:auto`는 거부됩니다. 터미널이나 UI의 탭 화면에서 켜세요.
- 구간이 끝나면(시간, 횟수, 폭주) 모드는 off로 돌아가고 대기 중인 질문은 사용자에게 넘어갑니다. 진행 중인 작업 agent의 단계는 끊지 않습니다.

**⑤ 상태 확인**

```
$ hctrl status
세션 herdr-ctrl  (프로젝트 /home/me/projA)
[dev-team3] 무인 approve · 남은 1시간
  dev-team3-orch orchestrator idle
  coder3         claude       working  마지막 변화 3분 전
  tester3        claude       idle
[dev-team3-build]
  build3         shell        shell

$ hctrl auto
탭 dev-team3: 무인 모드 approve
  구간: 시간 기준, 남은 시간 41분 12초 (사용: 답변 1회, 지시 0회)
  폭주 감지: 10분 20회
  답변 대기 600초 / 답변 작성 1800초 (켤 때의 정책)
  켠 쪽: user
  진행 신호: coder3 working · 마지막 변화 3분 전
  대기 중인 질문: 1개
    q0002 [choice] coder3
```

횟수 기준이면 탭 줄이 `[dev-team3] 무인 answer · 남은 답변 12 · 지시 8`로 보입니다. 꺼져 있으면 탭 줄에 아무것도 붙지 않습니다. `working`인데 "마지막 변화"가 10분(`stall_notice`) 넘게 이어지면 멈춤 의심 알림이 한 번 옵니다.

**⑥ UI에서**

- 탭 화면의 **"무인 모드" 카드**: 현재 모드, 남은 시간·횟수, 폭주 감지, 대기 질문 수, 진행 신호가 보이고 [켜기…](모드와 끝나는 기준: 시간 또는 횟수, 폭주 감지 체크)와 [끄기]가 있습니다. 끄면 구간 요약이 뜹니다.
- orchestrator 카드의 **고급 설정**: "무인 모드"는 시작 기본 모드이고, 아래 정책 칸에서 **답변 대기 시간**(확인 대기, 기본 10분), **답변 작성 시간**(기본 30분), **deny 목록**, **폭주 감지**(끄기 / 시간 창 / 횟수), **LLM 오류 재개 횟수**, **LLM 오류 문구 추가**, **멈춤 의심 알림** 시간을 고칩니다. 비우면 기본값입니다. 오류는 칸 옆에 표시되고, 기본값이 아니면 접힌 줄에 요약됩니다.

**⑦ 회사 LLM이 바쁠 때** ([LLM 오류 자동 재개](#llm-오류-자동-재개-무인-모드와-관계없이-항상))

작업 agent가 오류를 남기고 결과 파일 없이 멈추면 hctrl이 `llm_retry_interval`(기본 1분) 간격으로 "이어서 작업하라"고 다시 지시합니다(연속 최대 `llm_retry_max`, 기본 10회). 회사 LLM이 기본 목록(`API Error`, overloaded, rate limit, 429/5xx, 연결 오류)에 없는 문구를 쓰면 추가하세요.

```yaml
tabs:
  X:
    unattended_policy:
      llm_error_patterns: ["접속자가 너무 많습니다", "잠시 후 다시 시도"]
      llm_retry_max: 8        # 0이면 자동 재개 안 함
      llm_retry_interval: 90s # 재개 간격 (기본 1m)
```

인증 오류(401, 403, authentication, invalid api key)는 재개하지 않고 바로 실패 처리하며 "LLM 인증 오류 — 사용자 확인 필요"로 알립니다.

### 질문의 종류

- **텍스트 질문**: 작업 agent는 결과 파일 첫 줄을 `## QUESTION`으로 쓰고 질문을 남긴 뒤 턴을 끝냅니다(작업 규칙에 안내돼 있습니다). hctrl이 답을 다음 지시로 전달하고 같은 단계를 이어갑니다. 이 방식은 **무인 모드가 off여도** 동작하며, 그때는 사용자가 답합니다. orchestrator가 있는 탭에서는 결정이 아니라 계정·비밀번호·외부 승인처럼 작업에 꼭 필요한 정보를 물을 때만 씁니다 (결정은 `결정 필요:`로 orchestrator에게).
- **선택 질문**: claude의 선택지 질문(AskUserQuestion)입니다.
- **권한 승인**: claude의 "이 명령을 실행할까요?" 대화상자입니다. `approve`일 때만 orchestrator가 답합니다.

선택 질문과 권한 승인은 claude 작업 agent에 **항상** 넣어 두는 훅(`orchestrator`가 있는 탭의 모든 claude 작업 agent)을 통해 hctrl이 받습니다. 훅은 요청마다 현재 모드를 읽어, off이거나 `answer` 모드의 권한 요청이면 아무것도 하지 않고 평소 확인창을 그대로 띄웁니다. opencode 작업 agent는 훅 대신 1.x는 plugin([opencode 1.x에서의 차이](#opencode-1x에서의-차이)), 2.x는 bridge 프로세스([opencode 2.x에서의 차이](#opencode-2x에서의-차이))로 받습니다. 지원하지 않는 버전이거나 확인할 수 없는 opencode의 질문은 사용자에게 넘어갑니다.

### 명령

```bash
hctrl pending                         # 답을 기다리는 질문 (orchestrator는 자기 탭 것만)
hctrl answer q0003 "postgres로 하세요"  # 텍스트 질문
hctrl answer q0004 2                  # 선택 질문: 번호 또는 선택지 이름
hctrl answer q0005 --json '{"DB?": "postgres", "언어?": "go"}'   # 선택 질문이 여러 개일 때
hctrl answer q0006 allow              # 권한 승인
hctrl answer q0006 deny "배포는 사용자 결정입니다"   # 거절 (사유가 agent에게 전달됨)
```

- `hctrl wait <id>`는 질문이 생기면 **exit 3**으로 돌아옵니다. 답한 뒤 다시 `hctrl wait <id>`을 실행하세요. 실행 자체는 멈추지 않고 답을 기다립니다.
- **두 구간 대기**(느린 LLM 대응): orchestrator가 질문을 `hctrl pending`이나 `hctrl wait`로 확인하기 전에는 `answer_timeout`(확인 대기, 기본 10분)이 적용되고, 확인한 뒤에는 `answer_work_timeout`(답변 작성, 기본 30분)이 적용됩니다. 확인했는데 orchestrator가 답하지 않고 idle/done이 되면 1분 뒤 사용자에게 넘어갑니다. 질문을 기다리는 동안은 단계의 timeout 시계가 멈춥니다.
- **늦은 답도 받습니다.** 시간 안에 답이 오지 않아도 질문을 닫지 않습니다. herdr 알림 `hctrl: 질문 q0041: orchestrator 답변이 늦습니다`("화면에서 직접 처리해도 되고, orchestrator가 답하면 자동으로 이어집니다")를 **한 번** 보내고 계속 기다립니다. 화면의 대화상자도 그대로 떠 있으니 **먼저 온 쪽**이 처리합니다: 사용자가 화면에서 처리하거나, orchestrator가 `hctrl answer`로 답하면(답변 상한·실행자 규칙은 그대로) 자동으로 이어집니다. 구간 요약에는 "늦은 답으로 처리 N건"이 나옵니다.
- 기다림이 끝나는 경우: 사람이 화면에서 처리함, 무인 구간 종료(`auto off`, 시간·횟수, 폭주), orchestrator가 확인한 뒤 답 없이 idle/done이 되어 1분 경과, 훅 프로세스 자체 timeout(최대 구간 24시간 + 여유). 끝나면 권한·선택 질문은 대화상자를 직접 처리하고, 텍스트 질문은 실행이 `blocked`로 멈추므로 `hctrl answer`로 답한 뒤 `hctrl resume <id>`를 실행하세요.
- 무인 모드가 처음부터 off인 탭의 텍스트 질문(사용자가 답하는 경우)은 기존처럼 `answer_timeout` 뒤 `blocked`로 멈춥니다.
- 화면에서 사람이 먼저 대화상자에 답해도 됩니다. 그러면 그 질문은 만료됩니다.
- hctrl이 처리하지 않는 승인 요청(예: `answer` 모드의 명령 실행 승인, 사용자에게 넘긴 요청)이 생기면, 실행은 끝나지 않고 알림을 띄운 채 기다립니다. 화면에서 직접 승인하면 그대로 이어집니다. 무인 모드가 off인 탭도 같습니다(승인 대기 시간은 단계의 시간 제한에 포함됩니다). 단계를 시작할 때 이미 승인 대기 중인 agent에는 지시를 보내지 않고 `blocked`로 끝냅니다.

### 진행 신호 (느림과 멈춤 구분)

`hctrl status`, `hctrl auto`, UI의 탭 화면에 `working · 마지막 변화 3분 전`처럼 표시됩니다. 작업 agent와 orchestrator의 화면을 30초마다(그리고 명령을 실행할 때) 읽어서, 계속 움직이는 부분(스피너 줄 `✻ … (경과 · 토큰)`, 재시도 카운트다운, 입력창 아래 상태줄)을 뺀 내용이 바뀐 시각을 기록합니다. `working`인데 `stall_notice`(기본 10분) 동안 변화가 없으면 **멈춤 의심 알림을 한 번** 보냅니다. 자동으로 중단하거나 다시 지시하지는 않습니다. 화면 읽기는 `_hc` 탭의 watch가 맡으므로 watch가 떠 있어야 최신 값이 유지됩니다.

### LLM 오류 자동 재개 (무인 모드와 관계없이 항상)

작업 agent 단계에서 적용되며 shell 단계는 그대로입니다.

| 상황 | 동작 |
|---|---|
| `working` (오래 걸려도) | 진행 중으로 보고 총 상한(step의 `timeout:` 또는 `--timeout`, 없으면 1시간)까지 기다립니다. Claude Code가 자체 재시도 중(`Retrying in …`, 약 3분)일 때도 working입니다 |
| `idle`/`done`, 결과 파일 없음, 화면 마지막 20줄에 LLM 오류(`API Error`, overloaded, rate limit, 429/5xx, 연결 오류 등 + `llm_error_patterns`) | **자동 재개**: `[hctrl] LLM 오류로 중단됐습니다. 이어서 작업하고 결과를 <파일>에 쓰세요`를 보냅니다. 같은 지시의 재전송이 아니라 "이어서 하라"는 지시입니다 |
| 같은 상황 + 인증·권한 오류(401, 403, authentication, invalid api key, permission_error) | 재개하지 않고 즉시 `failed` ("LLM 인증 오류 — 사용자 확인 필요") |
| opencode agent가 `blocked`인데 열린 권한·질문이 없고 이번 지시 이후의 LLM 오류 기록이 있음 | **LLM 오류로 멈춘 것**으로 보고 위와 같은 자동 재개(간격, 횟수, 인증 오류 즉시 실패)를 적용합니다. 무인 모드가 꺼진 탭에서도 같습니다. 재개 지시는 `herdr agent prompt`가 `blocked`를 거부하므로 agent 화면에 글자를 입력해서 보냅니다. 열린 권한·질문이 있거나 판단이 확실하지 않으면(예: 2.x 서비스에 연결 안 됨) 이전처럼 승인 대기로 다룹니다. claude agent는 해당 없음 |
| opencode agent가 `blocked`인데 **열린 권한·질문이 확실히 없고** 입력 화면(prompt)에 있음 — 오류 기록이 없거나 재개 대상이 아니어도(예: 400) | **멈춤(blocked, 열린 요청 없음)**: 일이 끝났거나 실패했는데 herdr 상태만 `blocked`로 남은 경우입니다(`herdr agent prompt`는 거부하지만 창 입력은 받습니다). 6초(`HC_STALE_BLOCKED_S`) 동안 계속 그 상태일 때만 이렇게 봅니다. 결과 파일이 이미 있으면 단계는 그대로 성공이고, 없으면 기다림 없이 `[hctrl] 입력이 멈춰 있었습니다. 이어서 작업하고 …`를 창에 입력합니다(최대 3회, 그래도 반복되면 `failed`). 단계가 시작될 때(`hctrl run`/`resume`/`send`) 이미 이 상태이면 지시 본문을 그대로(여러 줄 포함) 창에 입력해 보냅니다. LLM 오류 기록이 있으면 위 행의 정책이 먼저 적용되고(시작 때는 재개 간격 없이 바로 입력, 인증 오류(401/403)만 멈추고 알림) `hctrl status`에는 `blocked (멈춤: 열린 요청 없음)`으로 표시됩니다. 판단 기준: 1.x는 hook 질문 없음 + 화면에 대화상자 없음 + 화면 아래 `ctrl+p commands` 표시(대화상자가 열리면 사라짐), 2.x는 서비스의 권한·질문 목록이 비어 있고 세션이 실행 중이 아님(`time.idle` ≥ `time.busy`). 하나라도 확실하지 않으면 승인 대기로 다룹니다 |
| `idle`/`done`, 결과 파일 없음, 오류 표시 없음 (claude·opencode) | **이어 하기 요청**: `[hctrl] 결과 파일이 아직 없습니다. 응답이 중간에 끊겼다면 이어서 작업하고, 끝났다면 결과를 <파일>에 쓰세요.`를 보내고 그 턴이 끝나면 처음부터 다시 판정합니다. 한 단계에서 최대 2회(`HC_NORESULT_MAX`로 바꿈, 0이면 끄기)이고, 그래도 없으면 `failed` (메시지에 재개 횟수). 보내지 않는 경우: 사람이 Esc로 멈춘 것으로 보임(아래), 단계의 남은 시간이 `llm_retry_interval`보다 짧음, agent가 이미 없음. 횟수는 run 요약("결과 파일 없이 끝나 자동 재개 N회")과 `answers.jsonl`(`noresult_resume`)에 남습니다. agy agent는 대상이 아니라 바로 실패 처리합니다 |

- 재개 간격은 매번 `llm_retry_interval`(기본 1분, 10초~1시간)로 같고, 최대 `llm_retry_max`(기본 10)회 **연속**입니다. 재개 뒤 agent가 다시 일하고, 다음 오류가 마지막 재개 후 max(5분, 간격×2) 이상 지나서 나오면 "성공 후 새 오류"로 보고 횟수를 0부터 다시 셉니다(`llm_resumes` 이력과 요약의 전체 횟수는 그대로). 연속 횟수를 다 쓰면 `failed` ("LLM 오류 반복")로 끝나고 알림이 옵니다. `0`이면 자동 재개를 하지 않습니다.
- **사람이 Esc로 멈춘 턴은 재개하지 않습니다** (LLM 오류, 멈춤 `blocked`, 결과 파일 없음 모두). claude는 화면의 마지막 블록이 `Interrupted`로 시작할 때, opencode는 입력창 바로 위 줄이 `… · interrupted`이거나 이 턴의 마지막 LLM 기록이 중단(`MessageAbortedError`, 2.x `aborted`, `interrupted`)일 때 그렇게 봅니다(orchestrator 재개도 같습니다). opencode는 **재시도를 기다리는 중에 누른 Esc**를 화면에도 오류에도 남기지 않으므로, hctrl이 따로 `interrupted`로 기록합니다: 1.x는 plugin이 "재시도 뒤 `session.error` 없이 idle이 되고 마지막 답이 끝나지도 실패하지도 않음"을, 2.x는 bridge가 `session.execution.interrupted`(`reason: user`)를 봅니다. 그래서 orchestrator 없는 탭의 opencode agent에도 **기록만 하는** plugin(1.x)과 bridge(2.x)가 붙습니다. 1.x plugin은 승인·질문에 관여하지 않고, 2.x bridge는 위험·보호 명령의 승인 요청만 판정합니다. 단계는 `failed`로 끝나고 `max_retries`로 지시를 다시 보내지도 않습니다.
- 재개를 기다린 시간도 단계의 총 상한에 포함됩니다. 총 상한에 닿으면 `timeout`입니다.
- 재개 횟수와 사유는 run 기록(`hctrl wait` 요약에 "LLM 오류 자동 재개 N회")과 `answers.jsonl`, 구간 요약에 남습니다.
- **opencode의 끊긴 응답**(오류로 보이지 않는 멈춤, 측정: [docs/opencode-stall-probe.md](docs/opencode-stall-probe.md)):
  - **1.x 끝없는 반복**: `finish_reason` 없이 끝난 응답을 1.x는 끝난 step으로 보고 상한 없이 다시 요청합니다. 도구 호출 없는 `finish=unknown` 답이 한 턴에 **연속 3번**이면 hctrl plugin이 기록한 뒤 그 턴을 중단(`session.abort`)하고, 위와 같은 LLM 오류 재개(간격, `llm_retry_max`)를 합니다. 화면에 `interrupted`가 보이지만 사용자의 Esc로 보지 않습니다.
  - **2.x 실패**: opencode가 재시도를 다 쓰고 `provider.invalid-output`(응답이 끝나지 않음)이나 `provider.transport`(연결 끊김, 응답 대기 시간 초과)로 포기하면 같은 방식으로 재개합니다.
  - **생각만 하고 끝난 턴**(orchestrator만): 마지막 답이 정상 종료인데 생각(reasoning)만 있고 글도 도구 호출도 없으면 `[hctrl] 응답이 생각 도중 끊겼습니다. 하던 일을 이어서 진행하세요.`를 보냅니다. **연속 2번**까지입니다(`llm_retry_max`가 더 작으면 그 값). 작업 agent는 위의 "결과 파일 없음" 재개가 처리합니다.
  - **응답 없이 연결만 열려 있는 경우**는 opencode가 시간 초과를 내야 위 재개가 동작합니다. 1.x는 기본 5분이고, 2.x(2.3.2)는 7분 동안 시간 초과가 없었습니다. opencode 설정(`opencode.json`)의 provider에 `chunkTimeout`(밀리초, 조각 사이의 최대 대기)을 **300000(5분) 정도**로 두기를 권합니다. 너무 짧으면 생각이 긴 모델의 응답이 끊깁니다. hctrl은 이 설정을 넣거나 바꾸지 않습니다.

    ```json
    { "provider": { "<provider id>": { "options": { "chunkTimeout": 300000 } } } }
    ```
- `fallback_model`을 설정한 작업 agent·orchestrator는 위의 "같은 모델 재개" 대신 [LLM fallback](#llm-fallback-fallback_model)이 적용됩니다.
- **context 한도로 대화가 망가진 작업 agent**(opencode 1.x·2.x, claude)는 위의 "이어서 하라" 재개로 낫지 않습니다(같은 대화는 다시 같은 오류). CLI가 스스로 요약(compaction)해 회복하는 동안은 건드리지 않고, **회복 불가가 확실할 때만** `hctrl restart <agent> --no-handoff`와 같은 새 대화로 다시 시작해 같은 단계를 이어 갑니다. 판정: opencode 1.x는 plugin의 최종 표지(요약마저 한도를 넘음, 또는 한도 초과가 연속 5번이라 plugin이 끊음) 또는 마지막 오류가 `ContextOverflowError`인 채 `done` 없이 20초 쉼, opencode 2.x는 최종 실패(`compaction.failed`/`provider.invalid-request`)의 메시지가 한도 초과, claude는 대화 기록의 마지막 답이 `Prompt is too long`/`Request too large` 오류이고 20초 동안 정상 답이 없음(`HC_CTX_SETTLE_S`). 새 대화의 첫 지시는 안내문 + 원래 단계 지시문 + 결과 파일 경로 + `git status --short`(최대 40줄)입니다(이전 대화 내용과 파일 내용은 붙이지 않습니다). **단계당 1회**이고, 새 대화에서도 넘치면 `failed`("새 대화에서도 context 한도 초과 — 모델 한도/brief 크기 확인 필요")로 끝나며 알림이 옵니다. orchestrator에는 재시작 알림을 보내지 않습니다. `llm_context_restart: false`면 재시작하지 않고 바로 실패 처리합니다. 기록은 단계의 `ctx_restart_log`와 `answers.jsonl`(`ctx_restart`/`ctx_giveup`)에 남습니다. agy는 대상이 아닙니다(판정 불가).

  **orchestrator도 같은 판정**(opencode 1.x plugin 기록·2.x bridge 기록·claude 대화 기록)을 씁니다. `hctrl watch`(orchresume 점검)가 망가진 대화를 보면 "이어서 하라"는 재개는 보내지 않고(같은 대화는 같은 오류), `hctrl restart <orchestrator> --no-handoff`와 같은 새 대화로 다시 시작해 하던 일을 이어 가게 첫 지시를 넣습니다. 첫 지시(작게: 경로와 요약만, 파일 내용 없음)는 안내문("이전 대화 내용은 없다, 이미 끝난 일이면 결과만 보고, 같은 지시를 작업자에게 중복으로 보내지 말라") + **사용자가 마지막으로 한 요청**(이전 대화 기록에서 사람이 친 글만 읽음: `[hctrl]` 알림·결과 통지·CLI 래퍼 제외, 마지막 3건·합계 약 4KB, 잘리면 표시, 읽지 못하면 그렇다고 적음) + 탭 작업 폴더(`.herdr-flow/work/<탭>/`)의 최근 수정 파일 경로 + 이 orchestrator가 시작한 job/run(id·상태·결과 파일, 실행 프로세스가 없는 것은 `hctrl resume <id>` 필요) + 대기 중인 질문 + `git status --short`(최대 40줄)입니다. **같은 사용자 요청(같은 "마지막 사람 글")당 1회**이고, 새 대화에서 사용자가 새로 치기 전에 또 망가지면 재시작하지 않고 알림(`hctrl notify`)과 `orch_ctx_giveup`만 남깁니다. `llm_context_restart: false`면 알림만 합니다. 입력창에 보내지 않은 글이 있으면 재시작하지 않고(글이 지워지므로) 알림 뒤 글이 없어지면 재시작합니다. 시작 때 10분보다 오래된 망가짐은 건드리지 않습니다(재개와 같은 규칙). 기록은 `answers.jsonl`의 `orch_ctx_restart`/`orch_ctx_giveup`. 대화가 망가진 동안 작업 agent의 재시작 알림과 `hctrl ask`는 그 orchestrator에게 가지 않습니다(같은 오류로 끝나므로 알림만 띄움).
- **orchestrator도 대상**입니다. `_hc` 탭(`hctrl watch`)이 약 5초마다 각 탭의 orchestrator를 보고, idle/done(opencode는 LLM 오류로 `blocked`인 경우 포함) 상태에서 LLM 오류가 보이면 `llm_retry_interval`만큼 기다린 뒤 "[hctrl] LLM 오류로 중단됐습니다. 하던 일을 이어서 진행하세요."를 입력합니다. claude·agy의 화면은 창의 보이는 줄 수까지만 읽습니다(그보다 많이 읽으면 herdr가 창을 실제로 스크롤해 화면이 깜빡이거나 밀립니다). claude 창에서 위로 스크롤해 둔 동안("Jump to bottom" 표시)에는 판정하지 않고, 맨 아래로 돌아오면 이어서 봅니다. 기다리는 동안 orchestrator가 일을 시작하거나 상태가 바뀌면(claude는 화면이 바뀌어도: 사용자가 입력 중이거나 새 메시지를 보냄) 그 오류에 대한 재개를 **포기**합니다. opencode는 화면이 스스로 바뀌기도 해서 화면은 비교하지 않고 herdr의 상태 변경 횟수와 입력창만 봅니다. 입력창에 미전송 글이 있으면 그 오류의 재개도 하지 않고 알림을 한 번 보냅니다(재개 문구가 글 뒤에 붙어 전송되지 않도록). 같은 오류는 다시 보지 않고, 새 오류일 때만 다시 기다립니다(opencode: 더 늦은 시각의 오류 기록, claude: 오류 줄이 한 번 사라졌다가 다시 나타남). `llm_retry_max`는 작업 agent와 같습니다. 연속 횟수는 **마지막 재개 뒤에 턴이 정상 종료됐으면** 바로 0부터 다시 셉니다(재개가 성공한 직후 5분 안에 새 오류가 나도 새 오류로 봅니다). claude는 대화 기록에서 글이 있는 `stop_reason: end_turn` 응답을, opencode는 1.x plugin·2.x bridge가 남기는 `done` 기록을 봅니다(API 오류, 사용자의 중단, 생각만 하고 끝난 턴은 정상 종료가 아닙니다). 정상 종료를 확인할 수 없을 때는 작업 agent의 규칙(다시 일한 뒤 max(5분, 간격×2) 이상)을 따릅니다. 인증 오류는 알림만 한 번 보냅니다. 상한에 닿으면 알림을 한 번 보내고, 오류가 사라질 때(다시 working이 될 때)까지 더 시도하지 않습니다. 재개는 `_hc` 탭 로그와 `answers.jsonl`(`llm_retry`/`llm_giveup`/`llm_auth`, `role: orchestrator`)에 남습니다. 오류를 보고도 재개하지 않으면 이유가 `llm_skip`(`reason`: `working`, `state_changed`, `screen_changed`, `input_draft`, `error_gone`, `aborted`, `not_retryable`, `approval_wait`, `status`, `agent_missing`, `no_pane`, `no_adapter`, `herdr_error`, `too_old`)으로 남고, 같은 이유는 상태가 바뀌기 전까지 한 번만 적습니다.
  - claude orchestrator는 답변 본문이 "429", "rate limit", "too many requests" 같은 문구를 인용할 수 있어서, 화면 맨 아래(입력창 위)의 **마지막 블록이 `API Error`로 시작할 때만** 오류로 봅니다(회사 고유 문구는 `llm_error_patterns`가 그 블록의 시작과 일치할 때). 답변 문단 안의 인용은 무시합니다. opencode는 adapter의 오류 기록(`statusCode`, `isRetryable`)만 믿고 화면 문구는 보지 않습니다. 이 기록은 1.x는 orchestrator의 plugin이, 2.x는 bridge가 남기며(작업 agent와 같은 `<이름>-llm.json`), orchestrator의 권한·질문 처리는 기록과 무관하게 그대로입니다. 승인·질문을 기다리는 `blocked`는 건드리지 않습니다. 마지막 기록이 중단(`MessageAbortedError`)이면 사람이 Esc로 멈춘 것과 구분할 수 없어 재개하지 않습니다(`llm_skip`의 `previous`에 그 앞 오류를 적습니다). `hctrl watch`를 시작할 때 idle/done이거나 LLM 오류로 `blocked`인 opencode orchestrator는 시작 전 10분 안의 오류 기록까지 봅니다(이미 재개했거나 포기한 오류는 제외). 그보다 오래된 오류로 멈춰 있으면 재개하지 않고 알림을 한 번 보냅니다. 오류 뒤에 정상 종료(`done`) 기록이 있으면 끝난 오류로 보고, opencode agent를 새 대화로 시작하면 이전 대화의 오류 기록은 지웁니다.
- hctrl은 **입력창에 보내지 않은 글이 있으면 그 창에 입력하지 않습니다**(합쳐져 하나의 지시로 전송됩니다. opencode 2.x는 Esc로 멈춘 지시를 입력창에 되돌립니다). orchestrator에게 보내는 알림(재시작 등)은 herdr 알림으로 대신하고, 역할 변경 알림과 `hctrl ask`는 이유를 알리고 멈춥니다(글을 보내거나 지운 뒤 다시). `hctrl run`/`send`의 지시는 보내지 않고 실패로 알립니다. claude 입력창의 흐린 안내문·다음 지시 제안은 글로 보지 않습니다. 재시작은 아래처럼 이어 갑니다.
- **재시작과 입력창의 글**: `hctrl restart`(탭 재시작, 탭을 옮기는 반영 포함)는 입력창의 보내지 않은 글을 먼저 `.herdr-flow/drafts/<agent>-<시각>.txt`(권한 0600, git에 올라가지 않음)에 저장하고, 재시작한 뒤 **입력창에 다시 넣기만 합니다. 보내지(Enter) 않습니다.**
  - 인수인계 재시작: claude·opencode는 저장 → 입력창 비우기(Ctrl+C, 글이 있을 때만 · `@` 메뉴만 닫힌 경우 한 번 더) → 빈 것 확인 → 인수인계 요청 순서입니다. 접힌 붙여넣기(`[Pasted …]`)·첨부 표시가 있거나, 글이 길어 일부만 보이거나, 상자를 알아보지 못하거나, 비워지지 않으면 **지우지 않고 거절**합니다. agy는 입력창을 안전하게 비울 키가 없어 지금처럼 거절합니다.
  - 같은 대화 재시작과 `--no-handoff`: 종료하면서 지워지는 글을 저장해 두고 다시 넣습니다(agy 포함). 되돌려 넣으면 안 되는 것(opencode의 `/단어`만 있는 첫 줄 뒤에 줄이 더 있는 글, agy의 `!`로 시작하는 글)은 파일 위치만 알립니다. 전부 읽을 수 없으면 보이는 만큼만 저장하고 결과 줄에 `일부만 저장됨`과 위치를 적습니다.
  - 인수인계나 종료가 실패하면 살아 있는 agent의 입력창에 되돌려 넣습니다. 새 창이 준비되지 않았거나, 승인·질문·신뢰 화면이거나, 그 사이 새로 친 글이 있으면 넣지 않고 파일 위치를 결과 줄과 알림에 적습니다.
  - 다시 넣은 글이 화면에서 원문과 똑같이 읽히면 저장 파일을 지웁니다. 확인이 안 되면 남깁니다.
  - hctrl이 보낸 글(`[hctrl]`, 사람이 덧붙인 것이 없는 것)은 다시 넣지 않고 위치만 알립니다. 입력 확인 표시 `~~`만 남은 것은 지웁니다.
  - `hctrl run`의 작업 중 재시작은 곧 지시를 보내야 하므로 다시 넣지 않고 위치만 적습니다. `[t] 새 주제로 시작`은 다시 넣지 않습니다(히스토리를 지우는 기능).
  - 화면에서 읽으므로, TUI가 줄을 넘긴 자리와 똑같은 위치에서 직접 친 줄바꿈은 한 줄로 이어질 수 있습니다(긴 한글 문장의 줄 넘김 자리 공백도 추정). 공백을 추정한 경우에는 저장 파일을 지우지 않고 화면에 보이던 줄(`.screen.txt`)도 함께 남깁니다.
- orchestrator에게는 "`hctrl wait`가 timeout이면 `hctrl status`로 판단하고, working이 오래 지속되면 사용자에게 보고하며, 재전송은 하지 않는다"고 안내되어 있습니다.

### LLM fallback (`fallback_model`)

작업 agent나 orchestrator에 `fallback_model`을 두면, 설정 모델이 LLM 오류·한도로 멈췄을 때 **같은 대화를 그 모델로 이어 갑니다**. 작업 agent는 `hctrl send`/flow 단계 안에서만, orchestrator는 `hctrl watch`(`_hc` 탭)가 돌고 있을 때입니다.

```yaml
x1: { kind: claude,   model: sonnet, fallback_model: haiku }
x2: { kind: opencode, model: anthropic/claude-sonnet-5-5, fallback_model: openai/gpt-5 }
```

| 오류 | 동작 |
|---|---|
| 사용 한도(quota·잔액·구독 한도) | 바로 전환. opencode는 fallback이 **같은 제공자**면 전환하지 않습니다(계정 한도는 그 제공자 전체가 막힘). claude의 5시간·주간 한도는 대부분 계정 공통이라 전환을 시도하되, fallback도 한도면 실패로 끝내지 않고 **리셋까지 기다립니다**(알림 1회) |
| 일시 오류(rate limit, 5xx, 연결 끊김) | CLI 자체 재시도가 끝나 hctrl이 처음 본 때 바로 전환(`llm_retry_max`의 같은 모델 재개는 하지 않음) |
| 인증 오류, 사용자 Esc, 잘못된 요청(400)·콘텐츠 정책 | 전환하지 않음(기존 처리) |
| context 한도 | 전환하지 않음(위의 새 대화 재시작이 처리) |

- **claude**: 과부하(529/500)는 claude의 자체 `fallbackModel`(hctrl이 `--settings`에 넣음, 값을 바꾸면 재시작 필요)이 처리하고, 429·한도는 hctrl이 `--resume <대화> --model <fallback>`로 다시 시작해 이어 하라고 지시합니다. `model`이 없으면 돌아올 값이 없어 429·한도 전환은 하지 않습니다.
- **opencode 2.x**: 서비스 API로 그 대화의 모델만 바꿉니다. **1.x와 agy는 아직 지원하지 않습니다.**
- 작업 agent는 **단계당 1회**입니다. fallback 모델에서도 hctrl이 판정하는 오류가 나면 두 오류를 함께 적어 `failed`로 끝내고(원래 모델로 다시 시도하지 않음, 단계 재시도 없음) 알립니다.
- **복귀**: 단계가 끝나면(성공·실패·중단) 설정 모델로 되돌립니다. 2.x에서 그 사이 사용자가 모델을 직접 바꿨으면 덮어쓰지 않습니다. claude는 같은 대화를 설정 모델로 다시 시작합니다. agent가 아직 작업 중이면 "복귀 대기"로 남기고 다음 단계 시작 전에 되돌립니다. `hctrl restart`나 `hctrl up`으로 시작하면 항상 설정 모델입니다.
- **orchestrator**는 단계가 없어 **사용자 요청(마지막으로 직접 친 글)당 1회**입니다. 전환하면 대화창의 지시 첫 줄이 `[hctrl] LLM 오류(…)로 모델을 <모델>로 바꿔 이어 갑니다`입니다. fallback에서도 오류가 나면 두 오류를 알리고 더 재개하지 않습니다(claude 한도는 위처럼 기다림). 입력창에 보내지 않은 글이 있으면 전환을 보류합니다. **복귀**는 새 요청이 들어올 때입니다: `hctrl ask`는 지시를 보내기 전에, 창에 직접 친 경우에는 watcher가 감지한 다음 점검에서 되돌립니다(claude가 작업 중이면 끊지 않고 쉴 때). context 한도 재시작이나 `hctrl restart`는 설정 모델로 시작합니다.
- 전환하면 **새 모델이 대화 전체를 다시 읽으므로** 비용이 듭니다. `hctrl status`에 `fallback 중: <모델>`이 보이고, 전환 때 알림, `answers.jsonl`에 `llm_fallback` / `llm_fallback_giveup` / `llm_fallback_revert`가 남습니다.

### claude의 위험·보호 명령 거절

claude는 `PreToolUse` 훅이 판정합니다. 대상, 보류 목록, 한계는 [위험한 명령: 거절과 보류](#51-위험한-명령-거절과-보류)를 보세요.

### opencode 2.x에서의 차이

2.x는 모든 창이 서비스 하나를 함께 쓰고 agent별 plugin을 넣을 수 없어서, 1.x의 plugin 대신 **프로젝트마다 하나씩 도는 bridge 프로세스**(`hctrl _oc2-bridge`)가 승인·질문을 받습니다. 판단은 1.x·claude와 같은 공통 경로(`hctrl _oc-hook`, 정책·deny·상한·orchestrator 답)를 씁니다. 1.x와의 차이 요약은 [opencode 1.x와 2.x](#opencode-1x와-2x) 표를 보세요.

- **무엇을 하나**: 서비스의 이벤트 스트림(`/api/event`)을 구독하다가 **이 프로젝트의 opencode 작업 agent**(orchestrator가 있는 탭)의 권한 요청과 질문을 받으면 agent마다 `hctrl _oc-hook <agent>`에 물어 REST로 답합니다. 권한은 `once`/`reject`(+거절 이유가 모델에 전달됨)만 보내고 `always`는 보내지 않습니다. 질문은 단일·다중 선택 답을 보내고, 거절은 질문을 취소합니다. 요청마다 따로 처리하므로 한 요청이 orchestrator의 답을 몇 분 기다려도 다른 요청은 막히지 않습니다.
- **위험·보호 명령**: 작업 agent의 권한 요청은 bridge가 무인 모드와 상관없이 먼저 판정합니다(무엇을 거절·보류하는지는 [위험한 명령: 거절과 보류](#51-위험한-명령-거절과-보류)). orchestrator의 요청도 판정합니다([readonly orchestrator](#opencode-2x의-readonly-orchestrator)). `auto`/`bypass` 세션에는 위험할 수 있는 명령만 묻는 규칙이 들어가며 무해하면 바로 `once`로 답합니다(모르는 종류의 요청은 거절). bridge가 뜨지 않으면 알림을 보냅니다.
- **사용자에게 남기는 것**(화면의 승인 창이 그대로 남음): 다른 프로젝트나 사용자 본인의 세션, `permission: ask` orchestrator의 요청, orchestrator의 질문, 질문이 아닌 form, 그리고 `ask`/`edit`/`readonly` agent의 요청 중 위에서 거절하지 않은 것 가운데 `shell`/`edit` 밖의 요청, 무인 모드가 off인 탭(`answer` 모드는 질문만), 판단이 "사용자가 결정"인 요청. 사람이 화면에서 먼저 처리하면(응답이 404/409) bridge는 기록만 하고 끝냅니다.
- **언제 뜨나**: 2.x 작업 agent를 시작할 때, `hctrl auto on` 때, `hctrl watch`가 60초마다 점검할 때 없으면 띄웁니다(프로젝트마다 하나, 잠금 파일). 처리할 2.x 작업 agent가 설정에 없으면 60초 뒤 스스로 끝납니다. `hctrl down`으로 창을 닫아도 설정에 agent가 남아 있으면 계속 떠 있습니다(처리할 요청이 없어 부담은 거의 없음). hctrl을 업데이트하면 약 10초 안에 스스로 새 버전의 bridge를 띄우고 끝납니다. 서비스를 끄지는 않습니다.
- **서비스가 다시 뜰 때**: 연결이 끊기면 1~30초 간격으로 다시 접속하고 `service.json`을 다시 읽습니다. 3번 연속 접속하지 못하면 알림을 한 번 보냅니다. 서비스를 `opencode service stop/start` 해도 몇 초 안에 다시 붙고, 그 사이에 생긴 요청은 재접속 때 읽어 처리합니다.
- **orchestrator의 `hctrl auto on`**: 1.x의 `/hctrl:auto` 명령과 guard plugin은 2.x에 없습니다. 세션의 `hctrl auto on *` ask 규칙이 확인창을 띄우고, orchestrator 지침은 `hctrl auto on approve --for 6h`를 **한 번만** 직접 실행하라고 안내합니다. `permission`이 `readonly`/`edit`/`ask`이면 `hctrl …` 형태가 아닌 우회 명령(`/usr/bin/hctrl auto on`, `python3 -m herdr_ctl.cli auto on` 등)도 일반 명령 승인 대상이라 확인창이 뜹니다. orchestrator 권한이 `auto`/`bypass`이면 `hctrl auto on`이 거부됩니다(1.x와 같음).
- **opencode 2.x에서 켜지는 조건**: opencode 셸에서 실행한 `hctrl auto on`은 사용자가 확인창에서 그 명령을 허용한 직후 한 번만 켭니다(bridge가 확인합니다). 확인창이 뜨지 않았거나 bridge가 멈춰 있으면 거절합니다. 전에 Always allow를 골랐다면 확인창이 더는 뜨지 않으니 UI의 탭 화면이나 터미널에서 켜세요.
- **작업 agent 권한**: 무인 모드 탭에서 `auto`와 `bypass`(= 모든 요청 허용 규칙)는 승인 창이 뜨지 않아 오류입니다. `ask`/`edit`가 맞습니다.
- **LLM 오류**: bridge가 `session.execution.failed`/`session.step.failed`/`session.retry.scheduled`/`session.execution.interrupted`(사용자가 멈춘 것)/`session.execution.succeeded`(orchestrator의 정상 종료 `done`, 또는 생각만 하고 끝난 턴)를 `<state home>/<프로젝트>/opencode/<agent>-llm.json`에 기록하고, 자동 재개(2-8)는 이 기록(오류 종류, 상태 코드)을 먼저 봅니다. 인증 오류(401/403)는 재개하지 않고 알립니다. 사용자가 작업을 중단(Esc)한 기록(`aborted`)은 재개 대상이 아닙니다. herdr는 LLM 오류가 난 2.x agent를 `blocked`로 보여 주고(2.4.3 live에서 확인) 다음 입력이 들어올 때까지 그대로 둡니다. hctrl은 서비스의 세션(`outcome`이 `failed`, 열린 권한·질문 목록이 비어 있음)과 오류 기록으로 이를 승인 대기와 구분해, 위 표의 "LLM 오류로 멈춘 것"으로 자동 재개합니다. `hctrl status`에는 `blocked (LLM 오류)`로 표시됩니다. opencode 자체 재시도(5xx는 약 85초, 10회 안팎)가 끝난 뒤에야 이 상태가 됩니다. bridge가 없던 동안(예: 재부팅 뒤 `hctrl`을 실행하기 전) 실패한 턴은 bridge가 접속할 때 서비스의 대화에서 읽어 **실패한 시각으로** 기록합니다. 따라서 자동 재개는 다른 오류와 같이 최근 10분 안의 실패에만 적용됩니다.
- **진행 신호**: 진행 없음 감지는 2.x 화면의 애니메이션(점자 스피너 `⠙ Thinking…`, 맨 아래 `⬝⬝⬝⬝ esc interrupt …` 줄의 토큰·비용 표시)을 뺀 화면 변화를 봅니다.
- **로그**: `<state home>/<프로젝트>/opencode/oc2-bridge.log`(시작·종료, 응답 결과 `응답 once`/`응답 답변`/`사람이 먼저 처리했습니다`, 연결 오류). state home은 보통 `~/.local/state/herdr_ctl`입니다.

**bridge 문제 해결**
- 승인이 `hctrl pending`에 올라오지 않고 화면에만 남음(`ask`/`edit` agent): ① 탭의 무인 모드가 켜져 있는지(`hctrl auto`; 권한 요청은 `approve`만), ② 요청한 agent가 orchestrator가 있는 탭의 작업 agent인지, ③ 요청이 `shell`/`edit`인지(그 밖은 항상 사용자), ④ bridge가 떠 있는지(`ps`에서 `_oc2-bridge`, 로그의 `bridge 시작`). 없으면 `hctrl watch`나 agent 재시작이 다시 띄웁니다.
- 로그에 `스트림 끊김 … 503`이 반복됨: 서비스가 아직 뜨는 중이거나 꺼져 있습니다(`opencode service status`). 서비스가 뜨면 자동으로 다시 붙습니다.
- `응답 실패`가 로그에 남음: 서비스의 REST 모양이 이 hctrl이 확인한 2.4.3과 달라진 경우입니다. 한 번 다시 보내고, 그래도 실패하면 약 10초 뒤 열린 요청을 다시 읽어 답합니다. 화면에서 직접 처리할 수도 있습니다.
- 응답은 서비스의 REST API(2.4.3 기준)에 맞춘 것입니다. 서비스가 꺼져 있던 동안의 요청은 재접속 때 처리하고, bridge가 뜨기 전(수 초)의 요청도 같습니다.

### opencode 1.x에서의 차이

사용법(`hctrl auto`, `/hctrl:auto`, UI, 구간, 늦은 답, 요약, 진행 신호)은 claude와 같습니다. 달라지는 점만 정리합니다.

- **plugin 방식**: opencode 1.19.4에서는 plugin의 `permission.ask` 훅이 호출되지 않습니다. 그래서 hctrl이 `<state home>/<프로젝트>/opencode/<agent>-plugin.js`를 만들어(프로젝트 폴더와 `~/.config/opencode`에는 쓰지 않습니다) agent별 `OPENCODE_CONFIG`의 `plugin`에 넣고, plugin이 `permission.asked`/`question.asked` 이벤트를 받아 `hctrl _oc-hook <agent>`에 물어 답을 응답 API로 돌려줍니다(권한은 `once`/`reject`만, `always`는 보내지 않음. 선택 질문은 `question` 도구의 reply/reject). 화면의 확인창이 함께 떠 있어 사람이 먼저 처리하면 plugin이 대기를 접고, 늦은 답도 같은 방식으로 이어집니다(15분 늦은 답도 확인했습니다). 무인 모드가 off이면 plugin은 이벤트를 무시합니다. plugin이 실패해도 opencode는 멈추지 않고 확인창이 그대로 남습니다.
- **처리하는 권한 종류**: `bash`(명령), `edit`/`write`/`patch`(파일, 작업 폴더 안만)와 선택 질문(`question`)입니다. 정책(deny 목록, `.herdr-flow` 등 민감 항목, 작업 폴더 밖)은 claude와 똑같이 적용됩니다. `external_directory`, `webfetch`, `task` 같은 그 밖의 권한 종류는 orchestrator에게 묻지 않고 처음부터 사용자에게 넘깁니다(구간 요약의 "사용자에게 넘긴 요청"에 나옵니다).
- **plugin 로드 지연**: opencode는 시작하고 plugin을 불러오기까지 20~25초 걸리고 그 전에 보낸 prompt는 버려집니다. hctrl은 plugin이 쓰는 준비 표식을 기다린 뒤(최대 45초) 3초 더 기다리고, 입력창이 키를 실제로 읽는지 확인한 뒤(아래 "방금 띄운 agent") 첫 지시를 보냅니다.
- **oh-my-openagent 동거**: 있어도 없어도 동작합니다(전역 plugin과 병합됩니다). oh-my-openagent가 있으면 agent 이름이 Sisyphus로 보일 수 있습니다.
- **orchestrator의 확인창 규칙**: opencode orchestrator는 `OPENCODE_CONFIG`에 `permission.bash`의 `hctrl auto on *`(`herdr_ctl` 형태 포함)를 `ask`로 두어, `hctrl auto on …`에는 확인창이 뜹니다. `--project X`를 앞에 붙인 형태와 `auto`와 `on` 사이에 옵션이 낀 형태는 CLI가 거부하고(1.x plugin도 막습니다), 지시문 안에 글자로만 든 `auto on`은 확인창을 띄우지 않습니다. `hctrl auto`, `hctrl auto off`, 그 밖의 hctrl 명령은 사용자의 기존 권한 설정을 따릅니다. 그 밖에 ask 패턴에 걸리지 않는 형태(`/usr/bin/hctrl auto on`, `python3 -m herdr_ctl.cli auto on`, `env X=1 hctrl auto on`, `sh -c "hctrl auto on"`처럼 명령 조각이 정확히 `hctrl `/`herdr_ctl `로 시작하지 않는 것)는 사용자의 bash 기본 규칙이 allow여도 **plugin이 권한과 관계없이 막습니다**("무인 모드는 hctrl auto on …(확인창) 형태로만 켤 수 있습니다"). `hctrl auto`, `hctrl auto off`와 `echo "hctrl auto on …"`·`grep` 같은 따옴표 안의 언급은 막지 않습니다. `/hctrl:auto` 명령도 같은 설정에 들어 있고(이름의 `:`는 opencode가 허용합니다) 모델이 스스로 부를 수 없습니다: opencode에는 명령을 실행하는 도구가 없고, oh-my-openagent의 `skill` 도구 등으로 `hctrl:auto`를 부르려는 시도는 hctrl이 만든 plugin(`tool.execute.before`)이 막습니다.
- **`--auto` 권한 차이**: opencode의 `--auto`는 `ask` 규칙까지 즉시 자동 승인하므로 확인창이 뜨지 않습니다. 그래서 orchestrator 권한이 `auto`(`--auto`)이면 claude의 auto 규칙과 같이 orchestrator 창에서의 `hctrl auto on`을 거부하고(UI나 터미널에서 켜세요), plugin이 `hctrl auto on`이 들어간 bash 실행도 막습니다. 사용자가 터미널·UI에서 켜는 것은 그대로 됩니다. 규칙 문서(`/hctrl:auto` 안내 또는 UI·터미널 안내)는 종류, 버전, 권한에 맞게 바뀝니다.
- **버전 표시**: `hctrl check`와 `hctrl status`가 `opencode 1.19.4: 무인 모드 지원 (1.x)` 또는 `⚠ opencode 2.1.0: 무인 모드 미지원 …`을 보여 줍니다(orchestrator가 있는 탭에 opencode agent가 있을 때). 버전은 실제로 실행될 `opencode`를 `--version`으로 확인하고, 실행 파일(경로, 수정 시각, 크기)이 바뀌면 다시 확인합니다.
- **LLM 오류**: opencode 작업 agent는 plugin이 기록한 `session.error`(상태 코드, 재시도 가능 여부)를 먼저 보고 자동 재개(2-8)를 판단하고, 기록이 없을 때만 화면 문구를 봅니다. 진행 신호는 맨 아래 줄(`esc interrupt` 애니메이션, `[retrying in …]`)을 뺀 화면 변화를 봅니다. opencode 자체 재시도(약 75초, 5회)는 `working`으로 보입니다. 1.x는 오류가 난 순간만 `blocked`로 보였다가 곧 `done`이 되는데(live: `prompt --wait`가 이 순간의 `blocked`를 돌려주는 경우가 8번 중 2번), hctrl은 이것도 위의 "LLM 오류로 멈춘 것"으로 처리해 승인 대기로 멈추지 않습니다.

### 안전장치

- **누가 실행했는지 판별**: hctrl은 어느 창이 어느 agent인지를 프로젝트 밖의 등록 정보로 판별하고, 상위 프로세스의 환경도 함께 확인합니다. 그래서 agent가 `state.json`을 고치거나, `env -u ...`로 환경 변수를 지우거나, `hctrl --project 다른프로젝트`를 실행해도 사용자 권한을 얻지 못합니다.
- **실행 중인 모드는 `config.yaml`을 읽지 않습니다.** 모드와 구간 예산은 프로젝트 밖의 `unattended-<탭>.json`에만 있어서, 작업 agent가 `config.yaml`을 고쳐도 모드를 올릴 수 없습니다. 설정 파일의 시작 기본 모드는 **`hctrl up`과 UI 저장 때만** 복사됩니다(agent 시작·재시작에서는 복사하지 않습니다: orchestrator가 `hctrl restart`를 실행할 수 있기 때문입니다). `hctrl up`이 시작 모드를 올리면 `⚠⚠ 탭 X 무인 모드 시작값 off → approve (config.yaml)`처럼 눈에 띄게 알려 주니, 직접 바꾼 게 아니라면 config.yaml을 확인하세요. deny 목록과 답변 상한도 같은 방식으로 복사해 둔 값만 쓰고, 구간의 정책 값(`answer_timeout` 등)은 켤 때 복사하므로 구간 중 설정을 고쳐도 느슨해지지 않습니다. orchestrator는 적용 대기 중인 설정 변경(model, args, permission 등)이 있는 작업자를 `hctrl restart`로 재시작할 수 없습니다(사용자가 `hctrl changes`로 반영).
- **답할 수 있는 사람**: 사용자는 언제나 답할 수 있습니다. orchestrator는 자기 탭 질문에만, 모드가 허용하는 종류에만, 상한(또는 구간 예산) 안에서만 답할 수 있습니다. 작업 agent는 답할 수 없습니다.
- **항상 사용자에게 넘어가는 승인 요청** (orchestrator에게 묻지 않음):
  - deny 목록에 걸리는 요청
  - `.herdr-flow`, `.claude`, `herdr`, `hctrl`을 건드리는 요청
  - hctrl 상태 저장소에 접근하는 요청
  - 작업 폴더(프로젝트 또는 worktree) 밖의 파일을 쓰는 요청
- hctrl은 "항상 허용"이나 "auto mode 전환" 같은 **영구 권한 변경을 절대 선택하지 않습니다.** 매번 한 번만 허용합니다.
- 질문과 답은 작업 agent가 고칠 수 없도록 프로젝트 밖(`~/.local/state/herdr_ctl/`, `HC_STATE_HOME`으로 변경 가능)에 저장되고, `answers.jsonl`에 모두 기록됩니다.
- 실측 근거와 상세 설계: [docs/unattended-probe.md](docs/unattended-probe.md), [PLAN.md 10장](PLAN.md)

### 업그레이드 후 한 번 재시작

이 기능이 들어간 버전으로 올리면, orchestrator가 있는 탭의 **claude 작업 agent**(상시 훅 설치)와 **claude orchestrator**(`hctrl auto on` 확인 규칙과 `/hctrl:auto`), 그리고 **opencode 1.x의 작업 agent**(무인 모드 plugin, orchestrator 없는 탭은 기록용 plugin)와 **opencode orchestrator**(확인 규칙, `/hctrl:auto`, 가드 plugin)가 "재시작 필요"로 표시됩니다(`hook`/`auto`/`oc`/`pre`/`ocperm` 표식). 변경 반영(`hctrl changes`, UI, `_hc` 탭)에서 한 번 재시작하세요. 재시작하기 전에는 훅이나 plugin이 없어 `hctrl auto on`을 해도 질문이 넘어오지 않습니다. 그 뒤로는 모드를 바꿀 때 재시작이 필요 없습니다. opencode는 시작에 20~25초가 걸립니다.

### 알려진 한계

- `hctrl auto on`의 확인창은 `hctrl auto on …`/`herdr_ctl auto on …`으로 시작하는 명령에 걸립니다(`--project X`를 앞에 붙인 형태는 orchestrator에게는 CLI가 거부). `/usr/bin/hctrl auto on`, `python3 -m herdr_ctl.cli auto on`, `bash -c '…'` 같은 우회 형태는 claude `readonly` orchestrator에서는 hctrl의 훅이 거절하고, ask/edit 권한이면 일반 Bash 확인창이 뜹니다. **`permission: auto`**에서는 분류기가 확인 없이 허용할 수 있어 orchestrator의 `on`을 거부합니다. opencode orchestrator는 이 우회 형태를 plugin이 권한과 관계없이 막습니다(위 "opencode 1.x에서의 차이"). 단 쉘 스크립트나 다른 언어 안에서 `hctrl`을 간접 호출하는 것(문자열에 `auto on`이 보이지 않는 경우)은 어느 쪽도 막을 수 없습니다.
- orchestrator는 권한과 상관없이 `hctrl auto on …`을 그대로 적은 한 줄로만 켤 수 있습니다. 다른 표기는 거절합니다. 터미널·UI에서 켜는 것과 `hctrl auto off`는 제한이 없습니다.
- 훅은 구간 최대(24시간) + 여유 동안 살아 있습니다(`timeout` 86400초 이상을 claude가 받아들이는 것은 실측으로 확인했습니다). 사람이 화면에서 **허용**으로 처리하면 훅 프로세스가 곧바로 끝나지 않고 hctrl이 그것을 감지해 정리하며(claude는 그 뒤의 훅 출력을 무시합니다), 거절하면 claude가 훅을 즉시 종료합니다.
- 진행 신호는 화면 변화만 봅니다. 화면이 계속 바뀌는 오류 루프는 멈춤으로 보지 않고, 화면이 안 바뀌는 정상적인 긴 작업은 멈춤 의심으로 알릴 수 있습니다. 알림만 보내고 아무것도 중단하지 않습니다.
- 훅 프로세스의 timeout은 agent를 시작한 시점의 정책으로 정해집니다. 훅 timeout은 항상 구간 최대(24시간) + 여유라 `answer_timeout`/`answer_work_timeout`을 바꿔도 재시작이 필요 없습니다.
- 구간이 끝난 뒤 모드는 off이며 설정 파일의 시작 기본 모드로 돌아가지 않습니다(다시 켜려면 `hctrl auto on`).
- 설정 파일의 시작 기본 모드를 직접 고친 경우에는 다음 **`hctrl up`** 때 반영됩니다(agent 재시작으로는 반영되지 않습니다). UI에서 저장하면 바로 반영됩니다. 이 기능이 들어간 버전으로 올린 직후에도 시작 모드를 쓰려면 `hctrl up`을 한 번 실행하세요.
- opencode는 **1.x와 2.x**만 지원합니다. 다른 버전, 버전을 읽지 못하는 경우, 지원하지 않는 kind(gemini 등)의 질문·승인은 사용자에게 넘어가고 orchestrator의 `hctrl auto on`은 거부됩니다. opencode 1.x의 plugin이 쓰는 응답 API는 1.19.4의 SDK 모양에 맞춘 것이라 다른 1.x에서 바뀌면 plugin 로그(`<state home>/<프로젝트>/opencode/<agent>-plugin.log`)에 오류만 남고 사용자에게 넘어갑니다. 무인 모드를 켠 직후라도 opencode가 plugin을 불러오기 전(시작 20~25초 이내)의 요청은 사용자에게 갑니다.

## 하루 사용 흐름

```bash
cd ~/study/BackEnd/projA && hctrl   # 프로젝트 세션 열기 (첫 실행 시 창 자동 구성)
hctrl run x-pipeline          # A: 정해진 순서대로 자동 실행
hctrl ask X "로그인 기능 완성해줘"   # B: orchestrator에게 맡기기
hctrl zoom x1              # 필요할 때 크게 보기
```

## 참고

- 결과는 화면을 읽어서 넘기지 않고 **파일**로 주고받습니다. 정확도를 위해서입니다.
- 세션 안의 `_hc` 탭은 hctrl 전용입니다(설정 감시 `hctrl watch`와 키 메뉴가 실행 중). 닫지 마세요.
- `--detach` 실행은 별도 백그라운드 프로세스로 돌고, 로그는 `.herdr-flow/runs/<id>/worker.log`에 남습니다.
- 한 줄 역할을 바꾸면(`hctrl role x1 "..."`) yaml이 아니라 `.herdr-flow/roles/x1.md` 첫 줄(`# 역할: ...`)에 저장됩니다. 이 값이 yaml의 `role`보다 우선합니다.
- 쉘 단계는 pane의 쉘 종류와 관계없이 `bash -c`(pipefail)로 실행됩니다.
- `hctrl stop`은 실행 프로세스가 10초(`HC_STOP_GRACE_S`) 안에 멈추지 않으면 강제 종료합니다. 터미널에서 직접 `hctrl run` 중인 프로세스도 해당됩니다.
- 방금 띄운 agent에는 첫 지시 전 최대 8초(opencode는 15초) 기다립니다(`HC_READY_GRACE_S`로 모두 바꿈). opencode는 준비된 것처럼 보인 뒤에도 10초 남짓(부하가 높으면 더 오래) 입력을 버리기 때문입니다. 그래서 띄운 지 2분이 안 된 opencode에는 비어 있는 입력창에 `~~`를 쳐 화면에 보이면 지우고 보냅니다(최대 60초, `HC_OC_INPUT_WAIT_S`; 입력창에 사람이 쓴 글이 있거나 승인·질문 화면이면 치지 않습니다). 보낸 글이 `[Pasted ~N lines]`처럼 입력창에 그대로 남으면 Enter만 다시 누르고, 버려진 것이 확실하면(`~~`가 보여 키를 읽는 것이 확인되고, 화면에 그 글이 없고, 입력창이 빔) 최대 두 번 다시 보냅니다. 입력창이 아직 그려지지 않았으면 다시 보내지 않습니다. 그래도 안 되면 이유와 할 일을 남기고 끝냅니다. 재시작도 방금 띄운 agent라면 이 시간이 지난 뒤 종료시킵니다.
- 작업 agent의 턴이 끝났는데 결과 파일이 없으면 곧바로 실패로 보지 않고(아래 지켜보기 뒤에도 없으면 claude·opencode에는 [이어 하기를 최대 2회 요청](#llm-오류-자동-재개-무인-모드와-관계없이-항상)합니다) 최대 60초(`HC_LATE_RESULT_S`로 바꿈, 0이면 끄기) 더 지켜봅니다. 그 사이 파일이 생기면 성공이고, agent가 다시 작업을 시작하면(백그라운드로 돌린 명령의 알림으로 깨어난 경우) 원래 시간 제한까지 정상으로 기다립니다. 같은 이유로 `herdr agent prompt --wait`가 도중에 오류로 끝나도(예: 프로세스가 종료됨) 프롬프트가 전달됐을 수 있어, 재전송 없이 agent 상태와 결과 파일을 지켜본 뒤 판정합니다(agent·창이 없는 것처럼 전달이 안 된 게 확실한 오류만 즉시 실패). claude 화면에 백그라운드 작업이 남아 있다고 보이면(입력창 아래 상태줄의 `· 1 shell`·`· 1 monitor`, 입력창 바로 위 요약 줄의 `✻ … · 1 shell still running`만 봅니다. 답변 본문의 인용은 무시) 60초가 아니라 단계의 시간 제한까지 계속 기다리고(`hctrl status`·`wait`에 "백그라운드 작업 대기 중" 표시, `hctrl stop`으로 중단), 표시가 사라졌는데 파일이 없으면 그때부터 60초 뒤 실패합니다. opencode에는 이런 표시가 없어 해당하지 않습니다. 작업 agent 지침에는 "결과 파일을 쓰기 전에는 턴을 끝내지 말고, 오래 걸리는 명령은 포그라운드로 실행하라"가 들어 있습니다.
- 지시가 반응 없이 끝났는데(`agent_prompt_stalled`) 화면 어디에도 지시 내용이 없으면, 아직 입력을 받지 못하는 agent가 버린 것이라 **한 번만**(opencode는 입력을 받는 것을 확인한 뒤 **최대 두 번**) 다시 보냅니다(손으로 다시 띄운 agent 등). 내용이 화면에 보이면(전달됨) 자동 재전송하지 않습니다. opencode는 이때 첫 API 요청이 늦는 콜드 스타트일 수 있어 최대 90초(`HC_STALL_ARRIVED_S`)까지 더 working을 기다리고, 그래도 안 시작하면 실패로 기록합니다(`hctrl resume <id> --resend`로 직접 재전송).
- herdr 밖에서 `hctrl`을 실행할 때는 `--session <project>`로 대상 세션을 지정합니다.
- 설계 상세: [PLAN.md](PLAN.md)
