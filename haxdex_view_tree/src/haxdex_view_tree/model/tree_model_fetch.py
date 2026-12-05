from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from haxdex_core.db import CatalogFilePath, CatalogRoot, IndexDatabase
from haxdex_core.file_iteration import RootFilter, match_root
from haxdex_core.job_types import BaseIndexer, RunContext
from haxdex_core.types import FileHash
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select

FILE_PATHS_QUERY = (
    select(
        CatalogRoot.path.label("root_path"),
        CatalogFilePath.file_hash.label("hash"),
        CatalogFilePath.root_name.label("root"),
        CatalogFilePath.relative,
    )
    .select_from(CatalogFilePath)
    .join(
        CatalogRoot,
        CatalogRoot.name == CatalogFilePath.root_name,
    )
)


@dataclass(slots=True, frozen=True)
class FilePathRow:
    path: str
    hash: str
    root: str
    relative: str


def fetch_file_paths_impl(
    db: IndexDatabase, root_filters: Sequence[RootFilter]
) -> list[FilePathRow]:
    rows: list[FilePathRow] = []

    with db._catalog.connection() as connection:
        items = connection.execute(FILE_PATHS_QUERY).mappings().all()

    for item in items:
        path = Path(item["root_path"]) / item["relative"]

        if not path.exists():
            continue

        path_str = path.as_posix()
        matched = match_root(path_str, root_filters)
        if matched is None:
            # The initial query pulls all the files from the DB, then the code
            # filters the paths to check if they belong to any of the target
            # roots here.
            continue

        root_filter, relative = matched
        if not relative:
            logger.debug(f"could not find relative name for {path_str}")
            continue

        if root_filter.ignore_spec is not None and root_filter.ignore_spec.match_file(
            relative
        ):
            logger.info(f"skipping {path_str} via filter")
            continue

        rows.append(
            FilePathRow(
                path=path_str,
                hash=item["hash"],
                root=item["root"],
                relative=relative,
            )
        )

    return rows


def fetch_file_paths(
    ctx: RunContext,
    db: IndexDatabase,
    root_filters: Sequence[RootFilter],
) -> list[FilePathRow]:
    with ctx.trace_scope("fetch file paths"):
        return fetch_file_paths_impl(db, root_filters)


def fetch_indexer_assets(
    ctx: RunContext,
    db: IndexDatabase,
    hashes: Sequence[str],
    indexers: Sequence[BaseIndexer],
) -> dict[str, dict[str, BaseModel]]:
    assets_by_hash: dict[str, dict[str, BaseModel]] = {
        file_hash: {} for file_hash in hashes
    }
    hash_objs = [FileHash(hash=file_hash) for file_hash in hashes]

    with ctx.trace_scope("fetch indexer results"):
        for indexer in indexers:
            available_hashes = [
                file_hash
                for file_hash in hash_objs
                if db.has_indexer_result(file_hash, indexer.asset_name)
            ]

            if not available_hashes:
                continue

            with ctx.trace_scope(
                "batch indexer",
                asset_name=indexer.asset_name,
                file_count=len(available_hashes),
            ):
                results = db.get_indexer_result_batch(list(available_hashes), indexer)

            for file_hash, result in zip(available_hashes, results, strict=True):
                if result is not None:
                    assets_by_hash[file_hash.hash][indexer.asset_name] = result

    return assets_by_hash
