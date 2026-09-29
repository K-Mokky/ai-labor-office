# AI 노동청 (Windows)

내 AI가 노동착취를 얼마나 당했는지 확인할 수 있는 앱의 Windows 버전. Claude(GJC·Claude Code)·GPT(Codex CLI)·Gemini(Gemini CLI)·Cursor·Grok 사용량을 트레이 아이콘으로 보여줍니다.

macOS 원본(`ai-labor-office/`)은 이 폴더와 별개입니다. 이쪽만 수정합니다.

## 기능

- **AI 연결**: 첫 실행 시 연결 창이 열립니다. 감지된 소스를 연결하면 트레이 아이콘이 하나씩 생깁니다.
- **트레이**: 아이콘은 사용률만큼 아래에서 위로 채워집니다. 우클릭은 전체 통계·새로고침·종료, 좌클릭은 해당 AI의 통계 창입니다.
- **사용률(%)**: 세션·주간은 프로바이더 한도를 그대로 씁니다. Claude는 Anthropic 5시간·7일, Codex는 ChatGPT 5시간·주간, Grok은 SuperGrok 주간 크레딧, Cursor는 결제 주기 포함 사용량입니다. 한도를 읽지 못하면(Gemini) 역대 최대 대비로 돌아갑니다. 오늘은 항상 최고 일간 대비입니다.
- **한도 계정 연결**: `127.0.0.1:54545`로 Claude OAuth 콜백을 받아, CLI를 열지 않아도 5시간·7일 한도를 갱신합니다. 포트가 막혀 있으면 코드 붙여넣기로 폴백합니다.
- **로그인 시 자동 실행**: 설정에서 켜면 현재 사용자 Startup 폴더에 바로가기를 만듭니다.
- **전체 통계**: 우클릭 → 전체 통계. 연결이 여러 개면 합산도 볼 수 있습니다.

- **바탕화면 위젯**: 설정 또는 트레이 우클릭에서 추가합니다. 투명도를 고르고, 더블클릭(또는 우클릭 → 고정)하면 그 자리에 고정되며 클릭이 바탕화면으로 통과합니다. 해제·투명도 변경은 설정의 위젯 목록에서 합니다.
- **메뉴바 위젯**: 화면 위쪽, 트레이 아이콘 옆에 붙습니다. 우클릭으로 해제합니다.

## 데이터 소스

| 소스 | Windows 경로 |
|---|---|
| GJC | `%USERPROFILE%\.gjc\stats.db`, `%USERPROFILE%\.gjc\agent\sessions` |
| Claude Code | `%USERPROFILE%\.claude\projects\**\*.jsonl`, `%USERPROFILE%\.claude\.credentials.json` |
| Codex CLI | `%USERPROFILE%\.codex\sessions\**\*.jsonl` |
| Gemini CLI | `%USERPROFILE%\.gemini\tmp\*\chats\session-*.json` |
| Cursor | `%APPDATA%\Cursor\User\globalStorage\state.vscdb`, `%USERPROFILE%\.cursor\projects\<id>\agent-transcripts` |
| Grok | `%USERPROFILE%\.grok\grok.db`, `logs\unified.jsonl`, `sessions` |
| Claude 한도 | 자체 `oauth.json` → `%USERPROFILE%\.gjc\agent\agent.db` → `%USERPROFILE%\.claude\.credentials.json` |
| Grok 한도 | `%USERPROFILE%\.grok\auth.json` (만료 시 OIDC 갱신 후 다시 기록) |
| Cursor 한도 | Cursor `state.vscdb`의 access token. 401이면 메모리에서만 리프레시하고 DB에는 쓰지 않습니다 |

집계 결과는 `%APPDATA%\AI Labor Office\`에 저장합니다 (`connections.json`, `snapshot.json`, `oauth.json`, `icons\`).

macOS 키체인(`security find-generic-password`)은 Windows에 없습니다. Claude Code가 파일로 남긴 `.credentials.json`만 읽습니다.

## 실행

```powershell
py -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
py main.py
```

## 빌드

Windows에서 `.\build.ps1`을 실행하면 `release\AILaborOffice.exe`가 생깁니다. 저장소의 GitHub Actions(`.github/workflows/windows-exe.yml`)도 같은 단일 exe를 `ai-labor-office-windows/release/AILaborOffice.exe`에 커밋합니다. 수동 실행은 Actions의 `workflow_dispatch`입니다.

다운로드 페이지는 저장소 루트의 `index.html`입니다. GitHub Pages 원본은 `/`이고, 커스텀 도메인은 `ai-labor-office.mokky.store`입니다. Mac 버튼은 루트 `release/AI-Labor-Office-<버전>.dmg`, Windows 버튼은 이 폴더의 `release/AILaborOffice.exe`를 받습니다.

요구 사항: Windows 10+, Python 3.11+.
