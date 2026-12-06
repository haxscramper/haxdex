from pathlib import Path

import pytest
from beartype.typing import Generator
from haxdex_core.db import IndexDatabase
from haxdex_core.hash_cache import HashCache
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.job_types import RunContext
from haxdex_core.types import IndexerRequest
from haxdex_read_media.indexers.chunk_indexing.full_text import (
    FullTextChunk,
    FullTextIndexer,
    FullTextSpan,
)
from haxdex_read_media.indexers.file_size import FileSize, FileSizeIndexer
from haxdex_read_media.indexers.file_stats import FileStatsIndexer
from haxdex_read_media.indexers.full_document.full_document import (
    DocumentBlockIndexer,
)
from haxdex_read_media.indexers.full_document.full_document_tables import (
    DocumentFragment,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


@pytest.fixture
def db(tmp_path: Path) -> Generator[IndexDatabase, None, None]:
    with IndexDatabase(
        directory=tmp_path / "databases",
        hash_cache=HashCache(tmp_path / "hashes.sqlite"),
    ) as database:
        yield database


@pytest.fixture
def runtime(db: IndexDatabase) -> IndexRuntime:
    indexer_types = (
        FileSizeIndexer,
        FileStatsIndexer,
        DocumentBlockIndexer,
        FullTextIndexer,
    )
    indexers = [
        indexer_type(
            database=db.open_indexer(indexer_type),
            config=indexer_type.config_type(),
        )
        for indexer_type in indexer_types
    ]
    return IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=indexers,
    )


@pytest.fixture
def sample_file(tmp_path: Path) -> Path:
    path = tmp_path / "sample.txt"
    path.write_text("alpha\nbeta\ngamma\n")
    return path


def test_file_size_indexer(runtime: IndexRuntime, sample_file: Path) -> None:
    root = runtime.db.add_root("main", sample_file.parent)
    ref = runtime.db.as_ref(root, sample_file)
    runtime.run_indexer(ref, runtime.get_indexers([FileSizeIndexer.get_name()]))
    out = runtime.get_indexer_result1(FileSizeIndexer, ref.hash)

    assert out.size_bytes == sample_file.stat().st_size


def test_file_stats_indexer(runtime: IndexRuntime, sample_file: Path) -> None:
    root = runtime.db.add_root("root", sample_file.parent)
    ref = runtime.db.as_ref(root, sample_file)
    runtime.run_indexer(ref, runtime.get_indexers([FileStatsIndexer.get_name()]))
    out = runtime.get_indexer_result1(FileStatsIndexer, ref.hash)

    assert out.size_bytes == sample_file.stat().st_size
    assert out.mtime == sample_file.stat().st_mtime


def test_full_text_indexer_with_reverser(
    runtime: IndexRuntime, sample_file: Path
) -> None:
    root = runtime.db.add_root("root", sample_file.parent)
    ref = runtime.db.as_ref(root, sample_file)
    runtime.run_indexer(ref, runtime.get_indexers([FullTextIndexer.get_name()]))

    text = sample_file.read_text()
    file_row = runtime.get_indexer_result1(FullTextIndexer, ref.hash)
    assert file_row.hash == ref.hash.hash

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

        chunk = chunks[0]
        assert chunk.text in text
        assert chunk.char_count == len(chunk.text)
        assert chunk.unit == "chars"
        assert chunk.hash != file_row.hash

        spans = list(
            session.scalars(
                select(FullTextSpan)
                .where(FullTextSpan.chunk_id == chunk.id)
                .order_by(FullTextSpan.index)
            )
        )
        assert spans
        assert all(span.chunk_id == chunk.id for span in spans)
        assert all(
            span.kind in {"core", "start_overlap", "end_overlap"} for span in spans
        )

    document_store = runtime.get_indexer(DocumentBlockIndexer).database
    with document_store.connection() as connection, Session(bind=connection) as session:
        fragment_ids = set(session.scalars(select(DocumentFragment.id)))

    assert {span.source_fragment_id for span in spans} <= fragment_ids


def test_db_indexer_result_uniqueness(
    runtime: IndexRuntime,
    stable_test_dir: Path,
) -> None:
    root = runtime.db.add_root("root", stable_test_dir)
    pa = stable_test_dir.joinpath("a.txt")
    pa.write_text("---")
    pb = stable_test_dir.joinpath("b.txt")
    pb.write_text("---")
    ref_a = runtime.db.as_ref(root, pa)
    ref_b = runtime.db.as_ref(root, pb)
    assert ref_a.hash == ref_b.hash

    indexer = runtime.get_indexer(FileSizeIndexer)
    for ref in (ref_a, ref_b):
        indexer.run(
            ctx=runtime.ctx,
            request=IndexerRequest(file_ref=ref),
            resources={},
            assets={},
        )

    store = indexer.database
    with store.connection() as connection, Session(bind=connection) as session:
        rows = list(session.scalars(select(FileSize)))

    assert len(rows) == 1
    assert rows[0].hash == ref_a.hash.hash
    assert rows[0].size_bytes == pa.stat().st_size
