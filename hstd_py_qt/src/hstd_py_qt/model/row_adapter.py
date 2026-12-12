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

    def get_row(self, position: int) -> BaseModel:
        return self.rows[position]

    def identity(self, position: int) -> object:
        return position

    def can_edit(self, path: FieldPath) -> bool:
        return True

    def replace_field(
        self,
        position: int,
        path: FieldPath,
        value: Any,
    ) -> bool:
        if not self.can_edit(path):
            return False

        current = self.rows[position]

        try:
            candidate = _replace_path(self.schema, current, path, value)
        except ValidationError as error:
            raise ValueError(
                f"Cannot edit row {self.identity(position)!r}, "
                f"field '{'.'.join(path)}', value {value!r}: {error}"
            ) from error

        if candidate == current:
            return False

        persisted = self.write_data(position, current, candidate, path)
        self.rows[position] = persisted
        return True

    @abstractmethod
    def write_data(
        self,
        position: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        """
        Write candidate to backing storage, using path to identify the edited field.
        Return the resulting row; on failure, raise without changing storage or the row cache.
        """
        raise NotImplementedError()
