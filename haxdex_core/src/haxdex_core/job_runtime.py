from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Optional, Sequence

from hstd_py_lib.indent_logging import IndentedConfigInit, IndentLogger
from sqlalchemy.orm import DeclarativeBase

from haxdex_core.db import IndexDatabase
from haxdex_core.db_utils import get_indexer_result
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseIndexerOrInstance,
    BaseResource,
    IndexerId,
    ResourceId,
    RunContext,
)
from haxdex_core.types import AnyHashRef, FileRef, IndexerRequest


@dataclass(frozen=True)
class PreparedFile:
    """
    File matched against which indexers can be run for the specified
    path.
    """

    ref: FileRef
    path: Path
    eligible_indexers: frozenset[IndexerId]


@dataclass(frozen=True)
class PlannedIndexerBatch:
    indexer: IndexerId
    file_refs: list[FileRef]
    sub_batches: list[list[FileRef]]


@dataclass(frozen=True)
class ExecutionPlan:
    batches: list[PlannedIndexerBatch]
    dependencies: dict[IndexerId, tuple[IndexerId, ...]]

    def total_runs(self) -> int:
        return sum(len(batch.file_refs) for batch in self.batches)

    def get_indexer_ids(self) -> list[IndexerId]:
        "Get all indexers that would be executed in this plan"
        return [batch.indexer for batch in self.batches]

    def get_indexer_type_names(self) -> list[str]:
        "Get the names of the indexers in the text form; only use for testing"
        return [t.get_name() for t in self.get_indexer_ids()]

    def to_text(self) -> str:
        lines = ["ExecutionPlan", f"  batches: {len(self.batches)}"]

        for index, batch in enumerate(self.batches, start=1):
            lines.append(
                f"    - batch {index}/{len(self.batches)}: "
                f"indexer={batch.indexer.get_name()}, "
                f"files={len(batch.file_refs)}, "
                f"sub_batches={len(batch.sub_batches)}"
            )

            for sub_index, chunk in enumerate(batch.sub_batches, start=1):
                lines.append(
                    f"      - sub_batch "
                    f"{sub_index}/{len(batch.sub_batches)}: size={len(chunk)}"
                )

        return "\n".join(lines)


class IndexRuntime(IndentLogger):
    """
    Indexer runtime is the main class managing the execution of the indexers.
    The runtime expects all indexers and DBs to be created already, and only
    deals with the order of how they are executed.
    """

    def __init__(
        self,
        ctx: RunContext,
        db: IndexDatabase,
        log_config: IndentedConfigInit,
        indexer_types: Sequence[BaseIndexer] = (),
        resource_types: Sequence[BaseResource] = (),
    ) -> None:
        super().__init__(log_config=log_config)
        self.ctx = ctx
        self.db = db

        self._indexer_instances: dict[IndexerId, BaseIndexer] = {}
        for indexer in indexer_types:
            indexer_type = type(indexer)
            if indexer_type in self._indexer_instances:
                raise ValueError(f"Duplicate indexer type: {indexer_type.__qualname__}")

            if db.get_indexer_database(indexer) is not indexer.database:
                raise ValueError(
                    f"Indexer {indexer.get_name()!r} uses an unmanaged database"
                )

            self._indexer_instances[indexer_type] = indexer

        self._resource_instances: dict[ResourceId, BaseResource] = {}
        for resource in resource_types:
            resource_type = type(resource)
            if resource_type in self._resource_instances:
                raise ValueError(
                    f"Duplicate resource type: {resource_type.__qualname__}"
                )
            self._resource_instances[resource_type] = resource

        self._indexer_by_name: dict[str, IndexerId] = {}
        for indexer_type in self._indexer_instances:
            name = indexer_type.get_name()
            existing = self._indexer_by_name.get(name)
            if existing is not None:
                raise ValueError(
                    f"Duplicate indexer name {name!r}: "
                    f"{existing.__module__}.{existing.__qualname__} and "
                    f"{indexer_type.__module__}.{indexer_type.__qualname__}"
                )
            self._indexer_by_name[name] = indexer_type

        self._validate_dependencies()

        self._indexer_order = list(
            TopologicalSorter(
                {
                    indexer_type: indexer.required_assets
                    for indexer_type, indexer in self._indexer_instances.items()
                }
            ).static_order()
        )

        self._resource_order = list(
            TopologicalSorter(
                {
                    resource_type: resource.required_resources
                    for resource_type, resource in self._resource_instances.items()
                }
            ).static_order()
        )

    def _validate_dependencies(self) -> None:
        for resource_type, resource in self._resource_instances.items():
            missing = set(resource.required_resources) - self._resource_instances.keys()
            if missing:
                raise ValueError(
                    f"Resource {resource_type.get_name()!r} requires missing resources: "
                    f"{sorted(required.get_name() for required in missing)}"
                )

        for indexer_type, indexer in self._indexer_instances.items():
            missing_assets = (
                set(indexer.required_assets) - self._indexer_instances.keys()
            )
            if missing_assets:
                raise ValueError(
                    f"Indexer {indexer_type.get_name()!r} requires missing indexers: "
                    f"{sorted(required.get_name() for required in missing_assets)}"
                )

            missing_resources = (
                set(indexer.required_resources) - self._resource_instances.keys()
            )
            if missing_resources:
                raise ValueError(
                    f"Indexer {indexer_type.get_name()!r} requires missing resources: "
                    f"{sorted(required.get_name() for required in missing_resources)}"
                )

    def _expand_requested(
        self,
        indexer_types: Sequence[IndexerId],
    ) -> set[IndexerId]:
        needed: set[IndexerId] = set()
        stack = list(indexer_types)

        while stack:
            indexer_type = stack.pop()
            if indexer_type in needed:
                continue

            indexer = self._indexer_instances[indexer_type]
            needed.add(indexer_type)
            stack.extend(indexer.required_assets)

        return needed

    def _requested_order(
        self,
        indexer_types: Sequence[IndexerId],
    ) -> list[IndexerId]:
        requested = self._expand_requested(indexer_types)
        return [
            indexer_type
            for indexer_type in self._indexer_order
            if indexer_type in requested
        ]

    def _resources_for_indexer(
        self,
        indexer: BaseIndexer,
    ) -> dict[ResourceId, BaseResource]:
        needed: set[ResourceId] = set()
        stack = list(indexer.required_resources)

        while stack:
            resource_type = stack.pop()
            if resource_type in needed:
                continue

            needed.add(resource_type)
            stack.extend(self._resource_instances[resource_type].required_resources)

        return {
            resource_type: self._resource_instances[resource_type]
            for resource_type in self._resource_order
            if resource_type in needed
        }

    def get_indexers(
        self,
        indexer_types: Sequence[IndexerId] | None = None,
    ) -> list[BaseIndexer]:
        if indexer_types is None:
            selected = self._indexer_order
        else:
            selected = list(indexer_types)

        for indexer_type in selected:
            if indexer_type not in self._indexer_instances:
                raise KeyError(
                    f"Unknown indexer {indexer_type.__module__}."
                    f"{indexer_type.__qualname__}, known indexers: "
                    f"{sorted(self._indexer_by_name)}"
                )

        return [self._indexer_instances[indexer_type] for indexer_type in selected]

    def get_indexer(self, name: IndexerId) -> BaseIndexer:
        return self._indexer_instances[name]

    def get_indexer_result[T: DeclarativeBase, C: BaseIndexerConfig](
        self,
        indexer: BaseIndexerOrInstance[T, C],
        hashes: Optional[Sequence[AnyHashRef]] = None,
    ):
        return get_indexer_result(self.db, indexer, hashes)

    def get_indexer_result1[T: DeclarativeBase, C: BaseIndexerConfig](
        self,
        indexer: BaseIndexerOrInstance[T, C],
        h: AnyHashRef,
    ):
        result = list(get_indexer_result(self.db, indexer, [h]))
        assert len(result) == 1
        return result[0]

    def prepare_files(
        self, refs: list[FileRef], indexers: Sequence[BaseIndexer]
    ) -> list[PreparedFile]:
        indexer_types = self._requested_order([type(indexer) for indexer in indexers])
        prepared: list[PreparedFile] = []

        for ref in refs:
            path = self.db.get_path(ref)
            eligible = frozenset(
                indexer_type
                for indexer_type in indexer_types
                if self._indexer_instances[indexer_type].can_run(path)
            )

            prepared.append(
                PreparedFile(
                    ref=ref,
                    path=path,
                    eligible_indexers=eligible,
                )
            )

        return prepared

    def create_plan(
        self,
        prepared: list[PreparedFile],
        indexers: Sequence[BaseIndexer],
    ) -> ExecutionPlan:
        indexer_types = self._requested_order([type(indexer) for indexer in indexers])
        batches: list[PlannedIndexerBatch] = []

        for indexer_type in indexer_types:
            indexer = self._indexer_instances[indexer_type]
            refs = [
                file.ref
                for file in prepared
                if indexer_type in file.eligible_indexers
                and not indexer.database.has_file(file.ref)
            ]
            if not refs:
                continue

            chunk_size = indexer.max_parallel
            buckets: dict[str, deque[FileRef]] = {}
            for ref in refs:
                buckets.setdefault(ref.hash.hash, deque()).append(ref)

            # Sub-batches run one after another, while refs inside a sub-batch run
            # concurrently, so refs sharing a content hash must not share a sub-batch.
            chunks: list[list[FileRef]] = []
            pending = deque(buckets.values())

            while pending:
                chunk: list[FileRef] = []
                for _ in range(min(chunk_size, len(pending))):
                    bucket = pending.popleft()
                    chunk.append(bucket.popleft())
                    if bucket:
                        pending.append(bucket)
                chunks.append(chunk)

            batches.append(
                PlannedIndexerBatch(
                    indexer=indexer_type,
                    file_refs=[ref for chunk in chunks for ref in chunk],
                    sub_batches=chunks,
                )
            )

        return ExecutionPlan(
            batches=batches,
            dependencies={
                indexer_type: self._indexer_instances[indexer_type].required_assets
                for indexer_type in indexer_types
            },
        )

    def prepare_and_create_plan(
        self,
        files: list[FileRef],
        indexers: Sequence[BaseIndexer],
    ) -> ExecutionPlan:
        return self.create_plan(
            self.prepare_files(files, indexers),
            indexers,
        )

    def _validate_plan(self, plan: ExecutionPlan) -> None:
        scheduled = {batch.indexer for batch in plan.batches}
        completed: set[IndexerId] = set()

        for batch in plan.batches:
            indexer_type = batch.indexer
            indexer = self._indexer_instances[indexer_type]
            name = indexer_type.get_name()

            if indexer_type in completed:
                raise ValueError(f"Plan contains multiple batches for indexer {name!r}")

            pending_dependencies = (
                set(indexer.required_assets) & scheduled
            ) - completed

            if pending_dependencies:
                raise ValueError(
                    f"Batch {name!r} precedes its dependencies: "
                    f"{sorted(required.get_name() for required in pending_dependencies)}"
                )

            flattened = [ref for chunk in batch.sub_batches for ref in chunk]
            if flattened != batch.file_refs:
                raise ValueError(f"Sub-batches do not match files for indexer {name!r}")

            if any(
                not chunk or len(chunk) > indexer.max_parallel
                for chunk in batch.sub_batches
            ):
                raise ValueError(f"Invalid sub-batch size for indexer {name!r}")

            completed.add(indexer_type)

    def execute_plan(self, plan: ExecutionPlan) -> None:
        self._validate_plan(plan)

        for batch_index, batch in enumerate(plan.batches, start=1):
            self.debug(
                "batch {}/{}: indexer={} files={} sub_batches={}".format(
                    batch_index,
                    len(plan.batches),
                    batch.indexer.get_name(),
                    len(batch.file_refs),
                    len(batch.sub_batches),
                )
            )

            with self.ctx.trace_scope(
                "execute batch",
                batch=batch_index,
                total_batches=len(plan.batches),
                indexer=batch.indexer.get_name(),
                files=len(batch.file_refs),
                sub_batches=len(batch.sub_batches),
            ):
                self._run_indexer_batch(batch)

    def _run_indexer_batch(self, batch: PlannedIndexerBatch) -> None:
        indexer = self._indexer_instances[batch.indexer]
        resources = self._resources_for_indexer(indexer)
        assets = {
            indexer_type: self.db.get_indexer_database(indexer_type)
            for indexer_type in indexer.required_assets
        }

        def work(ref: FileRef) -> None:
            request = IndexerRequest(file_ref=ref)

            if indexer.database.has_file(ref):
                # Early return -- the pre-existing files are filtered
                # at the planning stage, but if the plan itself contains
                # duplicate files, the secondary guard is necessary to
                # avoid processing the file twice.
                return

            path = self.ctx.get_path(ref)

            try:
                with self.ctx.trace_scope(
                    "index",
                    indexer=indexer.get_name(),
                    file=str(path),
                ):
                    self.info(f"Running indexer {indexer.get_name()} for {path}")
                    indexer.run(
                        ctx=self.ctx,
                        request=request,
                        resources=dict(resources),
                        assets=dict(assets),
                    )
            except Exception as error:
                error.add_note(
                    f"Running indexer {indexer.get_name()!r} "
                    f"for {path} ({ref.hash.hash})"
                )
                raise

        if indexer.max_parallel == 1:
            for sub_index, chunk in enumerate(batch.sub_batches, start=1):
                with self.ctx.trace_scope(
                    "execute sub-batch",
                    indexer=indexer.get_name(),
                    sub_batch=sub_index,
                    total_sub_batches=len(batch.sub_batches),
                    size=len(chunk),
                ):
                    for ref in chunk:
                        work(ref)
            return

        with ThreadPoolExecutor(max_workers=indexer.max_parallel) as executor:
            for sub_index, chunk in enumerate(batch.sub_batches, start=1):
                with self.ctx.trace_scope(
                    "execute sub-batch",
                    indexer=indexer.get_name(),
                    sub_batch=sub_index,
                    total_sub_batches=len(batch.sub_batches),
                    size=len(chunk),
                ):
                    for _ in executor.map(work, chunk):
                        pass

    def run_indexers(
        self,
        files: list[FileRef],
        indexers: Sequence[BaseIndexer],
    ) -> None:
        with self.ctx.trace_scope(
            "file preparation",
            files=len(files),
            indexers=len(indexers),
        ):
            prepared = self.prepare_files(files, indexers)

        with self.ctx.trace_scope(
            "plan construction",
            files=len(files),
            indexers=len(indexers),
        ):
            plan = self.create_plan(prepared, indexers)

        with self.ctx.trace_scope(
            "plan execution",
            batches=len(plan.batches),
            total_runs=plan.total_runs(),
        ):
            self.execute_plan(plan)

    def run_indexer(
        self,
        file: FileRef,
        indexers: Sequence[BaseIndexer],
    ) -> None:
        self.run_indexers([file], indexers)
