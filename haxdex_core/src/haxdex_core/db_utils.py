from collections.abc import Iterator, Sequence

import sqlalchemy
from beartype import beartype
from beartype.typing import Optional
from pydantic import BaseModel
from sqlalchemy import Integer
from sqlalchemy.orm import DeclarativeBase, MappedColumn, mapped_column

from haxdex_core.db import IndexDatabase
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseIndexerOrInstance,
    BaseResource,
    BaseResourceConfig,
    normalize_indexer_ref,
)
from haxdex_core.types import AnyHashRef


def duck_id_autoincrement(cls) -> MappedColumn[int]:
    sequence = sqlalchemy.Sequence(f"{cls.__tablename__}_id_seq")
    return mapped_column(
        Integer,
        sequence,
        server_default=sequence.next_value(),
        primary_key=True,
    )


def get_indexer_result[T: DeclarativeBase, C: BaseIndexerConfig](
    db: IndexDatabase,
    indexer: BaseIndexerOrInstance[T, C],
    hashes: Optional[Sequence[AnyHashRef]] = None,
) -> Iterator[T]:
    yield from db.get_indexer_database(indexer).get_select_for_hash_list(
        normalize_indexer_ref(indexer).get_table_type(), hashes
    )


type IndexerToResultMap = dict[type[BaseIndexer], Optional[DeclarativeBase]]
type ResourceToObjectMap = dict[type[BaseResource], BaseResource]


@beartype
def get_resource[R: BaseModel, C: BaseResourceConfig](
    resource: type[BaseResource[R, C]], result_map: ResourceToObjectMap
) -> BaseResource[R, C]:
    result = result_map[resource]
    assert result is not None
    return result  # type: ignore


@beartype
def get_one_indexer_result[T: DeclarativeBase, C: BaseIndexerConfig](
    indexer: type[BaseIndexer[T, C]],
    result_map: IndexerToResultMap,
) -> T:
    """
    Extract a single indexer result the map
    """
    result = result_map[indexer]
    assert result is not None
    return result  # type: ignore


def get_all_results_for_hash(
    db: IndexDatabase,
    indexers: Sequence[BaseIndexerOrInstance],
    hash: AnyHashRef,
) -> IndexerToResultMap:
    """
    Get all indexer results for a single provided hash
    """

    def get_one_result(i: BaseIndexerOrInstance) -> Optional[DeclarativeBase]:
        result = list(
            db.get_indexer_database(i).get_select_for_hash_list(
                normalize_indexer_ref(i).table_type,  # type: ignore
                [hash],
            )
        )
        assert len(result) <= 1, f"Indexer {i} created more than one result for {hash}"
        if result:
            return result[0]

        else:
            return None

    return {normalize_indexer_ref(i): get_one_result(i) for i in indexers}
