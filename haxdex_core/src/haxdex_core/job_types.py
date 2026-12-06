from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from types import get_original_bases
from typing import Annotated, Any, ClassVar, Iterator, Optional, get_args, get_origin

from beartype import beartype
from hstd_py_lib.indent_logging import (
    IndentedConfigInit,
    IndentLogger,
    read_logging_config,
)
from pydantic import BaseModel, BeforeValidator, PlainSerializer, WithJsonSchema
from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

from haxdex_core.database import IndexerStore
from haxdex_core.db import IndexDatabase
from haxdex_core.trace import TraceWriter
from haxdex_core.types import FileRef, IndexerRequest
from haxdex_core.utils import ident_to_upper_snake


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


def _build_type_map(types: tuple[type, ...], kind: str) -> dict[str, type]:
    result: dict[str, type] = {}

    for item in types:
        name = item.__name__
        existing = result.get(name)
        if existing is not None:
            raise ValueError(
                f"Duplicate {kind} name {name!r}: "
                f"{existing.__module__}.{existing.__qualname__} and "
                f"{item.__module__}.{item.__qualname__}"
            )

        result[name] = item

    return result


class BaseResource[R: BaseModel, C: BaseResourceConfig](ABC, IndentLogger):
    """
    Base class for all the resource providers that are necessary for the indexer to run.
    The resource provider receives a request and returns a pydantic model with the target
    structure.

    - Resource provider is not *expected* to do any sort of DB insertion, caching or
      anything else, but it may do so as needed based on the internal implementation.
    - Provider overall is close to a `Request -> Result` functor
    - Resource provider might depend on other resource providers
    """

    required_resources: tuple[type[BaseResource], ...] = ()
    config_type: type[C]
    result_type: type[R]

    _registry: ClassVar[list[type[BaseResource]]] = []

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

        BaseResource._registry.append(cls)

    def __init__(self, config: C, log_config: IndentedConfigInit = None) -> None:
        super().__init__(log_config=log_config)
        self.config = config

    @classmethod
    def get_name(cls) -> str:
        return cls.__name__

    @classmethod
    def get_config_type(cls) -> type[C]:
        return cls.config_type

    @classmethod
    def get_types(cls) -> tuple[type[BaseResource], ...]:
        return tuple(
            resource_type
            for resource_type in BaseResource._registry
            if not inspect.isabstract(resource_type)
        )

    @classmethod
    def get_type_map(cls) -> dict[str, type[BaseResource]]:
        return _build_type_map(cls.get_types(), "resource")

    @abstractmethod
    def handle(
        self,
        ctx: RunContext,
        request: BaseModel,
        resources: dict[type[BaseResource], BaseResource],
    ) -> R:
        raise NotImplementedError


class BaseIndexerConfig(BaseModel, extra="forbid"):
    reset_db: bool = False
    log_path: Optional[Path] = None


class BaseIndexer[
    T: DeclarativeBase,
    C: BaseIndexerConfig,
](ABC, IndentLogger):
    """
    Indexer is a base interface for inserting the indexing results into the database file.
    The indexer declares the table type and the configuration type, so the runtime would
    manage the lifetime of the database. Then the indexer performs data insertion into the
    database.

    Indexer might depend on other indexers or resources, the runtime will manage the
    ordering of the indexer execution.

    A single indexer instance is created for the duration of the full indexer run. The
    indexer can be stateful and support multi-threading if the max_parallel is more than
    one. The job runtime handles the parllel execution.
    """

    table_type: type[T]
    "Runtime access to the sqlalchemy declarative base for the table, auto-filled"
    config_type: type[C]
    "Runtime access to the target config type, auto-filled"
    config: C
    required_assets: tuple[type[BaseIndexer], ...] = ()
    required_resources: tuple[type[BaseResource], ...] = ()
    max_parallel: int = 1

    _registry: ClassVar[list[type[BaseIndexer]]] = []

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

        BaseIndexer._registry.append(cls)

    def __init__(
        self,
        database: IndexerStore,
        config: C,
        log_config: IndentedConfigInit = None,
    ) -> None:
        if not isinstance(config, self.config_type):
            raise TypeError(
                f"Indexer {self.get_name()!r} requires config of type "
                f"{self.config_type.__qualname__}, "
                f"got {type(config).__qualname__}"
            )

        if database.indexer_type is not type(self):
            raise ValueError(
                f"Database for {database.indexer_type.__module__}."
                f"{database.indexer_type.__qualname__} cannot be used by "
                f"indexer {type(self).__module__}.{type(self).__qualname__}"
            )

        if self.max_parallel < 1:
            raise ValueError("max_parallel must be greater than zero")

        super().__init__(
            log_config=log_config
            or read_logging_config(
                f"HAXDEX_{ident_to_upper_snake(self.get_name())}",
                log_file=config.log_path,
            )
        )

        self.database = database
        self.config = config

    @classmethod
    def get_name(cls) -> str:
        return cls.__name__

    @classmethod
    def get_types(cls) -> tuple[type[BaseIndexer], ...]:
        "Get full list of indexers derived from the base indexer; auto-tracked"
        return tuple(
            indexer_type
            for indexer_type in BaseIndexer._registry
            if not inspect.isabstract(indexer_type)
        )

    @classmethod
    def get_type_map(cls) -> dict[str, type[BaseIndexer]]:
        return _build_type_map(cls.get_types(), "indexer")

    @classmethod
    def get_table_type(cls) -> type[T]:
        return cls.table_type

    @classmethod
    def get_config_type(cls) -> type[C]:
        return cls.config_type

    def can_run(self, path: Path) -> bool:
        "Check if the path can be processed by the indexer; most commonly filter on extension"
        return True

    @abstractmethod
    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        """
        Execute a single indexing operation, inserting the resulting data into the
        database. The method will receive an instance of the resource provider to request
        the data, and the dictionary of the indexer stores. The list of provided resources
        and the assets depends on the dependencies declared in the class definition.
        """
        raise NotImplementedError

    def get_result_schema(self) -> MetaData:
        return self.table_type.metadata


type BaseIndexerOrInstance[
    T: DeclarativeBase,
    C: BaseIndexerConfig,
] = type[BaseIndexer[T, C]] | BaseIndexer[T, C]

type IndexerId = type[BaseIndexer]
type ResourceId = type[BaseResource]


def normalize_indexer_ref[T: DeclarativeBase, C: BaseIndexerConfig](
    value: BaseIndexerOrInstance[T, C],
) -> type[BaseIndexer[T, C]]:
    "Map the type-or-value to the type"
    if isinstance(value, type):
        return value

    else:
        return type(value)


@beartype
def _deserialize_indexer_type(value: object) -> object:
    match value:
        case str():
            indexers = BaseIndexer.get_type_map()
            if value not in indexers:
                raise ValueError(
                    f"Cannot deserialize indexer key {value!r}: no registered "
                    f"indexer matches it. Expected one of {sorted(indexers)}; "
                    "register the indexer before loading this model."
                )

            return indexers[value]

        case _:
            return value


@beartype
def _serialize_indexer_type(value: type[BaseIndexer]) -> str:
    for name, indexer in BaseIndexer.get_type_map().items():
        if indexer is value:
            return name

    raise ValueError(
        f"Cannot serialize indexer {value.__module__}.{value.__qualname__}: "
        "it is absent from BaseIndexer.get_type_map(). "
        "Register the indexer before serializing this model."
    )


type BaseIndexerTypeModel = Annotated[
    type[BaseIndexer],
    BeforeValidator(_deserialize_indexer_type),
    PlainSerializer(
        _serialize_indexer_type,
        return_type=str,
        when_used="json",
    ),
    WithJsonSchema({"type": "string"}),
]
