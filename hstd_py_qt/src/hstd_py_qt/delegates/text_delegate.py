from typing import override

from beartype import beartype
from beartype.typing import cast
from PyQt6.QtWidgets import QLineEdit, QWidget

from .field_delegate import FieldDelegate


@beartype
class TextDelegate(FieldDelegate):
    @override
    def createControl(self, parent: QWidget) -> QWidget:
        result = QLineEdit(parent)
        result.setObjectName("text-delegate-edit")
        return result

    @override
    def setControlValue(self, control: QWidget, value: object) -> None:
        cast(QLineEdit, control).setText(cast(str, value))

    @override
    def controlValue(self, control: QWidget) -> object:
        return cast(QLineEdit, control).text()
