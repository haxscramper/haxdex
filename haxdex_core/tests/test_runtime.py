from __future__ import annotations

import threading
import time
import types
from pathlib import Path

import pytest
from beartype.typing import Any
from haxdex_core.core_tests import db as db  # noqa
from haxdex_core.database import IndexerStore
from haxdex_core.db import IndexDatabase
from haxdex_core.hash_cache import HashCache
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseResource,
    RunContext,
)
from haxdex_core.types import FileRef, IndexerRequest
from sqlalchemy import MetaData, String, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


def _make_indexer(
    db: IndexDatabase,
    name: str,
    required_assets: tuple[type[BaseIndexer], ...] = (),
    max_parallel: int = 1,
) -> BaseIndexer:
    schema = MetaData()

    class Base(DeclarativeBase):
        metadata = schema

    class Table(Base):
        __tablename__ = name

        hash: Mapped[str] = mapped_column(String(64), primary_key=True)
        value: Mapped[str] = mapped_column(String, nullable=False)

    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        file_hash = request.get_hash_str()

        with (
            self.database.transaction() as connection,
            Session(bind=connection) as session,
        ):
            if session.get(Table, file_hash) is not None:
                return

            session.add(Table(hash=file_hash, value=name))
            session.flush()

    def populate(namespace: dict[str, Any]) -> None:
        namespace["required_assets"] = required_assets
        namespace["max_parallel"] = max_parallel
        namespace["run"] = run

    indexer_type = types.new_class(
        name,
        (BaseIndexer[Table, BaseIndexerConfig],),
        exec_body=populate,
    )

    return indexer_type(
        database=db.open_indexer(indexer_type),
        config=indexer_type.config_type(),
    )


def _make_refs(
    db: IndexDatabase,
    directory: Path,
    count: int,
) -> list[FileRef]:
    root = db.add_root("root", directory)
    refs: list[FileRef] = []

    for index in range(count):
        path = directory / f"{index}.txt"
        path.write_text(f"payload-{index}")
        refs.append(db.as_ref(root, path))

    return refs


def test_dependencies_and_separate_databases(
    db: IndexDatabase,
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    parent = _make_indexer(db, "parent")
    child = _make_indexer(db, "child", required_assets=(type(parent),))

    parent_run = parent.run
    child_run = child.run

    def run_parent(
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        calls.append("parent")
        parent_run(ctx, request, resources, assets)

    def run_child(
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        calls.append("child")
        assert assets[type(parent)] is parent.database
        assert assets[type(parent)].has_file(request.file_ref)
        child_run(ctx, request, resources, assets)

    parent.run = run_parent
    child.run = run_child

    runtime = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[child, parent],
    )
    refs = _make_refs(db, tmp_path, 1)
    plan = runtime.prepare_and_create_plan(
        refs,
        runtime.get_indexers([type(child)]),
    )

    assert plan.get_indexer_type_names() == ["parent", "child"]

    runtime.execute_plan(plan)

    assert calls == ["parent", "child"]
    assert parent.database.path != child.database.path
    assert db.has_indexer_result(refs[0], type(parent))
    assert db.has_indexer_result(refs[0], type(child))


def test_skip_decision_belongs_to_indexer(
    db: IndexDatabase,
    tmp_path: Path,
) -> None:
    indexer = _make_indexer(db, "repeat")
    root = db.add_root("root", tmp_path)
    first_path = tmp_path / "first.txt"
    second_path = tmp_path / "second.txt"
    first_path.write_text("---")
    second_path.write_text("---")
    first_ref = db.as_ref(root, first_path)
    second_ref = db.as_ref(root, second_path)
    assert first_ref.hash == second_ref.hash

    ctx = RunContext(db)
    for ref in (first_ref, second_ref):
        indexer.run(
            ctx=ctx,
            request=IndexerRequest(file_ref=ref),
            resources={},
            assets={},
        )

    with (
        indexer.database.connection() as connection,
        Session(bind=connection) as session,
    ):
        rows = list(session.scalars(select(type(indexer).table_type)))

    assert len(rows) == 1


def test_parallel_execution_and_sequential_indexer_batches(
    db: IndexDatabase,
    tmp_path: Path,
) -> None:
    first = _make_indexer(db, "first", max_parallel=4)
    second = _make_indexer(db, "second", max_parallel=4)

    lock = threading.Lock()
    barrier = threading.Barrier(4)
    active = 0
    peak = 0
    first_completed = 0

    def run_first(
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        nonlocal active, peak, first_completed

        with lock:
            active += 1
            peak = max(peak, active)

        try:
            barrier.wait(timeout=10)
            time.sleep(0.01)
        finally:
            with lock:
                active -= 1
                first_completed += 1

    def run_second(
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        with lock:
            assert active == 0
            assert first_completed == 8

    first.run = run_first
    second.run = run_second

    runtime = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[first, second],
    )
    refs = _make_refs(db, tmp_path, 8)
    plan = runtime.prepare_and_create_plan(refs, [first, second])

    assert [len(chunk) for chunk in plan.batches[0].sub_batches] == [4, 4]

    runtime.execute_plan(plan)

    assert peak == 4


def test_transaction_rolls_back(db: IndexDatabase) -> None:
    indexer = _make_indexer(db, "rollback")
    table = type(indexer).table_type

    with pytest.raises(RuntimeError, match="abort"):
        with (
            indexer.database.transaction() as connection,
            Session(bind=connection) as session,
        ):
            session.add(table(hash="a" * 64, value="uncommitted"))
            session.flush()
            raise RuntimeError("abort")

    assert not indexer.database.has_file("a" * 64)


def test_reordered_dependency_plan_is_rejected(
    db: IndexDatabase,
    tmp_path: Path,
) -> None:
    parent = _make_indexer(db, "parent")
    child = _make_indexer(db, "child", required_assets=(type(parent),))

    runtime = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[parent, child],
    )
    refs = _make_refs(db, tmp_path, 1)
    plan = runtime.prepare_and_create_plan(refs, [child])
    plan.batches.reverse()

    with pytest.raises(ValueError, match="precedes its dependencies"):
        runtime.execute_plan(plan)

    assert not parent.database.has_file(refs[0])


def test_persistence(tmp_path: Path) -> None:
    directory = tmp_path / "databases"
    hash_path = tmp_path / "hashes.sqlite"

    with IndexDatabase(
        directory=directory, hash_cache=HashCache(hash_path)
    ) as database:
        indexer = _make_indexer(database, "persistent")
        refs = _make_refs(database, tmp_path, 1)
        ref = refs[0]

        runtime = IndexRuntime(
            ctx=RunContext(database),
            db=database,
            indexer_types=[indexer],
        )
        runtime.run_indexers(refs, [indexer])

    with IndexDatabase(
        directory=directory, hash_cache=HashCache(hash_path)
    ) as database:
        indexer = _make_indexer(database, "persistent")

        assert indexer.database.has_file(ref)
        assert database.get_path(ref) == tmp_path / "0.txt"
        assert database.get_all_refs(ref.hash) == [ref]
