from pathlib import Path

import pytest
from haxdex_core.core_tests import db as db  # noqa
from haxdex_core.core_tests import runtime_impl
from haxdex_core.db import IndexDatabase
from haxdex_core.job_runtime import IndexRuntime
from haxdex_read_media.indexers.chunk_indexing.full_text import (
    FullTextChunk,
    FullTextIndexer,
)
from haxdex_read_media.indexers.file_size import FileSizeIndexer
from haxdex_read_media.indexers.file_stats import FileStatsIndexer
from haxdex_read_media.indexers.full_document.full_document import (
    DocumentBlockIndexer,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


@pytest.fixture
def runtime(db: IndexDatabase) -> IndexRuntime:
    return runtime_impl(
        db,
        [
            FileSizeIndexer,
            FileStatsIndexer,
            DocumentBlockIndexer,
            FullTextIndexer,
        ],
    )


def test_large_batch_indexing(
    db: IndexDatabase,
    tmp_path: Path,
    runtime: IndexRuntime,
) -> None:
    root = db.add_root("root", tmp_path)
    refs = []

    for idx in range(20):
        path = tmp_path / f"doc_{idx}.txt"
        path.write_text(f"document {idx}\nalpha beta\n")
        refs.append(db.as_ref(root, path))

    runtime.run_indexers(
        refs,
        runtime.get_indexers(
            [
                FileSizeIndexer,
                FileStatsIndexer,
                DocumentBlockIndexer,
                FullTextIndexer,
            ]
        ),
    )

    ref = db.as_ref(root, tmp_path.joinpath("doc_0.txt"))
    file_row = runtime.get_indexer_result1(FullTextIndexer, ref.hash)

    store = runtime.get_indexer(FullTextIndexer).database
    with store.connection() as connection, Session(bind=connection) as session:
        chunks = list(
            session.scalars(
                select(FullTextChunk)
                .where(FullTextChunk.file_id == file_row.id)
                .order_by(FullTextChunk.index)
            )
        )

    assert chunks
    assert any("alpha beta" in chunk.text for chunk in chunks)
