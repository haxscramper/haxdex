from enum import Enum
from types import UnionType
from typing import Annotated

from beartype import beartype
from beartype.typing import get_args, get_origin
from pydantic.fields import FieldInfo
from PyQt6.QtCore import QAbstractItemModel, QEvent, QModelIndex, QObject, Qt
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLineEdit,
    QSpinBox,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)


@beartype
def resolve_field_type(annotation: object) -> tuple[type, bool]:
    nullable = False

    while True:
        origin = get_origin(annotation)

        if origin is Annotated:
            annotation = get_args(annotation)[0]
        elif origin is UnionType or str(origin) == "typing.Union":
            arguments = get_args(annotation)
            members = [member for member in arguments if member is not type(None)]

            if len(members) != 1 or len(arguments) != 2:
                raise TypeError(
                    f"Cannot create a scalar editor for {annotation!r}; "
                    "use a scalar type, an optional scalar, or a column override"
                )

            nullable = True
            annotation = members[0]
        else:
            break

    if not isinstance(annotation, type):
        raise TypeError(
            f"Cannot create a scalar editor for {annotation!r}; "
            "provide a concrete type or a column override"
        )

    return annotation, nullable


@beartype
class _FieldEditor(QWidget):
    def __init__(
        self,
        control: QWidget,
        nullable: bool,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.control = control
        self.present: QCheckBox | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        if nullable:
            self.present = QCheckBox("Set", self)
            self.present.toggled.connect(control.setEnabled)
            layout.addWidget(self.present)

        control.setParent(self)
        layout.addWidget(control)
        self.setFocusProxy(control)


@beartype
class FieldDelegate(QStyledItemDelegate):
    def __init__(
        self,
        field: FieldInfo,
        label: str,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.field = field
        self.label = label
        self.value_type, self.nullable = resolve_field_type(field.annotation)

    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QWidget:
        value_type = self.value_type

        if issubclass(value_type, Enum):
            control = QComboBox(parent)
            for member in value_type:
                control.addItem(str(member.value), member)

        elif value_type is str:
            control = QLineEdit(parent)

        elif value_type is int:
            control = QSpinBox(parent)
            minimum = -(2**31)
            maximum = 2**31 - 1

            for metadata in self.field.metadata:
                if getattr(metadata, "ge", None) is not None:
                    minimum = max(minimum, int(metadata.ge))
                if getattr(metadata, "gt", None) is not None:
                    minimum = max(minimum, int(metadata.gt) + 1)
                if getattr(metadata, "le", None) is not None:
                    maximum = min(maximum, int(metadata.le))
                if getattr(metadata, "lt", None) is not None:
                    maximum = min(maximum, int(metadata.lt) - 1)

            if maximum < minimum:
                raise ValueError(
                    f"Integer field '{self.label}' has no values representable "
                    f"by QSpinBox: minimum={minimum}, maximum={maximum}"
                )

            control.setRange(minimum, maximum)

        elif value_type is float:
            control = QDoubleSpinBox(parent)
            control.setDecimals(12)
            minimum = -1e100
            maximum = 1e100

            for metadata in self.field.metadata:
                if getattr(metadata, "ge", None) is not None:
                    minimum = max(minimum, float(metadata.ge))
                if getattr(metadata, "le", None) is not None:
                    maximum = min(maximum, float(metadata.le))

            control.setRange(minimum, maximum)

        else:
            raise TypeError(
                f"Field '{self.label}' has unsupported editor type "
                f"{value_type!r}; provide a column override"
            )

        editor = _FieldEditor(control, self.nullable, parent)
        control.installEventFilter(self)
        control.setProperty("field_editor", editor)

        if isinstance(control, QComboBox):
            control.activated.connect(lambda position: self._commit(editor))

        return editor

    def _commit(self, editor: _FieldEditor) -> None:
        self.commitData.emit(editor)
        self.closeEditor.emit(
            editor,
            QAbstractItemDelegate.EndEditHint.NoHint,
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        editor = watched.property("field_editor")

        if isinstance(editor, _FieldEditor):
            if event.type() == QEvent.Type.KeyPress:
                key = event.key()

                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._commit(editor)
                    return True
                elif key == Qt.Key.Key_Escape:
                    self.closeEditor.emit(
                        editor,
                        QAbstractItemDelegate.EndEditHint.RevertModelCache,
                    )
                    return True

            return False
        else:
            return super().eventFilter(watched, event)

    def setEditorData(self, editor: QWidget, index: QModelIndex) -> None:
        if not isinstance(editor, _FieldEditor):
            raise TypeError(
                f"Field '{self.label}' expected _FieldEditor, "
                f"got {type(editor).__name__}"
            )

        value = index.data(Qt.ItemDataRole.EditRole)
        control = editor.control

        if editor.present is not None:
            editor.present.setChecked(value is not None)
            control.setEnabled(value is not None)

        if value is None:
            return

        match control:
            case QComboBox():
                position = control.findData(value)
                if position < 0:
                    raise ValueError(
                        f"Field '{self.label}' contains enum value {value!r}, "
                        "which is absent from its editor choices"
                    )
                control.setCurrentIndex(position)

            case QLineEdit():
                control.setText(value)

            case QSpinBox():
                if value < control.minimum() or control.maximum() < value:
                    raise ValueError(
                        f"Field '{self.label}' contains {value}, outside its "
                        f"QSpinBox range [{control.minimum()}, "
                        f"{control.maximum()}]; provide a wider-range editor"
                    )
                control.setValue(value)

            case QDoubleSpinBox():
                if value < control.minimum() or control.maximum() < value:
                    raise ValueError(
                        f"Field '{self.label}' contains {value}, outside its "
                        f"QDoubleSpinBox range [{control.minimum()}, "
                        f"{control.maximum()}]"
                    )
                control.setValue(value)

    def setModelData(
        self,
        editor: QWidget,
        model: QAbstractItemModel,
        index: QModelIndex,
    ) -> None:
        if not isinstance(editor, _FieldEditor):
            raise TypeError(
                f"Field '{self.label}' expected _FieldEditor, "
                f"got {type(editor).__name__}"
            )

        if editor.present is not None and not editor.present.isChecked():
            value = None
        else:
            match editor.control:
                case QComboBox() as control:
                    value = control.currentData()
                case QLineEdit() as control:
                    value = control.text()
                case QSpinBox() as control:
                    value = control.value()
                case QDoubleSpinBox() as control:
                    value = control.value()
                case control:
                    raise TypeError(
                        f"Field '{self.label}' has unsupported editor "
                        f"{type(control).__name__}"
                    )

        model.setData(index, value, Qt.ItemDataRole.EditRole)

    def updateEditorGeometry(
        self,
        editor: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        editor.setGeometry(option.rect)
