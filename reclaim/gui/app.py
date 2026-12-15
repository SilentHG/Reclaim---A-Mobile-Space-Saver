"""Entrypoint for the Reclaim PySide6 desktop GUI (`reclaim-gui`)."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from reclaim import __app_name__
from reclaim.gui.main_window import ReclaimMainWindow
from reclaim.gui.theme import apply_reclaim_theme


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    app.setOrganizationName(__app_name__)
    apply_reclaim_theme(app)

    win = ReclaimMainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
