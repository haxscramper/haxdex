from typing import override

from beartype import beartype
from beartype.typing import cast
from PyQt6.QtWidgets import QComboBox, QWidget

from .field_delegate import FieldDelegate


@beartype
class EnumDelegate(FieldDelegate):
    @override
    def createControl(self, parent: QWidget) -> QWidget:
        control = QComboBox(parent)

        for member in self.value_type:
            control.addItem(str(member.value), member)

        control.activated.connect(lambda position: self.commitControl(control))
        return control

    @override
    def setControlValue(self, control: QWidget, value: object) -> None:
        combo = cast(QComboBox, control)
        position = combo.findData(value)

        if position < 0:
            choices = [combo.itemData(index) for index in range(combo.count())]
            raise ValueError(
                f"Field '{self.label}' contains enum value {value!r}; "
                f"expected one of {choices!r}"
            )

        combo.setCurrentIndex(position)

    @override
    def controlValue(self, control: QWidget) -> object:
        return cast(QComboBox, control).currentData()
