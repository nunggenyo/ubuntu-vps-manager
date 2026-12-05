"""Dark / light themes (Qt style sheets)."""
from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

PALETTES = {
    "dark": dict(bg="#0e1320", sidebar="#0a0e19", surface="#161c2c", card="#1b2234", border="#2a3349",
                 text="#e7eaf3", muted="#8e98ae", accent="#4c8dff", accent_hover="#6aa0ff",
                 input="#111726", ok="#2ecc71", warn="#f5a623", bad="#ef5350", select="#25314f"),
    "light": dict(bg="#f2f4f9", sidebar="#ffffff", surface="#ffffff", card="#ffffff", border="#dce1ec",
                  text="#1a2133", muted="#68728a", accent="#2f6bff", accent_hover="#4d82ff",
                  input="#f7f8fc", ok="#1fa85a", warn="#d9890b", bad="#d93f3c", select="#e3ebff"),
}

_current = "dark"


def current() -> str:
    return _current


def pal() -> dict[str, str]:
    return PALETTES[_current]


def color(name: str) -> QColor:
    return QColor(pal()[name])


def stylesheet(name: str) -> str:
    p = PALETTES[name]
    return f"""
* {{ font-family: "Segoe UI", "Inter", "Ubuntu", "Helvetica Neue", sans-serif; font-size: 13px; }}
QMainWindow, QDialog, QWidget#Page {{ background: {p['bg']}; color: {p['text']}; }}
QWidget {{ color: {p['text']}; }}
QLabel {{ background: transparent; }}
QLabel#Title {{ font-size: 22px; font-weight: 700; }}
QLabel#Subtitle, QLabel#Muted {{ color: {p['muted']}; }}
QLabel#CardTitle {{ color: {p['muted']}; font-size: 12px; font-weight: 600; }}
QLabel#CardValue {{ font-size: 20px; font-weight: 700; }}
QLabel#SectionTitle {{ font-size: 15px; font-weight: 600; }}

QFrame#Card {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 12px; }}
QFrame#Sidebar {{ background: {p['sidebar']}; border-right: 1px solid {p['border']}; }}
QFrame#TopBar {{ background: {p['surface']}; border-bottom: 1px solid {p['border']}; }}
QLabel#Brand {{ font-size: 15px; font-weight: 700; padding: 2px 4px; }}

QPushButton#NavButton {{ text-align: left; padding: 10px 14px; border: none; border-radius: 8px;
    background: transparent; color: {p['muted']}; font-size: 13px; }}
QPushButton#NavButton:hover {{ background: {p['select']}; color: {p['text']}; }}
QPushButton#NavButton:checked {{ background: {p['accent']}; color: white; font-weight: 600; }}

QPushButton {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 8px;
    padding: 7px 14px; color: {p['text']}; }}
QPushButton:hover {{ border-color: {p['accent']}; }}
QPushButton:disabled {{ color: {p['muted']}; background: {p['surface']}; border-color: {p['border']}; }}
QPushButton[kind="primary"] {{ background: {p['accent']}; border-color: {p['accent']}; color: white; font-weight: 600; }}
QPushButton[kind="primary"]:hover {{ background: {p['accent_hover']}; }}
QPushButton[kind="primary"]:disabled {{ background: {p['border']}; border-color: {p['border']}; color: {p['muted']}; }}
QPushButton[kind="danger"] {{ background: transparent; border-color: {p['bad']}; color: {p['bad']}; }}
QPushButton[kind="danger"]:hover {{ background: {p['bad']}; color: white; }}
QPushButton[kind="danger"]:disabled {{ border-color: {p['border']}; color: {p['muted']}; background: transparent; }}

QLineEdit, QSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{ background: {p['input']}; border: 1px solid {p['border']};
    border-radius: 8px; padding: 6px 8px; color: {p['text']}; selection-background-color: {p['accent']}; selection-color: white; }}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border-color: {p['accent']}; }}
QPlainTextEdit#Console {{ font-family: "Cascadia Mono", "Consolas", "Ubuntu Mono", monospace; font-size: 12px; }}
QComboBox QAbstractItemView {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']};
    selection-background-color: {p['accent']}; selection-color: white; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QCheckBox {{ spacing: 8px; background: transparent; }}

QTableWidget, QTreeWidget, QTreeView, QListWidget, QTableView {{ background: {p['card']}; border: 1px solid {p['border']};
    border-radius: 10px; alternate-background-color: {p['surface']}; gridline-color: {p['border']}; outline: 0; }}
QTableWidget::item, QTreeWidget::item, QTreeView::item, QListWidget::item {{ padding: 4px 6px; }}
QTableWidget::item:selected, QTreeWidget::item:selected, QTreeView::item:selected, QListWidget::item:selected {{
    background: {p['select']}; color: {p['text']}; }}
QHeaderView::section {{ background: {p['surface']}; color: {p['muted']}; border: none; border-bottom: 1px solid {p['border']};
    padding: 7px 8px; font-weight: 600; }}

QTabWidget::pane {{ border: 1px solid {p['border']}; border-radius: 10px; background: {p['card']}; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {p['muted']}; padding: 8px 18px; border-radius: 8px; margin-right: 4px; }}
QTabBar::tab:selected {{ background: {p['select']}; color: {p['text']}; font-weight: 600; }}

QProgressBar {{ background: {p['input']}; border: 1px solid {p['border']}; border-radius: 7px; text-align: center;
    height: 14px; color: {p['text']}; }}
QProgressBar::chunk {{ background: {p['accent']}; border-radius: 6px; }}

QGroupBox {{ border: 1px solid {p['border']}; border-radius: 10px; margin-top: 14px; padding: 14px 10px 8px 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {p['muted']}; font-weight: 600; }}

QLabel#Badge {{ border-radius: 9px; padding: 3px 10px; font-weight: 600; font-size: 11px; }}
QLabel#Badge[kind="ok"] {{ background: rgba(46,204,113,0.18); color: {p['ok']}; }}
QLabel#Badge[kind="warn"] {{ background: rgba(245,166,35,0.20); color: {p['warn']}; }}
QLabel#Badge[kind="bad"] {{ background: rgba(239,83,80,0.18); color: {p['bad']}; }}
QLabel#Badge[kind="info"] {{ background: rgba(76,141,255,0.18); color: {p['accent']}; }}
QLabel#Badge[kind="idle"] {{ background: {p['surface']}; color: {p['muted']}; }}

QScrollBar:vertical {{ background: transparent; width: 11px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {p['border']}; border-radius: 5px; min-height: 28px; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; }}
QScrollBar::handle:horizontal {{ background: {p['border']}; border-radius: 5px; min-width: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QSplitter::handle {{ background: transparent; }}
QToolTip {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']}; padding: 4px; }}
QMessageBox {{ background: {p['bg']}; }}
QStatusBar {{ background: {p['surface']}; color: {p['muted']}; }}
"""


def apply(app: QApplication, name: str) -> None:
    global _current
    _current = name if name in PALETTES else "dark"
    app.setStyleSheet(stylesheet(_current))
