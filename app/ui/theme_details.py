"""Derive secondary surfaces from the selected skin, including extension skins."""
from PySide6.QtGui import QColor


def mix(base, tint, fraction):
    a, b = QColor(base).getRgb(), QColor(tint).getRgb()
    return QColor(*(round(x + (y-x)*fraction) for x, y in zip(a[:3], b[:3]))).name()


def themed_controls(skin, zoom):
    accent, surface, edge, plot = skin
    light = QColor(surface).lightness() > 150
    ink = mix(surface, "#000000" if light else "#ffffff", .87)
    muted = mix(surface, ink, .80)
    panel = mix(surface, plot, .46)
    button = mix(surface, edge, .42)
    hover = mix(surface, accent, .18)
    selected = mix(surface, accent, .28)
    line = mix(surface, edge, .78)
    accent_text = mix(accent, ink, .22)
    return f"""
    QWidget {{font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;}}
    QLabel, QCheckBox, QRadioButton {{color:{ink}; background:transparent;}}
    QWidget#panelCard QCheckBox, QWidget#plotHeader QLabel,
    QToolButton#timeScale, QStatusBar QLabel {{font-size:{9.5*zoom/100:g}pt;}}
    QGroupBox, QWidget#leftPanel QGroupBox, QWidget#rightPanel QGroupBox,
    QWidget#panelCard {{background:{panel}; border-color:{line};}}
    QLineEdit#panelTitle {{background:{surface};color:{ink};border-color:{line};font-weight:600;}}
    QLineEdit#panelTitle:focus {{border-color:{accent};}}
    QSplitter::handle {{background:{line};}}
    QSplitter::handle:hover {{background:{accent};}}
    QGroupBox::title, QLabel#sidebarHeading {{color:{accent_text}; font-weight:600;}}
    QComboBox,QLineEdit,QSpinBox,QDoubleSpinBox,QPlainTextEdit,QTextEdit,
    QTableView,QListView,QTreeView {{background:{plot}; color:{ink}; border-color:{line};
        selection-background-color:{selected}; selection-color:{ink};}}
    QComboBox:hover,QLineEdit:hover,QAbstractSpinBox:hover {{border-color:{muted};}}
    QComboBox:focus,QLineEdit:focus,QAbstractSpinBox:focus,
    QPlainTextEdit:focus,QTextEdit:focus {{border-color:{accent};}}
    QPushButton,QToolButton,QToolButton#timeScale {{background:{button};color:{ink};border-color:{line};}}
    QPushButton:hover,QToolButton:hover,QToolButton#activityButton:hover,
    QWidget#plotHeader QToolButton#plotAction:hover,
    QTabWidget#utilityTabs QTabBar::tab:hover:!selected {{background:{hover}; color:{ink};}}
    QPushButton:checked,QToolButton:checked,QToolButton#activityButton:checked,
    QTabWidget#utilityTabs QTabBar::tab:selected {{background:{selected};color:{ink};border-color:{accent};}}
    QPushButton:pressed,QToolButton:pressed {{background:{selected};color:{ink};}}
    QPushButton:disabled,QToolButton:disabled {{color:{mix(surface, ink, .56)};background:{surface};}}
    QFrame#activityBar,QStatusBar,QMenu {{background:{panel};color:{ink};}}
    QMenu {{padding:4px;}}
    QMenu::item {{padding:5px 20px 5px 30px; margin:0; border-radius:4px;}}
    QMenu::indicator {{subcontrol-origin: padding; subcontrol-position: center left;
        left:8px; width:10px; height:10px; border-radius:3px; image:none;
        border:1px solid {muted}; background:transparent;}}
    QMenu::indicator:checked {{background:{accent};border-color:{accent};}}
    QMenu::item:selected {{background:{hover};color:{ink};}}
    QHeaderView::section {{background:{button};color:{ink};border-color:{line};font-weight:600;}}
    QTableView {{gridline-color:{line};alternate-background-color:{panel};}}
    QTabWidget#utilityTabs QTabBar::tab {{color:{muted};}}
    QScrollBar::handle:vertical,QScrollBar::handle:horizontal {{background:{edge};}}
    QScrollBar::handle:vertical:hover,QScrollBar::handle:horizontal:hover {{background:{muted};}}
    QCheckBox,QCheckBox:checked,QCheckBox:focus,QCheckBox:hover {{
        border:none; background:transparent; outline:none; color:{ink};
    }}
    QCheckBox::indicator:focus {{ border-color:{accent}; }}
    QToolButton#activityButton,QToolButton#activityButton:checked {{
        background:transparent; border:1px solid transparent; color:{ink};
    }}
    QToolButton#activityButton:hover {{background:{hover};}}
    QWidget#panelCard QWidget#plotHeader QLineEdit#panelTitle,
    QWidget#panelCard QWidget#plotHeader QToolButton#plotAction,
    QWidget#terminalTools QToolButton, QWidget#terminalTools QPushButton,
    QWidget#terminalTools QComboBox {{
        background:transparent; border:1px solid transparent; color:{ink};
        min-height:0; padding-top:0; padding-bottom:0;
    }}
    QWidget#panelCard QWidget#plotHeader QLineEdit#panelTitle:focus,
    QWidget#panelCard QWidget#plotHeader QLineEdit#panelTitle:hover,
    QWidget#panelCard QWidget#plotHeader QToolButton#plotAction:enabled:hover,
    QWidget#terminalTools QToolButton:hover, QWidget#terminalTools QPushButton:hover,
    QWidget#terminalTools QComboBox:hover {{background:{hover};}}
    QWidget#panelCard QWidget#plotHeader QToolButton#plotAction:disabled {{
        background:transparent; border:0;
    }}
    QWidget#plotHeader QLineEdit#panelTitle, QWidget#plotHeader QToolButton {{
        min-height:0; padding-top:0; padding-bottom:0;
    }}
    QWidget#terminalTools QPushButton:disabled {{color:{mix(surface, ink, .56)};}}
    QWidget#titleStrip QToolButton#versionButton {{color:{accent_text};font-weight:600;}}
    QWidget#titleStrip QToolButton#versionButton:hover {{background:{hover};}}
    QTabBar#canSubpages::tab, QTabBar#canSubpages::tab:selected,
    QTabBar#workspaceHeaderTabs::tab:selected {{background:transparent;border:0;}}
    """
