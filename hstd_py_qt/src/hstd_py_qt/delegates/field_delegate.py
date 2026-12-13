from types import UnionType
from typing import Annotated, override

from beartype import beartype
from beartype.typing import Union, get_args, get_origin
from pydantic.fields import FieldInfo
from PyQt6.QtCore import QAbstractItemModel, QEvent, QModelIndex, QObject, Qt
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QCheckBox,
    QHBoxLayout,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)


@beartype
def resolve_field_type(annotation: object) -> tuple[type, bool]:
    """Resolve a scalar annotation into its concrete type and nullable status."""
    nullable = False

    while True:
        origin = get_origin(annotation)

        if origin is Annotated:
            annotation = get_args(annotation)[0]

        elif annotation is dict or origin is dict:
            annotation = dict
            break

        elif annotation is list or origin is list:
            annotation = list
            break

        elif origin in (UnionType, Union):
            arguments = get_args(annotation)
            members = [member for member in arguments if member is not type(None)]

            if len(members) != 1 or len(arguments) != 2:
                raise TypeError(
                    f"Cannot create a scalar editor for {annotation!r}; "
                    f"origin was {origin!r}. "
                    "use a scalar type, an optional scalar, or a column override"
                )

            nullable = True
            annotation = members[0]

        else:
            break

    if not isinstance(annotation, type):
        raise TypeError(
            f"Cannot create a scalar editor for {annotation!r}; "
            f"Annotation is not a type: {type(annotation)} "
            "provide a concrete type or a column override"
        )

    return annotation, nullable


@beartype
class _FieldEditor(QWidget):
    """Wrap a scalar control with an optional switch for representing None."""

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
    """Manage scalar editor creation, nullable values, and Qt commit/cancel events."""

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

    def createControl(self, parent: QWidget) -> QWidget:
        """Create the type-specific input widget, without the nullable wrapper."""
        raise NotImplementedError(
            f"{type(self).__name__} must implement createControl() "
            f"for field '{self.label}'"
        )

    def setControlValue(self, control: QWidget, value: object) -> None:
        """Populate the input widget from a non-None EditRole value."""
        raise NotImplementedError(
            f"{type(self).__name__} must implement setControlValue() "
            f"for field '{self.label}'"
        )

    def controlValue(self, control: QWidget) -> object:
        """Read the typed value that the input widget will submit to the model."""
        raise NotImplementedError(
            f"{type(self).__name__} must implement controlValue() "
            f"for field '{self.label}'"
        )

    @override
    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QWidget:
        """Wrap the concrete input widget and install commit/cancel handling."""
        control = self.createControl(parent)
        editor = _FieldEditor(control, self.nullable, parent)
        editor.setObjectName(f"field-{self.field.title}-editor")

        self._watch_control(control, editor)
        self._watch_control(editor, editor)

        if editor.present is not None:
            self._watch_control(editor.present, editor)

        return editor

    def _watch_control(
        self,
        control: QWidget,
        editor: _FieldEditor,
    ) -> None:
        control.setProperty("field_editor", editor)
        control.installEventFilter(self)

    def commitControl(self, control: QWidget) -> None:
        """Commit and close the enclosing editor associated with this control."""
        editor = control.property("field_editor")

        if not isinstance(editor, _FieldEditor):
            raise TypeError(
                f"Cannot commit field '{self.label}': control "
                f"{type(control).__name__} has no associated field editor"
            )

        self.commitData.emit(editor)
        self.closeEditor.emit(
            editor,
            QAbstractItemDelegate.EndEditHint.NoHint,
        )

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Commit on Enter and discard the pending edit on Escape."""
        editor = watched.property("field_editor")

        if isinstance(editor, _FieldEditor):
            if event.type() == QEvent.Type.KeyPress:
                key = event.key()

                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self.commitControl(editor)
                    return True

                elif key == Qt.Key.Key_Escape:
                    self.closeEditor.emit(
                        editor,
                        QAbstractItemDelegate.EndEditHint.RevertModelCache,
                    )
                    return True

            if watched is editor:
                return super().eventFilter(watched, event)
            else:
                return False

        else:
            return super().eventFilter(watched, event)

    @override
    def setEditorData(self, editor: QWidget, index: QModelIndex) -> None:
        """Load EditRole data without converting None into a scalar default."""
        if not isinstance(editor, _FieldEditor):
            raise TypeError(
                f"Field '{self.label}' expected _FieldEditor, "
                f"got {type(editor).__name__}"
            )

        value = index.data(Qt.ItemDataRole.EditRole)

        if editor.present is not None:
            editor.present.setChecked(value is not None)
            editor.control.setEnabled(value is not None)

        if value is not None:
            self.setControlValue(editor.control, value)

    @override
    def setModelData(
        self,
        editor: QWidget,
        model: QAbstractItemModel,
        index: QModelIndex,
    ) -> None:
        """Submit either None or the concrete control's typed value through setData."""
        if not isinstance(editor, _FieldEditor):
            raise TypeError(
                f"Field '{self.label}' expected _FieldEditor, "
                f"got {type(editor).__name__}"
            )

        if editor.present is not None and not editor.present.isChecked():
            value = None
        else:
            value = self.controlValue(editor.control)

        model.setData(index, value, Qt.ItemDataRole.EditRole)

    @override
    def updateEditorGeometry(
        self,
        editor: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        """Fit the editor wrapper to the cell rectangle."""
        editor.setGeometry(option.rect)
