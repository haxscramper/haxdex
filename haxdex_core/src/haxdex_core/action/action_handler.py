from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from beartype import beartype
from beartype.typing import Any, ClassVar, Mapping
from haxdex_core.action.action_db import OperationRow
from haxdex_core.generic_handler import GenericHandler, TypeParam
from haxdex_core.job_runtime import IndexRuntime
from haxdex_core.types import AnyRootedRef
from hstd_py_lib.indent_logging import IndentedConfigInit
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


@beartype
@dataclass
class ActionContext:
    runtime: IndexRuntime

    def as_path(self, ref: AnyRootedRef) -> Path:
        return self.runtime.db.get_path(ref)


class ActionHandler[A: BaseAction, C: ActionHandlerConfig](GenericHandler[A, C]):
    """
    Action handler is a base interface for executing and reverting a single action type.
    The handler declares the action and config types it can process, and the runtime
    uses the auto-tracked registry to build the handler map without importing every handler.
    """

    type_spec = (
        TypeParam(field="action_type", base=BaseAction, label="action"),
        TypeParam(field="config_type", base=ActionHandlerConfig, label="config"),
    )
    type_kind = "action handler"

    action_type: type[A]
    "Runtime access to the target action type, auto-filled"
    config_type: type[C]
    "Runtime access to the handler config type, auto-filled"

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
    def get_key(cls) -> str:
        return cls.action_type.kind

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
