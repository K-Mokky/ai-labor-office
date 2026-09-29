# Build AI 노동청 for Windows as one exe, matching the download page.
#   .\build.ps1            # dist\AILaborOffice.exe and release\AILaborOffice.exe
param()

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -m pip install -r requirements.txt
python -m PyInstaller --noconfirm --onefile --windowed --name "AILaborOffice" `
    --collect-all PySide6 `
    --paths src `
    main.py

New-Item -ItemType Directory -Force -Path release | Out-Null
Copy-Item -Force dist\AILaborOffice.exe release\AILaborOffice.exe
Write-Host "Built release\AILaborOffice.exe"
