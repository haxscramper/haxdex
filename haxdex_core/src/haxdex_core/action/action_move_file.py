import shutil
from pathlib import Path

from beartype import beartype
from beartype.typing import ClassVar
from haxdex_core.action.action_db import OperationRow
from haxdex_core.action.action_handler import (
    ActionContext,
    ActionHandler,
    ActionHandlerConfig,
    BaseAction,
)
from loguru import logger


class MoveAction(BaseAction):
    kind: ClassVar[str] = "move"
    dest: str


class MoveActionHandlerConfig(ActionHandlerConfig):
    dry_run: bool


class MoveActionHandler(ActionHandler[MoveAction]):
    config_type = MoveActionHandlerConfig

    @beartype
    def __init__(self, ctx: ActionContext, config: MoveActionHandlerConfig) -> None:
        super().__init__(ctx=ctx, config=config)
        self.dry_run = config.dry_run

    @beartype
    def do_action(self, row: OperationRow, action: MoveAction) -> None:
        _ = row
        dest = action.dest
        src = self.ctx.as_path(action.file)

        logger.info(f"do action for file move: executing move({src} -> {dest}")

        if self.dry_run:
            return

        shutil.move(str(src), str(dest))

    @beartype
    def undo_action(self, row: OperationRow, action: MoveAction) -> None:
        _ = row
        dest = self.ctx.as_path(action.file)
        src = Path(action.dest)

        logger.info(f"Undo action for file move: executing move({src} -> {dest})")
        if self.dry_run:
            return

        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))

    @beartype
    def verify_consistency_single(self, action: MoveAction) -> None:
        dest = action.dest
        src = self.ctx.as_path(action.file)

        if not Path(src).exists():
            raise ValueError(f"Move source path does not exist: {src}")

        if Path(src) == Path(dest):
            raise ValueError(f"Move source and destination must differ: {src}")
