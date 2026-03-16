"""
main.py
Entry point for the Windows Update Catalog Assistant.
"""

import logging
import sys

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt

from winupdate.ui import MainWindow

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def main():
    # Enable High-DPI scaling
    app = QApplication(sys.argv)
    app.setApplicationName("Windows Update Catalog Assistant")
    app.setOrganizationName("WinUpdateApp")

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
