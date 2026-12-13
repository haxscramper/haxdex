from __future__ import annotations

import inspect
from abc import ABC
from dataclasses import dataclass
from pathlib import Path
from types import get_original_bases

from beartype import beartype
from beartype.typing import ClassVar, Self, TypeVar, get_args, get_origin
from hstd_py_lib.indent_logging import IndentLogger, LoggingConfig, read_logging_config

from haxdex_core.utils import ident_to_upper_snake


@beartype
@dataclass(frozen=True)
class TypeParam:
    """Description of a single type parameter declared by a handler base class."""

    field: str
    "Attribute name on the handler class that receives the resolved type"

    base: type
    "Expected base class for the resolved type"


def _build_type_map(types: tuple[type, ...], kind: str) -> dict[str, type]:
    result: dict[str, type] = {}

    for item in types:
        name = item.get_key()
        existing = result.get(name)
        if existing is not None:
            raise ValueError(
                f"Duplicate {kind} name {name!r}: "
                f"{existing.__module__}.{existing.__qualname__} and "
                f"{item.__module__}.{item.__qualname__}"
            )

        result[name] = item

    return result


class SubtypeTracker(ABC):
    """Track subclasses in independent registries declared with track_root=True."""

    _registry: ClassVar[list[type[SubtypeTracker]]] = []
    "Registered subclasses belonging to the registry root"

    _handler_root: ClassVar[type[SubtypeTracker] | None] = None
    "Registry root inherited by subclasses unless they declare their own root"

    def __init_subclass__(cls, *, track_root: bool = False) -> None:
        """Create an independent registry or register with the inherited root."""
        super().__init_subclass__()

        if track_root:
            cls._handler_root = cls
            cls._registry = []
        elif cls._handler_root is not None:
            cls._handler_root._registry.append(cls)

    @classmethod
    def get_key(cls) -> str:
        """Key used to register the subtype in the type map."""
        return cls.__name__

    @classmethod
    def get_types(cls) -> tuple[type[Self], ...]:
        """Get concrete subtypes registered with this class's registry root."""
        root = cls._handler_root
        if root is None:
            raise TypeError(
                f"{cls.__qualname__}: no subtype registry root; declare "
                "track_root=True on the base class whose subtypes should be tracked"
            )

        return tuple(  # type: ignore
            subtype for subtype in root._registry if not inspect.isabstract(subtype)
        )

    @classmethod
    def get_type_map(cls) -> dict[str, type[Self]]:
        """Map registered concrete subtype keys to their classes."""
        root = cls._handler_root
        if root is None:
            raise TypeError(
                f"{cls.__qualname__}: no subtype registry root; declare "
                "track_root=True on the base class whose subtypes should be tracked"
            )

        return _build_type_map(cls.get_types(), root.__name__)


class GenericHandler[*Ts](SubtypeTracker, IndentLogger):
    """Resolve and validate handler type parameters, with logging and subtype tracking.
    Each intermediate generic base owns an independent subtype registry.
    """

    type_spec: ClassVar[tuple[TypeParam, ...]] = ()
    "Ordered description of the type parameters declared by the concrete base"

    def __init_subclass__(cls) -> None:
        """Resolve concrete parameters or establish an intermediate registry root."""
        spec = cls.type_spec
        if not spec:
            raise TypeError(
                f"{cls.__qualname__}: missing type_spec; declare the type "
                "parameters on the intermediate base class"
            )

        args: tuple[object, ...] = ()
        for base in get_original_bases(cls):
            origin = get_origin(base)
            if isinstance(origin, type) and issubclass(origin, GenericHandler):
                args = get_args(base)
                break

        if len(args) != len(spec):
            expected = ", ".join(param.field for param in spec)
            raise TypeError(
                f"{cls.__qualname__}: expected {len(spec)} type parameters "
                f"({expected}), got {len(args)}"
            )

        if any(isinstance(arg, TypeVar) for arg in args):
            super().__init_subclass__(track_root=True)
            return

        for param, arg in zip(spec, args):
            if not isinstance(arg, type) or not issubclass(arg, param.base):
                raise TypeError(
                    f"{cls.__qualname__}: {param.field} parameter {arg!r} "
                    "must be a concrete subclass of "
                    f"{param.base.__module__}.{param.base.__qualname__}"
                )

            setattr(cls, param.field, arg)

        if cls._handler_root is None:
            raise TypeError(
                f"{cls.__qualname__}: no handler root; declare an intermediate "
                "generic base with type_spec before defining concrete handlers"
            )

        super().__init_subclass__()

    @classmethod
    def get_name(cls) -> str:
        """Name used to identify the handler in logging configuration."""
        return cls.__name__

    @classmethod
    def get_log_config(cls, log_dir: Path, log_prefix: str = "") -> LoggingConfig:
        """Load handler logging configuration and create its log directory."""
        log_dir.mkdir(parents=True, exist_ok=True)
        return read_logging_config(
            ident_to_upper_snake(cls.get_name()),
            log_file=log_dir.joinpath(f"{log_prefix}{cls.get_name()}.log"),
        )
