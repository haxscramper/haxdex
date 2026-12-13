import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import duckdb
from beartype import beartype
from beartype.typing import Any
from hstd_py_qt.model.row_adapter import FieldPath, RowProvider
from pydantic import BaseModel, create_model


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

    def write_data(
        self,
        position: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        field = path[0]
        write = self.writes[field]

        # REFACTOR: Is it possible to sqlalchemy here?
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
