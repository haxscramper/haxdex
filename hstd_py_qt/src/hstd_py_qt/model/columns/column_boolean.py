from typing import override

from beartype import beartype
from beartype.typing import Any
from hstd_py_qt.delegates.boolean_delegate import BooleanDelegate
from hstd_py_qt.delegates.field_delegate import resolve_field_type
from PyQt6.QtCore import QModelIndex, Qt

from .column_scalar import RowHandle, ScalarColumn


@beartype
class BooleanColumn(ScalarColumn):
    scalar_type = bool
    delegate_type = BooleanDelegate

    @override
    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        match role:
            case Qt.ItemDataRole.DisplayRole:
                return ""

            case Qt.ItemDataRole.CheckStateRole:
                value = self.value(index)

                if value is None:
                    return Qt.CheckState.PartiallyChecked
                else:
                    return Qt.CheckState.Checked if value else Qt.CheckState.Unchecked

            case _:
                return super().data(index, role)

    @override
    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if role == Qt.ItemDataRole.CheckStateRole:
            state = Qt.CheckState(value)
            _value_type, nullable = resolve_field_type(self.field.annotation)

            if state == Qt.CheckState.PartiallyChecked:
                if not nullable:
                    return False
                value = None
            else:
                value = state == Qt.CheckState.Checked

            return super().setData(
                index,
                value,
                Qt.ItemDataRole.EditRole,
            )

        else:
            return super().setData(index, value, role)

    @override
    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        handle: RowHandle = index.internalPointer()
        result = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

        if handle.provider.can_edit(self.path):
            result |= Qt.ItemFlag.ItemIsUserCheckable
            _value_type, nullable = resolve_field_type(self.field.annotation)

            if nullable:
                result |= Qt.ItemFlag.ItemIsUserTristate

        return result
