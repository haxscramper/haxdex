from pathlib import Path

from beartype import beartype
from beartype.typing import Any, Mapping, Sequence
from hstd_py_lib.pydantic_utils import ExistingDir, ExistingPath, OutputDir, OutputFile
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    GetJsonSchemaHandler,
    TypeAdapter,
    field_validator,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from haxdex_core.file_iteration import DirConfig
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseIndexerTypeModel,
    BaseResource,
    BaseResourceConfig,
)
from haxdex_core.utils import get_xdg_cache_dir


@beartype
def _resolve_plugin_type(
    key: Any,
    registry: dict[str, type],
    kind: str,
) -> type:
    if isinstance(key, str):
        plugin_type = registry.get(key)
        if plugin_type is None:
            raise ValueError(
                f"Unknown {kind} '{key}', expected names: {sorted(registry.keys())}"
            )

        return plugin_type

    if isinstance(key, type):
        if key not in registry.values():
            known = sorted(
                f"{item.__module__}.{item.__qualname__}" for item in registry.values()
            )
            raise ValueError(
                f"Unknown {kind} type {key.__module__}.{key.__qualname__}, "
                f"expected one of: {known}"
            )

        return key

    raise TypeError(
        f"{kind.capitalize()} key must be a name or a type, got {type(key).__name__}"
    )


@beartype
def _validate_plugin_config_map(
    raw: dict[Any, Any],
    registry: dict[str, type],
    kind: str,
) -> dict[type, BaseModel]:
    validated: dict[type, BaseModel] = {}
    for key, cfg in raw.items():
        cls = _resolve_plugin_type(key=key, registry=registry, kind=kind)
        config_type = getattr(cls, "config_type", None)
        if not isinstance(config_type, type) or not issubclass(config_type, BaseModel):
            raise TypeError(
                f"{kind.capitalize()} '{cls.get_name()}' has invalid config_type, "
                f"got {config_type}, but expected to be a pydantic-derived type"
            )

        if cfg is None:
            cfg = {}
        if isinstance(cfg, dict):
            validated[cls] = config_type.model_validate(cfg)

        elif isinstance(cfg, config_type):
            validated[cls] = cfg

        else:
            raise TypeError(
                f"{kind.capitalize()} '{cls.get_name()}' config must be an object, "
                f"got {type(cfg).__name__}"
            )

    return validated


class IndexPathConfig(BaseModel, extra="forbid"):
    """
    Configuration for the individual indexing root. Index config can define multiple
    roots and each root can have sub-directories under it. More fine-grained filtering
    can be done on the level of the `BaseIndexerConfig.ignore_spec`, but it would only
    allow removing unwanted files, not adding the files to the overall index.
    """

    name: str
    root_path: ExistingDir
    paths: list[DirConfig]


class IndexConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    paths: Sequence[IndexPathConfig] = Field(default_factory=list)
    reset: bool = False
    limit_total: int | None = None
    "Total cap on how many files the indexing run should complete"
    limit_per_path: int | None = None
    "Cap on the number of files indexed per one item of IndexPathConfig.paths"
    max_plan_run_size: int = 256
    "Maximum file count per one plan iteration, this controls the size of the batching"
    # TODO: Move to the whisper transcribe configuration when available.
    media_transcribe_whisper_server: ExistingPath | None = None


class DatabaseConfig(BaseModel, extra="forbid"):
    directory: Path


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    log_dir: OutputDir | None = None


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

    indexer_types: list[BaseIndexerTypeModel] = Field(
        default_factory=lambda: list(BaseIndexer.get_types()),
        exclude=True,
        description="List of all types the indexer service can handle",
    )

    resource_types: list[type[BaseResource]] = Field(
        default_factory=lambda: list(BaseResource.get_types()),
        exclude=True,
        description="List of all resources the service can create",
    )

    indexer_configs: dict[BaseIndexerTypeModel, BaseIndexerConfig] = Field(
        default_factory=dict,
        exclude=True,
        description="Configuration objects for a subset of known indexers",
    )

    resource_configs: dict[type[BaseResource], BaseResourceConfig] = Field(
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
            data["indexer_configs"] = {
                indexer_type: {} for indexer_type in BaseIndexer.get_types()
            }

        if "resource_configs" not in data:
            data["resource_configs"] = {
                resource_type: {} for resource_type in BaseResource.get_types()
            }

        return data

    @field_validator("indexer_configs", mode="before")
    @classmethod
    def _validate_indexers_field(cls, value: Any) -> dict[type[BaseIndexer], BaseModel]:
        if value is None:
            value = {}

        if not isinstance(value, dict):
            raise TypeError(
                f"Indexers config must be an object, got {type(value).__name__}"
            )

        return _validate_plugin_config_map(
            raw=value,
            registry=BaseIndexer.get_type_map(),
            kind="indexer_configs",
        )

    @field_validator("resource_configs", mode="before")
    @classmethod
    def _validate_resources_field(
        cls, value: Any
    ) -> dict[type[BaseResource], BaseModel]:
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise TypeError(
                f"Resources config must be an object, got {type(value).__name__}"
            )
        return _validate_plugin_config_map(
            raw=value,
            registry=BaseResource.get_type_map(),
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

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        core_schema: CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        schema = handler.resolve_ref_schema(
            super().__get_pydantic_json_schema__(core_schema, handler)
        )

        if handler.mode == "validation":
            for field_name, plugins in (
                ("indexer_configs", BaseIndexer.get_types()),
                ("resource_configs", BaseResource.get_types()),
            ):
                field_schema = schema["properties"][field_name]
                field_schema.pop("propertyNames", None)
                field_schema["additionalProperties"] = False
                field_schema["properties"] = {
                    plugin.get_name(): handler(
                        TypeAdapter(plugin.get_config_type()).core_schema
                    )
                    for plugin in plugins
                }

        return schema
