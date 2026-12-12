from enum import Enum
from typing import Annotated

from beartype import beartype
from hstd_py_qt.model.row_adapter_pydantic import PydanticListProvider
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel, Field
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QLineEdit,
    QSpinBox,
    QTableView,
)
from pytestqt.qtbot import QtBot


class Choice(Enum):
    FIRST = "first"
    SECOND = "second"


class EditorRow(BaseModel):
    text: str = "original"
    number: Annotated[int, Field(ge=0, le=10)] = 2
    enabled: bool = False
    choice: Choice = Choice.FIRST
    optional_text: str | None = None


@beartype
def make_view(
    qtbot: QtBot,
) -> tuple[QTableView, ProviderTableModel, list[EditorRow]]:
    rows: list[EditorRow] = [EditorRow()]
    model = ProviderTableModel(PydanticListProvider(rows))
    view = QTableView()
    qtbot.addWidget(view)
    view.setModel(model)
    model.configureView(view)
    view.resize(900, 250)
    view.show()
    return view, model, rows


@beartype
def test_text_editor_commits_and_escape_cancels(
    qtbot: QtBot,
) -> None:
    view, model, rows = make_view(qtbot)
    index = model.index(0, 0)
    view.setCurrentIndex(index)
    view.edit(index)

    editor = view.findChild(QLineEdit)
    assert editor is not None
    editor.selectAll()
    qtbot.keyClicks(editor, "replacement")
    qtbot.keyClick(editor, Qt.Key.Key_Return)

    assert rows[0].text == "replacement"
    assert index.data() == "replacement"

    view.edit(index)
    qtbot.waitUntil(
        lambda: any(candidate.isVisible() for candidate in view.findChildren(QLineEdit))
    )
    editor = next(
        candidate for candidate in view.findChildren(QLineEdit) if candidate.isVisible()
    )
    editor.selectAll()
    qtbot.keyClicks(editor, "cancelled")
    qtbot.keyClick(editor, Qt.Key.Key_Escape)

    assert rows[0].text == "replacement"


@beartype
def test_integer_editor_uses_constraints(qtbot: QtBot) -> None:
    view, model, rows = make_view(qtbot)
    index = model.index(0, 1)
    view.edit(index)

    editor = view.findChild(QSpinBox)
    assert editor is not None
    assert editor.minimum() == 0
    assert editor.maximum() == 10

    editor.setValue(8)
    qtbot.keyClick(editor, Qt.Key.Key_Return)

    assert rows[0].number == 8
    assert index.data(Qt.ItemDataRole.EditRole) == 8


@beartype
def test_enum_editor_commits_enum_member(qtbot: QtBot) -> None:
    view, model, rows = make_view(qtbot)
    index = model.index(0, 3)
    view.edit(index)

    editor = view.findChild(QComboBox)
    assert editor is not None
    assert [editor.itemData(position) for position in range(editor.count())] == [
        Choice.FIRST,
        Choice.SECOND,
    ]

    editor.setFocus()
    qtbot.keyClick(editor, Qt.Key.Key_Down)
    qtbot.keyClick(editor, Qt.Key.Key_Return)

    assert rows[0].choice is Choice.SECOND


@beartype
def test_checkbox_interaction(qtbot: QtBot) -> None:
    view, model, rows = make_view(qtbot)
    index = model.index(0, 2)
    view.setCurrentIndex(index)
    view.setFocus()

    qtbot.keyClick(view, Qt.Key.Key_Space)

    assert rows[0].enabled is True
    assert index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked


@beartype
def test_nullable_editor_preserves_none(qtbot: QtBot) -> None:
    view, model, rows = make_view(qtbot)
    index = model.index(0, 4)
    view.edit(index)

    editor = view.findChild(QLineEdit)
    assert editor is not None
    assert not editor.isEnabled()

    qtbot.keyClick(editor.parentWidget(), Qt.Key.Key_Return)

    assert rows[0].optional_text is None


@beartype
def test_delegates_are_not_shared_between_views(
    qtbot: QtBot,
) -> None:
    rows = [EditorRow()]
    model = ProviderTableModel(PydanticListProvider(rows))
    first = QTableView()
    second = QTableView()
    qtbot.addWidget(first)
    qtbot.addWidget(second)

    for view in (first, second):
        view.setModel(model)
        model.configureView(view)

    assert first.itemDelegateForColumn(0) is not second.itemDelegateForColumn(0)
