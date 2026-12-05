# Build AI 노동청 for Windows as one exe, matching the download page.
#   .\build.ps1            # dist\AILaborOffice.exe and release\AILaborOffice.exe
param()

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# exe에 들어갈 Python의 OpenSSL이 3.5 이상이어야 HTTPS가 기본으로 양자내성 하이브리드
# 키 교환(X25519MLKEM768)을 쓴다. 낮으면 고전 키 교환만 되므로 빌드를 멈춘다.
python -c "import ssl, sys; sys.exit(0 if ssl.OPENSSL_VERSION_INFO >= (3, 5) else ssl.OPENSSL_VERSION + ' < 3.5: X25519MLKEM768 unavailable')"
if ($LASTEXITCODE -ne 0) { throw "Python OpenSSL too old for post-quantum TLS" }

python -m pip install -r requirements.txt
python -m PyInstaller --noconfirm --onefile --windowed --name "AILaborOffice" `
    --collect-all PySide6 `
    --paths src `
    main.py

New-Item -ItemType Directory -Force -Path release | Out-Null
Copy-Item -Force dist\AILaborOffice.exe release\AILaborOffice.exe
Write-Host "Built release\AILaborOffice.exe"
