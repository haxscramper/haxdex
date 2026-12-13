from collections.abc import Callable
from pathlib import Path

import pytest
from beartype import beartype
from hstd_py_lib.external_packages.rich_utils import render_rich
from hstd_py_lib.indent_logging import read_logging_config
from hstd_py_qt.misc.signal_logger import QtTrace
from PyQt6.QtCore import QModelIndex, QObject, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QAbstractItemView, QListView, QTreeView, QWidget
from rich.pretty import Pretty, pretty_repr
from rich.text import Text
from rich.tree import Tree


@beartype
def _add_view_model_info(
    view: QAbstractItemView,
    branch: Tree,
    add_property: Callable[[Tree, str, object], None],
) -> None:
    """Describe the model and dump cell data for the current viewport."""
    model = view.model()
    model_branch = branch.add(Text("Model"))

    if model is None:
        model_branch.add(Text("None"))
        return

    root = view.rootIndex()
    viewport_rect = view.viewport().rect()

    def _index_path(index: QModelIndex) -> str:
        parts: list[str] = []
        current = index
        while current.isValid():
            parts.append(f"({current.row()}, {current.column()})")
            current = current.parent()

        return "/".join(reversed(parts)) if parts else "<root>"

    roles = {int(role): role.name for role in Qt.ItemDataRole}
    for role, raw_name in model.roleNames().items():
        roles[role] = bytes(raw_name).decode()

    add_property(model_branch, "class", model.metaObject().className())
    add_property(model_branch, "objectName", model.objectName())
    add_property(model_branch, "root rows", model.rowCount())
    add_property(model_branch, "root columns", model.columnCount())
    add_property(model_branch, "view root", _index_path(root))
    add_property(model_branch, "view root rows", model.rowCount(root))
    add_property(model_branch, "view root columns", model.columnCount(root))
    add_property(model_branch, "can fetch more at view root", model.canFetchMore(root))

    role_branch = model_branch.add(Text("Roles"))
    for role, name in sorted(roles.items()):
        add_property(role_branch, str(role), name)

    headers = model_branch.add(Text("Horizontal headers"))
    for column in range(model.columnCount(root)):
        value = model.headerData(
            column,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.DisplayRole,
        )
        add_property(headers, str(column), value)

    visible_rows = model_branch.add(Text("Visible rows"))
    current_index = view.currentIndex()

    def _build_row(parent_index: QModelIndex, row: int) -> Tree | None:
        row_index = model.index(row, 0, parent_index)
        row_branch = Tree(Text(f"Row {_index_path(row_index)}"))
        has_visible_content = False

        if isinstance(view, QListView):
            columns = [view.modelColumn()]
        else:
            columns = range(model.columnCount(parent_index))

        for column in columns:
            index = model.index(row, column, parent_index)
            if not index.isValid():
                continue

            rect = QAbstractItemView.visualRect(view, index)
            if rect.isEmpty() or not rect.intersects(viewport_rect):
                continue

            has_visible_content = True
            cell = row_branch.add(Text(f"Column {column}"))

            add_property(cell, "viewport rectangle", rect)
            add_property(
                cell,
                "fully visible",
                viewport_rect.contains(rect),
            )
            add_property(cell, "current", index == current_index)
            add_property(cell, "flags", model.flags(index))
            add_property(cell, "nested rows", model.rowCount(index))
            add_property(cell, "nested columns", model.columnCount(index))
            add_property(cell, "can fetch more", model.canFetchMore(index))

            selection_model = view.selectionModel()
            if selection_model is not None:
                add_property(
                    cell,
                    "selected",
                    selection_model.isSelected(index),
                )

            vertical_header = model.headerData(
                row,
                Qt.Orientation.Vertical,
                Qt.ItemDataRole.DisplayRole,
            )
            if vertical_header is not None:
                add_property(cell, "vertical header", vertical_header)

            data_branch = cell.add(Text("Data"))
            for role, name in sorted(roles.items()):
                value = model.data(index, role)
                if value is not None:
                    add_property(data_branch, f"{name} ({role})", value)

        if isinstance(view, QTreeView) and view.isExpanded(row_index):
            for nested_row in range(model.rowCount(row_index)):
                nested_branch = _build_row(row_index, nested_row)
                if nested_branch is not None:
                    row_branch.add(nested_branch)
                    has_visible_content = True

        if has_visible_content:
            return row_branch
        else:
            return None

    visible_row_count = 0
    for row in range(model.rowCount(root)):
        row_branch = _build_row(root, row)
        if row_branch is not None:
            visible_rows.add(row_branch)
            visible_row_count += 1

    if visible_row_count == 0:
        visible_rows.add(Text("No model cells intersect the viewport"))


@beartype
def dump_widget(widget: QWidget, filepath: Path) -> Path:
    """Save the QObject hierarchy and readable Qt properties as a text tree."""

    def _build_tree(obj: QObject) -> Tree:
        meta = obj.metaObject()
        tree = Tree(Text(f"{meta.className()} objectName={obj.objectName()!r}"))

        def _add_property(branch: Tree, name: str, value: object) -> None:
            rendered = pretty_repr(value, max_width=100, expand_all=True)
            if len(rendered) == 0 or rendered == "''":
                pass

            elif "\n" not in rendered:
                branch.add(Text(f"{name}: {rendered}"))

            else:
                entry = branch.add(Text(name))
                entry.add(Pretty(value, expand_all=True))

        properties = tree.add(Text("Qt properties"))
        for index in range(meta.propertyCount()):
            prop = meta.property(index)
            if prop.isReadable():
                _add_property(properties, prop.name(), prop.read(obj))

        dynamic_names = obj.dynamicPropertyNames()
        if dynamic_names:
            dynamic_properties = tree.add(Text("Dynamic properties"))
            for raw_name in dynamic_names:
                name = bytes(raw_name).decode()
                _add_property(dynamic_properties, name, obj.property(name))

        if isinstance(obj, QAbstractItemView):
            _add_view_model_info(obj, tree, _add_property)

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
