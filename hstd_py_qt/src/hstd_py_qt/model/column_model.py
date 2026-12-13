from abc import ABC, abstractmethod
from typing import override

from beartype import beartype
from beartype.typing import Any, Sequence
from PyQt6.QtCore import QAbstractItemModel, QModelIndex, QObject, Qt
from PyQt6.QtWidgets import QAbstractItemDelegate, QAbstractItemView

from haxdex.gui.common.qt_model_roles import CustomModelRole


@beartype
class ColumnSpec(ABC):
    """
    Base class for the column-based models. This class is intended to
    pivot how the qt models are defined and managed by providing an API
    for the single-cell operations.

    The Qt abstract item model allows user to override the "get data at
    index" operation and similar ones -- but if you handle one column
    you also need to handle the rest, and do it all in a single
    monolithic model. This class is instead designed to be slotted
    into the AbstractColumnItemModel that handles all the repetitive
    definitions like row count, column count and the rest.

    All methods defined for the column spec are modeled after the
    corresponding abstract item model versions, but only for the single
    item at the specified index.
    """

    @abstractmethod
    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        raise NotImplementedError()

    @abstractmethod
    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        raise NotImplementedError()

    @abstractmethod
    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        raise NotImplementedError()

    @abstractmethod
    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        raise NotImplementedError()

    def getDelegate(self) -> QAbstractItemDelegate | None:
        return None


@beartype
class AbstractColumnItemModel(QAbstractItemModel):
    """
    Implement all the item model features based on the
    nested column definitions.
    """

    def __init__(
        self,
        columns: Sequence[ColumnSpec],
        parent: QObject | None = None,
        view: QAbstractItemView | None = None,
    ) -> None:
        super().__init__(parent)
        self.columns: tuple[ColumnSpec, ...] = tuple(columns)
        self.delegates: tuple[QAbstractItemDelegate | None, ...] = tuple(
            column.getDelegate() for column in self.columns
        )

        if view is not None:
            self.configureView(view)

    @override
    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return len(self.columns)

    @override
    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        match index.isValid():
            case False:
                return None
            case True:
                if role == CustomModelRole.ColumnSpecRole.value:
                    if index.column() < len(self.columns):
                        return self.columns[index.column()]

                    else:
                        return None

                else:
                    return self.columns[index.column()].data(index, role)

    @override
    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        match index.isValid():
            case False:
                return False
            case True:
                changed = self.columns[index.column()].setData(index, value, role)

                if changed:
                    self.dataChanged.emit(index, index, [role])

                return changed

    @override
    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        match index.isValid():
            case False:
                return Qt.ItemFlag.NoItemFlags
            case True:
                return self.columns[index.column()].flags(index)

    @override
    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        match orientation:
            case Qt.Orientation.Horizontal if 0 <= section < len(self.columns):
                return self.columns[section].headerData(section, orientation, role)
            case _:
                return None

    def configureView(self, view: QAbstractItemView) -> None:
        for column, delegate in enumerate(self.delegates):
            if delegate is not None:
                view.setItemDelegateForColumn(column, delegate)
