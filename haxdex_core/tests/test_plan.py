from __future__ import annotations

import threading
import time
import types
from dataclasses import dataclass
from pathlib import Path

from beartype.typing import Any, Callable, cast
from haxdex_core.core_tests import db as db  # noqa
from haxdex_core.database import IndexerStore
from haxdex_core.db import IndexDatabase
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseResource,
    BaseResourceConfig,
    RunContext,
)
from haxdex_core.types import IndexerRequest
from pydantic import BaseModel
from sqlalchemy import MetaData, String
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


def _make_table(name: str) -> type[DeclarativeBase]:
    schema = MetaData()

    class Base(DeclarativeBase):
        metadata = schema

    class Table(Base):
        __tablename__ = name

        hash: Mapped[str] = mapped_column(String(64), primary_key=True)
        value: Mapped[str] = mapped_column(String, nullable=False)

    return Table


def _make_indexer(
    db: IndexDatabase,
    name: str,
    required_resources: tuple[type[BaseResource], ...] = (),
    required_assets: tuple[type[BaseIndexer], ...] = (),
    max_parallel: int = 1,
    can_run: Callable[[BaseIndexer, Path], bool] | None = None,
) -> BaseIndexer:
    table = _make_table(name)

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
            if session.get(table, file_hash) is not None:
                return

            session.add(table(hash=file_hash, value=name))
            session.flush()

    attributes: dict[str, Any] = {
        "required_assets": required_assets,
        "required_resources": required_resources,
        "max_parallel": max_parallel,
        "run": run,
    }
    if can_run is not None:
        attributes["can_run"] = can_run

    def populate(namespace: dict[str, Any]) -> None:
        namespace.update(attributes)

    indexer_type = types.new_class(
        name,
        (BaseIndexer[table, BaseIndexerConfig],),
        exec_body=populate,
    )

    return indexer_type(
        database=db.open_indexer(indexer_type),
        config=indexer_type.config_type(),
    )


def _touch(path: Path) -> None:
    path.write_text("payload")


def test_plan_structure_3_files_2_indexers(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """3 files × 2 independent indexers → 2 batches of 3, topological order."""
    for i in range(3):
        _touch(stable_test_dir / f"f{i}.txt")

    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[
            _make_indexer(db, "a"),
            _make_indexer(db, "b"),
        ],
    )
    root = db.add_root("root", stable_test_dir)
    files = [db.as_ref(root, stable_test_dir / f"f{i}.txt") for i in range(3)]

    plan = rt.prepare_and_create_plan(files, rt.get_indexers())
    assert len(plan.batches) == 2
    assert all(len(b.file_refs) == 3 for b in plan.batches)
    assert plan.batches[0].indexer.get_name() == "a"
    assert plan.batches[1].indexer.get_name() == "b"


def test_plan_topological_order(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """If indexer_b depends on indexer_a, plan must order a before b."""
    _touch(stable_test_dir / "f.txt")
    idx_a = _make_indexer(db, "a")
    idx_b = _make_indexer(db, "b", required_assets=(type(idx_a),))
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[idx_a, idx_b],
    )
    root = db.add_root("root", stable_test_dir)
    ref = db.as_ref(root, stable_test_dir / "f.txt")

    plan = rt.prepare_and_create_plan([ref], rt.get_indexers())
    assert plan.get_indexer_type_names() == ["a", "b"]


def test_plan_sub_batching(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """20 files with max_parallel=4 → 5 sub-batches of 4."""
    for i in range(20):
        stable_test_dir.joinpath(f"f{i}.txt").write_text(f"payload-{i}")

    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[_make_indexer(db, "a", max_parallel=4)],
    )
    root = db.add_root("root", stable_test_dir)
    files = [db.as_ref(root, stable_test_dir / f"f{i}.txt") for i in range(20)]

    plan = rt.prepare_and_create_plan(files, rt.get_indexers())
    assert len(plan.batches) == 1
    subs = plan.batches[0].sub_batches
    assert len(subs) == 5
    assert all(len(s) == 4 for s in subs)


def test_plan_separates_duplicate_hashes_across_sub_batches(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """Files with identical content must never share a sub-batch."""
    for i in range(6):
        (stable_test_dir / f"f{i}.txt").write_text(f"duplicate-{i % 2}")

    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[_make_indexer(db, "a", max_parallel=4)],
    )
    root = db.add_root("root", stable_test_dir)
    files = [db.as_ref(root, stable_test_dir / f"f{i}.txt") for i in range(6)]

    plan = rt.prepare_and_create_plan(files, rt.get_indexers())
    subs = plan.batches[0].sub_batches
    assert all(len({ref.hash.hash for ref in chunk}) == len(chunk) for chunk in subs)
    assert all(len(chunk) <= 4 for chunk in subs)
    assert [ref for chunk in subs for ref in chunk] == plan.batches[0].file_refs


def test_plan_can_run_filter(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """Files that fail can_run are excluded from the batch."""
    _touch(stable_test_dir / "a.txt")
    _touch(stable_test_dir / "b.log")

    def can_run(self, path: Path) -> bool:
        return path.suffix == ".txt"

    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[_make_indexer(db, "txt_only", can_run=can_run)],
    )
    root = db.add_root("root", stable_test_dir)
    files = [
        db.as_ref(root, stable_test_dir / "a.txt"),
        db.as_ref(root, stable_test_dir / "b.log"),
    ]
    plan = rt.prepare_and_create_plan(files, rt.get_indexers())
    assert len(plan.batches[0].file_refs) == 1


class _ModelRequest(BaseModel):
    model: str
    text: str


class _ModelResponse(BaseModel):
    model: str
    result: str


class StatefulModelResource(BaseResource[_ModelResponse, BaseResourceConfig]):
    def __init__(self, config: BaseResourceConfig):
        super().__init__(config=config)
        self.current_model: str | None = None
        self.load_count = 0
        self.lock = threading.Lock()

    def handle(
        self,
        ctx: RunContext,
        request: BaseModel,
        resources: dict[type[BaseResource], BaseResource],
    ) -> _ModelResponse:
        model_request = cast(_ModelRequest, request)

        with self.lock:
            if self.current_model != model_request.model:
                self.current_model = model_request.model
                self.load_count += 1
                time.sleep(0.02)

        return _ModelResponse(
            model=model_request.model,
            result=f"processed:{model_request.text}",
        )


SUMMARY_SCHEMA = MetaData()


class SUMMARY_BASE(DeclarativeBase):
    metadata = SUMMARY_SCHEMA


class SummaryResult(SUMMARY_BASE):
    __tablename__ = "summary"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    summary: Mapped[str] = mapped_column(String, nullable=False)


class SummaryIndexer(BaseIndexer[SummaryResult, BaseIndexerConfig]):
    required_resources = (StatefulModelResource,)
    max_parallel = 4

    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        resp = resources[StatefulModelResource].handle(
            ctx,
            _ModelRequest(model="gemma-26b", text="x"),
            resources,
        )

        with (
            self.database.transaction() as connection,
            Session(bind=connection) as session,
        ):
            session.add(
                SummaryResult(
                    hash=request.get_hash_str(),
                    summary=resp.result,
                )
            )
            session.flush()


def test_stateful_resource_no_churn_within_batch(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """20 files in one batch requesting the same model → load_model called once."""
    for i in range(20):
        (stable_test_dir / f"f{i}.txt").write_text(f"doc {i}")

    model_res = StatefulModelResource(config=StatefulModelResource.config_type())
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[
            SummaryIndexer(
                database=db.open_indexer(SummaryIndexer),
                config=SummaryIndexer.config_type(),
            )
        ],
        resource_types=[model_res],
    )
    root = db.add_root("root", stable_test_dir)
    files = [db.as_ref(root, stable_test_dir / f"f{i}.txt") for i in range(20)]

    rt.run_indexers(files, rt.get_indexers())
    assert model_res.load_count == 1


def _make_summary_indexer(
    db: IndexDatabase,
    name: str,
    model: str,
    max_parallel: int = 2,
) -> BaseIndexer:
    table = _make_table(name)

    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        resp = resources[StatefulModelResource].handle(
            ctx,
            _ModelRequest(model=model, text="x"),
            resources,
        )

        with (
            self.database.transaction() as connection,
            Session(bind=connection) as session,
        ):
            session.add(
                table(
                    hash=request.get_hash_str(),
                    value=resp.result,
                )
            )
            session.flush()

    def populate(namespace: dict[str, Any]) -> None:
        namespace["required_resources"] = (StatefulModelResource,)
        namespace["max_parallel"] = max_parallel
        namespace["run"] = run

    indexer_type = types.new_class(
        name,
        (BaseIndexer[table, BaseIndexerConfig],),
        exec_body=populate,
    )

    return indexer_type(
        database=db.open_indexer(indexer_type),
        config=indexer_type.config_type(),
    )


def test_stateful_resource_churn_across_batches(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """Two indexer types requesting different models from same resource."""
    model_res = StatefulModelResource(config=StatefulModelResource.config_type())
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[
            _make_summary_indexer(db, "summary_a", "gemma-26b"),
            _make_summary_indexer(db, "summary_b", "llama-70b"),
        ],
        resource_types=[model_res],
    )
    root = db.add_root("root", stable_test_dir)
    _touch(stable_test_dir / "f.txt")
    ref = db.as_ref(root, stable_test_dir / "f.txt")

    rt.run_indexers([ref], rt.get_indexers())
    assert model_res.load_count == 2


@dataclass
class _ConcurrencyState:
    current: int = 0
    max_concurrent: int = 0


def _make_parallel_indexer(
    db: IndexDatabase,
    name: str,
    max_parallel: int,
) -> tuple[BaseIndexer, _ConcurrencyState]:
    table = _make_table(name)
    state = _ConcurrencyState()
    lock = threading.Lock()

    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        with lock:
            state.current += 1
            state.max_concurrent = max(state.max_concurrent, state.current)
        time.sleep(0.05)
        with lock:
            state.current -= 1

        with (
            self.database.transaction() as connection,
            Session(bind=connection) as session,
        ):
            session.add(table(hash=request.get_hash_str(), value=name))
            session.flush()

    def populate(namespace: dict[str, Any]) -> None:
        namespace["max_parallel"] = max_parallel
        namespace["run"] = run

    indexer_type = types.new_class(
        name,
        (BaseIndexer[table, BaseIndexerConfig],),
        exec_body=populate,
    )

    indexer = indexer_type(
        database=db.open_indexer(indexer_type),
        config=indexer_type.config_type(),
    )
    return indexer, state


def test_parallel_execution_respects_max_parallel(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """20 files with max_parallel=4 → at most 4 concurrent executions."""
    for i in range(20):
        (stable_test_dir / f"f{i}.txt").write_text(f"x{i}")

    indexer, state = _make_parallel_indexer(db, "parallel_test", max_parallel=4)
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[indexer],
    )
    root = db.add_root("root", stable_test_dir)
    files = [db.as_ref(root, stable_test_dir / f"f{i}.txt") for i in range(20)]

    rt.run_indexers(files, [indexer])
    assert state.max_concurrent == 4


def test_parallel_execution_max_parallel_1(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """max_parallel=1 → never more than 1 concurrent."""
    for i in range(10):
        (stable_test_dir / f"f{i}.txt").write_text("x")

    indexer, state = _make_parallel_indexer(db, "serial_test", max_parallel=1)
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[indexer],
    )
    root = db.add_root("root", stable_test_dir)
    files = [db.as_ref(root, stable_test_dir / f"f{i}.txt") for i in range(10)]

    rt.run_indexers(files, rt.get_indexers([type(indexer)]))
    assert state.max_concurrent == 1


class ReqA(BaseModel):
    text: str


class RespA(BaseModel):
    value: str


class ReqB(BaseModel):
    text: str


class RespB(BaseModel):
    value: str


class ResourceA(BaseResource[RespA, BaseResourceConfig]):
    def handle(
        self,
        ctx: RunContext,
        request: BaseModel,
        resources: dict[type[BaseResource], BaseResource],
    ) -> RespA:
        req_a = cast(ReqA, request)
        return RespA(value=f"A:{req_a.text}")


class ResourceB(BaseResource[RespB, BaseResourceConfig]):
    required_resources = (ResourceA,)

    def handle(
        self,
        ctx: RunContext,
        request: BaseModel,
        resources: dict[type[BaseResource], BaseResource],
    ) -> RespB:
        req_b = cast(ReqB, request)
        resp_a = resources[ResourceA].handle(ctx, ReqA(text=req_b.text), resources)
        return RespB(value=f"B({resp_a.value})")


DEP_SCHEMA = MetaData()


class DEP_BASE(DeclarativeBase):
    metadata = DEP_SCHEMA


class DepResult(DEP_BASE):
    __tablename__ = "dep_result"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)


class DepIndexer(BaseIndexer[DepResult, BaseIndexerConfig]):
    required_resources = (ResourceB,)

    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ) -> None:
        resp = resources[ResourceB].handle(ctx, ReqB(text="hello"), resources)

        with (
            self.database.transaction() as connection,
            Session(bind=connection) as session,
        ):
            session.add(
                DepResult(
                    hash=request.get_hash_str(),
                    value=resp.value,
                )
            )
            session.flush()


def test_resource_dependency_chain(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """Resource B depends on resource A; indexer calls B which calls A."""
    _touch(stable_test_dir / "f.txt")
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[
            DepIndexer(
                database=db.open_indexer(DepIndexer),
                config=DepIndexer.config_type(),
            )
        ],
        resource_types=[
            ResourceA(config=ResourceA.config_type()),
            ResourceB(config=ResourceB.config_type()),
        ],
    )
    root = db.add_root("root", stable_test_dir)
    ref = db.as_ref(root, stable_test_dir / "f.txt")
    rt.run_indexer(ref, rt.get_indexers([DepIndexer]))
    out = rt.get_indexer_result1(DepIndexer, ref.hash)
    assert out.value == "B(A:hello)"


def test_plan_is_inspectable_and_rearrangeable(
    db: IndexDatabase,
    stable_test_dir: Path,
):
    """Plan can be inspected and reordered before execution."""
    for i in range(5):
        _touch(stable_test_dir / f"f{i}.txt")

    idx_a = _make_indexer(db, "a")
    idx_b = _make_indexer(db, "b")
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[idx_a, idx_b],
    )
    root = db.add_root("root", stable_test_dir)
    files = [db.as_ref(root, stable_test_dir / f"f{i}.txt") for i in range(5)]

    plan = rt.prepare_and_create_plan(
        files,
        rt.get_indexers([type(idx_a), type(idx_b)]),
    )
    assert plan.total_runs() == 10
    assert plan.get_indexer_type_names() == ["a", "b"]

    plan.batches.reverse()
    assert plan.get_indexer_type_names() == ["b", "a"]

    rt.execute_plan(plan)
    assert rt.db.has_indexer_result(files[0], idx_a)
    assert rt.db.has_indexer_result(files[0], idx_b)
