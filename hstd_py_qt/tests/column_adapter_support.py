from beartype import beartype
from hstd_py_qt.model.row_adapter import (
    FieldPath,
)
from hstd_py_qt.model.row_provider_model import ProviderTableModel


@beartype
def column_number(
    model: ProviderTableModel,
    path: FieldPath,
) -> int:
    for position, column in enumerate(model.columns):
        if column.path == path:
            return position

    raise ValueError(
        f"Model has no column for {path!r}; available paths are "
        f"{[column.path for column in model.columns]!r}"
    )
