import sqlite3
from abc import ABC, abstractmethod
from collections import Counter
from copy import copy
from dataclasses import dataclass, is_dataclass, replace
from enum import Enum
from pathlib import Path

import duckdb
from beartype import beartype
from beartype.typing import Any, Mapping, Sequence, get_type_hints
from hstd_py_qt.delegates.field_delegate import (
    FieldDelegate,
    resolve_field_type,
)
from hstd_py_qt.delegates.image_delegate import ImageDelegate
from hstd_py_qt.delegates.tags_delegate import TagsCollection, TagsDelegate
from hstd_py_qt.model.column_model import AbstractColumnItemModel, ColumnSpec
from pydantic import BaseModel, ValidationError, create_model
from pydantic.fields import FieldInfo
from PyQt6.QtCore import QModelIndex, QObject, Qt
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
)

from haxdex.gui.common.qt_model_roles import CustomModelRole

type FieldPath = tuple[str, ...]


@beartype
@dataclass(frozen=True)
class ColumnSplicingConfig:
    """Expose the nested model's fields as individual table columns."""


@beartype
def _read_path(row: BaseModel, path: FieldPath) -> Any:
    value: Any = row
    for part in path:
        value = getattr(value, part)
    return value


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

        persisted = self.persist(position, current, candidate, path)
        self.rows[position] = persisted
        return True

    @abstractmethod
    def persist(
        self,
        position: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        raise NotImplementedError()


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
                schema = create_model(
                    f"{object_type.__name__}Columns",
                    **definitions,
                )

        rows = [
            schema.model_validate(
                {name: getattr(value, name) for name in schema.model_fields}
            )
            for value in objects
        ]
        super().__init__(schema, rows)

    def persist(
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
                original,
                **{name: getattr(candidate, name) for name in self.schema.model_fields},
            )
        else:
            replacement = copy(original)
            for name in self.schema.model_fields:
                setattr(replacement, name, getattr(candidate, name))

        self.objects[position] = replacement
        return candidate


@beartype
class PydanticListProvider(ObjectListProvider):
    def __init__(
        self,
        objects: Sequence[BaseModel],
        schema: type[BaseModel] | None = None,
    ) -> None:
        super().__init__(objects, schema)


@beartype
@dataclass(frozen=True)
class SqlKey:
    result_field: str
    target_column: str


@beartype
@dataclass(frozen=True)
class SqlWrite:
    table: str
    column: str
    keys: tuple[SqlKey, ...]


@beartype
def _quote_identifier(value: str) -> str:
    if not value or "\x00" in value:
        raise ValueError(
            f"Invalid SQL identifier {value!r}; "
            "identifiers must be nonempty and contain no NUL characters"
        )
    return '"' + value.replace('"', '""') + '"'


@beartype
class _SqlRowProvider(RowProvider):
    def __init__(
        self,
        connection: Any,
        query: str,
        identity_fields: tuple[str, ...],
        writes: Mapping[str, SqlWrite] | None = None,
        schema: type[BaseModel] | None = None,
        parameters: tuple[Any, ...] = (),
        duck_types: bool = False,
    ) -> None:
        self.connection = connection
        self.query = query
        self.parameters = parameters
        self.identity_fields = identity_fields
        self.writes = dict(writes or {})

        cursor = connection.execute(query, parameters)
        description = tuple(cursor.description or ())
        values = cursor.fetchall()
        names = [item[0] for item in description]

        duplicates = [name for name, count in Counter(names).items() if 1 < count]
        if duplicates:
            raise ValueError(
                f"Query exposes duplicate column names {duplicates}; "
                "alias joined columns to unique result names"
            )

        if schema is None:
            definitions: dict[str, Any] = {}

            for position, name in enumerate(names):
                if duck_types:
                    database_type = str(description[position][1]).upper()

                    match database_type:
                        case "BOOLEAN":
                            annotation = bool
                        case (
                            "TINYINT"
                            | "SMALLINT"
                            | "INTEGER"
                            | "BIGINT"
                            | "HUGEINT"
                            | "UTINYINT"
                            | "USMALLINT"
                            | "UINTEGER"
                            | "UBIGINT"
                            | "UHUGEINT"
                        ):
                            annotation = int
                        case "FLOAT" | "DOUBLE":
                            annotation = float
                        case "VARCHAR":
                            annotation = str
                        case _:
                            raise TypeError(
                                f"Query column '{name}' has DuckDB type "
                                f"{database_type!r}; pass a Pydantic schema "
                                "for types without an automatic scalar mapping"
                            )

                else:
                    observed = {
                        type(row[position])
                        for row in values
                        if row[position] is not None
                    }

                    if observed == {int}:
                        annotation = int
                    elif observed in ({float}, {int, float}):
                        annotation = float
                    elif observed == {str}:
                        annotation = str
                    elif observed == {bytes}:
                        annotation = bytes
                    else:
                        raise TypeError(
                            f"Cannot infer SQLite query column '{name}' "
                            f"from observed types {observed!r}; "
                            "pass a Pydantic schema, especially for empty "
                            "or entirely NULL result columns"
                        )

                definitions[name] = (annotation | None, ...)

            schema = create_model("SqlResultRow", **definitions)

        expected = set(schema.model_fields)
        actual = set(names)

        if expected != actual:
            raise ValueError(
                f"Query/schema mismatch: missing result fields "
                f"{sorted(expected - actual)}, unexpected result fields "
                f"{sorted(actual - expected)}"
            )

        unknown_keys = set(identity_fields) - actual
        unknown_writes = set(self.writes) - actual

        if unknown_keys or unknown_writes:
            raise ValueError(
                f"Invalid SQL mapping: unknown identity fields "
                f"{sorted(unknown_keys)}, unknown writable fields "
                f"{sorted(unknown_writes)}; result fields are {names}"
            )

        if self.writes and not identity_fields:
            raise ValueError(
                "Writable SQL results require identity_fields; "
                "configure stable, unique result keys"
            )

        for field, write in self.writes.items():
            if field in identity_fields:
                raise ValueError(
                    f"Identity field '{field}' cannot be writable; "
                    "use a stable, non-editable result identity"
                )

            if not write.keys:
                raise ValueError(
                    f"Writable field '{field}' has no target keys for "
                    f"table '{write.table}'; configure SqlKey mappings"
                )

            unknown = {
                key.result_field for key in write.keys if key.result_field not in actual
            }
            if unknown:
                raise ValueError(
                    f"Writable field '{field}' references missing key "
                    f"fields {sorted(unknown)}; result fields are {names}"
                )

            for key in write.keys:
                if key.result_field in self.writes:
                    raise ValueError(
                        f"Target key '{key.result_field}' for field '{field}' "
                        "must be read-only"
                    )

        rows = [
            schema.model_validate(dict(zip(names, row, strict=True))) for row in values
        ]
        super().__init__(schema, rows)

        if identity_fields:
            identities = [self.identity(position) for position in range(len(rows))]
            duplicates = [
                identity for identity, count in Counter(identities).items() if 1 < count
            ]
            if duplicates:
                raise ValueError(
                    f"SQL result has duplicate row identities {duplicates!r} "
                    f"for fields {identity_fields!r}; include enough result "
                    "keys to identify each joined row uniquely"
                )

    def identity(self, position: int) -> object:
        if self.identity_fields:
            return tuple(
                getattr(self.rows[position], name) for name in self.identity_fields
            )
        else:
            return position

    def can_edit(self, path: FieldPath) -> bool:
        return len(path) == 1 and path[0] in self.writes

    def persist(
        self,
        position: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        field = path[0]
        write = self.writes[field]

        assignments = f"{_quote_identifier(write.column)} = ?"
        predicates = " AND ".join(
            f"{_quote_identifier(key.target_column)} IS NOT DISTINCT FROM ?"
            for key in write.keys
        )
        statement = (
            f"UPDATE {_quote_identifier(write.table)} "
            f"SET {assignments} WHERE {predicates} RETURNING 1"
        )

        value = getattr(candidate, field)
        if isinstance(value, Enum):
            value = value.value
        elif isinstance(value, Path):
            value = str(value)

        parameters = (
            value,
            *(getattr(current, key.result_field) for key in write.keys),
        )

        self.connection.execute("BEGIN TRANSACTION")
        try:
            affected = self.connection.execute(
                statement,
                parameters,
            ).fetchall()

            if len(affected) != 1:
                raise ValueError(
                    f"Editing result row {self.identity(position)!r}, "
                    f"field '{field}' matched {len(affected)} records in "
                    f"table '{write.table}'; expected exactly one record "
                    f"using keys {write.keys!r}"
                )

            cursor = self.connection.execute(self.query, self.parameters)
            names = [item[0] for item in cursor.description]
            identity = self.identity(position)
            refreshed: list[BaseModel] = []

            for values in cursor.fetchall():
                row = self.schema.model_validate(dict(zip(names, values, strict=True)))
                row_identity = tuple(
                    getattr(row, name) for name in self.identity_fields
                )
                if row_identity == identity:
                    refreshed.append(row)

            if len(refreshed) != 1:
                raise ValueError(
                    f"Editing result row {identity!r}, field '{field}' "
                    f"left {len(refreshed)} matching query rows; expected "
                    "one row with the same stable identity"
                )

            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

        return refreshed[0]

    def close(self) -> None:
        self.connection.close()


@beartype
class SqliteRowProvider(_SqlRowProvider):
    def __init__(
        self,
        database: Path,
        query: str,
        identity_fields: tuple[str, ...] = (),
        writes: Mapping[str, SqlWrite] | None = None,
        schema: type[BaseModel] | None = None,
        parameters: tuple[Any, ...] = (),
    ) -> None:
        connection = sqlite3.connect(database, autocommit=True)
        try:
            super().__init__(
                connection,
                query,
                identity_fields,
                writes,
                schema,
                parameters,
            )
        except Exception:
            connection.close()
            raise


@beartype
class DuckDbRowProvider(_SqlRowProvider):
    def __init__(
        self,
        database: Path,
        query: str,
        identity_fields: tuple[str, ...] = (),
        writes: Mapping[str, SqlWrite] | None = None,
        schema: type[BaseModel] | None = None,
        parameters: tuple[Any, ...] = (),
    ) -> None:
        connection = duckdb.connect(str(database))
        try:
            super().__init__(
                connection,
                query,
                identity_fields,
                writes,
                schema,
                parameters,
                duck_types=True,
            )
        except Exception:
            connection.close()
            raise


@beartype
@dataclass(frozen=True)
class _RowHandle:
    provider: RowProvider
    position: int


@beartype
class FieldColumn(ColumnSpec):
    def __init__(self, path: FieldPath, field: FieldInfo) -> None:
        self.path = path
        self.field = field
        self.label = field.title or path[-1]

    def validate(self) -> None:
        try:
            value_type, _nullable = resolve_field_type(self.field.annotation)
        except TypeError as error:
            raise TypeError(
                f"Field '{'.'.join(self.path)}' has unsupported annotation "
                f"{self.field.annotation!r}: {error}"
            ) from error

        if value_type not in (str, int, float, bool) and not issubclass(
            value_type, Enum
        ):
            raise TypeError(
                f"Field '{'.'.join(self.path)}' has unsupported type "
                f"{self.field.annotation!r}; provide a column override"
            )

    def value(self, index: QModelIndex) -> Any:
        handle: _RowHandle = index.internalPointer()
        return _read_path(
            handle.provider.get_row(handle.position),
            self.path,
        )

    def display(self, value: Any) -> str:
        if value is None:
            return ""
        elif isinstance(value, Enum):
            return str(value.value)
        else:
            return str(value)

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        value = self.value(index)

        match role:
            case Qt.ItemDataRole.EditRole:
                return value

            case Qt.ItemDataRole.DisplayRole:
                value_type, nullable = resolve_field_type(self.field.annotation)
                return "" if value_type is bool else self.display(value)

            case Qt.ItemDataRole.CheckStateRole:
                value_type, nullable = resolve_field_type(self.field.annotation)
                if value_type is bool:
                    if value is None:
                        return Qt.CheckState.PartiallyChecked
                    else:
                        return (
                            Qt.CheckState.Checked if value else Qt.CheckState.Unchecked
                        )
                return None

            case Qt.ItemDataRole.ToolTipRole:
                return self.field.description or self.display(value)

            case value_role if value_role == CustomModelRole.SortDataRole.value:
                return value.value if isinstance(value, Enum) else value

            case value_role if value_role == CustomModelRole.FilterDataRole.value:
                return self.display(value)

            case _:
                return None

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        value_type, nullable = resolve_field_type(self.field.annotation)

        if role == Qt.ItemDataRole.CheckStateRole:
            if value_type is not bool:
                return False

            state = Qt.CheckState(value)
            if state == Qt.CheckState.PartiallyChecked:
                if not nullable:
                    return False
                value = None
            else:
                value = state == Qt.CheckState.Checked

        elif role != Qt.ItemDataRole.EditRole:
            return False

        handle: _RowHandle = index.internalPointer()
        return handle.provider.replace_field(
            handle.position,
            self.path,
            value,
        )

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        handle: _RowHandle = index.internalPointer()
        result = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

        if handle.provider.can_edit(self.path):
            value_type, nullable = resolve_field_type(self.field.annotation)

            if value_type is bool:
                result |= Qt.ItemFlag.ItemIsUserCheckable
                if nullable:
                    result |= Qt.ItemFlag.ItemIsUserTristate
            else:
                result |= Qt.ItemFlag.ItemIsEditable

        return result

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        match role:
            case Qt.ItemDataRole.DisplayRole:
                return self.label
            case Qt.ItemDataRole.ToolTipRole:
                return self.field.description or self.label
            case _:
                return None

    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate | None:
        value_type, nullable = resolve_field_type(self.field.annotation)

        if value_type is bool:
            return None
        else:
            return FieldDelegate(
                self.field,
                ".".join(self.path),
                view,
            )


@beartype
class ImageColumn(FieldColumn):
    def validate(self) -> None:
        if self.field.annotation is not Path:
            raise TypeError(
                f"Image field '{'.'.join(self.path)}' must use pathlib.Path; "
                f"got {self.field.annotation!r}"
            )

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        return False

    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate:
        return ImageDelegate(view)


@beartype
class TagsColumn(FieldColumn):
    def validate(self) -> None:
        if self.field.annotation is not TagsCollection:
            raise TypeError(
                f"Tags field '{'.'.join(self.path)}' must use TagsCollection; "
                f"got {self.field.annotation!r}"
            )

    def display(self, value: Any) -> str:
        return "\n".join(
            f"{'[x]' if tag.is_selected else '[ ]'} "
            f"{tag.category + ':' if tag.category is not None else ''}"
            f"{tag.name}"
            f"{f' {tag.probability:.1%}' if tag.probability is not None else ''}"
            for tag in value.tags
        )

    def createDelegate(
        self,
        view: QAbstractItemView,
    ) -> QAbstractItemDelegate:
        return TagsDelegate(view)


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

            else:
                column = FieldColumn(path, field)
                column.validate()
                result.append(column)

    visit(schema, (), ())

    unknown = set(overrides) - consumed
    if unknown:
        raise ValueError(
            f"Column overrides reference unknown paths "
            f"{sorted('.'.join(path) for path in unknown)}"
        )

    return result


@beartype
class ProviderTableModel(AbstractColumnItemModel):
    def __init__(
        self,
        provider: RowProvider,
        overrides: Mapping[FieldPath, type[FieldColumn]] | None = None,
        parent: QObject | None = None,
        view: QAbstractItemView | None = None,
    ) -> None:
        self.provider = provider
        self.handles = tuple(
            _RowHandle(provider, position) for position in range(provider.row_count())
        )
        columns = columns_from_schema(provider.schema, overrides)
        super().__init__(columns, parent)

        if view is not None:
            self.configureView(view)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self.provider.row_count()

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex = QModelIndex(),
    ) -> QModelIndex:
        if (
            parent.isValid()
            or not 0 <= row < self.rowCount()
            or not 0 <= column < len(self.columns)
        ):
            return QModelIndex()

        return self.createIndex(row, column, self.handles[row])

    def parent(self, index: QModelIndex) -> QModelIndex:
        return QModelIndex()

    def _owns_index(self, index: QModelIndex) -> bool:
        return (
            index.isValid()
            and index.model() is self
            and 0 <= index.row() < self.rowCount()
            and 0 <= index.column() < len(self.columns)
        )

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if not self._owns_index(index):
            return None
        else:
            return super().data(index, role)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not self._owns_index(index):
            return Qt.ItemFlag.NoItemFlags
        else:
            return super().flags(index)

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if not self._owns_index(index):
            return False

        changed = self.columns[index.column()].setData(
            index,
            value,
            role,
        )

        if changed:
            self.dataChanged.emit(
                self.index(index.row(), 0),
                self.index(index.row(), len(self.columns) - 1),
                [],
            )

        return changed

    def configureView(self, view: QAbstractItemView) -> None:
        for position, column in enumerate(self.columns):
            delegate = column.createDelegate(view)
            if delegate is not None:
                view.setItemDelegateForColumn(position, delegate)
