# claude 입력창의 흐린 글자 (실측)

측정일: 2026-12-09. Claude Code **2.1.339**, herdr 0.9.5, 모델 haiku. 버리는 herdr 세션(`XDG_CONFIG_HOME` 분리),
`claude --setting-sources '' --settings <scratch 파일 {"promptSuggestionEnabled": true}> --strict-mcp-config --tools ''`,
환경변수 `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=true`. 사용자의 설정 파일은 바꾸지 않았다.

`herdr pane read <pane> --source visible --format ansi`로 본 입력창 줄:

| 상태 | 줄 (`ESC` = \x1b) | 글자만 읽은 옛 판정 |
|---|---|---|
| 첫 화면 안내문 | `❯ ESC[0mESC[2mTry "fix typecheck errors"ESC[0m` | 빈 칸(예외 처리) |
| 응답 뒤 다음 지시 제안 | `❯ ESC[0mESC[2mwrite a test for itESC[0m` | **쓰다 만 글로 오판** |
| 사용자가 일부 입력 | `❯ write a te` (흐림 없음) | 글 |

- 제안과 안내문은 **SGR 2(흐림)**, 입력한 글은 속성이 없다. 커서를 글 중간에 옮겨도 반전(SGR 7) 표시는 나오지 않았다.
- 제안은 처음 두 번의 짧은 응답 뒤에는 없었고, 되묻는 응답 뒤에 나타났다.
- hctrl은 claude 창을 `--format ansi`로 읽어 흐린 글자를 뺀 뒤 판정한다(`orchresume.without_dim`).
- 확인 못 함: 다른 Claude Code 버전, 클라이언트가 붙어 포커스가 있는 창.
