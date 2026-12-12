from __future__ import annotations

import inspect
from abc import ABC
from dataclasses import dataclass
from types import get_original_bases
from typing import Self, TypeVar, get_args, get_origin

from beartype import beartype
from beartype.typing import ClassVar
from hstd_py_lib.indent_logging import IndentLogger


@beartype
@dataclass(frozen=True)
class TypeParam:
    """
    Description of a single type parameter declared by a handler base class.
    """

    field: str
    "Attribute name on the handler class that receives the resolved type"
    base: type
    "Expected base class for the resolved type"
    label: str
    "Human-readable parameter name used in error messages"


def _find_parameterized_base(cls: type) -> object | None:
    for base in get_original_bases(cls):
        origin = get_origin(base)
        if isinstance(origin, type) and issubclass(origin, GenericHandler):
            return base

    return None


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


class GenericHandler[*Ts](ABC, IndentLogger):
    """
    Base class for plugin-style handlers that declare a fixed set of type parameters.
    Subclasses describe the parameters with `type_spec`; the base resolves the
    parameterized base arguments, validates them, stores them, and tracks the registry.
    """

    type_spec: ClassVar[tuple[TypeParam, ...]] = ()
    "Ordered description of the type parameters declared by the concrete base"
    type_kind: ClassVar[str] = "handler"
    "Human-readable handler kind used in error messages"

    _registry: ClassVar[list[type[GenericHandler]]] = []
    _handler_root: ClassVar[type[GenericHandler] | None] = None

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()

        spec = cls.type_spec
        if not spec:
            raise TypeError(
                f"{cls.__qualname__}: missing type_spec; declare the type "
                "parameters on the intermediate base class"
            )

        parameterized_base = _find_parameterized_base(cls)
        if parameterized_base is None:
            expected = ", ".join(param.label for param in spec)
            raise TypeError(
                f"{cls.__qualname__}: expected a parameterized base "
                f"{cls.__name__}[{expected}]"
            )

        args = get_args(parameterized_base)
        if len(args) != len(spec):
            expected = ", ".join(param.label for param in spec)
            raise TypeError(
                f"{cls.__qualname__}: expected {len(spec)} type parameters "
                f"({expected}), got {len(args)}"
            )

        if any(isinstance(arg, TypeVar) for arg in args):
            cls._handler_root = cls
            cls._registry = []
            return

        for param, arg in zip(spec, args):
            if not isinstance(arg, type) or not issubclass(arg, param.base):
                raise TypeError(
                    f"{cls.__qualname__}: {param.label} parameter {arg!r} "
                    "must be a concrete subclass of "
                    f"{param.base.__module__}.{param.base.__qualname__}"
                )

            setattr(cls, param.field, arg)

        root = cls._handler_root
        if root is None:
            raise TypeError(
                f"{cls.__qualname__}: no handler root; the intermediate base "
                "must declare type_spec"
            )

        root._registry.append(cls)

    @classmethod
    def get_name(cls) -> str:
        return cls.__name__

    @classmethod
    def get_key(cls) -> str:
        "Key used to register the handler in the type map"
        return cls.__name__

    @classmethod
    def get_types(cls) -> tuple[type[Self], ...]:
        "Get full list of concrete handlers derived from the intermediate base"
        root = cls._handler_root
        if root is None:
            raise TypeError(
                f"{cls.__qualname__}: no handler root; call get_types on a "
                "concrete intermediate base"
            )

        return tuple(
            handler_type
            for handler_type in root._registry
            if not inspect.isabstract(handler_type)
        )

    @classmethod
    def get_type_map(cls) -> dict[str, type[Self]]:
        return _build_type_map(cls.get_types(), cls.type_kind)
