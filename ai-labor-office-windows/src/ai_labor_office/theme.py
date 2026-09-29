"""Windows 창이 쓰는 어두운 색.

Mac 팝오버의 시스템 패널에 맞춘 값이다. 마케팅 페이지 색과 섞지 않는다.
HEAT_*는 기여 그래프 5단계이고, Mac HeatmapView.palette와 같은 색이다.
QSS는 팝오버·통계 창에 한 번만 입힌다.
"""

BG = "#1c1c1e"
CARD = "#2c2c2e"
TEXT = "#f2f2f7"
MUTED = "#98989d"
DIM = "#636366"
LINE = "#3a3a3c"
RED = "#ff453a"
GREEN = "#30d158"

HEAT_DARK = ("#2d333b", "#0e4429", "#006d32", "#26a641", "#39d353")
HEAT_LIGHT = ("#ebedf0", "#9be9a8", "#40c463", "#30a14e", "#216e39")

QSS = f"""
QWidget {{
    background: {BG};
    color: {TEXT};
    font-family: "Segoe UI", "Malgun Gothic", sans-serif;
    font-size: 13px;
}}
QLabel#title {{ font-size: 15px; font-weight: 600; }}
QLabel#section {{ font-size: 13px; font-weight: 600; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#dim {{ color: {DIM}; font-size: 11px; }}
QLabel#cardTitle {{ color: {MUTED}; font-size: 11px; }}
QLabel#big {{ font-size: 18px; font-weight: 700; }}
QFrame#card {{
    background: {CARD};
    border-radius: 10px;
}}
QPushButton {{
    background: #3a3a3c;
    border: none;
    border-radius: 6px;
    padding: 4px 10px;
}}
QPushButton:hover {{ background: #48484a; }}
QPushButton#link {{
    background: transparent;
    color: #64d2ff;
    padding: 0;
}}
QPushButton#danger {{
    background: transparent;
    color: {RED};
    padding: 0;
}}
QComboBox, QLineEdit {{
    background: #3a3a3c;
    border: none;
    border-radius: 6px;
    padding: 3px 8px;
}}
QScrollArea {{ border: none; }}
QCheckBox::indicator {{ width: 14px; height: 14px; }}
"""
