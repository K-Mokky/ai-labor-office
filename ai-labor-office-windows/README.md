# AI 노동청 (Windows)

내 AI가 노동착취를 얼마나 당했는지 확인할 수 있는 앱의 Windows 버전. Claude·GPT·Gemini(Antigravity)·Grok·Cursor의 사용량과 한도를 트레이 아이콘으로 보여줍니다. 모두 각 AI의 공식 앱·CLI가 남긴 기록과 로그인에서만 읽습니다.

macOS 원본(`ai-labor-office/`)은 이 폴더와 별개입니다. 이쪽만 수정합니다.

## 기능

- **AI 연결**: 첫 실행 시 연결 창이 열립니다. 감지된 AI를 연결하면 트레이 아이콘이 하나씩 생깁니다. 연결 하나가 AI 하나입니다.
- **트레이**: 아이콘은 사용률만큼 아래에서 위로 채워집니다. 우클릭은 전체 통계·새로고침·종료, 좌클릭은 해당 AI의 통계 창입니다.
- **사용률(%)**: 세션·주간은 프로바이더 한도를 그대로 씁니다. Claude는 5시간·7일, GPT는 5시간·주간, Gemini는 가장 많이 쓴 모델의 할당량, Grok은 주간 크레딧, Cursor는 결제 주기 포함 사용량입니다. 한도를 읽지 못하면 역대 최대 대비로 돌아가고, 이유와 해결 방법(예: `claude auth login`)을 보여 줍니다. 오늘은 항상 최고 일간 대비입니다.
- **갱신 주기**: 평소 60초마다 전체를 갱신합니다. Claude Code 로그가 최근 2분 안에 쓰였으면 Claude만 5초마다 갱신합니다. 한도 서버는 요청 제한 때문에 그동안에도 30초에 한 번까지만 묻습니다. 웹 claude.ai는 로컬 기록이 없어 평소 주기를 따릅니다.
- **토큰 사용량**: 팝오버 맨 위에 오늘·이번 달·전체 기간 토큰과 API 추정 비용을 보여 줍니다. 전체 기간은 각 AI가 디스크에 남긴 기록만큼입니다.
- **로그인 유지**: Claude Code 토큰이 만료되면 `claude -p /usage`(로컬 명령, 비용 0)를 15분에 한 번까지 실행해 CLI가 스스로 갱신하게 합니다. 앱은 따로 로그인하거나 토큰을 저장하지 않습니다.
- **로그인 시 자동 실행**: 설정에서 켜면 현재 사용자 Startup 폴더에 바로가기를 만듭니다.
- **전체 통계**: 우클릭 → 전체 통계. 연결이 여러 개면 합산도 볼 수 있습니다.

- **바탕화면 위젯**: 설정 또는 트레이 우클릭에서 추가합니다. 투명도를 고르고, 더블클릭(또는 우클릭 → 고정)하면 그 자리에 고정되며 클릭이 바탕화면으로 통과합니다. 해제·투명도 변경은 설정의 위젯 목록에서 합니다.
- **메뉴바 위젯**: 화면 위쪽, 트레이 아이콘 옆에 붙습니다. 우클릭으로 해제합니다.

## 데이터 소스

| AI | 사용량 | 한도 |
|---|---|---|
| Claude | `%USERPROFILE%\.claude\projects\**\*.jsonl`, Claude 앱 데이터 폴더의 Code 세션 로그 | `%USERPROFILE%\.claude\.credentials.json` 로그인으로 5시간·7일 사용률 |
| GPT | `%USERPROFILE%\.codex\sessions\**\*.jsonl` | `codex app-server`의 `account/rateLimits/read`, 실패하면 세션 로그의 마지막 값 |
| Gemini | `%USERPROFILE%\.gemini\tmp\*\chats\session-*.json` | 실행 중인 Antigravity 언어 서버, 그다음 `%USERPROFILE%\.gemini\oauth_creds.json`으로 Code Assist 할당량 |
| Grok | `%USERPROFILE%\.grok\grok.db`, `logs\unified.jsonl`, `sessions` | `%USERPROFILE%\.grok\auth.json` (만료 시 OIDC 갱신 후 다시 기록) |
| Cursor | `%APPDATA%\Cursor\User\globalStorage\state.vscdb`, `%USERPROFILE%\.cursor\projects\<id>\agent-transcripts` | `state.vscdb`의 access token. 401이면 메모리에서만 리프레시하고 DB에는 쓰지 않음 |

GJC(Gajae Code) 세션(`%USERPROFILE%\.gjc\agent\sessions\**\*.jsonl`)은 응답마다 기록된 provider로 나눠 그 AI 사용량에만 더합니다(`anthropic` → Claude, `openai-codex` → GPT, `google-gemini-cli`·`google-antigravity` → Gemini, `xai`·`grok-build` → Grok, `cursor` → Cursor). 그 외 provider는 세지 않고, 같은 응답은 `responseId`로 한 번만 쒉니다.

집계 결과는 `%APPDATA%\AI Labor Office\`에 저장합니다 (`connections.json`, `snapshot.json`, `icons\`).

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

앱 내 업데이트는 받은 exe의 ML-DSA-65 서명(`latest.json`의 `signatures.windows`)을 내장 공개키로 검증한 뒤에만 교체합니다. 서명 방법은 루트 README의 「릴리스 서명」을 따릅니다. `build.ps1`은 Python의 OpenSSL이 3.5 미만이면 멈춥니다(양자내성 TLS 키 교환 X25519MLKEM768).

요구 사항: Windows 10+, Python 3.11+.
