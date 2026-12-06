from __future__ import annotations

from pathlib import Path

from beartype.typing import cast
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


RootResult = _make_table("root_result")
NestedResult = _make_table("nested_result")
ResultA = _make_table("result_a")
ResultB = _make_table("result_b")
ResultC = _make_table("result_c")
ResultD = _make_table("result_d")
EchoResult = _make_table("echo_result")


def _touch(path: Path) -> None:
    path.write_text("payload")


def _write_result(
    database: IndexerStore,
    table: type[DeclarativeBase],
    request: IndexerRequest,
    value: str,
) -> None:
    file_hash = request.get_hash_str()

    with (
        database.transaction() as connection,
        Session(bind=connection) as session,
    ):
        if session.get(table, file_hash) is not None:
            return

        session.add(table(hash=file_hash, value=value))
        session.flush()


def _read_value(
    database: IndexerStore,
    table: type[DeclarativeBase],
    file_hash: str,
) -> str:
    with (
        database.connection() as connection,
        Session(bind=connection) as session,
    ):
        row = session.get(table, file_hash)

        if row is None:
            raise LookupError(
                f"Cannot load {table.__tablename__} for hash {file_hash!r} from "
                f"{database.path}: no row exists; run the producing indexer first."
            )

        return row.value


class ResourceRequest(BaseModel):
    value: str


class ResourceResponse(BaseModel):
    value: str


class EchoResource(BaseResource[ResourceResponse, BaseResourceConfig]):
    def handle(
        self,
        ctx: RunContext,
        request: BaseModel,
        resources: dict[type[BaseResource], BaseResource],
    ) -> ResourceResponse:
        echo_request = cast(ResourceRequest, request)
        return ResourceResponse(value=echo_request.value)


def test_chain_two_indexers(
    db: IndexDatabase,
    stable_test_dir: Path,
) -> None:
    call_logger: list[str] = []

    class RootIndexer(BaseIndexer[RootResult, BaseIndexerConfig]):
        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            call_logger.append("root")
            _write_result(self.database, RootResult, request, "root-value")

    class NestedIndexer(BaseIndexer[NestedResult, BaseIndexerConfig]):
        required_assets = (RootIndexer,)

        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            call_logger.append("nested")
            root_value = _read_value(
                assets[RootIndexer], RootResult, request.get_hash_str()
            )
            assert root_value == "root-value"
            _write_result(self.database, NestedResult, request, "nested-value")

    file_path = stable_test_dir / "doc.txt"
    _touch(file_path)

    runtime = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[
            RootIndexer(
                database=db.open_indexer(RootIndexer),
                config=RootIndexer.config_type(),
            ),
            NestedIndexer(
                database=db.open_indexer(NestedIndexer),
                config=NestedIndexer.config_type(),
            ),
        ],
    )

    root = db.add_root("root", file_path.parent)
    ref = db.as_ref(root, file_path)
    runtime.run_indexer(ref, runtime.get_indexers([RootIndexer, NestedIndexer]))

    out = runtime.get_indexer_result1(NestedIndexer, ref.hash)
    assert out.value == "nested-value"
    assert call_logger == ["root", "nested"]


def test_branching_indexers(
    db: IndexDatabase,
    stable_test_dir: Path,
) -> None:
    call_logger: list[str] = []

    class IndexerA(BaseIndexer[ResultA, BaseIndexerConfig]):
        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            call_logger.append("A")
            _write_result(self.database, ResultA, request, "A")

    class IndexerB(BaseIndexer[ResultB, BaseIndexerConfig]):
        required_assets = (IndexerA,)

        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            call_logger.append("B")
            assert IndexerA in assets
            _write_result(self.database, ResultB, request, "B")

    class IndexerC(BaseIndexer[ResultC, BaseIndexerConfig]):
        required_assets = (IndexerB,)

        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            call_logger.append("C")
            assert IndexerB in assets
            _write_result(self.database, ResultC, request, "C")

    class IndexerD(BaseIndexer[ResultD, BaseIndexerConfig]):
        required_assets = (IndexerB,)

        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            call_logger.append("D")
            assert IndexerB in assets
            _write_result(self.database, ResultD, request, "D")

    path = stable_test_dir / "branch.txt"
    _touch(path)

    runtime = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        indexer_types=[
            IndexerA(
                database=db.open_indexer(IndexerA),
                config=IndexerA.config_type(),
            ),
            IndexerB(
                database=db.open_indexer(IndexerB),
                config=IndexerB.config_type(),
            ),
            IndexerC(
                database=db.open_indexer(IndexerC),
                config=IndexerC.config_type(),
            ),
            IndexerD(
                database=db.open_indexer(IndexerD),
                config=IndexerD.config_type(),
            ),
        ],
    )

    root = db.add_root("root", stable_test_dir)
    runtime.run_indexer(
        db.as_ref(root, path),
        runtime.get_indexers([IndexerA, IndexerB, IndexerC, IndexerD]),
    )

    assert call_logger[0] == "A"
    assert call_logger[1] == "B"
    assert call_logger.index("B") < call_logger.index("C")
    assert call_logger.index("B") < call_logger.index("D")
    assert set(call_logger) == {"A", "B", "C", "D"}


def test_indexer_receives_resource(
    db: IndexDatabase,
    stable_test_dir: Path,
) -> None:
    class EchoIndexer(BaseIndexer[EchoResult, BaseIndexerConfig]):
        required_resources = (EchoResource,)

        def run(
            self,
            ctx: RunContext,
            request: IndexerRequest,
            resources: dict[type[BaseResource], BaseResource],
            assets: dict[type[BaseIndexer], IndexerStore],
        ) -> None:
            assert EchoResource in resources
            response = resources[EchoResource].handle(
                ctx,
                ResourceRequest(value="ping"),
                resources,
            )
            _write_result(self.database, EchoResult, request, response.value)

    file_path = stable_test_dir / "resource.txt"
    _touch(file_path)

    runtime = IndexRuntime(
        ctx=RunContext(db),
        db=db,
        resource_types=[EchoResource(config=EchoResource.config_type())],
        indexer_types=[
            EchoIndexer(
                database=db.open_indexer(EchoIndexer),
                config=EchoIndexer.config_type(),
            )
        ],
    )

    root = db.add_root("root", stable_test_dir)
    ref = db.as_ref(root, file_path)
    runtime.run_indexer(ref, runtime.get_indexers([EchoIndexer]))

    out = runtime.get_indexer_result1(EchoIndexer, ref.hash)
    assert out.value == "ping"
