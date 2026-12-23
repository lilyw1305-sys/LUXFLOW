import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from lux.chrome import application_icon
from lux.ui import MainWindow


def main() -> int:
    if sys.platform == "win32":
        from ctypes import c_wchar_p, windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID(c_wchar_p("LuxEditor.Desktop"))
    app = QApplication(sys.argv)
    app.setApplicationName("光序 LUXFLOW")
    app.setOrganizationName("LuxEditor")
    app.setStyle("Fusion")
    app.setWindowIcon(application_icon())
    window = MainWindow()
    window.show()
    if len(sys.argv) == 2:
        path = Path(sys.argv[1])
        if path.suffix.lower() in {".luxproj", ".luxmap", ".luxplay", ".ledc"} and path.is_file():
            window.open_path(path.resolve())
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
