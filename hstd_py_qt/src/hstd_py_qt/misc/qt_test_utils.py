from pathlib import Path

import pytest
from beartype import beartype
from hstd_py_lib.external_packages.rich_utils import render_rich
from hstd_py_lib.indent_logging import read_logging_config
from hstd_py_qt.misc.signal_logger import QtTrace
from PyQt6.QtCore import QObject, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QWidget
from rich.pretty import Pretty
from rich.text import Text
from rich.tree import Tree


@beartype
def dump_widget(widget: QWidget, filepath: Path) -> Path:
    """Save the QObject hierarchy and readable Qt properties as a text tree."""

    def _build_tree(obj: QObject) -> Tree:
        meta = obj.metaObject()
        tree = Tree(Text(f"{meta.className()} objectName={obj.objectName()!r}"))

        properties = tree.add(Text("Qt properties"))
        for index in range(meta.propertyCount()):
            prop = meta.property(index)
            if prop.isReadable():
                entry = properties.add(Text(prop.name()))
                entry.add(Pretty(prop.read(obj), expand_all=True))

        dynamic_names = obj.dynamicPropertyNames()
        if dynamic_names:
            dynamic_properties = tree.add(Text("Dynamic properties"))
            for raw_name in dynamic_names:
                name = bytes(raw_name).decode()
                entry = dynamic_properties.add(Text(name))
                entry.add(Pretty(obj.property(name), expand_all=True))

        nested_objects = obj.findChildren(
            QObject,
            options=Qt.FindChildOption.FindDirectChildrenOnly,
        )
        for nested in nested_objects:
            tree.add(_build_tree(nested))

        return tree

    filepath.write_text(render_rich(_build_tree(widget)))
    return filepath


def take_screenshot(widget: QWidget, filepath: Path) -> Path:
    """Capture screenshot of a widget and save to file."""
    pixmap = widget.grab() if hasattr(widget, "grab") else QPixmap.grabWidget(widget)
    pixmap.save(str(filepath))
    assert filepath.exists(), f"Could not save screenshot to {filepath}"
    return filepath


@pytest.fixture
def log_qt_signal_events(stable_test_dir: Path):
    with QtTrace(
        log_config=read_logging_config(
            "QT_SIGNAL_LOGS", stable_test_dir.joinpath("signal.log")
        )
    ) as trace:
        yield trace
