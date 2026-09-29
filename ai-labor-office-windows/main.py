"""AI 노동청 Windows 진입점.

PyInstaller도 이 파일을 연다. 앱 로직은 src/ai_labor_office에 있다.
"""

from ai_labor_office.app import main

if __name__ == "__main__":
    raise SystemExit(main())
