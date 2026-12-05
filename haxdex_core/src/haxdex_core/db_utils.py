from collections.abc import Iterator, Sequence

import sqlalchemy
from beartype import beartype
from beartype.typing import Optional
from sqlalchemy import Integer
from sqlalchemy.orm import DeclarativeBase, MappedColumn, mapped_column

from haxdex_core.db import IndexDatabase
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseIndexerOrInstance,
    normalize_indexer_ref,
)
from haxdex_core.types import AnyFileRef, FileHash, FileRef


def duck_id_autoincrement(cls) -> MappedColumn[int]:
    sequence = sqlalchemy.Sequence(f"{cls.__tablename__}_id_seq")
    return mapped_column(
        Integer,
        sequence,
        server_default=sequence.next_value(),
        primary_key=True,
    )


def get_indexer_result[TableT: DeclarativeBase, ConfigT: BaseIndexerConfig](
    db: IndexDatabase,
    indexer: BaseIndexer[TableT, ConfigT],
    hashes: Optional[Sequence[FileHash | FileRef | str]] = None,
) -> Iterator[TableT]:
    yield from db.get_indexer_database(indexer).get_select_for_hash_list(
        indexer.get_table_type(), hashes
    )


type IndexerToResultMap = dict[type[BaseIndexer], Optional[DeclarativeBase]]


@beartype
def get_one_indexer_result[TableT: DeclarativeBase, ConfigT: BaseIndexerConfig](
    indexer: type[BaseIndexer[TableT, ConfigT]],
    result_map: IndexerToResultMap,
) -> TableT:
    """
    Extract a single indexer result the map
    """
    result = result_map[indexer]
    assert result is not None
    return result


def get_all_results_for_hash(
    db: IndexDatabase,
    indexers: Sequence[BaseIndexerOrInstance],
    hash: AnyFileRef,
) -> IndexerToResultMap:
    """
    Get all indexer results for a single provided hash
    """

    def get_one_result(i: BaseIndexerOrInstance) -> Optional[DeclarativeBase]:
        result = list(
            db.get_indexer_database(i).get_select_for_hash_list(
                normalize_indexer_ref(i).table_type, [hash]
            )
        )
        assert len(result) <= 1, f"Indexer {i} created more than one result for {hash}"
        if result:
            return result[0]

        else:
            return None

    return {normalize_indexer_ref(i): get_one_result(i) for i in indexers}
