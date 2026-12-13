from collections.abc import Mapping

import PyQt6.QtWidgets
from beartype import beartype
from beartype.typing import Any
from hstd_py_qt.model.column_factory import columns_from_schema
from hstd_py_qt.model.column_model import AbstractColumnItemModel
from hstd_py_qt.model.columns.column_scalar import FieldColumn, RowHandle
from hstd_py_qt.model.row_adapter import FieldPath, RowProvider
from PyQt6.QtCore import QModelIndex, QObject, Qt


@beartype
class ProviderTableModel(AbstractColumnItemModel):
    columns: list[FieldColumn]  # type: ignore

    def __init__(
        self,
        provider: RowProvider,
        overrides: Mapping[FieldPath, type[FieldColumn]] | None = None,
        parent: QObject | None = None,
        view: PyQt6.QtWidgets.QAbstractItemView | None = None,
    ) -> None:
        self.provider = provider
        self.handles = tuple(
            RowHandle(provider, position) for position in range(provider.row_count())
        )
        columns = columns_from_schema(provider.schema, overrides)
        super().__init__(columns, parent)

        if view is not None:
            self.configureView(view)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self.provider.row_count()

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex = QModelIndex(),
    ) -> QModelIndex:
        if (
            parent.isValid()
            or not 0 <= row < self.rowCount()
            or not 0 <= column < len(self.columns)
        ):
            return QModelIndex()

        return self.createIndex(row, column, self.handles[row])

    def parent(self, index: QModelIndex) -> QModelIndex:
        return QModelIndex()

    def _owns_index(self, index: QModelIndex) -> bool:
        return (
            index.isValid()
            and index.model() is self
            and 0 <= index.row() < self.rowCount()
            and 0 <= index.column() < len(self.columns)
        )

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if not self._owns_index(index):
            return None
        else:
            return super().data(index, role)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not self._owns_index(index):
            return Qt.ItemFlag.NoItemFlags
        else:
            return super().flags(index)

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if not self._owns_index(index):
            return False

        changed = self.columns[index.column()].setData(
            index,
            value,
            role,
        )

        if changed:
            self.dataChanged.emit(
                self.index(index.row(), 0),
                self.index(index.row(), len(self.columns) - 1),
                [],
            )

        return changed

    def configureView(self, view: PyQt6.QtWidgets.QAbstractItemView) -> None:
        """
        Automatically configure delegates for all columns that provide the overrides.
        """
        for position, column in enumerate(self.columns):
            delegate = column.createDelegate(view)
            if delegate is not None:
                view.setItemDelegateForColumn(position, delegate)
