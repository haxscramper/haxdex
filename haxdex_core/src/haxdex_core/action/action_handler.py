from __future__ import annotations

import hashlib
import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from types import get_original_bases
from typing import get_args, get_origin

from beartype import beartype
from beartype.typing import Any, ClassVar, Mapping, cast
from haxdex_core.action.action_db import OperationRow
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.types import AnyRootedRef
from hstd_py_lib.indent_logging import IndentedConfigInit, IndentLogger
from hstd_py_lib.pydantic_utils import FrozenModel
from pydantic import BaseModel, model_validator
from pydantic_core import PydanticCustomError


class BaseAction(FrozenModel):
    message: str | None = None
    kind: ClassVar[str]

    # TODO: Remove the kind field for the action handler, instead the
    # conversion handler should define the automatic registry to
    # handle the de-serialization of the stored types.
    @model_validator(mode="before")
    @classmethod
    def _check_and_strip_kind(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data

        data = dict(data)  # avoid mutating input
        incoming = data.pop("kind", None)

        if incoming is None:
            return data

        if incoming != cls.kind:
            raise PydanticCustomError(
                "kind_mismatch",
                f"Invalid `kind` for {cls.__name__}: expected {cls.kind!r}, got {incoming!r}",
            )

        return data


class ActionHandlerConfig(BaseModel, extra="forbid"):
    pass


def _build_type_map(types: tuple[type, ...], kind: str) -> dict[str, type]:
    result: dict[str, type] = {}

    for item in types:
        name = item.action_type.kind
        existing = result.get(name)
        if existing is not None:
            raise ValueError(
                f"Duplicate {kind} name {name!r}: "
                f"{existing.__module__}.{existing.__qualname__} and "
                f"{item.__module__}.{item.__qualname__}"
            )

        result[name] = item

    return result


@beartype
@dataclass
class ActionContext:
    runtime: IndexRuntime

    def as_path(self, ref: AnyRootedRef) -> Path:
        return self.runtime.db.get_path(ref)


class ActionHandler[A: BaseAction, C: ActionHandlerConfig](ABC, IndentLogger):
    """
    Action handler is a base interface for executing and reverting a single action type.
    The handler declares the action and config types it can process, and the runtime
    uses the auto-tracked registry to build the handler map without importing every handler.
    """

    action_type: type[A]
    "Runtime access to the target action type, auto-filled"
    config_type: type[C]
    "Runtime access to the handler config type, auto-filled"

    _registry: ClassVar[list[type[ActionHandler]]] = []

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()

        for base in get_original_bases(cls):
            if get_origin(base) is ActionHandler:
                action_type, config_type = get_args(base)

                if not isinstance(action_type, type) or not issubclass(
                    action_type, BaseAction
                ):
                    raise TypeError(
                        f"{cls.__qualname__}: action parameter {action_type!r} "
                        "must be a concrete subclass of BaseAction"
                    )

                if not isinstance(config_type, type) or not issubclass(
                    config_type, ActionHandlerConfig
                ):
                    raise TypeError(
                        f"{cls.__qualname__}: config parameter {config_type!r} "
                        "must be a concrete subclass of ActionHandlerConfig"
                    )

                cls.action_type = cast(type[A], action_type)
                cls.config_type = cast(type[C], config_type)
                break
        else:
            raise TypeError(
                f"{cls.__qualname__}: expected a parameterized base "
                "ActionHandler[ConcreteAction, ConcreteConfig]"
            )

        ActionHandler._registry.append(cls)

    def __init__(
        self,
        ctx: ActionContext,
        config: C,
        # TODO: Logging configuration for the individual handlers must be done with the
        # action handler configuration in some way.
        log_config: IndentedConfigInit,
    ) -> None:
        super().__init__(log_config=log_config)
        self.ctx = ctx
        config_type = self.get_config_type()
        if not isinstance(config, config_type):
            raise TypeError(
                f"Action handler {self.get_name()!r} requires config of type "
                f"{config_type.__qualname__}, got {type(config).__qualname__}"
            )

        self.config = config

    @classmethod
    def get_name(cls) -> str:
        return cls.__name__

    @classmethod
    def get_types(cls) -> tuple[type[ActionHandler], ...]:
        "Get full list of action handlers derived from the base handler; auto-tracked"
        return tuple(
            handler_type
            for handler_type in ActionHandler._registry
            if not inspect.isabstract(handler_type)
        )

    @classmethod
    def get_type_map(cls) -> dict[str, type[ActionHandler]]:
        return _build_type_map(cls.get_types(), "action handler")

    @classmethod
    def get_action_type(cls) -> type[A]:
        return cls.action_type

    @classmethod
    def get_config_type(cls) -> type[C]:
        return cls.config_type

    @abstractmethod
    def do_action(self, row: OperationRow, action: A) -> None:
        raise NotImplementedError

    @abstractmethod
    def undo_action(self, row: OperationRow, action: A) -> None:
        raise NotImplementedError

    def get_hash(self, action: A) -> str:
        return hashlib.sha256(action.model_dump_json().encode("utf-8")).hexdigest()

    @abstractmethod
    def verify_consistency_single(self, action: A) -> None:
        raise NotImplementedError

    def as_path(self, path: AnyRootedRef) -> Path:
        return self.ctx.as_path(path)


class ActionResult(ABC):
    @abstractmethod
    def getResultPaths(self) -> list[Path]:
        raise NotImplementedError
