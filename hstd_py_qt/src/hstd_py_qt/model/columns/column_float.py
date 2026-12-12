from beartype import beartype
from hstd_py_qt.delegates.float_delegate import FloatDelegate

from .column_scalar import ScalarColumn


@beartype
class FloatColumn(ScalarColumn):
    scalar_type = float
    delegate_type = FloatDelegate
