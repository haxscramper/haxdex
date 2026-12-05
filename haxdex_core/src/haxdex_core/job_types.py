from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from types import get_original_bases
from typing import Any, ClassVar, Iterator, get_args, get_origin

from pydantic import BaseModel
from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

from haxdex_core.database import IndexerStore
from haxdex_core.db import IndexDatabase
from haxdex_core.trace import TraceWriter
from haxdex_core.types import FileRef, IndexerRequest


class RunContext:
    def __init__(self, db: IndexDatabase) -> None:
        self._db = db
        self.writer: TraceWriter | None = None

    def get_path(self, ref: FileRef) -> Path:
        return self._db.get_path(ref)

    def start_trace(self) -> None:
        self.writer = TraceWriter()

    @contextmanager
    def trace_scope(self, message: str, **args: Any) -> Iterator[None]:
        writer = self.writer
        if writer is None:
            yield
            return

        writer.begin(message, **args)
        try:
            yield
        finally:
            writer.end(message)


class BaseResourceConfig(BaseModel, extra="forbid"):
    pass


class BaseResource[ResultT: BaseModel, ConfigT: BaseResourceConfig](ABC):
    """
    Base class for all the resource providers that are necessary
    for the indexer to run. The resource provider receives a request
    and returns a pydantic model with the target structure.

    - Resource provider is not *expected* to do any sort of DB
      insertion, caching or anything else, but it may do so
      as needed based on the internal implementation.
    - Provider overall is close to a `Request -> ResultT` functor
    - Resource provider might depend on other resource providers
    """

    resource_key: str
    required_resources: tuple[str, ...] = ()
    config_type: type[ConfigT]
    result_type: type[ResultT]

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()

        for base in get_original_bases(cls):
            if get_origin(base) is BaseResource:
                result_type, config_type = get_args(base)

                for name, parameter, expected_base in (
                    ("config", config_type, BaseResourceConfig),
                    ("result", result_type, BaseModel),
                ):
                    if not isinstance(parameter, type) or not issubclass(
                        parameter, expected_base
                    ):
                        raise TypeError(
                            f"{cls.__qualname__}: {name} parameter {parameter!r} "
                            f"must be a concrete subclass of {expected_base.__qualname__}"
                        )

                cls.config_type = config_type
                cls.result_type = result_type
                break
        else:
            raise TypeError(
                f"{cls.__qualname__}: expected a parameterized base "
                "BaseResource[ConcreteConfig, ConcreteResult]"
            )

    def __init__(self, config: ConfigT) -> None:
        self.config = config

    @abstractmethod
    def handle(
        self,
        ctx: RunContext,
        request: BaseModel,
        resources: dict[str, BaseResource],
    ) -> ResultT:
        raise NotImplementedError


class BaseIndexerConfig(BaseModel, extra="forbid"):
    reset_db: bool = False


class BaseIndexer[
    TableT: DeclarativeBase,
    ConfigT: BaseIndexerConfig,
](ABC):
    """
    Indexer is a base interface for inserting the indexing results
    into the database file. The indexer declares the table type
    and the configuration type, so the runtime would manage the
    lifetime of the database. Then the indexer performs data
    insertion into the database.

    Indexer might depend on other indexers or resources, the runtime
    will manage the ordering of the indexer execution.
    """

    asset_name: str
    result_schema: ClassVar[MetaData]
    table_type: type[TableT]
    config_type: type[ConfigT]
    config: ConfigT
    required_assets: tuple[str, ...] = ()
    required_resources: tuple[str, ...] = ()
    max_parallel: int = 1

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()

        for base in get_original_bases(cls):
            if get_origin(base) is BaseIndexer:
                table_type, config_type = get_args(base)

                if not isinstance(table_type, type) or not issubclass(
                    table_type, DeclarativeBase
                ):
                    raise TypeError(
                        f"{cls.__qualname__}: table parameter {table_type!r} "
                        "must be a concrete subclass of "
                        "sqlalchemy.orm.DeclarativeBase"
                    )

                if not isinstance(config_type, type) or not issubclass(
                    config_type, BaseIndexerConfig
                ):
                    raise TypeError(
                        f"{cls.__qualname__}: config parameter {config_type!r} "
                        "must be a concrete subclass of BaseIndexerConfig"
                    )

                cls.table_type = table_type
                cls.config_type = config_type
                break
        else:
            raise TypeError(
                f"{cls.__qualname__}: expected a parameterized base "
                "BaseIndexer[ConcreteTable, ConcreteConfig]"
            )

    def __init__(
        self,
        database: IndexerStore,
        config: ConfigT,
    ) -> None:
        if not isinstance(config, self.config_type):
            raise TypeError(
                f"Indexer {self.asset_name!r} requires config of type "
                f"{self.config_type.__qualname__}, "
                f"got {type(config).__qualname__}"
            )

        if database.asset_name != self.asset_name:
            raise ValueError(
                f"Database for {database.asset_name!r} cannot be used by "
                f"indexer {self.asset_name!r}"
            )

        if database.result_schema is not self.get_result_schema():
            raise ValueError(
                f"Indexer {self.asset_name!r} and its database must share "
                f"the MetaData instance from {self.table_type.__qualname__}.metadata"
            )

        if self.max_parallel < 1:
            raise ValueError("max_parallel must be greater than zero")

        self.database = database
        self.config = config

    def can_run(self, path: Path) -> bool:
        return True

    @abstractmethod
    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[str, BaseResource],
        assets: dict[str, IndexerStore],
    ) -> None:
        """
        Execute a single indexing operation, inserting the resulting data
        into the database. The method will receive an instance of the resource
        provider to request the data, and the dictionary of the indexer
        stores. The list of provided resources and the assets depends on the
        dependencies declared in the class definition.
        """
        raise NotImplementedError

    def get_result_schema(self) -> MetaData:
        return self.table_type.metadata
