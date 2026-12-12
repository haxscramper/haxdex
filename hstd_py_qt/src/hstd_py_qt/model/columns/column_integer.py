from beartype import beartype
from hstd_py_qt.delegates.integer_delegate import IntegerDelegate

from .column_scalar import ScalarColumn


@beartype
class IntegerColumn(ScalarColumn):
    scalar_type = int
    delegate_type = IntegerDelegate
