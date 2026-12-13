from enum import Enum
from typing import override

from beartype import beartype
from beartype.typing import Any
from hstd_py_qt.delegates.enum_delegate import EnumDelegate

from .column_scalar import ScalarColumn


@beartype
class EnumColumn(ScalarColumn):
    scalar_type = Enum
    delegate_type = EnumDelegate

    @override
    def display(self, value: Any) -> str:
        return "" if value is None else str(value.value)

    @override
    def sortValue(self, value: Any) -> Any:
        return None if value is None else value.value
