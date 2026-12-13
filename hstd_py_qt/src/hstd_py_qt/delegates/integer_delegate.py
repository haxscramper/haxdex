from math import ceil, floor
from typing import override

from beartype import beartype
from beartype.typing import cast
from PyQt6.QtWidgets import QSpinBox, QWidget

from .field_delegate import FieldDelegate


@beartype
class IntegerDelegate(FieldDelegate):
    @override
    def createControl(self, parent: QWidget) -> QWidget:
        control = QSpinBox(parent)
        minimum = -(2**31)
        maximum = 2**31 - 1

        for metadata in self.field.metadata:
            if getattr(metadata, "ge", None) is not None:
                minimum = max(minimum, ceil(metadata.ge))

            if getattr(metadata, "gt", None) is not None:
                minimum = max(minimum, floor(metadata.gt) + 1)

            if getattr(metadata, "le", None) is not None:
                maximum = min(maximum, floor(metadata.le))

            if getattr(metadata, "lt", None) is not None:
                maximum = min(maximum, ceil(metadata.lt) - 1)

        if maximum < minimum:
            raise ValueError(
                f"Integer field '{self.label}' has no values representable "
                f"by QSpinBox: minimum={minimum}, maximum={maximum}"
            )

        control.setRange(minimum, maximum)
        return control

    @override
    def setControlValue(self, control: QWidget, value: object) -> None:
        spin_box = cast(QSpinBox, control)
        integer = cast(int, value)

        if integer < spin_box.minimum() or spin_box.maximum() < integer:
            raise ValueError(
                f"Field '{self.label}' contains {integer}, outside its "
                f"QSpinBox range [{spin_box.minimum()}, "
                f"{spin_box.maximum()}]; provide a wider-range editor"
            )

        spin_box.setValue(integer)

    @override
    def controlValue(self, control: QWidget) -> object:
        return cast(QSpinBox, control).value()
