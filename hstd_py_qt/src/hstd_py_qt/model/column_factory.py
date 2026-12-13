from collections.abc import Mapping
from enum import Enum
from pprint import pformat

from beartype import beartype
from hstd_py_lib.script_logging import ExceptionContextNote
from hstd_py_qt.delegates.field_delegate import resolve_field_type
from hstd_py_qt.model.row_adapter import ColumnSplicingConfig, FieldPath
from pydantic import BaseModel

from .columns import column_image, column_tags  # noqa
from .columns.column_boolean import BooleanColumn
from .columns.column_enum import EnumColumn
from .columns.column_float import FloatColumn
from .columns.column_integer import IntegerColumn
from .columns.column_json import JsonColumn
from .columns.column_scalar import FieldColumn, ScalarColumn
from .columns.column_text import TextColumn


@beartype
def scalar_column_type(
    annotation: object,
    path: tuple[str, ...],
) -> type[ScalarColumn]:
    """Select a concrete scalar column from the field's declared annotation."""
    try:
        value_type, _nullable = resolve_field_type(annotation)
    except TypeError as error:
        raise TypeError(
            f"Field '{'.'.join(path)}' has unsupported annotation "
            f"{annotation!r}: {error}"
        ) from error

    match value_type:
        case _ if value_type is bool:
            return BooleanColumn
        case _ if value_type is str:
            return TextColumn
        case _ if value_type is int:
            return IntegerColumn
        case _ if value_type is float:
            return FloatColumn
        case _ if issubclass(value_type, Enum):
            return EnumColumn
        case _:
            raise TypeError(
                f"Field '{'.'.join(path)}' has unsupported type "
                f"{annotation!r}; provide a column override"
            )


@beartype
def columns_from_schema(
    schema: type[BaseModel],
    overrides: Mapping[FieldPath, type[FieldColumn]] | None = None,
) -> list[FieldColumn]:
    overrides = dict(overrides or {})
    consumed: set[FieldPath] = set()
    result: list[FieldColumn] = []

    def visit(
        nested_schema: type[BaseModel],
        prefix: FieldPath,
        ancestors: tuple[type[BaseModel], ...],
    ) -> None:
        if nested_schema in ancestors:
            raise TypeError(
                f"Recursive column splicing at '{'.'.join(prefix)}' "
                f"through {nested_schema.__name__}; use a column override"
            )

        for name, field in nested_schema.model_fields.items():
            path = (*prefix, name)

            if path in overrides:
                column_type = overrides[path]
                consumed.add(path)
                column = column_type(path, field)
                column.validate()
                result.append(column)

            elif any(
                isinstance(metadata, ColumnSplicingConfig)
                for metadata in field.metadata
            ):
                annotation = field.annotation

                if not isinstance(annotation, type) or not issubclass(
                    annotation, BaseModel
                ):
                    raise TypeError(
                        f"Spliced field '{'.'.join(path)}' must be a "
                        f"non-optional Pydantic model; got {annotation!r}"
                    )

                visit(
                    annotation,
                    path,
                    (*ancestors, nested_schema),
                )

            elif (resolved := resolve_field_type(field.annotation)[0]) and (
                resolved is dict or resolved is list
            ):
                column = JsonColumn(path, field)
                column.validate()
                result.append(column)

            else:
                column_type = scalar_column_type(field.annotation, path)
                column = column_type(path, field)
                column.validate()
                result.append(column)

    with ExceptionContextNote(
        lambda: (
            f"formatting schema {schema.__name__}:\n"
            f"{pformat(schema.model_fields, sort_dicts=False)}"
        )
    ):
        visit(schema, (), ())

    unknown = set(overrides) - consumed
    if unknown:
        raise ValueError(
            f"Column overrides reference unknown paths "
            f"{sorted('.'.join(path) for path in unknown)}"
        )

    return result
