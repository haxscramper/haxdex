Rewrite the indexer code, replacing persisted `Result` documents with typed SQLAlchemy tables. The new declaration pattern is:

```python
INDEXER_SCHEMA = MetaData()


class INDEXER_BASE(DeclarativeBase):
    metadata = INDEXER_SCHEMA


class MainResult(INDEXER_BASE):
    __tablename__ = "main_result"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
```

- Use declarative classes with `Mapped` and `mapped_column`; do not construct tables with `Table()`.
- Declare metadata, the declarative base, and table classes separately, in the indexer module.
- Declare the indexer as `BaseIndexer[MainResult, ConfigModel]`, using the main **table class**, not its name.
- `table_type`, `config_type`, and the result schema are derived from these declarations.
- Remove `result_model`, `config_model`, and `asset_name`. Indexer identity is the class name, available through `get_name()`.
- `run()` returns `None` and writes directly to `self.database`, an `IndexerStore`. Do not return `IndexerOutput`.
- Use typed ORM operations such as `session.get()`, `session.add()`, and `session.scalars(select(TableClass))`.
- The indexer controls whether an existing result should be skipped.

Example: `haxdex_read_media/src/haxdex_read_media/indexers/file_size.py`

```python
from haxdex_core.database import IndexerStore
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseResource,
    RunContext,
)
from haxdex_core.types import IndexerRequest
from sqlalchemy import BigInteger, MetaData, String
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

FILE_SIZE_SCHEMA = MetaData()


class FILE_SIZE_BASE(DeclarativeBase):
    metadata = FILE_SIZE_SCHEMA


class FileSize(FILE_SIZE_BASE):
    __tablename__ = "file_size"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)


class FileSizeIndexer(BaseIndexer[FileSize, BaseIndexerConfig]):
    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        file_hash = request.get_hash_str()
        size = ctx.get_path(request.file_ref).stat().st_size

        with (
            self.database.transaction() as connection,
            Session(bind=connection) as session,
        ):
            if session.get(FileSize, file_hash) is not None:
                return

            session.add(
                FileSize(
                    hash=file_hash,
                    size_bytes=size,
                )
            )
            session.flush()
```

- Declare dependencies as tuples of **classes**, not strings:
  - `required_assets = (FileSizeIndexer,)`
  - `required_resources = (ResourceProvider,)`
- Access preceding assets through `assets[FileSizeIndexer]`, which returns an `IndexerStore`.
- Access resources through `resources[ResourceProvider]`.
- Resource providers use `BaseResource[ResponseModel, ConfigModel]`; resource responses remain Pydantic models.

Example of reading a preceding asset:

```python
def _load_size(
    database: IndexerStore,
    file_hash: str,
) -> int:
    with database.connection() as connection, Session(bind=connection) as session:
        document = session.get(FileSize, file_hash)

        if document is None:
            raise LookupError(
                f"Cannot load file size for hash {file_hash!r} from "
                f"{database.path}: no FileSize row exists; "
                "run FileSizeIndexer before the consuming indexer."
            )

        return document.size_bytes
```

Declare `required_assets = (FileSizeIndexer,)` on the consuming indexer and call `_load_size(assets[FileSizeIndexer], request.get_hash_str())` from its `run()` method.

- Open stores through `IndexDatabase.open_indexer(IndexerClass)`. Do not pass an SQLAlchemy engine or independently constructed store to the indexer.
- Instantiate configuration through `IndexerClass.config_type()`.
- Pass indexer classes or instances—not name strings—to `db.get_indexer_database()`.

```python
config = FileSizeIndexer.config_type()
indexer = FileSizeIndexer(
    database=db.open_indexer(FileSizeIndexer, reset_db=config.reset_db),
    config=config,
)
```

The main result table must have a non-nullable `String(64)` hash as its **first SQL column**. The store uses this column for external file tracking.

- Ordinary result tables use `hash` as the primary key, as in `FileSize`.
- Full-document tables instead use an autoincrement integer `id` as the sole primary key and second SQL column. Keep `hash` first, non-nullable, and unique.
- When `id` is the primary key, look up rows by hash using `session.scalar(select(DocumentFile).where(DocumentFile.hash == file_hash))`; `session.get()` expects the integer ID.
- Document-file tables must not store the source path or MIME type.
- Document fragments use autoincrement integer IDs instead of UUIDs.
- Use `nested` in names.
- Do not create a separate file for indexer tables.

For DuckDB autoincrement IDs, import `duck_id_autoincrement` from `haxdex_core.db_utils` and `declared_attr` from `sqlalchemy.orm`:

```python
@declared_attr
def id(cls) -> Mapped[int]:
    return duck_id_autoincrement(cls)
```

Ensure mapped-column ordering keeps `hash` first and the full-document `id` second; declaration order alone may not place a `declared_attr` column second.

- Update tests to use managed DuckDB stores and query persisted ORM rows.
- Construct test databases with `IndexDatabase(directory=..., hash_cache=...)`, not the old ArangoDB constructor.
- Planning assertions use `batch.indexer` and class-keyed dependencies. Name-based selection uses class names, such as `runtime.get_indexers([FileSizeIndexer.get_name()])`.
- Replace obsolete `build_windows()` assertions with sequential indexer-batch assertions. `max_parallel` controls concurrency within each indexer batch.

## Test migration notes discovered during the first migration pass

### Test fixtures and `hstd_py_lib`

`hstd_py_lib.test_utils` only provides generic fixtures and hooks:

- `stable_test_dir` creates a per-test directory under `/tmp/haxorg_tests` and sets `HSTD_STABLE_TEST_DIR_PATH`.
- `stable_unique_test_name`, `cached_test_dir`, `failed_test_logs`.
- `pytest_runtest_makereport`, `pytest_exception_interact`.

It does **not** provide `db`, `runtime`, or `index_cache_database`. Package conftests such as `haxdex_read_media/tests/conftest.py` only re-export the generic fixtures. The old `db` and `runtime` fixtures live in `haxdex/tests/conftest.py`, which applies only to `haxdex/tests`, not to package test directories. Migrated package tests therefore need local fixtures or a package conftest update.

Local `db` fixture:

```python
@pytest.fixture
def db(tmp_path: Path) -> Generator[IndexDatabase, None, None]:
    with IndexDatabase(
        directory=tmp_path / "databases",
        hash_cache=HashCache(tmp_path / "hashes.sqlite"),
    ) as database:
        yield database
```

Local `runtime` fixture:

```python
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
```

### `IndexDatabase` and `IndexerStore`

`IndexDatabase(directory, hash_cache)` manages `catalog.duckdb` and `indexers/<name>.duckdb`. It is a context manager; `close()` closes all indexer stores, the catalog, and the hash cache.

- `add_root(name, path)` requires an existing directory; passing a file raises `NotADirectoryError`.
- `as_ref(root, path)` returns `FileRef` and registers the file and path in the catalog.
- `get_path(ref)` resolves the absolute path.
- `open_indexer(indexer_type, reset_db=False)` opens or reuses the store for the indexer class.
- `get_indexer_database(indexer)` expects an indexer class or instance, not a name string.
- `has_indexer_result(ref, indexer)` checks the store's hash column.
- `reset_database(directory)` removes managed DuckDB files and WAL files.

`IndexerStore` exposes `connection()`, `transaction()`, `has_file(ref)`, `get_select_for_hash_list(target, hashes)`, `main_table`, `hash_column`, `result_schema`, `path`, `name`, and `indexer_type`. The constructor validates that the first SQL column of the main table is a non-nullable `String`.

### `IndexRuntime` API details

- `IndexRuntime(ctx, db, indexer_types, resource_types)` validates that each indexer's `database` is the store returned by `db.get_indexer_database(indexer)`.
- `get_indexers(names)` resolves **class-name strings**; use `runtime.get_indexers([FileSizeIndexer.get_name()])`. The annotation currently says `Sequence[IndexerId]`, so static analysis reports a false positive for strings.
- `get_indexer(indexer_type)` expects the **class**, not a name string
- `get_indexer_result(indexer, hashes)` and `get_indexer_result1(indexer, hash)` accept an indexer class or instance and `AnyFileRef` (`FileHash | FileRef | str`).
- `prepare_files`, `create_plan`, `prepare_and_create_plan`, `execute_plan`, `run_indexers`, and `run_indexer` are the planning and execution entry points.
- `ExecutionPlan.batches` contains `PlannedIndexerBatch` entries with `indexer`, `file_refs`, and `sub_batches`; `ExecutionPlan.dependencies` is keyed by indexer class.
- `max_parallel` controls the sub-batch size and the `ThreadPoolExecutor` concurrency.

Known runtime defect: `_run_indexer_batch` builds `assets` with `self.db.get_indexer_database(indexer_type.get_name())`. `get_indexer_database` calls `.get_name()` on its argument, so passing a string raises `AttributeError` for any indexer with `required_assets`. The fix is to pass `indexer_type` itself. Until fixed, tests can access stores through `runtime.get_indexer(IndexerClass).database`.

### ORM query patterns

- Writes: `with self.database.transaction() as connection, Session(bind=connection) as session:`.
- Reads: `with database.connection() as connection, Session(bind=connection) as session:`.
- Hash-primary-key tables: `session.get(Table, file_hash)`.
- Integer-primary-key tables: `session.scalar(select(Table).where(Table.hash == file_hash))`.
- Full scans: `session.scalars(select(Table))`.
- Call `session.flush()` before using generated integer IDs.

### Table ordering

- The main table's first SQL column must be a non-nullable `String(64)` `hash`.
- Ordinary result tables use `hash` as the primary key.
- Full-document tables use an autoincrement integer `id` as the sole primary key and second SQL column; `hash` stays first, non-nullable, and unique.
- Use `@declared_attr` with `duck_id_autoincrement(cls)` for the integer `id`.
- `IndexerStore` rejects a main table whose first column is not a non-nullable string.

### Migration status

Migrated indexers include `FileSizeIndexer`, `FileStatsIndexer`, `FullTextIndexer`, `DocumentBlockIndexer`, `ExifMetadataIndexer`, `ComfyInputIndexer`, `FFProbeIndexer`, `FileLshIndexer`, `GenerationParamsIndexer`, `ImageHashIndexer`, `FileMimeIndexer`, `PdfIndexer`, `SafetensorIndexer`, and `WdTagIndexer`.

Not migrated yet: `FileSummaryIndexer`, `FileEmbeddingIndexer`, and `MediaTranscriptionIndexer`. They still import `haxdex.services.core`, which does not exist in the monorepo. `FileSummaryIndexer` cannot even be imported, so its test must be removed or skipped until the indexer is migrated.

Removed APIs that tests must not use:

- `IndexDatabase.store_derivation`, `ensure_collections`, `truncate_all`, `store_indexer_output`.
- `IndexerOutput`, `IndexDocument`, `MultiDocumentModel` in migrated indexers.
- `BaseIndexer.result_model`, `config_model`, `asset_name`.

### Test migration specifics

- `test_file_size_indexer` and `test_file_stats_indexer` use `runtime.get_indexers([IndexerClass.get_name()])` and `runtime.get_indexer_result1(IndexerClass, ref.hash)`.
- `test_full_text_indexer_with_reverser` now depends on `DocumentBlockIndexer` (pandoc), not the reverser resource. It queries `FullTextChunk` and `FullTextSpan` and validates `source_fragment_id` against `DocumentFragment`.
- `test_db_indexer_result_uniqueness` uses the managed store and calls `indexer.run` directly for two refs with the same hash, then asserts a single row because the indexer skips existing results.
- `test_db_store_derivation` is removed because `store_derivation` no longer exists.
- `test_file_summary_indexer_with_flm` is removed until `FileSummaryIndexer` is migrated.

The pre-migration clone at `/home/haxscramper/tmp/haxdex_tmp_clone` uses a different layout (`src/haxdex/services/...`, `tests/db/test_indexers.py`) and is useful only as a reference for the old API.
