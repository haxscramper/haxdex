from typing import override

from beartype import beartype
from beartype.typing import cast
from PyQt6.QtWidgets import QDoubleSpinBox, QWidget

from .field_delegate import FieldDelegate


@beartype
class FloatDelegate(FieldDelegate):
    @override
    def createControl(self, parent: QWidget) -> QWidget:
        control = QDoubleSpinBox(parent)
        control.setDecimals(12)
        minimum = -1e100
        maximum = 1e100

        for metadata in self.field.metadata:
            if getattr(metadata, "ge", None) is not None:
                minimum = max(minimum, float(metadata.ge))

            if getattr(metadata, "le", None) is not None:
                maximum = min(maximum, float(metadata.le))

        if maximum < minimum:
            raise ValueError(
                f"Float field '{self.label}' has no values representable "
                f"by QDoubleSpinBox: minimum={minimum}, maximum={maximum}"
            )

        control.setRange(minimum, maximum)
        return control

    @override
    def setControlValue(self, control: QWidget, value: object) -> None:
        spin_box = cast(QDoubleSpinBox, control)
        number = cast(float, value)

        if number < spin_box.minimum() or spin_box.maximum() < number:
            raise ValueError(
                f"Field '{self.label}' contains {number}, outside its "
                f"QDoubleSpinBox range [{spin_box.minimum()}, "
                f"{spin_box.maximum()}]"
            )

        spin_box.setValue(number)

    @override
    def controlValue(self, control: QWidget) -> object:
        return cast(QDoubleSpinBox, control).value()
