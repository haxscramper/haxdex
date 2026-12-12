from collections.abc import Sequence
from copy import copy
from dataclasses import is_dataclass, replace

from beartype import beartype
from beartype.typing import Any, get_type_hints
from hstd_py_qt.model.row_adapter import FieldPath, RowProvider
from pydantic import BaseModel, create_model


@beartype
class ObjectListProvider(RowProvider):
    def __init__(
        self,
        objects: Sequence[Any],
        schema: type[BaseModel] | None = None,
    ) -> None:
        self.objects = objects

        if schema is None:
            if not objects:
                raise ValueError(
                    "Cannot infer a row schema from an empty object list; "
                    "pass schema explicitly"
                )

            object_type = type(objects[0])

            if issubclass(object_type, BaseModel):
                schema = object_type
            else:
                annotations = get_type_hints(
                    object_type,
                    include_extras=True,
                )
                if not annotations:
                    raise TypeError(
                        f"Cannot infer columns from {object_type.__name__}: "
                        "the type has no annotated fields; pass schema explicitly"
                    )

                definitions = {
                    name: (annotation, ...) for name, annotation in annotations.items()
                }
                schema = create_model(  # type: ignore
                    f"{object_type.__name__}Columns",
                    **definitions,  # type: ignore
                )

        rows = [
            schema.model_validate(
                {name: getattr(value, name) for name in schema.model_fields}
            )
            for value in objects
        ]
        super().__init__(schema, rows)  # type: ignore

    def write_data(
        self,
        position: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        original = self.objects[position]

        if isinstance(original, BaseModel):
            replacement = candidate
        elif is_dataclass(original):
            replacement = replace(
                original,  # type: ignore
                **{name: getattr(candidate, name) for name in self.schema.model_fields},
            )
        else:
            replacement = copy(original)
            for name in self.schema.model_fields:
                setattr(replacement, name, getattr(candidate, name))

        self.objects[position] = replacement  # type: ignore
        return candidate


@beartype
class PydanticListProvider(ObjectListProvider):
    def __init__(
        self,
        objects: Sequence[BaseModel],
        schema: type[BaseModel] | None = None,
    ) -> None:
        super().__init__(objects, schema)
