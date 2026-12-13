from pathlib import Path

from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QWidget


def take_screenshot(widget: QWidget, filepath: Path) -> Path:
    """Capture screenshot of a widget and save to file."""
    pixmap = widget.grab() if hasattr(widget, "grab") else QPixmap.grabWidget(widget)
    pixmap.save(str(filepath))
    assert filepath.exists(), f"Could not save screenshot to {filepath}"
    return filepath
