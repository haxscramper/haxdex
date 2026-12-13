from __future__ import annotations

from typing import override

from beartype.typing import Dict, List, Optional, Tuple
from PyQt6.QtCore import (
    QAbstractItemModel,
    QAbstractProxyModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    pyqtSignal,
)


class TreeToTableProxyModel(QAbstractProxyModel):
    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.flat: List[QPersistentModelIndex] = []
        self.positions: Dict[QPersistentModelIndex, int] = {}
        self.connections: List[Tuple[pyqtSignal, object]] = []
        self._reset_pending = False

    @override
    def setSourceModel(self, model: Optional[QAbstractItemModel]) -> None:
        for signal, slot in self.connections:
            signal.disconnect(slot)
        self.connections = []

        self.beginResetModel()
        super().setSourceModel(model)
        if model is not None:
            for signal in (
                model.modelAboutToBeReset,
                model.layoutAboutToBeChanged,
                model.rowsAboutToBeInserted,
                model.rowsAboutToBeRemoved,
                model.rowsAboutToBeMoved,
                model.columnsAboutToBeInserted,
                model.columnsAboutToBeRemoved,
                model.columnsAboutToBeMoved,
            ):
                signal.connect(self._on_source_structure_about_to_change)
                self.connections.append(
                    (signal, self._on_source_structure_about_to_change)
                )

            for signal in (
                model.modelReset,
                model.layoutChanged,
                model.rowsInserted,
                model.rowsRemoved,
                model.rowsMoved,
                model.columnsInserted,
                model.columnsRemoved,
                model.columnsMoved,
            ):
                signal.connect(self._on_source_structure_changed)
                self.connections.append((signal, self._on_source_structure_changed))

            model.dataChanged.connect(self._on_source_data_changed)
            self.connections.append((model.dataChanged, self._on_source_data_changed))

        self._rebuild()
        self.endResetModel()

    def _on_source_structure_about_to_change(self, *args: object) -> None:
        if not self._reset_pending:
            self._reset_pending = True
            self.beginResetModel()

    def _on_source_structure_changed(self, *args: object) -> None:
        if not self._reset_pending:
            self.beginResetModel()
        else:
            self._reset_pending = False

        self._rebuild()
        self.endResetModel()

    def _on_source_data_changed(
        self,
        top_left: QModelIndex,
        bottom_right: QModelIndex,
        roles: Optional[List[int]] = None,
    ) -> None:
        source = self.sourceModel()
        assert source
        parent = top_left.parent()
        for row in range(top_left.row(), bottom_right.row() + 1):
            for column in range(top_left.column(), bottom_right.column() + 1):
                proxy_index = self.mapFromSource(source.index(row, column, parent))
                if proxy_index.isValid():
                    self.dataChanged.emit(proxy_index, proxy_index, roles or [])

    def _verify_structure(self) -> None:
        source = self.sourceModel()
        assert source is not None
        root_columns = source.columnCount(QModelIndex())

        def check(parent: QModelIndex, parent_description: str) -> None:
            assert source is not None
            rows = source.rowCount(parent)
            columns = source.columnCount(parent)
            if 0 < rows and columns != root_columns:
                raise ValueError(
                    f"Parent {parent_description} exposes {columns} columns "
                    f"but the root exposes {root_columns} columns; every level "
                    f"must expose the same number of columns to be flattened"
                )
            for row in range(rows):
                for column in range(columns):
                    cell = source.index(row, column, parent)
                    if column != 0 and source.hasChildren(cell):
                        raise ValueError(
                            f"Cell at row {row} column {column} under "
                            f"{parent_description} has nested rows; only column 0 "
                            f"is allowed to carry nested rows"
                        )
                check(
                    source.index(row, 0, parent),
                    f"row {row} under {parent_description}",
                )

        check(QModelIndex(), "<root>")

    def _rebuild(self) -> None:
        self.flat = []
        self.positions = {}
        source = self.sourceModel()
        if source is None:
            return
        self._verify_structure()

        def walk(parent: QModelIndex) -> None:
            assert source is not None
            for row in range(source.rowCount(parent)):
                node = source.index(row, 0, parent)
                persistent = QPersistentModelIndex(node)
                self.positions[persistent] = len(self.flat)
                self.flat.append(persistent)
                walk(node)

        walk(QModelIndex())

    @override
    def mapToSource(self, proxyIndex: QModelIndex) -> QModelIndex:
        if not proxyIndex.isValid():
            return QModelIndex()
        node = self.flat[proxyIndex.row()]
        source = self.sourceModel()
        return source.index(node.row(), proxyIndex.column(), node.parent())

    @override
    def mapFromSource(self, sourceIndex: QModelIndex) -> QModelIndex:
        if not sourceIndex.isValid():
            return QModelIndex()
        column_zero = sourceIndex.sibling(sourceIndex.row(), 0)
        key = QPersistentModelIndex(column_zero)
        if key not in self.positions:
            return QModelIndex()
        return self.createIndex(self.positions[key], sourceIndex.column())

    @override
    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex = QModelIndex(),
    ) -> QModelIndex:
        if parent.isValid():
            return QModelIndex()
        if row < 0 or len(self.flat) <= row:
            return QModelIndex()
        if column < 0 or self.columnCount() <= column:
            return QModelIndex()
        return self.createIndex(row, column)

    @override
    def parent(self, index: QModelIndex = QModelIndex()) -> QModelIndex:
        return QModelIndex()

    @override
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.flat)

    @override
    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        source = self.sourceModel()
        if source is None:
            return 0
        return source.columnCount(QModelIndex())

    @override
    def data(
        self,
        proxyIndex: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if not proxyIndex.isValid():
            return None
        return self.sourceModel().data(self.mapToSource(proxyIndex), role)

    @override
    def setData(
        self,
        proxyIndex: QModelIndex,
        value: object,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if not proxyIndex.isValid():
            return False
        return self.sourceModel().setData(self.mapToSource(proxyIndex), value, role)

    @override
    def flags(self, proxyIndex: QModelIndex) -> Qt.ItemFlag:
        if not proxyIndex.isValid():
            return Qt.ItemFlag.NoItemFlags
        return self.sourceModel().flags(self.mapToSource(proxyIndex))

    @override
    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        source = self.sourceModel()
        if source is None:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return source.headerData(section, orientation, role)
        return super().headerData(section, orientation, role)
