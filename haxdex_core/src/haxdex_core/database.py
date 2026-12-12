from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from pathlib import Path

from beartype.typing import Iterator, Optional, Sequence
from hstd_py_lib.script_logging import ExceptionContextNote
from loguru import logger
from sqlalchemy import (
    ARRAY,
    URL,
    Connection,
    String,
    Table,
    bindparam,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Session
from sqlalchemy.pool import StaticPool

from haxdex_core.job_type_protocols import BaseIndexerProtocol
from haxdex_core.types import AnyHashRef, get_hash


class IndexerStore:
    """
    Wrapper for storing results of a single indexer. The base indexer declares
    the table schema and the main table, the indexer store manages creation of the
    database, resetting it as needed, and provides an API to access the resulting
    content.
    """

    def __init__(
        self,
        path: Path,
        indexer_type: type[BaseIndexerProtocol],
        reset_db: bool,
    ) -> None:
        name = indexer_type.get_name()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None:
            raise ValueError(f"Invalid indexer store name: {name!r}")

        table = indexer_type.table_type.__table__
        columns = list(table.columns)
        if not columns:
            raise ValueError(f"Table {table.name!r} must contain a hash column")

        hash_column = columns[0]
        if not isinstance(hash_column.type, String):
            raise TypeError(
                f"The first column of {table.name!r} must be a SQL string column, "
                f"got {hash_column.type!r}"
            )

        if hash_column.nullable:
            raise ValueError(f"The first column of {table.name!r} must be non-nullable")

        self.path = path.expanduser().absolute()
        self.indexer_type = indexer_type
        self.name = name
        self.table_type: type[DeclarativeBase] = indexer_type.table_type
        self.result_schema = indexer_type.table_type.metadata
        self.main_table: Table = table
        self.hash_column = hash_column

        self.path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._engine = create_engine(
            URL.create("duckdb", database=str(self.path)),
            poolclass=StaticPool,
        )

        try:
            with (
                self.transaction() as connection,
                ExceptionContextNote(f"creating indexer DB {name}"),
            ):
                if reset_db:
                    logger.warning(
                        f"Reset DB was enabled for the {name}, dropping all for {path}"
                    )
                    self.result_schema.drop_all(connection)
                self.result_schema.create_all(connection)
        except BaseException:
            self._engine.dispose()
            raise

    @contextmanager
    def connection(self) -> Iterator[Connection]:
        with self._lock, self._engine.connect() as connection:
            yield connection

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        with self._lock, self._engine.begin() as connection:
            yield connection

    # TODO: This function should be moved to the individual indexer so it could
    # override the implementation as needed for partial incremental updates.
    def has_file(self, ref: AnyHashRef) -> bool:
        statement = (
            select(self.hash_column).where(self.hash_column == get_hash(ref)).limit(1)
        )

        with self.connection() as connection:
            return connection.execute(statement).first() is not None

    def close(self) -> None:
        with self._lock:
            self._engine.dispose()

    def get_select_for_hash_list[T](
        self,
        target: type[T],
        hashes: Optional[Sequence[AnyHashRef]] = None,
    ) -> Iterator[T]:
        """
        Iterate over the main table in the indexed DB, optioally filtering
        it for a subset of target hashes.
        """
        if hashes is not None and len(hashes) == 0:
            return

        statement = select(target)

        if hashes is not None:
            hash_parameter = bindparam(
                "hashes",
                value=[get_hash(ref) for ref in hashes],
                type_=ARRAY(String()),
            )
            statement = statement.where(
                self.hash_column.in_(select(func.unnest(hash_parameter)))
            )

        with Session(bind=self._engine) as session:
            yield from session.scalars(
                statement,
                execution_options={"yield_per": 1000},
            )
