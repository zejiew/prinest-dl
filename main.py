import os
import sys

# Disable FedCM so Google OAuth falls back to standard popup window in QtWebEngine
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-features=FedCm")

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from ui.main_window import MainWindow
from ui.theme import resource_path


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("Prinest-DL")
    app.setOrganizationName("PrinestDL")

    icon_path = resource_path("assets/app_icon.png")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
