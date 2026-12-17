"""Qt stylesheet and colour palette (dark, modern, high-contrast)."""

from __future__ import annotations

COLORS = {
    "bg": "#1d1f27",
    "card": "#252836",
    "card_border": "#343850",
    "input": "#1b1d24",
    "text": "#e8eaf2",
    "muted": "#9aa0b4",
    "accent": "#5b8def",
    "accent_hover": "#6f9cf5",
    "success": "#3ddc97",
    "warning": "#ffb020",
    "error": "#ff6060",
}

STYLESHEET = f"""
* {{
    font-family: "Inter", "Cantarell", "Noto Sans", "DejaVu Sans", sans-serif;
    font-size: 13px;
    color: {COLORS['text']};
}}
QMainWindow, QDialog {{
    background-color: {COLORS['bg']};
}}
QWidget#Central {{
    background-color: {COLORS['bg']};
}}
QLabel#AppTitle {{
    font-size: 22px;
    font-weight: 700;
}}
QLabel#AppSubtitle {{
    font-size: 12px;
    color: {COLORS['muted']};
}}
QLabel.muted, QLabel#HintLabel, QLabel#StatusLabel, QLabel#ProgressDetail {{
    color: {COLORS['muted']};
    font-size: 12px;
}}
QLabel#NoticeLabel {{
    color: {COLORS['warning']};
    font-size: 12px;
    padding: 8px 10px;
    background-color: rgba(255, 176, 32, 0.08);
    border: 1px solid rgba(255, 176, 32, 0.35);
    border-radius: 6px;
}}
QLabel#CameraTitle {{
    font-size: 15px;
    font-weight: 600;
}}
QLabel#LimitLabel {{
    color: {COLORS['muted']};
    font-size: 11px;
    line-height: 1.35;
}}
QGroupBox {{
    background-color: {COLORS['card']};
    border: 1px solid {COLORS['card_border']};
    border-radius: 10px;
    margin-top: 12px;
    padding: 14px 14px 12px 14px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 14px;
    top: 2px;
    padding: 0 4px;
    color: {COLORS['muted']};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.6px;
}}
QPushButton {{
    background-color: #2f3346;
    border: 1px solid {COLORS['card_border']};
    border-radius: 6px;
    padding: 7px 14px;
    min-height: 18px;
}}
QPushButton:hover {{ background-color: #3a3f57; }}
QPushButton:disabled {{ color: #6b7186; background-color: #262a3a; }}
QPushButton[role="primary"] {{
    background-color: {COLORS['accent']};
    border: 1px solid {COLORS['accent']};
    color: #0d1220;
    font-weight: 700;
}}
QPushButton[role="primary"]:hover {{ background-color: {COLORS['accent_hover']}; }}
QPushButton[role="primary"]:disabled {{
    background-color: #33415f; border-color: #33415f; color: #7f8aa5;
}}
QPushButton[role="danger"] {{
    background-color: transparent; border: 1px solid rgba(255,96,96,0.55); color: #ff8a8a;
}}
QPushButton[role="danger"]:hover {{ background-color: rgba(255,96,96,0.15); }}
QLineEdit, QComboBox, QSpinBox {{
    background-color: {COLORS['input']};
    border: 1px solid {COLORS['card_border']};
    border-radius: 6px;
    padding: 6px 8px;
    min-height: 18px;
    selection-background-color: {COLORS['accent']};
}}
QLineEdit:focus, QComboBox:focus {{ border: 1px solid {COLORS['accent']}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{
    background-color: {COLORS['card']};
    border: 1px solid {COLORS['card_border']};
    selection-background-color: {COLORS['accent']};
    selection-color: #0d1220;
}}
QListWidget {{
    background-color: {COLORS['input']};
    border: 1px solid {COLORS['card_border']};
    border-radius: 6px;
    padding: 4px;
}}
QListWidget::item {{ padding: 6px 6px; border-radius: 4px; }}
QListWidget::item:selected {{ background-color: {COLORS['accent']}; color: #0d1220; }}
QListWidget::item:hover:!selected {{ background-color: #2b3044; }}
QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 15px; height: 15px; }}
QCheckBox::indicator {{
    border: 1px solid {COLORS['card_border']}; border-radius: 4px;
    background-color: {COLORS['input']};
}}
QCheckBox::indicator:checked {{ background-color: {COLORS['accent']}; border-color: {COLORS['accent']}; }}
QRadioButton::indicator {{
    border: 1px solid {COLORS['card_border']}; border-radius: 8px;
    background-color: {COLORS['input']};
}}
QRadioButton::indicator:checked {{
    border: 4px solid {COLORS['accent']}; background-color: #0d1220;
}}
QProgressBar {{
    background-color: {COLORS['input']};
    border: 1px solid {COLORS['card_border']};
    border-radius: 6px;
    text-align: center;
    min-height: 18px;
}}
QProgressBar::chunk {{
    background-color: {COLORS['accent']};
    border-radius: 5px;
}}
QProgressBar#FileProgress::chunk {{ background-color: {COLORS['success']}; }}
QProgressBar#FileProgress {{ min-height: 8px; max-height: 8px; border-radius: 4px; }}
QPlainTextEdit#LogView {{
    background-color: {COLORS['input']};
    border: 1px solid {COLORS['card_border']};
    border-radius: 6px;
    font-family: "DejaVu Sans Mono", "Noto Sans Mono", monospace;
    font-size: 11px;
    color: #c8cde0;
}}
QStatusBar {{ color: {COLORS['muted']}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #3c415a; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QToolTip {{
    background-color: {COLORS['card']};
    border: 1px solid {COLORS['card_border']};
    color: {COLORS['text']};
    padding: 4px;
}}
"""
