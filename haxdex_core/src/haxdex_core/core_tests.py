from collections.abc import Generator
from pathlib import Path

import pytest

from haxdex_core.db import IndexDatabase
from haxdex_core.hash_cache import HashCache
from haxdex_core.indexer.file_size import FileSizeIndexer
from haxdex_core.indexer.file_stats import FileStatsIndexer
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.job_types import IndexerId, RunContext


@pytest.fixture
def db(stable_test_dir: Path) -> Generator[IndexDatabase]:
    """
    Create an indexer database object, the reulting indexer will store
    index results and the hash cache database in the specified root
    directory.
    """
    with IndexDatabase(
        directory=stable_test_dir / "databases",
        hash_cache=HashCache(stable_test_dir / "hashes.sqlite"),
    ) as database:
        yield database


def runtime_impl(db: IndexDatabase, use_indexers: list[IndexerId]) -> IndexRuntime:
    """
    Base logic for the runtime fixture -- each individual test might want
    to use a separate set of indexers, so for now I'm importing the impl logic
    and then passing it to construct the runtime.
    """
    indexers = [
        indexer_type(
            database=db.open_indexer(indexer_type),
            config=indexer_type.config_type(),
        )
        for indexer_type in use_indexers
    ]
    return IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=indexers,
    )


@pytest.fixture
def trivial_runtime(db: IndexDatabase) -> IndexRuntime:
    return runtime_impl(
        db,
        [
            FileSizeIndexer,
            FileStatsIndexer,
        ],
    )
