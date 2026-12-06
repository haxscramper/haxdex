from collections.abc import Generator
from pathlib import Path

import pytest

from haxdex_core.db import IndexDatabase
from haxdex_core.hash_cache import HashCache
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.job_types import IndexerId, RunContext


@pytest.fixture
def db(tmp_path: Path) -> Generator[IndexDatabase]:
    # DOC: TODO
    with IndexDatabase(
        directory=tmp_path / "databases",
        hash_cache=HashCache(tmp_path / "hashes.sqlite"),
    ) as database:
        yield database


def runtime_impl(db: IndexDatabase, use_indexers: list[IndexerId]) -> IndexRuntime:
    # DOC: TODO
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
