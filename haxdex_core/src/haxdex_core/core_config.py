from pathlib import Path
from typing import Literal

from beartype import beartype
from beartype.typing import Any, Mapping, Sequence
from haxdex_cli.cli_indexers import CLI_INDEXER_TYPES, CLI_RESOURCE_TYPES
from hstd_py_lib.pydantic_utils import ExistingDir, ExistingPath, OutputFile
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from haxdex_core.file_iteration import DirConfig
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseResource,
    BaseResourceConfig,
)
from haxdex_core.utils import get_xdg_cache_dir

_INDEXER_BY_NAME = {cls.asset_name: cls for cls in CLI_INDEXER_TYPES}
_RESOURCE_BY_NAME = {cls.resource_key: cls for cls in CLI_RESOURCE_TYPES}


@beartype
def _validate_plugin_config_map(
    raw: dict[str, Any],
    registry: dict[str, type],
    kind: str,
) -> dict[str, BaseModel]:
    validated: dict[str, BaseModel] = {}
    for name, cfg in raw.items():
        if name not in registry:
            raise ValueError(
                f"Unknown {kind} '{name}', expected names: {sorted(registry.keys())}"
            )

        cls = registry[name]
        config_model = getattr(cls, "config_model", None)
        if not isinstance(config_model, type) or not issubclass(
            config_model, BaseModel
        ):
            raise TypeError(f"{kind.capitalize()} '{name}' has invalid config_model")

        if cfg is None:
            cfg = {}
        if isinstance(cfg, dict):
            validated[name] = config_model.model_validate(cfg)

        elif isinstance(cfg, config_model):
            validated[name] = cfg

        else:
            raise TypeError(
                f"{kind.capitalize()} '{name}' config must be an object, got {type(cfg).__name__}"
            )

    return validated


class IndexPathConfig(BaseModel, extra="forbid"):
    name: str
    root_path: ExistingDir
    paths: list[DirConfig]


class IndexConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    paths: Sequence[IndexPathConfig] = Field(default_factory=list)
    reset: bool = False
    limit_total: int | None = None
    limit_per_path: int | None = None
    max_plan_run_size: int = 256
    media_transcribe_whisper_server: ExistingPath | None = None


class DatabaseConfig(BaseModel, extra="forbid"):
    directory: Path


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logfile: OutputFile | None = None
    logfile_format: Literal["text", "json"] = "text"  # type: ignore
    setup_handlers: bool = True


class IndexServiceConfig(BaseModel, extra="forbid"):
    fuck_off__schema: str | None = Field(alias="$schema", default=None)

    db: DatabaseConfig
    hash_cache: OutputFile = Field(
        description="DB location for the file hash cache",
        default_factory=lambda: get_xdg_cache_dir([]).joinpath(
            "file_hash_cache.sqlite"
        ),
    )

    common_ignore_prefix: list[str] = Field(default_factory=list)

    logging: LoggingConfig = Field(default_factory=LoggingConfig)

    indexer_types: list[type[BaseIndexer]] = Field(
        exclude=True, description="List of all types the indexer service can handle"
    )

    resource_types: list[type[BaseResource]] = Field(
        exclude=True, description="List of all resources the service can create"
    )

    indexer_configs: dict[str, BaseIndexerConfig] = Field(
        default_factory=dict,
        exclude=True,
        description="Configuration objects for a subset of known indexers",
    )
    resource_configs: dict[str, BaseResourceConfig] = Field(
        default_factory=dict,
        exclude=True,
        description="Configuration objects for a subset of known resources",
    )
    perf_trace_file: OutputFile | None = None

    # exactly one of these must be set
    index: IndexConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def _defaults_for_plugin_maps(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        if "indexer_configs" not in data:
            data["indexer_configs"] = {name: {} for name in _INDEXER_BY_NAME}

        if "resource_configs" not in data:
            data["resource_configs"] = {name: {} for name in _RESOURCE_BY_NAME}

        return data

    @field_validator("indexer_configs", mode="before")
    @classmethod
    def _validate_indexers_field(cls, value: Any) -> dict[str, BaseModel]:
        if value is None:
            value = {}

        if not isinstance(value, dict):
            raise TypeError(
                f"Indexers config must be an object, got {type(value).__name__}"
            )

        return _validate_plugin_config_map(
            raw=value,
            registry=_INDEXER_BY_NAME,
            kind="indexer_configs",
        )

    @field_validator("resource_configs", mode="before")
    @classmethod
    def _validate_resources_field(cls, value: Any) -> dict[str, BaseModel]:
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise TypeError(
                f"Resources config must be an object, got {type(value).__name__}"
            )
        return _validate_plugin_config_map(
            raw=value,
            registry=_RESOURCE_BY_NAME,
            kind="resource_configs",
        )

    @model_validator(mode="after")
    def validate_full_config(self) -> "IndexServiceConfig":
        return self

    @classmethod
    def _append_common_ignore_prefix(cls, value: object, prefix: list[str]) -> None:
        if isinstance(value, DirConfig):
            value.ignore = [*prefix, *value.ignore]
            return

        if isinstance(value, BaseModel):
            for field_name in value.__class__.model_fields:
                cls._append_common_ignore_prefix(getattr(value, field_name), prefix)
            return

        if isinstance(value, Mapping):
            for item in value.values():
                cls._append_common_ignore_prefix(item, prefix)
            return

        if isinstance(value, (list, tuple, set)):
            for item in value:
                cls._append_common_ignore_prefix(item, prefix)
