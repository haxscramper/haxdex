from pathlib import Path

from beartype import beartype
from hstd_py_lib.indent_logging import read_logging_config
from loguru import logger

from haxdex_core.core_config import IndexServiceConfig
from haxdex_core.db import IndexDatabase
from haxdex_core.hash_cache import HashCache
from haxdex_core.indexing_flow import run_indexing_per_root_plan
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.job_types import BaseIndexer, BaseResource, IndexerId, RunContext
from haxdex_core.utils import ident_to_upper_snake, sort_types


@beartype
class IndexService:
    @staticmethod
    def reset_for_config(cfg: IndexServiceConfig) -> None:
        IndexDatabase.reset_database(cfg.db.directory)

    def get_indexer(self, name: IndexerId) -> BaseIndexer:
        for indexer in self.indexer_instances:
            if indexer == name:
                return indexer

        raise KeyError(
            f"Unknown indexer {name!r}, known indexers: "
            f"{sorted(self.indexer_instances, key=lambda it: it.get_name())}"
        )

    def __init__(self, cfg: IndexServiceConfig) -> None:
        self.cfg = cfg
        self.resource_instances: list[BaseResource] = []
        self.indexer_instances: list[BaseIndexer] = []

        enabled_resources = set(cfg.resource_configs)
        enabled_indexers = set(cfg.indexer_configs)

        for resource_type in self.cfg.resource_types:
            if resource_type not in enabled_resources:
                continue

            missing = set(resource_type.required_resources) - enabled_resources
            if missing:
                raise ValueError(
                    f"Resource {resource_type!r} requires resources: "
                    f"{sort_types(missing)}"
                )

            self.resource_instances.append(
                resource_type(
                    config=cfg.resource_configs[resource_type],
                    log_config=resource_type.get_log_config(
                        cfg.logging.log_dir, "resource_"
                    )
                    if cfg.logging.log_dir
                    else None,
                )
            )

        for indexer_type in self.cfg.indexer_types:
            if indexer_type not in enabled_indexers:
                continue

            missing_resources = set(indexer_type.required_resources) - enabled_resources
            if missing_resources:
                raise ValueError(
                    f"Indexer {indexer_type!r} requires resources: "
                    f"{sort_types(missing_resources)}"
                )

            missing_assets = set(indexer_type.required_assets) - enabled_indexers
            if missing_assets:
                raise ValueError(
                    f"Indexer {indexer_type!r} requires indexers: "
                    f"{sort_types(missing_assets)}"
                )

        self.db = IndexDatabase(
            directory=cfg.db.directory,
            hash_cache=HashCache(Path(cfg.hash_cache).expanduser().absolute()),
            log_config=read_logging_config(
                ident_to_upper_snake(IndexDatabase),
                log_file=cfg.logging.log_dir.joinpath("index_db.log")
                if cfg.logging.log_dir
                else None,
            ),
        )

        try:
            for indexer_type in self.cfg.indexer_types:
                if indexer_type not in enabled_indexers:
                    continue

                database = self.db.open_indexer(
                    indexer_type=indexer_type,
                    reset_db=cfg.indexer_configs[indexer_type].reset_db,
                )

                self.indexer_instances.append(
                    indexer_type(
                        database=database,
                        config=cfg.indexer_configs[indexer_type],
                        log_config=indexer_type.get_log_config(
                            cfg.logging.log_dir, "indexer_"
                        )
                        if cfg.logging.log_dir
                        else None,
                    )
                )
        except BaseException:
            self.db.close()
            raise

        self.ctx = RunContext(self.db)

    def close(self) -> None:
        self.db.close()

    import sys
    from datetime import datetime
    from pathlib import Path

    from loguru import logger

    def run_index(self) -> None:

        assert self.cfg.index is not None
        index_cfg = self.cfg.index
        self.ctx.start_trace()

        with self.ctx.trace_scope("create runner"):
            runner = IndexRuntime(
                ctx=self.ctx,
                db=self.db,
                indexer_types=self.indexer_instances,
                resource_types=self.resource_instances,
                log_config=read_logging_config(
                    ident_to_upper_snake(IndexDatabase),
                    log_file=self.cfg.logging.log_dir.joinpath("runtime.log")
                    if self.cfg.logging.log_dir
                    else None,
                ),
            )

        logger.info(
            f"Enabled indexers {[t.get_name() for t in self.indexer_instances]}"
        )

        run_indexing_per_root_plan(
            db=self.db,
            runner=runner,
            ctx=self.ctx,
            indexers=self.indexer_instances,
            cfg=index_cfg,
        )

    # def get_builders(self) -> list[WidgetBuilder]:
    #     builders = list()
    #     for inst in self.indexer_instances:
    #         match inst:
    #             case ComfyInputIndexer():
    #                 builders.append(ComfyInputWidgetBuilder(inst))

    #             case WdTagIndexer():
    #                 builders.append(WdTaggerWidgetBuilder(inst))

    #             case ExifMetadataIndexer():
    #                 builders.append(ExifPreviewrWidgetBuilder(inst))

    #     return builders

    # def run_flat_query_view(self) -> None:
    #     qt_app = QApplication(sys.argv)

    #     win = FlatQueryViewWindow(
    #         self.db,
    #         collection_names=[t for t in self.cfg.indexers.keys()],
    #         builders=self.get_builders(),
    #     )
    #     win.show()
    #     sys.exit(qt_app.exec())
