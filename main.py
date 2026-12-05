"""Ubuntu VPS Manager – entry point."""
from __future__ import annotations

import sys


def main() -> int:
    if sys.version_info < (3, 11):
        print("Ubuntu VPS Manager requires Python 3.11 or newer.")
        return 1
    from PySide6.QtWidgets import QApplication

    from app import workers
    from app.config import APP_NAME, ensure_dirs
    from app.context import AppContext
    from app.ui import theme
    from app.ui.main_window import MainWindow

    ensure_dirs()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("UbuntuVPSManager")
    workers.init_bridge()
    ctx = AppContext()
    theme.apply(app, ctx.db.get_setting("theme", "dark"))
    window = MainWindow(ctx)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
