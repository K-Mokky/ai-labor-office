# AI 노동청

내 AI가 노동착취를 얼마나 당했는지 확인하는 앱입니다. Claude, GPT, Gemini(Antigravity), Grok, Cursor 다섯 AI의 사용량과 한도를 한곳에서 봅니다. 모두 각 AI의 공식 앱·CLI가 남긴 기록과 로그인에서만 읽습니다.

현재 버전은 **3.1**입니다. Mac plist와 Windows `__version__`이 같은 번호를 씁니다.

| | macOS | Windows |
|---|---|---|
| 형태 | 메뉴바 앱 + WidgetKit 위젯 | 트레이 앱 + 바탕화면·메뉴바 위젯 |
| 구현 | Swift, Xcode 없이 `swiftc` | Python, PySide6 |
| 소스 | `ai-labor-office-mac/` | `ai-labor-office-windows/` |
| 배포 | `AI-Labor-Office-<버전>.dmg` | `AILaborOffice.exe` |
| 요구 사항 | macOS 14+, Apple Silicon, Xcode Command Line Tools | Windows 10+ 64비트. 소스 실행은 Python 3.11+ |

사용량은 각 AI의 공식 앱·CLI가 사용자 홈에 남긴 로컬 기록에서만 집계합니다. 한도는 그 앱·CLI의 로그인으로 프로바이더에 직접 묻습니다. 앱이 따로 로그인하거나 토큰을 저장하지 않습니다. 인터넷은 한도 조회와 업데이트 확인에만 씁니다. 계정 토큰, 자격 증명 파일, 세션 원문은 이 저장소에 두지 않습니다.

## 공통 기능

- **AI 연결**: 첫 실행 때 연결 화면이 열립니다. 이 컴퓨터에서 감지된 AI 중 원하는 것만 연결하면 아이콘이 하나씩 생깁니다. 연결 하나가 AI 하나입니다. 색은 연결할 때 고를 수 있고, 기본은 민트입니다.
- **게이지**: 아이콘은 사용률만큼 아래에서 위로 채워집니다. 100%면 아이콘이 가득 찹니다.
- **사용률**: 세션·주간은 프로바이더가 알려 주는 한도를 그대로 씁니다. Claude는 5시간·7일, GPT는 5시간·주간, Gemini는 가장 많이 쓴 모델의 할당량, Grok은 주간 크레딧, Cursor는 결제 주기의 포함 사용량입니다. 한도를 읽지 못하면 역대 최대 대비로 돌아가고, 팝오버에 이유와 해결 방법(예: `claude auth login`)을 보여 줍니다. 오늘은 항상 최고 일간 대비입니다.
- **갱신 주기**: 평소에는 60초마다 전체를 갱신합니다. Claude Code(CLI 또는 Claude 앱의 Code 세션)가 최근 2분 안에 로그를 썼으면 사용 중으로 보고 Claude만 5초마다 갱신합니다. 로컬 사용량은 5초마다, 한도 서버는 요청 제한(429) 때문에 30초에 한 번까지만 묻습니다. 웹 claude.ai는 로컬 기록이 없어 사용 중인지 알 수 없으므로 평소 주기를 따릅니다.
- **토큰 사용량**: 팝오버 맨 위에 오늘·이번 달(1일부터)·전체 기간 토큰을 보여 주고, 그 아래에 공개 단가로 추정한 API 비용을 적습니다. 전체 기간은 각 AI가 디스크에 남긴 기록만큼입니다. Claude Code는 기본 설정에서 30일이 지난 대화 기록을 지웁니다.
- **통계**: 아이콘을 누르면 해당 AI의 요약, 모델별 사용량, 기여 그래프가 열립니다. 연결이 여러 개면 전체 통계에서 합산도 볼 수 있습니다. API 비용 추정과 구독 한도는 단위가 다릅니다.
- **로그인 유지**: Claude Code 토큰은 몇 시간이면 만료됩니다. 만료되면 앱이 `claude -p /usage`(모델을 부르지 않는 로컬 명령, 비용 0)를 15분에 한 번까지 실행해 CLI가 스스로 갱신하게 합니다. 리프레시 토큰은 쓸 때마다 바뀌므로 앱이 직접 쓰지 않습니다. CLI 로그인 자체가 끊겼으면 팝오버의 **Claude 로그인** 버튼을 누릅니다. 앱이 `claude auth login`을 띄우고, CLI가 브라우저 로그인을 받아 자기 자격 증명에 저장합니다. 브라우저가 CLI에 닿지 못하면 페이지에 나온 코드를 팝오버에 붙여넣습니다.
- **로그인 시 자동 실행**: 설정에서 켤 수 있습니다.
- **업데이트**: 실행 시와 이후 주기적으로 최신 릴리스를 확인합니다. 자동 설치는 설정에서 끌 수 있습니다. 받은 설치 파일은 양자내성 서명(ML-DSA-65)을 앱에 내장된 공개키로 검증한 뒤에만 설치하고, 서명이 없거나 맞지 않으면 설치하지 않습니다. Mac에서 이 검증은 macOS 26 이상에서만 되므로, 그 아래 버전은 설치 페이지에서 직접 받습니다. 업데이트가 끝나면 그 업데이트에 쓴 설치 파일(예: 3.2로 업데이트했다면 3.2 설치 파일) 하나만 지웁니다. 다른 파일은 건드리지 않습니다.

한도 소진율은 로컬 로그로 재현할 수 없습니다. 한도 단위가 달러가 아니고, 플랜 상한도 디스크에 없기 때문입니다. 그래서 한도는 항상 프로바이더에 묻고, 실패하면 마지막으로 읽은 값을 기준 시각과 함께 초기화 시각까지만 보여 줍니다.

## macOS

메뉴바 앱입니다. 연결한 AI마다 상태 아이콘이 생기고, 클릭하면 그 AI의 팝오버가 열립니다.

- 아이콘별로 모양(앱 아이콘, 프로바이더 글리프, 차트), 색, 채움 기준(세션/오늘/주간)을 바꿀 수 있습니다.
- 우클릭에서 전체 통계를 엽니다.
- 위젯은 네 종류입니다. 기여 그래프, 요약, 모델별, 세션 링 게이지. 데이터 소스(합산/개별 AI)와 단위(비용/토큰)는 앱 설정에서 고릅니다.
- 위젯은 첫 실행 뒤 데스크탑 우클릭 → **위젯 편집**, 또는 알림 센터에서 **AI 노동청**으로 추가합니다.
- 자동 실행은 로그인 항목으로 등록합니다. 시스템이 ad-hoc 서명을 거부하면 사용자 LaunchAgent로 폴백하고, 앱이 자기 위치를 옮기면 다음 실행 때 그 경로를 갱신합니다.

집계 결과는 `~/Library/Application Support/AI Labor Office/`의 스냅샷·위젯 설정 파일에 저장됩니다. 위젯은 이 파일만 읽습니다.

### 빌드와 설치

`ai-labor-office-mac/`에서 실행합니다.

```sh
./build.sh          # build/AI Labor Office.app (ad-hoc 서명)
./build.sh install  # /Applications 에 설치 후 실행, 위젯 등록 확인
./build.sh dmg      # 버전별 DMG 생성
```

DMG에는 앱과 `/Applications` 심볼릭 링크가 들어 있어 드래그로 설치합니다. `./build.sh dmg`는 앱·위젯 plist의 버전이 같을 때만 진행하고, 로컬 보관용 한글 파일명과 릴리스용 ASCII 파일명(`AI-Labor-Office-<버전>.dmg`)을 함께 만듭니다. 한글 파일명은 릴리스 업로드에서 빠질 수 있어, 배포에는 ASCII 이름을 씁니다.

버전을 올릴 때는 `Resources/App-Info.plist`와 `Resources/Widget-Info.plist`의 `CFBundleShortVersionString`·`CFBundleVersion`을 같은 값으로 맞춘 뒤 DMG를 만듭니다. 앱 내 업데이트가 동작하려면 릴리스에 그 DMG 에셋이 있어야 합니다.

번들 폴더명은 ASCII(`AI Labor Office.app`)여야 합니다. 폴더명이 한글이면 위젯 확장이 Launch Services에 등록되지 않아 갤러리에 뜨지 않습니다. Finder에 보이는 한글 이름은 지역화 문자열이 담당합니다. 예전 경로로 설치된 앱은 실행 시 현재 번들명으로 옮긴 뒤 재시작합니다.

ad-hoc 서명이라 다른 Mac에서는 첫 실행 때 앱을 우클릭하고 **열기**를 눌러야 합니다.

### 소스 구성

```
ai-labor-office-mac/
  Sources/Shared/   데이터 모델, 히트맵, 프로바이더 아이콘
  Sources/App/      메뉴바, 연결, 통계, 사용량 수집, AI별 한도 프로브, CLI 실행, 업데이트
  Sources/Widget/   위젯 4종
  Resources/        Info.plist, entitlements, 앱 아이콘
  build.sh          swiftc 빌드, 서명, 설치, DMG
  assets/           버전별 DMG
```

## Windows

트레이 앱입니다. 동작은 Mac과 같고, 위젯은 WidgetKit 대신 앱이 직접 그립니다.

- 좌클릭은 해당 AI의 통계 창, 우클릭은 전체 통계·새로고침·종료입니다.
- 바탕화면 위젯은 설정 또는 트레이 우클릭에서 추가합니다. 투명도를 고르고, 더블클릭하거나 우클릭 → 고정하면 그 자리에 고정되며 클릭이 바탕화면으로 통과합니다. 해제와 투명도 변경은 설정의 위젯 목록에서 합니다.
- 메뉴바 위젯은 화면 위쪽, 트레이 아이콘 옆에 붙습니다. 우클릭으로 해제합니다.
- 자동 실행은 현재 사용자 Startup 폴더의 바로가기로 등록합니다.
- Mac의 키체인은 없습니다. Claude 자격 증명은 CLI가 파일로 남긴 `.credentials.json`만 읽습니다.

집계 결과와 연결 설정은 `%APPDATA%\AI Labor Office\`에 저장됩니다. 이 파일들은 저장소에 포함되지 않습니다.

### 실행

`ai-labor-office-windows/`에서 실행합니다.

```powershell
py -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
py main.py
```

### 빌드

Windows에서 `.\build.ps1`을 실행하면 `ai-labor-office-windows\release\AILaborOffice.exe`가 생깁니다. 저장소의 GitHub Actions도 같은 단일 exe를 그 경로에 커밋합니다. 수동 실행은 Actions의 `workflow_dispatch`입니다.

다운로드 페이지는 저장소 루트의 `index.html`입니다. GitHub Pages 원본은 `/`, 도메인은 `https://ai-labor-office.mokky.store`입니다. Mac 버튼은 `release/AI-Labor-Office-<버전>.dmg`, Windows 버튼은 `ai-labor-office-windows/release/AILaborOffice.exe`를 받습니다. 두 파일 모두 100MB를 넘으면 GitHub이 거부합니다.

### 릴리스 서명

앱 내 업데이트는 `latest.json`의 `signatures`(ML-DSA-65, FIPS 204)를 검증합니다. 서명 대상은 플랫폼·버전·파일 SHA-512라서, 다른 파일이나 다른 버전 번호를 붙인 파일은 거부됩니다. 개인키는 저장소와 CI에 두지 않고 릴리스 담당자 컴퓨터(`~/.config/ai-labor-office/update-signing-mldsa65.pem`)에만 둡니다. 잃어버리면 기존 앱이 새 버전을 자동 설치할 수 없으니 오프라인으로 백업합니다.

1. DMG를 `release/AI-Labor-Office-<버전>.dmg`, exe를 `ai-labor-office-windows/release/AILaborOffice.exe`에 둡니다. exe가 없으면 `latest.json`에서 Windows 항목이 빠지고, Windows 앱은 그 버전을 자동 설치하지 않습니다.
2. `pip install cryptography` 후 `python3 tools/release_sign.py sign --version <버전>`으로 `latest.json`을 작성·서명하고 커밋합니다.
3. `v<버전>` 태그를 푸시합니다. Actions는 `release_sign.py verify`가 통과해야 GitHub Release를 만듭니다.

Windows exe는 OpenSSL 3.5 이상인 Python으로만 빌드됩니다(`build.ps1`이 확인). 그래야 HTTPS가 서버가 지원할 때 양자내성 하이브리드 키 교환(X25519MLKEM768)을 씁니다. Mac은 macOS 26의 URLSession이 같은 키 교환을 기본으로 씁니다.

코드 서명이 없어서 Windows SmartScreen이 실행을 막을 수 있습니다. 이 저장소에서 받은 파일만 실행하고, 차단되면 **추가 정보 → 실행**으로 진행합니다.

### 소스 구성

```
ai-labor-office-windows/
  src/ai_labor_office/  트레이, 수집, 한도 조회, 위젯, 업데이트
  tests/                핵심 로직 테스트
  main.py               진입점
  build.ps1             PyInstaller 단일 exe
  release/              다운로드용 exe
```

저장소 루트의 `index.html`, `CNAME`, `icon.png`, `release/`가 다운로드 페이지입니다. `tools/release_sign.py`는 릴리스 서명 도구입니다.

## 데이터 소스

경로는 각 도구의 기본 사용자 디렉터리입니다. Mac은 `~`, Windows는 `%USERPROFILE%` 또는 `%APPDATA%`입니다.

| AI | 사용량 (로컬 기록) | 한도 (공식 로그인) |
|---|---|---|
| Claude | Claude Code CLI 프로젝트 로그와 Claude 앱의 Code 세션 로그. 비용이 없으면 공개 단가로 추정 | Claude Code 로그인(Mac 키체인 `Claude Code-credentials`, 또는 `~/.claude/.credentials.json`)으로 5시간·7일 사용률. 만료되면 CLI가 스스로 갱신하게 함. 3분에 한 번 조회, Claude Code 사용 중에는 30초에 한 번 |
| GPT | Codex CLI·Codex 앱의 세션 롤아웃 토큰 이벤트. 큰 폴더는 변경분만 다시 읽음 | `codex app-server`의 `account/rateLimits/read`(Codex가 자기 로그인으로 조회). 실패하면 세션 로그에 남은 마지막 사용률 |
| Gemini | Gemini CLI 채팅 세션의 토큰·모델. 체크포인트 사본은 제외 | 실행 중인 Antigravity 언어 서버의 모델별 할당량, 그다음 Gemini CLI 로그인으로 Code Assist 할당량. 가장 많이 쓴 모델을 표시 |
| Grok | Grok CLI 사용량 DB, 빌드 로그, 세션. 로그가 없으면 세션 곡선으로 추정. 표시 금액은 공개 단가 추정 | Grok CLI 로그인으로 주간 크레딧 사용률. 5시간 한도는 없음 |
| Cursor | Cursor 상태 DB의 대화와 에이전트 트랜스크립트. 토큰이 없으면 텍스트 길이로 추정. 같은 대화는 한 번만 계산 | Cursor에 저장된 로그인으로 결제 주기 사용률. 갱신이 필요하면 메모리에서만 하고 DB에는 쓰지 않음 |

**GJC(Gajae Code)**: `~/.gjc/agent/sessions/**/*.jsonl`의 응답마다 provider가 기록돼 있어, 그 provider의 AI 사용량에만 더합니다. `anthropic` → Claude, `openai-codex` → GPT, `google-gemini-cli`·`google-antigravity` → Gemini, `xai`·`grok-build` → Grok, `cursor` → Cursor입니다. 그 외 provider(게이트웨이·API 중계 등)는 어느 AI에도 넣지 않습니다. 세션 분기로 같은 응답이 두 파일에 남아도 `responseId`로 한 번만 쒉니다. 한도는 계정 단위라 따로 읽지 않습니다. GJC가 각 AI 공식 CLI와 같은 계정에 로그인돼 있으면 위 한도에 이미 포함됩니다. Anthropic 응답이 최근 2분 안에 기록된 GJC 세션도 Claude 사용 중으로 봅니다.

## 개인정보

이 앱은 사용량 집계를 위해 로컬 자격 증명을 읽을 수 있습니다. README, 이슈, 커밋, 릴리스 노트에는 다음을 넣지 않습니다.

- 계정 토큰, 세션 쿠키, API 키, 자격 증명 파일 내용
- 실명, 이메일, 사용자 홈의 절대 경로, 조직·저장소의 비공개 식별자
- 대화 원문, 프롬프트, 프로젝트 경로가 섞인 로그 샘플

재현이 필요하면 식별자를 지운 최소 예시만 남깁니다.
