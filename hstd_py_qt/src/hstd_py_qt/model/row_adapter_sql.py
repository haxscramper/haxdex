import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import reduce
from operator import or_
from pathlib import Path
from uuid import UUID

import duckdb
from beartype import beartype
from beartype.typing import Any
from hstd_py_qt.model.row_adapter import FieldPath, RowProvider
from pydantic import BaseModel, create_model
from sqlalchemy import (
    SelectBase,
    and_,
    bindparam,
    column,
    literal,
    literal_column,
    table,
    text,
)
from sqlalchemy.dialects.sqlite import dialect as SqliteDialect
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql import ClauseElement, Executable
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.elements import TextClause, quoted_name


@beartype
@dataclass(frozen=True)
class SqlKey:
    """Map a query-result field to a target-table key column."""

    result_field: str
    """Query-result field supplying the key value."""

    target_column: str
    """Target-table column compared against the key value."""


@beartype
@dataclass(frozen=True)
class SqlWrite:
    """Describe how a result-field edit updates one underlying table row."""

    table: str
    """Unqualified table name within the containing database configuration."""

    column: str
    """Target-table column assigned the edited value."""

    keys: tuple[SqlKey, ...]
    """Key mappings combined with null-safe AND predicates."""


@beartype
@dataclass(frozen=True)
class SqlDatabase:
    """Configure one database attached to the provider's native connection."""

    name: str
    """SQL attachment name used to qualify tables in queries."""

    path: Path
    """Database file to attach."""

    writes: Mapping[str, SqlWrite] = field(default_factory=dict)
    """Writable result fields whose target tables belong to this database."""


@beartype
def _validate_identifier(value: str, context: str) -> None:
    if not value or "\x00" in value:
        raise ValueError(
            f"Invalid SQL identifier {value!r} for {context}; "
            "use a nonempty name containing no NUL characters"
        )


@beartype
def _parameter_value(value: Any) -> Any:
    """Recursively convert model values into database-compatible parameters."""

    match value:
        case BaseModel():
            return _parameter_value(value.model_dump(mode="python"))
        case Enum():
            return _parameter_value(value.value)
        case Path():
            return str(value)
        case dict():
            return {
                _parameter_value(key): _parameter_value(item)
                for key, item in value.items()
            }
        case list():
            return [_parameter_value(item) for item in value]
        case tuple():
            return tuple(_parameter_value(item) for item in value)
        case _:
            return value


class _AttachDatabase(Executable, ClauseElement):
    """Represent ATTACH without requiring an engine or database-specific driver."""

    inherit_cache = False

    def __init__(self, database: SqlDatabase) -> None:
        self.database = database


@compiles(_AttachDatabase)
def _compile_attach(
    statement: _AttachDatabase,
    compiler: SQLCompiler,
    **kwargs: Any,
) -> str:
    # DuckDB requires the attachment path to be a literal rather than a parameter.
    path = compiler.process(
        literal(str(statement.database.path.resolve())),
        literal_binds=True,
    )
    name = compiler.preparer.quote_identifier(statement.database.name)
    return f"ATTACH DATABASE {path} AS {name}"


@beartype
def _duckdb_shape_name(database_type: Any) -> str:
    """
    Encode the mapped type structure without query paths.

    The algorithm is similar to the c++ mangling logic but designed to produce more human
    readable type names and structures. `{label: "text", result: 12}` in the duck db
    query will result in the `SqlStruct_sText_iResult()` pydantic type in the resulting
    auto-generated model.
    """

    match database_type.id.upper():
        case "STRUCT":
            fields = [
                f"{_duckdb_shape_name(field_type)}"
                f"{field_name[:1].upper()}{field_name[1:]}"
                for field_name, field_type in database_type.children
            ]
            return "SqlStruct_" + "_".join(fields)

        case "MAP":
            metadata = dict(database_type.children)
            key = _duckdb_shape_name(metadata["key"])
            value = _duckdb_shape_name(metadata["value"])
            return f"Map_{key}_{value}"

        case "LIST":
            metadata = database_type.children
            element = _duckdb_shape_name(metadata[0][1])
            return f"List_{element}"

        case "ARRAY":
            metadata = database_type.children
            element = _duckdb_shape_name(metadata[0][1])
            size = dict(metadata)["size"]
            return f"Array{size}_{element}"

        case "UNION":
            members = [
                f"{_duckdb_shape_name(member_type)}"
                f"{member_name[:1].upper()}{member_name[1:]}"
                for member_name, member_type in database_type.children
            ]
            return "Union_" + "_".join(members)

        case _:
            annotation = _duckdb_annotation((), database_type)
            prefixes = {
                bool: "b",
                int: "i",
                float: "f",
                str: "s",
                bytes: "Bytes",
                Decimal: "Decimal",
                date: "Date",
                time: "Time",
                datetime: "Datetime",
                timedelta: "Timedelta",
                UUID: "Uuid",
                type(None): "Null",
                Any: "Any",
            }
            return prefixes[annotation]


@beartype
def _sqlite_annotation(
    name: str,
    position: int,
    values: Sequence[tuple[Any, ...]],
) -> Any:
    observed = {type(row[position]) for row in values if row[position] is not None}

    match observed:
        case _ if observed == {int}:
            return int
        case _ if observed in ({float}, {int, float}):
            return float
        case _ if observed == {str}:
            return str
        case _ if observed == {bytes}:
            return bytes
        case _:
            raise TypeError(
                f"Cannot infer SQLite query column {name!r} from observed "
                f"types {observed!r}; pass a Pydantic schema for empty, "
                "entirely NULL, or heterogeneous result columns"
            )


@beartype
def _duckdb_annotation(
    path: tuple[str, ...],
    database_type: Any,
) -> Any:
    """Map DuckDB metadata recursively, naming struct models by result-field path."""

    type_id = database_type.id.upper()

    match type_id:
        case "BOOLEAN":
            return bool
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
            | "VARINT"
            | "BIGNUM"
        ):
            return int
        case "FLOAT" | "DOUBLE":
            return float
        case "DECIMAL":
            return Decimal
        case "VARCHAR" | "ENUM" | "BIT":
            return str
        case "BLOB":
            return bytes
        case "DATE":
            return date
        case "TIME" | "TIME_TZ" | "TIME WITH TIME ZONE":
            return time
        case (
            "TIMESTAMP"
            | "TIMESTAMP_S"
            | "TIMESTAMP_MS"
            | "TIMESTAMP_NS"
            | "TIMESTAMP_TZ"
            | "TIMESTAMP WITH TIME ZONE"
        ):
            return datetime
        case "INTERVAL":
            return timedelta
        case "UUID":
            return UUID

        case "MAP":
            metadata = dict(database_type.children)
            key_annotation = _duckdb_annotation(
                (*path, "map-key"),
                metadata["key"],
            )
            value_annotation = _duckdb_annotation(
                (*path, "map-value"),
                metadata["value"],
            )
            return dict[key_annotation, value_annotation | None]

        case "STRUCT":
            definitions: dict[str, Any] = {}

            for field_name, field_type in database_type.children:
                if field_name.startswith("_") or hasattr(BaseModel, field_name):
                    raise ValueError(
                        f"DuckDB struct field {field_name!r} at path {path!r} "
                        "cannot be used directly as a Pydantic field because it "
                        "starts with an underscore or conflicts with a BaseModel "
                        "attribute; rename it in the query or supply a schema "
                        "with an explicit field alias"
                    )

                annotation = _duckdb_annotation(
                    (*path, "struct-field", field_name),
                    field_type,
                )
                definitions[field_name] = (annotation | None, ...)

            model_name = _duckdb_shape_name(database_type)

            return create_model(model_name, **definitions)

        case "LIST":
            metadata = database_type.children
            annotation = _duckdb_annotation(
                (*path, "list-element"),
                metadata[0][1],
            )
            return list[annotation | None]

        case "ARRAY":
            metadata = database_type.children
            annotation = _duckdb_annotation(
                (*path, "array-element"),
                metadata[0][1],
            )
            size = dict(metadata)["size"]
            element_annotations = (annotation | None,) * size
            return tuple[element_annotations]

        case "UNION":
            annotations = [
                _duckdb_annotation(
                    (*path, "union-member", member_name),
                    member_type,
                )
                for member_name, member_type in database_type.children
            ]
            return reduce(or_, annotations) | None

        case "SQLNULL":
            return type(None)

        case "VARIANT":
            return Any

        case _:
            raise TypeError(
                f"Query field at path {path!r} has unsupported automatic "
                f"DuckDB type {str(database_type)!r}, type ID {type_id!r}; "
                "pass a Pydantic schema for this result"
            )


@beartype
class _SqlRowProvider(RowProvider):
    """Execute queries and transactional edits through a native DB-API connection."""

    def __init__(
        self,
        connection: Any,
        databases: Sequence[SqlDatabase],
        query: str | SelectBase | TextClause,
        identity_fields: tuple[str, ...],
        dialect: DefaultDialect,
        schema: type[BaseModel] | None = None,
        parameters: Mapping[str, Any] | tuple[Any, ...] = (),
        schema_overrides: Mapping[str, Any] | None = None,
        duck_types: bool = False,
    ) -> None:
        # TODO: DOC cover the remaining arguments.
        """
        Attach databases, validate mappings, and materialize the query result.

        :param schema_overrides: Configure how individual column in the query result is
            going to be interpreted at the type level.
        """

        self.connection = connection
        self.databases = tuple(databases)
        self.query = query
        self.parameters = parameters
        self.identity_fields = identity_fields
        self._dialect = dialect
        self._duck_types = duck_types

        if not self.databases:
            raise ValueError(
                "SQL row provider received no databases; "
                "configure at least one SqlDatabase"
            )

        reserved_names = {"main", "temp", "memory", "system"}
        aliases: dict[str, list[str]] = {}

        for database in self.databases:
            _validate_identifier(database.name, "database attachment")

            normalized = database.name.casefold()
            aliases.setdefault(normalized, []).append(database.name)

            if normalized in reserved_names:
                raise ValueError(
                    f"Database attachment name {database.name!r} is reserved; "
                    f"use a name outside {sorted(reserved_names)!r}"
                )

        duplicate_aliases = [names for names in aliases.values() if 1 < len(names)]
        if duplicate_aliases:
            raise ValueError(
                f"Database attachment names collide case-insensitively: "
                f"{duplicate_aliases!r}; assign a distinct name to each database"
            )

        owners: dict[str, list[str]] = {}
        self.writes: dict[str, SqlWrite] = {}
        self._write_databases: dict[str, str] = {}

        for database in self.databases:
            for result_field, write in database.writes.items():
                owners.setdefault(result_field, []).append(database.name)
                self.writes[result_field] = write
                self._write_databases[result_field] = database.name

        duplicate_writes = {
            result_field: names
            for result_field, names in owners.items()
            if 1 < len(names)
        }
        if duplicate_writes:
            raise ValueError(
                f"Writable result fields have multiple database owners: "
                f"{duplicate_writes!r}; configure each field in exactly one database"
            )

        for database in self.databases:
            self._execute(_AttachDatabase(database))

        cursor = self._execute(query, parameters)
        description = tuple(cursor.description or ())

        if not description:
            raise ValueError(
                "SQL row-provider query exposes no result columns; "
                "provide a SELECT query"
            )

        values = cursor.fetchall()
        names = [item[0] for item in description]
        self._result_types = {item[0]: item[1] for item in description}

        duplicates = [name for name, count in Counter(names).items() if 1 < count]
        if duplicates:
            raise ValueError(
                f"Query exposes duplicate column names {duplicates!r}; "
                "alias joined columns to unique result names"
            )

        overrides = dict(schema_overrides or {})
        unknown_overrides = overrides.keys() - set(names)

        if unknown_overrides:
            raise ValueError(
                f"Schema overrides reference missing query columns "
                f"{sorted(unknown_overrides)!r}; available result columns "
                f"are {names!r}. Use query-result column names as override keys"
            )

        if schema is not None and overrides:
            raise ValueError(
                f"Schema overrides for columns {sorted(overrides)!r} cannot "
                f"be combined with explicit schema {schema.__name__!r}; "
                "omit schema to customize inferred column types, or declare "
                "the desired types directly in the explicit schema"
            )

        if schema is None:
            definitions: dict[str, Any] = {}

            for position, name in enumerate(names):
                if name in overrides:
                    annotation = overrides[name]
                elif duck_types:
                    annotation = _duckdb_annotation(
                        (name,),
                        description[position][1],
                    )
                else:
                    annotation = _sqlite_annotation(name, position, values)

                if name in overrides:
                    definitions[name] = (annotation, ...)
                else:
                    definitions[name] = (annotation | None, ...)

            schema = create_model("SqlResultRow", **definitions)

        expected = set(schema.model_fields)
        actual = set(names)

        if expected != actual:
            raise ValueError(
                f"Query/schema mismatch: missing result fields "
                f"{sorted(expected - actual)!r}, unexpected result fields "
                f"{sorted(actual - expected)!r}"
            )

        unknown_keys = set(identity_fields) - actual
        unknown_writes = set(self.writes) - actual

        if unknown_keys or unknown_writes:
            raise ValueError(
                f"Invalid SQL mapping: unknown identity fields "
                f"{sorted(unknown_keys)!r}, unknown writable fields "
                f"{sorted(unknown_writes)!r}; result fields are {names!r}"
            )

        if self.writes and not identity_fields:
            raise ValueError(
                "Writable SQL results require identity_fields; "
                "configure stable, unique result keys"
            )

        for result_field, write in self.writes.items():
            database_name = self._write_databases[result_field]
            context = f"writable field {result_field!r} in database {database_name!r}"

            _validate_identifier(write.table, f"table for {context}")
            _validate_identifier(write.column, f"column for {context}")

            if result_field in identity_fields:
                raise ValueError(
                    f"Identity field {result_field!r} cannot be writable; "
                    "use a stable, non-editable result identity"
                )

            if not write.keys:
                raise ValueError(
                    f"Writable field {result_field!r} targeting "
                    f"{database_name!r}.{write.table!r} has no keys; "
                    "configure SqlKey mappings identifying exactly one row"
                )

            unknown = {
                key.result_field for key in write.keys if key.result_field not in actual
            }
            if unknown:
                raise ValueError(
                    f"Writable field {result_field!r} references missing key "
                    f"fields {sorted(unknown)!r}; result fields are {names!r}"
                )

            for key in write.keys:
                _validate_identifier(
                    key.target_column,
                    f"key column for {context}",
                )

                if key.result_field in self.writes:
                    raise ValueError(
                        f"Target key {key.result_field!r} for field "
                        f"{result_field!r} is writable; target-key result "
                        "fields must be read-only"
                    )

        rows = [
            schema.model_validate(dict(zip(names, row, strict=True))) for row in values
        ]
        super().__init__(schema, rows)

        if identity_fields:
            identities = [self.identity(position) for position in range(len(rows))]
            duplicate_identities = [
                identity for identity, count in Counter(identities).items() if 1 < count
            ]
            if duplicate_identities:
                raise ValueError(
                    f"SQL result has duplicate row identities "
                    f"{duplicate_identities!r} for fields {identity_fields!r}; "
                    "include enough result keys to identify each joined row uniquely"
                )

    def _execute(
        self,
        statement: str | ClauseElement,
        parameters: Mapping[str, Any] | tuple[Any, ...] = (),
    ) -> Any:
        """Compile SQLAlchemy statements and execute them without an engine."""

        if isinstance(statement, str):
            if isinstance(parameters, tuple):
                return self.connection.execute(
                    statement,
                    tuple(_parameter_value(value) for value in parameters),
                )
            else:
                statement = text(statement)
        elif isinstance(parameters, tuple) and parameters:
            raise TypeError(
                f"SQLAlchemy statement received positional parameters "
                f"{parameters!r}; use named parameters or bind values "
                "directly in the expression"
            )

        supplied = dict(parameters) if isinstance(parameters, Mapping) else {}
        compiled = statement.compile(dialect=self._dialect)
        expanded = compiled.construct_expanded_state(supplied)

        values: list[Any] = []
        for name in expanded.positiontup or ():
            value = expanded.parameters[name]

            if name in expanded.processors:
                value = expanded.processors[name](value)

            values.append(_parameter_value(value))

        return self.connection.execute(expanded.statement, tuple(values))

    def identity(self, position: int) -> object:
        """Return the configured stable identity, or the read-only row position."""

        if self.identity_fields:
            return tuple(
                getattr(self.rows[position], name) for name in self.identity_fields
            )
        else:
            return position

    def can_edit(self, path: FieldPath) -> bool:
        """Allow edits only to explicitly mapped top-level result fields."""

        return len(path) == 1 and path[0] in self.writes

    def _write_value(self, result_field: str, value: Any) -> Any:
        """Preserve DuckDB container types when binding edited Python values."""

        value = _parameter_value(value)

        if self._duck_types and value is not None:
            database_type = self._result_types[result_field]

            if database_type.id.upper() in {"MAP", "STRUCT", "LIST", "ARRAY"}:
                value = duckdb.Value(value, database_type)

        return value

    def write_data(
        self,
        position: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        """Update exactly one target row and reload its query projection atomically."""

        if not self.can_edit(path):
            raise ValueError(
                f"Cannot edit SQL result path {path!r}; writable top-level "
                f"fields are {sorted(self.writes)!r}"
            )

        result_field = path[0]
        write = self.writes[result_field]
        database_name = self._write_databases[result_field]

        column_names = tuple(
            dict.fromkeys(
                (
                    write.column,
                    *(key.target_column for key in write.keys),
                )
            )
        )
        target = table(
            quoted_name(write.table, True),
            *(column(quoted_name(name, True)) for name in column_names),
            schema=quoted_name(database_name, True),
        )

        predicates = [
            target.c[key.target_column].is_not_distinct_from(
                bindparam(f"target_key_{index}")
            )
            for index, key in enumerate(write.keys)
        ]

        statement = (
            target.update()
            .values({target.c[write.column]: bindparam("edited_value")})
            .where(and_(*predicates))
            .returning(literal_column("1"))
        )

        parameters: dict[str, Any] = {
            "edited_value": self._write_value(
                result_field,
                getattr(candidate, result_field),
            ),
        }
        parameters.update(
            {
                f"target_key_{index}": _parameter_value(
                    getattr(current, key.result_field)
                )
                for index, key in enumerate(write.keys)
            }
        )

        identity = self.identity(position)
        self._execute(text("BEGIN TRANSACTION"))

        try:
            affected = self._execute(statement, parameters).fetchall()

            if len(affected) != 1:
                key_values = {
                    key.target_column: getattr(current, key.result_field)
                    for key in write.keys
                }
                raise ValueError(
                    f"Editing result row {identity!r}, field {result_field!r}, "
                    f"matched {len(affected)} records in "
                    f"{database_name!r}.{write.table!r}; expected exactly one "
                    f"record using target keys {key_values!r}"
                )

            cursor = self._execute(self.query, self.parameters)
            names = [item[0] for item in cursor.description]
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
                    f"Editing result row {identity!r}, field {result_field!r}, "
                    f"left {len(refreshed)} matching query rows; expected one "
                    "row with the same stable identity"
                )

            self._execute(text("COMMIT"))
        except Exception:
            self._execute(text("ROLLBACK"))
            raise

        return refreshed[0]

    def close(self) -> None:
        """Close the native connection and all its database attachments."""

        self.connection.close()


@beartype
class SqliteRowProvider(_SqlRowProvider):
    """Query attached SQLite files through the standard-library driver."""

    def __init__(
        self,
        databases: Sequence[SqlDatabase],
        query: str | SelectBase | TextClause,
        identity_fields: tuple[str, ...] = (),
        schema: type[BaseModel] | None = None,
        parameters: Mapping[str, Any] | tuple[Any, ...] = (),
        schema_overrides: Mapping[str, Any] | None = None,
    ) -> None:
        connection = sqlite3.connect(":memory:", autocommit=True)

        try:
            super().__init__(
                connection=connection,
                databases=databases,
                query=query,
                identity_fields=identity_fields,
                dialect=SqliteDialect(paramstyle="qmark"),
                schema=schema,
                parameters=parameters,
                schema_overrides=schema_overrides,
            )
        except Exception:
            connection.close()
            raise


@beartype
class DuckDbRowProvider(_SqlRowProvider):
    """Query attached DuckDB files without requiring duckdb-engine."""

    def __init__(
        self,
        databases: Sequence[SqlDatabase],
        query: str | SelectBase | TextClause,
        identity_fields: tuple[str, ...] = (),
        schema: type[BaseModel] | None = None,
        parameters: Mapping[str, Any] | tuple[Any, ...] = (),
        schema_overrides: Mapping[str, Any] | None = None,
    ) -> None:
        connection = duckdb.connect(":memory:")
        dialect = DefaultDialect(paramstyle="qmark")
        dialect.supports_native_boolean = True

        try:
            super().__init__(
                connection=connection,
                databases=databases,
                query=query,
                identity_fields=identity_fields,
                dialect=dialect,
                schema=schema,
                parameters=parameters,
                schema_overrides=schema_overrides,
                duck_types=True,
            )
        except Exception:
            connection.close()
            raise
