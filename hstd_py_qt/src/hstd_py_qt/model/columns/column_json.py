import json
from types import NoneType, UnionType
from typing import Annotated, override

from beartype import beartype
from beartype.typing import Any, Union, get_args, get_origin
from hstd_py_qt.model.columns.column_scalar import FieldColumn
from PyQt6.QtCore import QAbstractItemModel, QModelIndex, Qt
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QPlainTextEdit,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)


@beartype
def _annotation_variants(annotation: Any) -> list[Any]:
    match get_origin(annotation):
        case origin if origin is Annotated:
            return _annotation_variants(get_args(annotation)[0])

        case origin if origin in (Union, UnionType):
            result: list[Any] = []
            for argument in get_args(annotation):
                result.extend(_annotation_variants(argument))
            return result

        case _:
            return [annotation]


@beartype
def _reject_json_constant(value: str) -> Any:
    raise ValueError(
        f"JSON contains the nonstandard numeric constant {value!r}; "
        "use a finite number or null"
    )


@beartype
class _JsonDelegate(QStyledItemDelegate):
    """Edit object and array values as indented JSON text."""

    def __init__(self, path: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._path = path

    @override
    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QWidget:
        editor = QPlainTextEdit(parent)
        editor.setTabChangesFocus(True)
        editor.setMinimumHeight(160)
        return editor

    @override
    def setEditorData(
        self,
        editor: QWidget,
        index: QModelIndex,
    ) -> None:
        if not isinstance(editor, QPlainTextEdit):
            raise TypeError(
                f"JSON editor for field {self._path!r} must be "
                f"QPlainTextEdit, got {type(editor).__name__}"
            )

        editor.setPlainText(
            json.dumps(
                index.data(Qt.ItemDataRole.EditRole),
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
            )
        )

    @override
    def setModelData(
        self,
        editor: QWidget,
        model: QAbstractItemModel,
        index: QModelIndex,
    ) -> None:
        if not isinstance(editor, QPlainTextEdit):
            raise TypeError(
                f"JSON editor for field {self._path!r} must be "
                f"QPlainTextEdit, got {type(editor).__name__}"
            )

        try:
            value = json.loads(
                editor.toPlainText(),
                parse_constant=_reject_json_constant,
            )
        except ValueError as error:
            raise ValueError(
                f"Cannot edit JSON field {self._path!r}: {error}"
            ) from error

        if value is not None and not isinstance(value, (dict, list)):
            raise ValueError(
                f"JSON field {self._path!r} requires an object, array, "
                f"or nullable value; got {type(value).__name__}: {value!r}"
            )

        model.setData(index, value, Qt.ItemDataRole.EditRole)

    @override
    def updateEditorGeometry(
        self,
        editor: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        editor.setGeometry(option.rect)


@beartype
class JsonColumn(FieldColumn):
    """Display JSON objects and arrays and edit them using a multiline delegate."""

    def validate(self) -> None:
        """Require dict/list annotations, optionally allowing None."""
        variants = _annotation_variants(self.field.annotation)
        containers = [variant for variant in variants if variant is not NoneType]

        if not containers or any(
            (get_origin(variant) or variant) not in (dict, list)
            for variant in containers
        ):
            raise TypeError(
                f"Field {'.'.join(self.path)!r} uses annotation "
                f"{self.field.annotation!r}, but JsonColumn requires "
                "dict, list, or a union of those types, optionally including None"
            )

        for variant in containers:
            if (get_origin(variant) or variant) is dict:
                arguments = get_args(variant)
                if arguments and arguments[0] is not str:
                    raise TypeError(
                        f"JSON field {'.'.join(self.path)!r} uses dictionary "
                        f"key annotation {arguments[0]!r}; JSON objects require "
                        "string keys, so use dict[str, ...]"
                    )

    def display(self, value: Any) -> str:
        """Render compact JSON for display, tooltips, and filtering."""
        if value is None:
            return ""
        else:
            return json.dumps(
                value,
                ensure_ascii=False,
                allow_nan=False,
                separators=(", ", ": "),
                indent=2,
            )

    def sortValue(self, value: Any) -> str:
        """Expose comparable text with deterministic object-key ordering."""
        if value is None:
            return ""
        else:
            return json.dumps(
                value,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )

    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate:
        """Construct a JSON editor owned by the supplied view."""
        return _JsonDelegate(".".join(self.path), view)
