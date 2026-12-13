from typing import override

from beartype import beartype
from pydantic.fields import FieldInfo
from PyQt6.QtCore import QModelIndex, QObject
from PyQt6.QtWidgets import (
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)


@beartype
class BooleanDelegate(QStyledItemDelegate):
    """Use Qt's native checkbox painting and CheckStateRole event handling."""

    def __init__(
        self,
        field: FieldInfo,
        label: str,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.field = field
        self.label = label

    @override
    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QWidget | None:
        return None
