from abc import abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import override

from beartype import beartype
from beartype.typing import Any, ClassVar
from haxdex_core.generic_handler import SubtypeTracker
from hstd_py_qt.delegates.field_delegate import resolve_field_type
from hstd_py_qt.model.column_model import ColumnSpec
from hstd_py_qt.model.row_adapter import FieldPath, RowProvider
from pydantic import BaseModel
from pydantic.fields import FieldInfo
from PyQt6.QtCore import QModelIndex, Qt
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
)

from haxdex.gui.common.qt_model_roles import CustomModelRole


@beartype
@dataclass(frozen=True)
class RowHandle:
    """Resolve an index to the provider's current snapshot at a fixed row position."""

    provider: RowProvider
    position: int


@beartype
def _read_path(row: BaseModel, path: FieldPath) -> Any:
    value: Any = row
    for part in path:
        value = getattr(value, part)
    return value


class FieldColumn(
    ColumnSpec,
    SubtypeTracker,
    track_root=True,
):
    """
    Map a row attribute path to Qt roles and route edits through its provider.
    Field column class inherits from SubtypeTracker and automatically registers all
    derived types.
    """

    def __init__(self, path: FieldPath, field: FieldInfo) -> None:
        """Retain the attribute path, schema metadata, and displayed header."""
        if not path:
            raise ValueError(
                "A column requires a nonempty field path identifying "
                "an attribute within its row"
            )

        self.path = path
        self.field = field
        self.label = field.title or path[-1]

    @abstractmethod
    def validate(self) -> None:
        """Reject schema annotations that this column cannot represent."""
        raise NotImplementedError()

    def value(self, index: QModelIndex) -> Any:
        """Read the column's attribute path from the current provider row."""
        handle: RowHandle = index.internalPointer()
        return _read_path(
            handle.provider.get_row(handle.position),
            self.path,
        )

    def display(self, value: Any) -> str:
        """Convert a field value into its displayed and searchable text."""
        return "" if value is None else str(value)

    def sortValue(self, value: Any) -> Any:
        """Return the value exposed through the custom sorting role."""
        return value

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        """Expose typed edit data, formatted text, metadata, and proxy-model roles."""
        value = self.value(index)

        match role:
            case Qt.ItemDataRole.EditRole:
                return value

            case Qt.ItemDataRole.DisplayRole:
                return self.display(value)

            case Qt.ItemDataRole.ToolTipRole:
                return self.field.description or self.display(value)

            case value_role if value_role == CustomModelRole.SortDataRole.value:
                return self.sortValue(value)

            case value_role if value_role == CustomModelRole.FilterDataRole.value:
                return self.display(value)

            case _:
                return None

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        """Submit an EditRole replacement for validation and backing-store update."""
        if role != Qt.ItemDataRole.EditRole:
            return False

        handle: RowHandle = index.internalPointer()
        return handle.provider.replace_field(
            handle.position,
            self.path,
            value,
        )

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        """Enable selection and allow editing when the provider accepts this path."""
        handle: RowHandle = index.internalPointer()
        result = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

        if handle.provider.can_edit(self.path):
            result |= Qt.ItemFlag.ItemIsEditable

        return result

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        """Expose the schema title and description as header text and tooltip."""
        match role:
            case Qt.ItemDataRole.DisplayRole:
                return self.label
            case Qt.ItemDataRole.ToolTipRole:
                return self.field.description or self.label
            case _:
                return None

    @abstractmethod
    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate | None:
        """Create a delegate owned by the view rather than shared between views."""
        raise NotImplementedError()


@beartype
class ScalarColumn(FieldColumn):
    """Share annotation validation and delegate construction for concrete scalar columns."""

    # REFACTOR: Scalar column can be reimplemented in the generic format
    # as well. There is more than one instance of the generic handler
    # but the generic handler logic does not require every type to
    # have only one instance.
    scalar_type: ClassVar[type]
    """Concrete value type accepted by the column, or Enum for enumeration subclasses."""

    delegate_type: ClassVar[type[QAbstractItemDelegate]]
    """Delegate constructed with field metadata, its attribute-path label, and the view."""

    @override
    def validate(self) -> None:
        """Require the declared scalar type, allowing an optional wrapper."""
        try:
            value_type, _nullable = resolve_field_type(self.field.annotation)
        except TypeError as error:
            raise TypeError(
                f"Field '{'.'.join(self.path)}' has unsupported annotation "
                f"{self.field.annotation!r}: {error}"
            ) from error

        if self.scalar_type is Enum:
            accepted = issubclass(value_type, Enum)
        else:
            accepted = value_type is self.scalar_type

        if not accepted:
            raise TypeError(
                f"Field '{'.'.join(self.path)}' uses annotation "
                f"{self.field.annotation!r}, but {type(self).__name__} "
                f"requires {self.scalar_type.__name__} or its optional form; "
                "choose a matching column or provide a column override"
            )

    @override
    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate:
        """Construct this scalar column's dedicated delegate for the supplied view."""
        return self.delegate_type(
            self.field,
            ".".join(self.path),
            view,
        )
