from beartype import beartype
from hstd_py_qt.delegates.text_delegate import TextDelegate

from .column_scalar import ScalarColumn


@beartype
class TextColumn(ScalarColumn):
    scalar_type = str
    delegate_type = TextDelegate
