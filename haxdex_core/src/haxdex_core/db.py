from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Self

from beartype import beartype
from hstd_py_lib.indent_logging import IndentedConfigInit, IndentLogger
from sqlalchemy import Connection, String, and_, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from haxdex_core.database import IndexerStore
from haxdex_core.hash_cache import HashCache
from haxdex_core.job_type_protocols import BaseIndexerProtocol
from haxdex_core.types import (
    AnyRootedRef,
    FileHash,
    FilePathRef,
    FileRef,
    RootRef,
    get_root,
)


class CatalogBase(DeclarativeBase):
    pass


class CatalogRoot(CatalogBase):
    __tablename__ = "roots"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    path: Mapped[str] = mapped_column(String, nullable=False)


class CatalogFile(CatalogBase):
    __tablename__ = "files"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)


class CatalogFilePath(CatalogBase):
    """
    File path in a rooted catalog, without resolved absolte paths. This database lists all
    the files encountered during processsing, along with their hashes. To restore full
    path, resolve it through `roots.path + file_paths.relative`

    """

    __tablename__ = "file_paths"

    file_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    root_name: Mapped[str] = mapped_column(String, primary_key=True)
    """
    Name of the root where the index is stored, the root name and 
    path is stored separately, to allow the index database to be moved
    or re-targeted without rebuilding the whole index. Especially 
    relevant for indexing on the externally mounted storage. 
    """
    relative: Mapped[str] = mapped_column(String, primary_key=True)
    suffix: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)


class CatalogStoreType:
    """Store source for the catalog, which is not a plugin indexer."""

    table_type = CatalogFile

    @classmethod
    def get_name(cls) -> str:
        return "catalog"


@beartype
class IndexDatabase(IndentLogger):
    def __init__(
        self,
        directory: Path,
        hash_cache: HashCache,
        log_config: IndentedConfigInit,
    ) -> None:
        super().__init__(log_config=log_config)
        self.directory = directory.expanduser().absolute()
        self.directory.mkdir(parents=True, exist_ok=True)

        self.hash_cache = hash_cache
        self._indexer_databases: dict[str, IndexerStore] = {}

        self._catalog = IndexerStore(
            path=self.directory / "catalog.duckdb",
            indexer_type=CatalogStoreType,
            reset_db=False,
        )

        # STYLE: Use the typed representation of the catalog types, it should be
        # possible to import all the types directly as needed instead of this
        # untyped bullshit.
        self._roots_table = self._catalog.result_schema.tables["roots"]
        self._files_table = self._catalog.result_schema.tables["files"]
        self._paths_table = self._catalog.result_schema.tables["file_paths"]

        with self._catalog.connection() as connection:
            rows = connection.execute(select(self._roots_table)).mappings().all()

        self.roots: dict[str, Path] = {row["name"]: Path(row["path"]) for row in rows}

    def open_indexer(
        self,
        indexer_type: type[BaseIndexerProtocol],
        reset_db: bool = False,
    ) -> IndexerStore:
        name = indexer_type.get_name()
        existing = self._indexer_databases.get(name)
        if existing is not None:
            if existing.indexer_type is not indexer_type:
                raise ValueError(
                    f"Indexer {name!r} is already open as "
                    f"{existing.indexer_type.__module__}."
                    f"{existing.indexer_type.__qualname__}, got "
                    f"{indexer_type.__module__}.{indexer_type.__qualname__}"
                )
            return existing

        database = IndexerStore(
            path=self.directory / "indexers" / f"{name}.duckdb",
            indexer_type=indexer_type,
            reset_db=reset_db,
        )
        self.info(f"Opening indexer {name} to {database.path}")
        self._indexer_databases[name] = database
        return database

    def get_indexer_database(
        self,
        name: type[BaseIndexerProtocol] | BaseIndexerProtocol,
    ) -> IndexerStore:
        return self._indexer_databases[name.get_name()]

    def has_indexer_result(
        self,
        ref: FileHash | FileRef,
        indexer: type[BaseIndexerProtocol] | BaseIndexerProtocol,
    ) -> bool:
        return self.get_indexer_database(indexer).has_file(ref)

    @contextmanager
    def get_indexer_connection(
        self,
        name: type[BaseIndexerProtocol] | BaseIndexerProtocol,
    ) -> Iterator[Connection]:
        with self.get_indexer_database(name).connection() as connection:
            yield connection

    def add_root(self, name: str, root: Path) -> RootRef:
        """
        Add a new named root path to the index database, all absolute paths must be
        added under some root via `as_ref`.
        """
        root = root.expanduser().absolute()

        if not root.is_dir():
            raise NotADirectoryError(root)

        known = self.roots.get(name)
        if known is not None:
            if known != root:
                raise ValueError(f"Root {name!r} already refers to {known}, not {root}")
            return RootRef(name=name)

        with self._catalog.transaction() as connection:
            connection.execute(
                self._roots_table.insert().values(
                    name=name,
                    path=str(root),
                )
            )

        self.roots[name] = root
        return RootRef(name=name)

    def get_root(self, root: AnyRootedRef) -> Path:
        return self.roots[get_root(root).name]

    def get_path(self, ref: AnyRootedRef) -> Path:
        if isinstance(ref, (FileRef, FilePathRef)):
            return self.get_root(ref.root).joinpath(ref.relative).absolute()

        else:
            return self.get_root(ref).absolute()

    def as_path_ref(self, root: RootRef, path: Path) -> FilePathRef:
        "Return the file path reference without computing the hash info"
        root_path = self.get_root(root)
        full_path = path.expanduser().absolute()
        relative = str(full_path.relative_to(root_path))

        ref = FilePathRef(relative=relative, root=root)

        return ref

    def as_ref(self, root: RootRef, path: Path) -> FileRef:
        """
        Get the file reference and compute the file hash updating the database. This
        method is used primarily for the indexing, where specific file must exist and
        deduplicated.
        """
        path_ref = self.as_path_ref(root, path)
        file_hash = self.hash_cache.hash(path)

        ref = FileRef(
            hash=file_hash,
            relative=path_ref.relative,
            root=root,
        )

        path_condition = and_(
            self._paths_table.c.file_hash == file_hash.hash,
            self._paths_table.c.root_name == root.name,
            self._paths_table.c.relative == path_ref.relative,
        )

        with self._catalog.transaction() as connection:
            file_exists = connection.execute(
                select(self._files_table.c.hash).where(
                    self._files_table.c.hash == file_hash.hash
                )
            ).first()

            if file_exists is None:
                connection.execute(
                    self._files_table.insert().values(hash=file_hash.hash)
                )

            path_exists = connection.execute(
                select(self._paths_table.c.file_hash).where(path_condition)
            ).first()

            if path_exists is None:
                connection.execute(
                    self._paths_table.insert().values(
                        file_hash=file_hash.hash,
                        root_name=root.name,
                        relative=path_ref.relative,
                        suffix=path.suffix,
                        name=path.name,
                    )
                )

        return ref

    def iterate_file_catalog(self) -> Iterator[CatalogFilePath]:
        with self._catalog.connection() as connection:
            yield from connection.execute(select(CatalogFilePath)).scalars()

    def get_all_refs(self, file_hash: FileHash) -> list[FileRef]:
        with self._catalog.connection() as connection:
            rows = (
                connection.execute(
                    select(
                        self._paths_table.c.root_name,
                        self._paths_table.c.relative,
                    ).where(self._paths_table.c.file_hash == file_hash.hash)
                )
                .mappings()
                .all()
            )

        return [
            FileRef(
                hash=file_hash,
                relative=row["relative"],
                root=RootRef(name=row["root_name"]),
            )
            for row in rows
        ]

    def close(self) -> None:
        for database in self._indexer_databases.values():
            database.close()

        self._catalog.close()
        self.hash_cache.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    @staticmethod
    def reset_database(directory: Path) -> None:
        """Remove managed database files. All connections must be closed."""
        directory = directory.expanduser().absolute()
        paths = [
            directory / "catalog.duckdb",
            *(directory / "indexers").glob("*.duckdb"),
        ]

        for path in paths:
            Path(str(path) + ".wal").unlink(missing_ok=True)
            path.unlink(missing_ok=True)
