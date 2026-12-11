import enum
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from beartype import beartype
from beartype.typing import Any, Callable, Literal, Optional, Set
from platformdirs import user_cache_dir
from pydantic import (
    BaseModel,
    ConfigDict,
    GetCoreSchemaHandler,
    GetPydanticSchema,
    PlainSerializer,
    WithJsonSchema,
    create_model,
)
from pydantic_core import CoreSchema
from sqlalchemy import URL, Engine, create_engine, inspect
from sqlalchemy.orm import DeclarativeBase


def get_xdg_cache_dir(target: list[str]) -> Path:
    cache_dir = Path(user_cache_dir(appname="hax_haxdex"))
    result = cache_dir.joinpath(*target)
    result.mkdir(parents=True, exist_ok=True)
    return result


@beartype
@dataclass
class FrameInfo:
    filename: str
    line_no: int
    func_name: str
    args: dict[str, Any]
    arg_types: dict[str, str]
    runtime_types: dict[str, str]
    code_line: str


def propagate_logger_level(logger_name: str, level: int):
    logger = logging.getLogger(logger_name)
    logger.setLevel(level)
    logger.propagate = False
    logger.handlers.clear()


def stfu_logs():
    from PyQt6.QtCore import QLoggingCategory

    for logger_name in [
        "openai._base_client",
        "git.cmd",
        "alembic",
        "git.util",
        # toggle this to see database interactions in tests
        "urllib3.connectionpool",
        # openai uses this for connection
        "httpcore.connection",
        # each individual resource actor creation and start
        "pykka",
        # execution of individual steps is printed to stderr?
        "dagster",
        "dagster.builtin",
        "asyncio",
        "PIL.Image",
        "PIL.PngImagePlugin",
        "PIL.TiffImagePlugin",
        "PIL",
        "httpcore.http11",
        "httpx",
        "faker.factory",
        "jax._src",
        "plumbum",
        "parso",
    ]:
        propagate_logger_level(logger_name, logging.CRITICAL + 1)

    QLoggingCategory.setFilterRules(
        "qt.multimedia.ffmpeg.*=false\nqt.multimedia.*=false"
    )


# FIXME: This function is redundant and should be merged with
# the "to_debug_json" from the hstd_py_lib
def dump_with_type(
    obj: Any,
    include_single_underscore_attrs: bool = False,
    include_double_underscore_attrs: bool = False,
    skip_cyclic_data: bool = True,
    override_callback: Optional[Callable] = None,
    with_stable_formatting: bool = True,
) -> Any:
    visited: Set[Any] = set()

    def aux(obj: Any) -> Any:
        if override_callback:
            override_result = override_callback(obj)
            if override_result:
                return override_result

        if isinstance(obj, (int, float, str, bool, type(None))):
            return obj

        elif isinstance(obj, (enum.Enum, enum.IntEnum, enum.StrEnum)):
            return str(obj)

        if skip_cyclic_data and id(obj) in visited:
            if with_stable_formatting:
                return f"cycle {type(obj)}"

            else:
                return f"cycle {type(obj)} {id(obj)}"

        visited.add(id(obj))

        # Handle different data types
        if isinstance(obj, dict):
            result = {}
            for key, value in obj.items():
                result[str(key)] = aux(value)

            return result

        elif isinstance(obj, (list, tuple, set, frozenset)):
            return [aux(item) for item in obj]

        elif callable(obj):
            return f"{obj}"

        else:

            def include_attr(name: str) -> bool:
                has_double = name.startswith("__")
                has_single = name.startswith("_")
                is_regular = not has_single
                return (
                    (has_double and include_double_underscore_attrs)
                    or (
                        not has_double
                        and has_single
                        and include_single_underscore_attrs
                    )
                    or is_regular
                )

            try:
                hasattr(obj, "__dict__")

            except TypeError as e:
                if "Unregistered" in str(e):
                    return str(e)

                else:
                    raise e from None

            if hasattr(obj, "__dict__"):
                result = {}
                for key, value in obj.__dict__.items():
                    if include_attr(key):
                        result[key] = aux(value)
                result["__type__"] = str(type(obj))
                return result

            elif hasattr(obj, "__slots__"):
                result = {}
                for slot_name in obj.__slots__:
                    if include_attr(slot_name):
                        value = getattr(obj, slot_name)
                        result[slot_name] = aux(value)
                result["__type__"] = str(type(obj))
                return result

            elif hasattr(obj, "keys") and hasattr(obj, "__getitem__"):
                keys = obj.keys()
                if all(isinstance(it, str) for it in keys):
                    return {key: aux(obj[key]) for key in keys}

                else:
                    return [[aux(key), aux(obj[key])] for key in keys]

            elif hasattr(obj, "__len__") and hasattr(obj, "__getitem__"):
                return [aux(obj[i]) for i in range(0, len(obj))]

            elif hasattr(obj, "__iter__"):
                return [aux(item) for item in obj]

            elif hasattr(obj, "__str__") or hasattr(obj, "__repr__"):
                return f"{type(obj)} = {obj}"

            elif hasattr(obj, "__int__"):
                return f"{type(obj)} = {int(obj)}"

            else:
                return f"unhandled {type(obj)}"

    return aux(obj)


def dumps_with_type(
    obj: Any,
    include_single_underscore_attrs: bool = False,
    include_double_underscore_attrs: bool = False,
    skip_cyclic_data: bool = True,
    override_callback: Optional[Callable] = None,
    with_stable_formatting: bool = True,
) -> Any:
    return json.dumps(
        dump_with_type(
            obj=obj,
            include_single_underscore_attrs=include_single_underscore_attrs,
            include_double_underscore_attrs=include_double_underscore_attrs,
            skip_cyclic_data=skip_cyclic_data,
            override_callback=override_callback,
            with_stable_formatting=with_stable_formatting,
        ),
        indent=2,
        sort_keys=True,
    )


class ExceptionDump:
    """
    If context body raises an exception, add a full dump of the exception object
    """

    def __enter__(self) -> "ExceptionDump":
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> Literal[False]:
        import json

        if exc_value is not None:
            if not hasattr(exc_value, "__notes__"):
                exc_value.__notes__ = []
            exc_value.__notes__.append(json.dumps(dump_with_type(exc_value), indent=2))

        return False


@beartype
def format_time_delta(dt: datetime, now: datetime) -> str:
    delta = now - dt
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return f"{seconds} seconds ago"

    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} minutes ago"

    hours = minutes // 60
    if hours < 24:
        return f"{hours} hours ago"

    days = hours // 24
    return f"{days} days ago"


@beartype
def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    total = int(seconds)
    hours = total // 3600
    minutes = (total % 3600) // 60
    sec = total % 60
    return f"{hours:02d}:{minutes:02d}:{sec:02d}"


@beartype
def format_timestamp_relative(ts: float | None) -> str:
    if ts is None:
        return "none"

    else:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
        now = datetime.now(tz=dt.tzinfo)
        return f"{dt.isoformat(timespec='seconds')} ({format_time_delta(dt, now)})"


@beartype
def format_size(size: int) -> str:
    if size == 0:
        return "0 B"
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    value = float(size)
    index = 0
    while 1024.0 <= value and index < len(units) - 1:
        value /= 1024.0
        index += 1
    if index == 0:
        return f"{int(value)} {units[index]}"
    return f"{value:.2f} {units[index]}"


def create_cache_engine(cache_path: Path) -> Engine:
    cache_path.parent.mkdir(parents=True, exist_ok=True)

    return create_engine(
        URL.create("sqlite+pysqlite", database=str(cache_path)),
        hide_parameters=True,
    )


def _pydantic_from_orm(
    orm_type: type[DeclarativeBase],
) -> type[BaseModel]:
    fields: dict[str, Any] = {}

    for attribute in inspect(orm_type).column_attrs:
        column = attribute.columns[0]
        annotation = column.type.python_type

        if column.nullable:
            annotation = annotation | None

        fields[attribute.key] = (annotation, ...)

    return create_model(
        f"{orm_type.__name__}Data",
        __config__=ConfigDict(from_attributes=True),
        **fields,
    )


def _orm_schema(
    orm_type: type[DeclarativeBase],
    handler: GetCoreSchemaHandler,
) -> CoreSchema:
    payload = _pydantic_from_orm(orm_type)

    return handler.generate_schema(
        Annotated[
            orm_type,
            PlainSerializer(
                payload.model_validate,
                return_type=payload,
                when_used="json",
            ),
            WithJsonSchema(payload.model_json_schema()),
        ]
    )


type OrmValue[T] = Annotated[T, GetPydanticSchema(_orm_schema)]
"Wrap SQLAlchemy ORM objects when used in the pydantic models"


@beartype
def split_identifier(value: str) -> list[str]:
    """Split camelCase, PascalCase, and snake_case, preserving acronyms."""
    return [
        segment
        for segment in re.split(
            r"_+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])",
            value,
        )
        if segment
    ]


@beartype
def ident_to_upper_snake(value: str) -> str:
    """
    PascalCase -> PASCAL_CASE
    """
    return "_".join(it.upper() for it in split_identifier(value))


@beartype
def sort_types[T: type](values: Iterable[T]) -> list[T]:
    return sorted(values, key=lambda it: it.__qualname__)
