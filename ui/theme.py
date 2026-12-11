import sys
from pathlib import Path


def resource_path(relative_path: str) -> str:
    """Resolve asset path for both source run and PyInstaller bundle."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return str(base / relative_path)


MAIN_STYLESHEET = """
QMainWindow {
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:1,
        stop:0 #F0F9FF,
        stop:0.5 #E0F2FE,
        stop:1 #BAE6FD
    );
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    color: #0C4A6E;
}

QWidget {
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    color: #0C4A6E;
}

/* Header Banner */
#HeaderBanner {
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 #7DD3FC,
        stop:0.5 #38BDF8,
        stop:1 #0EA5E9
    );
    border-radius: 18px;
    border: 2px solid rgba(255, 255, 255, 0.75);
}

#AppTitle {
    color: #FFFFFF;
    font-size: 21px;
    font-weight: 800;
    letter-spacing: 0.5px;
}

#AppSubtitle {
    color: #F0F9FF;
    font-size: 12px;
    font-weight: 500;
}

/* Glass Card Containers */
#GlassPanel {
    background: rgba(255, 255, 255, 0.88);
    border: 1.5px solid #BAE6FD;
    border-radius: 16px;
}

/* Inputs */
QLineEdit {
    background: #FFFFFF;
    border: 1.5px solid #BAE6FD;
    border-radius: 14px;
    padding: 8px 14px;
    font-size: 13px;
    color: #0C4A6E;
    selection-background-color: #7DD3FC;
}
QLineEdit:focus {
    border: 2px solid #0EA5E9;
    background: #F8FDFF;
}

/* Buttons */
QPushButton {
    background: #FFFFFF;
    border: 1.5px solid #7DD3FC;
    border-radius: 13px;
    padding: 7px 14px;
    font-size: 12px;
    font-weight: 600;
    color: #0284C7;
}
QPushButton:hover {
    background: #E0F2FE;
    border-color: #38BDF8;
}
QPushButton:pressed {
    background: #BAE6FD;
}
QPushButton:disabled {
    background: #F1F5F9;
    border-color: #CBD5E1;
    color: #94A3B8;
}

QPushButton#PrimaryBtn {
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 #38BDF8,
        stop:1 #0EA5E9
    );
    border: none;
    color: #FFFFFF;
    font-weight: 700;
    padding: 8px 18px;
}
QPushButton#PrimaryBtn:hover {
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 #0EA5E9,
        stop:1 #0284C7
    );
}
QPushButton#PrimaryBtn:disabled {
    background: #BAE6FD;
    color: #F8FAFC;
}

QPushButton#HeaderBtn {
    background: rgba(255, 255, 255, 0.92);
    border: 1.5px solid #FFFFFF;
    border-radius: 14px;
    color: #0284C7;
    padding: 6px 14px;
    font-weight: 700;
}
QPushButton#HeaderBtn:hover {
    background: #FFFFFF;
}

QPushButton#TabPill {
    background: rgba(255, 255, 255, 0.72);
    border: 1.5px solid #BAE6FD;
    border-radius: 15px;
    padding: 7px 18px;
    font-size: 13px;
    font-weight: 700;
    color: #0369A1;
}
QPushButton#TabPill:checked {
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 #38BDF8,
        stop:1 #0EA5E9
    );
    border-color: #0EA5E9;
    color: #FFFFFF;
}

/* Checkboxes */
QCheckBox {
    spacing: 6px;
    font-size: 12px;
    color: #0369A1;
    font-weight: 600;
}
QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border-radius: 6px;
    border: 2px solid #38BDF8;
    background: #FFFFFF;
}
QCheckBox::indicator:checked {
    background: #0EA5E9;
    border-color: #0EA5E9;
}

/* Progress Bar */
QProgressBar {
    background: #E0F2FE;
    border: 1px solid #BAE6FD;
    border-radius: 8px;
    height: 14px;
    text-align: center;
    font-size: 11px;
    font-weight: 700;
    color: #0C4A6E;
}
QProgressBar::chunk {
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0 #7DD3FC,
        stop:1 #0EA5E9
    );
    border-radius: 7px;
}

/* ScrollArea & Scrollbars */
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 4px 0 4px 0;
}
QScrollBar::handle:vertical {
    background: rgba(56, 189, 248, 0.55);
    border-radius: 4px;
    min-height: 36px;
}
QScrollBar::handle:vertical:hover {
    background: #0EA5E9;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""
