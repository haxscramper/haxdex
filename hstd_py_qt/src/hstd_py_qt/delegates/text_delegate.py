from beartype import beartype
from beartype.typing import cast
from PyQt6.QtWidgets import QLineEdit, QWidget

from .field_delegate import FieldDelegate


@beartype
class TextDelegate(FieldDelegate):
    def createControl(self, parent: QWidget) -> QWidget:
        result = QLineEdit(parent)
        result.setObjectName("text-delegate-edit")
        return result

    def setControlValue(self, control: QWidget, value: object) -> None:
        cast(QLineEdit, control).setText(cast(str, value))

    def controlValue(self, control: QWidget) -> object:
        return cast(QLineEdit, control).text()
