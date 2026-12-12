from pathlib import Path

from beartype import beartype
from beartype.typing import Any
from hstd_py_qt.delegates.image_delegate import ImageDelegate
from hstd_py_qt.model.columns.column_scalar import FieldColumn
from PyQt6.QtCore import QModelIndex, Qt
from PyQt6.QtWidgets import QAbstractItemDelegate, QAbstractItemView


@beartype
class ImageColumn(FieldColumn):
    def validate(self) -> None:
        if self.field.annotation is not Path:
            raise TypeError(
                f"Image field '{'.'.join(self.path)}' must use pathlib.Path; "
                f"got {self.field.annotation!r}"
            )

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        return False

    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate:
        return ImageDelegate(view)
