from abc import ABC, abstractmethod
from dataclasses import dataclass

from beartype import beartype
from beartype.typing import Any, Sequence
from pydantic import BaseModel, ValidationError

type FieldPath = tuple[str, ...]
"""
Attribute names traversed from a row object to the field represented by a column.

If the sub-object is spliced into the base model it is necessary to know how to access
the sub-fields. 
"""


@beartype
@dataclass(frozen=True)
class ColumnSplicingConfig:
    """Expose the nested model's fields as individual table columns."""


@beartype
def _replace_path(
    schema: type[BaseModel],
    row: BaseModel,
    path: FieldPath,
    value: Any,
) -> BaseModel:
    data = row.model_dump(mode="python", round_trip=True)
    cursor = data

    for part in path[:-1]:
        cursor = cursor[part]

    cursor[path[-1]] = value
    return schema.model_validate(data)


@beartype
class RowProvider(ABC):
    def __init__(
        self,
        schema: type[BaseModel],
        rows: Sequence[BaseModel],
    ) -> None:
        self.schema = schema
        self.rows: list[BaseModel] = list(rows)

    def row_count(self) -> int:
        return len(self.rows)

    def get_row(self, row_index: int) -> BaseModel:
        return self.rows[row_index]

    def identity(self, row_index: int) -> object:
        return row_index

    # TODO: Can
    def can_edit(self, path: FieldPath) -> bool:
        """
        Check if the underlying model data is editable -- the model can disallow edits on
        the special path elements, or in case of the SQL elements and views, simply don't
        have any way to correlate the edit back into the original table.
        """
        return True

    def replace_field(
        self,
        row_index: int,
        path: FieldPath,
        value: Any,
    ) -> bool:
        """
        Set a new field value at the specified path. The default implementation updates
        the whole row via `write_data`.
        """
        if not self.can_edit(path):
            return False

        current = self.rows[row_index]

        try:
            candidate = _replace_path(self.schema, current, path, value)
        except ValidationError as error:
            raise ValueError(
                f"Cannot edit row {self.identity(row_index)!r}, "
                f"field '{'.'.join(path)}', value {value!r}: {error}"
            ) from error

        if candidate == current:
            return False

        persisted = self.write_data(row_index, current, candidate, path)
        self.rows[row_index] = persisted
        return True

    @abstractmethod
    def write_data(
        self,
        row_index: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        """
        Write candidate to backing storage, using path to identify the edited field.
        Return the resulting row; on failure, raise without changing storage or the row cache.

        :param current: Current value of the row as seen by the adapter
        :param candidate: New updated value for the row, to be inserted as a replacement
        :param path: Original path to the edited field
        :param row_index: Row index to edit.
        """
        raise NotImplementedError()
