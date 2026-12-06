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
