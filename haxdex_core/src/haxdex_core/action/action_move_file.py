import shutil

from beartype import beartype
from beartype.typing import ClassVar
from haxdex_core.action.action_db import OperationRow
from haxdex_core.action.action_handler import (
    ActionContext,
    ActionHandler,
    ActionHandlerConfig,
    BaseAction,
)
from haxdex_core.types import FilePathRef
from hstd_py_lib.indent_logging import IndentedConfigInit
from loguru import logger


class MoveAction(BaseAction):
    kind: ClassVar[str] = "move"
    source_file: FilePathRef
    target_file: FilePathRef


class MoveActionHandlerConfig(ActionHandlerConfig):
    dry_run: bool


class MoveActionHandler(ActionHandler[MoveAction]):
    config_type = MoveActionHandlerConfig

    @beartype
    def __init__(
        self,
        ctx: ActionContext,
        config: MoveActionHandlerConfig,
        log_config: IndentedConfigInit,
    ) -> None:
        super().__init__(ctx=ctx, config=config, log_config=log_config)
        # FIXME: Instead of assigning the config field here, just ensure the base
        # class will set the config object properly, and address the dry run as
        # "self.config.dry_run"
        self.dry_run = config.dry_run

    @beartype
    def do_action(self, row: OperationRow, action: MoveAction) -> None:
        _ = row
        dest = self.as_path(action.target_file)
        src = self.as_path(action.source_file)

        logger.info(f"do action for file move: executing move({src} -> {dest}")

        if self.dry_run:
            return

        shutil.move(str(src), str(dest))

    @beartype
    def undo_action(self, row: OperationRow, action: MoveAction) -> None:
        _ = row
        dest = self.as_path(action.source_file)
        src = self.as_path(action.target_file)

        logger.info(f"Undo action for file move: executing move({src} -> {dest})")
        if self.dry_run:
            return

        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(src, dest)

    @beartype
    def verify_consistency_single(self, action: MoveAction) -> None:
        dest = self.as_path(action.target_file)
        src = self.as_path(action.source_file)

        if not src.exists():
            raise ValueError(f"Move source path does not exist: {src}")

        if src == dest:
            raise ValueError(f"Move source and destination must differ: {src}")
