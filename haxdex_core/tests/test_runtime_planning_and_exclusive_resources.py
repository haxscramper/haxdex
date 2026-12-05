from __future__ import annotations

import threading
from pathlib import Path

import pytest
from beartype import beartype
from beartype.typing import Iterator
from haxdex_core.database import IndexerStore
from haxdex_core.db import IndexDatabase
from haxdex_core.hash_cache import HashCache
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseResource,
    BaseResourceConfig,
    RunContext,
)
from haxdex_core.types import FileRef, IndexerRequest
from pydantic import BaseModel
from sqlalchemy import MetaData, String, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

NOOP_SCHEMA = MetaData()
SUMMARY_SCHEMA = MetaData()


class NOOP_BASE(DeclarativeBase):
    metadata = NOOP_SCHEMA


class NoopRecord(NOOP_BASE):
    __tablename__ = "noop"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)


class SUMMARY_BASE(DeclarativeBase):
    metadata = SUMMARY_SCHEMA


class SummaryRecord(SUMMARY_BASE):
    __tablename__ = "summary"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    summary: Mapped[str] = mapped_column(String, nullable=False)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[IndexDatabase]:
    with IndexDatabase(
        directory=tmp_path / "databases",
        hash_cache=HashCache(database_path=tmp_path / "hashes.sqlite"),
    ) as database:
        yield database


@beartype
def _make_refs(db: IndexDatabase, stable_test_dir: Path, n: int) -> list[FileRef]:
    root = db.add_root("root", stable_test_dir)
    refs: list[FileRef] = []
    for i in range(n):
        path = stable_test_dir / f"f_{i}.txt"
        path.write_text(f"payload-{i}")
        refs.append(db.as_ref(root, path))
    return refs


@beartype
def _make_indexer[T: BaseIndexer](db: IndexDatabase, indexer_type: type[T]) -> T:
    return indexer_type(
        database=db.open_indexer(indexer_type),
        config=indexer_type.config_type(),
    )


class _EchoRequest(BaseModel):
    value: str


class _EchoResponse(BaseModel):
    value: str


class _EchoResource(BaseResource[_EchoResponse, BaseResourceConfig]):
    def __init__(self, config: BaseResourceConfig) -> None:
        super().__init__(config=config)
        self.calls: list[str] = []

    def handle(
        self,
        ctx: RunContext,
        request: _EchoRequest,
        resources: dict[type[BaseResource], BaseResource],
    ) -> _EchoResponse:
        self.calls.append(request.value)
        return _EchoResponse(value=request.value)


class _NestedEchoResource(BaseResource[_EchoResponse, BaseResourceConfig]):
    required_resources = (_EchoResource,)

    def handle(
        self,
        ctx: RunContext,
        request: _EchoRequest,
        resources: dict[type[BaseResource], BaseResource],
    ) -> _EchoResponse:
        return resources[_EchoResource].handle(ctx, request, resources)


class _OtherNestedEchoResource(BaseResource[_EchoResponse, BaseResourceConfig]):
    required_resources = (_EchoResource,)

    def handle(
        self,
        ctx: RunContext,
        request: _EchoRequest,
        resources: dict[type[BaseResource], BaseResource],
    ) -> _EchoResponse:
        return resources[_EchoResource].handle(ctx, request, resources)


class NoopIndexer(BaseIndexer[NoopRecord, BaseIndexerConfig]):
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
            if session.get(NoopRecord, file_hash) is not None:
                return

            value = "ok"
            for resource_type in self.required_resources:
                response = resources[resource_type].handle(
                    ctx, _EchoRequest(value=self.get_name()), resources
                )
                value = response.value

            session.add(NoopRecord(hash=file_hash, value=value))
            session.flush()


def test_plan_structure_and_topological_batches(
    db: IndexDatabase,
    stable_test_dir: Path,
) -> None:
    class A(NoopIndexer, BaseIndexer[NoopRecord, BaseIndexerConfig]):
        pass

    class B(NoopIndexer, BaseIndexer[NoopRecord, BaseIndexerConfig]):
        required_assets = (A,)

    refs = _make_refs(db, stable_test_dir, 3)
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[_make_indexer(db, B), _make_indexer(db, A)],
    )

    plan = rt.prepare_and_create_plan(refs, rt.get_indexers([B.get_name()]))
    assert [batch.indexer for batch in plan.batches] == [A, B]
    assert plan.dependencies == {A: (), B: (A,)}
    assert plan.batches[0].file_refs == refs
    assert plan.batches[1].file_refs == refs


def test_plan_sub_batching_respects_max_parallel(
    db: IndexDatabase,
    stable_test_dir: Path,
) -> None:
    class MP(NoopIndexer, BaseIndexer[NoopRecord, BaseIndexerConfig]):
        max_parallel = 4

    refs = _make_refs(db, stable_test_dir, 20)
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[_make_indexer(db, MP)],
    )

    plan = rt.prepare_and_create_plan(refs, rt.get_indexers([MP.get_name()]))
    assert len(plan.batches) == 1
    assert len(plan.batches[0].sub_batches) == 5
    assert all(len(chunk) <= 4 for chunk in plan.batches[0].sub_batches)
    assert [ref for chunk in plan.batches[0].sub_batches for ref in chunk] == refs


@pytest.mark.parametrize(
    "resource_types",
    [
        (_EchoResource, _NestedEchoResource),
        (_NestedEchoResource, _NestedEchoResource),
        (_NestedEchoResource, _OtherNestedEchoResource),
    ],
    ids=["direct-and-transitive", "same-direct-consumer", "different-direct-consumers"],
)
def test_resource_consumers_use_sequential_indexer_batches(
    db: IndexDatabase,
    stable_test_dir: Path,
    resource_types: tuple[type[BaseResource], type[BaseResource]],
) -> None:
    class A(NoopIndexer, BaseIndexer[NoopRecord, BaseIndexerConfig]):
        required_resources = (resource_types[0],)

    class B(NoopIndexer, BaseIndexer[NoopRecord, BaseIndexerConfig]):
        required_resources = (resource_types[1],)

    resource = _EchoResource(config=_EchoResource.config_type())
    first = _make_indexer(db, A)
    second = _make_indexer(db, B)
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[first, second],
        resource_types=[
            resource,
            _NestedEchoResource(config=_NestedEchoResource.config_type()),
            _OtherNestedEchoResource(config=_OtherNestedEchoResource.config_type()),
        ],
    )
    refs = _make_refs(db, stable_test_dir, 3)

    plan = rt.prepare_and_create_plan(refs, rt.get_indexers())
    assert [batch.indexer for batch in plan.batches] == [A, B]
    assert all(batch.file_refs == refs for batch in plan.batches)

    rt.execute_plan(plan)

    assert resource.calls == [A.get_name()] * len(refs) + [B.get_name()] * len(refs)
    for indexer in (first, second):
        assert all(indexer.database.has_file(ref) for ref in refs)
        with (
            indexer.database.connection() as connection,
            Session(bind=connection) as session,
        ):
            assert session.scalars(select(NoopRecord.value)).all() == [
                indexer.get_name()
            ] * len(refs)


def test_stateful_resource_model_load_not_churned(
    db: IndexDatabase,
    stable_test_dir: Path,
) -> None:
    class LlamaRequest(BaseModel):
        model: str
        prompt: str

    class LlamaResponse(BaseModel):
        text: str

    class GemmaRequest(BaseModel):
        prompt: str

    class Llama(BaseResource[LlamaResponse, BaseResourceConfig]):
        def __init__(self, config: BaseResourceConfig) -> None:
            super().__init__(config=config)
            self.current_model: str | None = None
            self.load_count = 0
            self.lock = threading.Lock()

        def handle(
            self,
            ctx: RunContext,
            request: LlamaRequest,
            resources: dict[type[BaseResource], BaseResource],
        ) -> LlamaResponse:
            with self.lock:
                if self.current_model != request.model:
                    self.current_model = request.model
                    self.load_count += 1
            return LlamaResponse(text=f"{request.model}:{request.prompt}")

    class Gemma(BaseResource[LlamaResponse, BaseResourceConfig]):
        required_resources = (Llama,)

        def handle(
            self,
            ctx: RunContext,
            request: GemmaRequest,
            resources: dict[type[BaseResource], BaseResource],
        ) -> LlamaResponse:
            return resources[Llama].handle(
                ctx,
                LlamaRequest(model="gemma-26b", prompt=request.prompt),
                resources,
            )

    class SummaryIndexer(BaseIndexer[SummaryRecord, BaseIndexerConfig]):
        required_resources = (Gemma,)
        max_parallel = 4

        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            file_hash = request.get_hash_str()
            out = resources[Gemma].handle(ctx, GemmaRequest(prompt="x"), resources)

            with (
                self.database.transaction() as connection,
                Session(bind=connection) as session,
            ):
                if session.get(SummaryRecord, file_hash) is not None:
                    return

                session.add(SummaryRecord(hash=file_hash, summary=out.text))
                session.flush()

    llama = Llama(config=Llama.config_type())
    indexer = _make_indexer(db, SummaryIndexer)
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[indexer],
        resource_types=[llama, Gemma(config=Gemma.config_type())],
    )

    refs = _make_refs(db, stable_test_dir, 12)
    rt.run_indexers(refs, rt.get_indexers([SummaryIndexer.get_name()]))
    assert llama.load_count == 1
    assert all(indexer.database.has_file(ref) for ref in refs)
    with (
        indexer.database.connection() as connection,
        Session(bind=connection) as session,
    ):
        assert session.scalars(select(SummaryRecord.summary)).all() == [
            "gemma-26b:x"
        ] * len(refs)


def test_max_parallel_execution_bound(
    db: IndexDatabase,
    stable_test_dir: Path,
) -> None:
    class ParallelIndexer(NoopIndexer, BaseIndexer[NoopRecord, BaseIndexerConfig]):
        max_parallel = 4

        def __init__(self, config: BaseIndexerConfig, database: IndexerStore) -> None:
            super().__init__(config=config, database=database)
            self.active = 0
            self.peak = 0
            self.lock = threading.Lock()
            self.barrier = threading.Barrier(self.max_parallel)

        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            try:
                self.barrier.wait(timeout=10)
                super().run(ctx, request, resources, assets)
            finally:
                with self.lock:
                    self.active -= 1

    idx = _make_indexer(db, ParallelIndexer)
    rt = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[idx],
    )

    refs = _make_refs(db, stable_test_dir, 12)
    rt.run_indexers(refs, rt.get_indexers([ParallelIndexer.get_name()]))
    assert idx.peak == idx.max_parallel
    assert idx.active == 0
    assert all(idx.database.has_file(ref) for ref in refs)
    with idx.database.connection() as connection, Session(bind=connection) as session:
        assert session.scalars(select(NoopRecord.value)).all() == ["ok"] * len(refs)
