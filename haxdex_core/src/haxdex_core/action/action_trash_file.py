import os
import shutil
from pathlib import Path

from beartype import beartype
from beartype.typing import ClassVar, override
from haxdex_core.action.action_db import OperationRow
from haxdex_core.action.action_handler import (
    ActionContext,
    ActionHandler,
    ActionHandlerConfig,
    BaseAction,
)
from haxdex_core.types import FilePathRef
from hstd_py_lib.indent_logging import IndentedConfigInit
from hstd_py_lib.pydantic_utils import model_update
from loguru import logger


class TrashAction(BaseAction):
    kind: ClassVar[str] = "trash"
    original_file: FilePathRef


class TrashActionHandlerConfig(ActionHandlerConfig):
    trash_root: Path
    dry_run: bool


def validate_output_path(dest: Path) -> None:
    parent = dest.parent

    if not parent.exists():
        raise FileNotFoundError(parent)

    if not parent.is_dir():
        raise NotADirectoryError(parent)

    fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    os.unlink(dest)


@beartype
class TrashActionHandler(ActionHandler[TrashAction]):
    config_type = TrashActionHandlerConfig

    def __init__(
        self,
        ctx: ActionContext,
        config: TrashActionHandlerConfig,
        log_config: IndentedConfigInit,
    ) -> None:
        super().__init__(ctx=ctx, config=config, log_config=log_config)
        self.trash_root = ctx.runtime.db.add_root(
            f"{self.get_name()}_root", config.trash_root
        )
        self.dry_run = config.dry_run

    def _get_deleted_ref(self, action: TrashAction) -> FilePathRef:
        return model_update(action.original_file, root=self.trash_root)

    def _get_source_ref(self, action: TrashAction) -> FilePathRef:
        return action.original_file

    def get_dest_forward(self, action: TrashAction) -> Path:
        """
        Get path of the location the deleted file will be moved to -- including the auto
        incrementl of the number suffix.
        """
        base = self.as_path(self._get_deleted_ref(action))

        if not base.exists():
            return base

        idx = 1
        while True:
            candidate = base.with_name(f"{base.name}.{idx}")
            if not candidate.exists():
                return candidate
            idx += 1

    def get_dest_undo(self, action: TrashAction) -> Path:
        """
        Get reverted location of the file to move to.
        """
        base = self.as_path(self._get_deleted_ref(action))
        parent = base.parent

        if not parent.exists():
            raise FileNotFoundError(f"No trash entry found for {action.original_file}")

        prefix = f"{base.name}."
        best_idx = -1
        best_path: Path | None = None

        if base.exists():
            best_idx = 0
            best_path = base

        for p in parent.iterdir():
            if not p.name.startswith(prefix):
                continue
            suffix = p.name[len(prefix) :]
            if not suffix.isdigit():
                continue
            idx = int(suffix)
            if idx > best_idx:
                best_idx = idx
                best_path = p

        if best_path is None:
            raise FileNotFoundError(f"No trash entry found for {action.original_file}")

        return best_path

    @beartype
    def do_action(self, row: OperationRow, action: TrashAction) -> None:
        src = self.as_path(self._get_source_ref(action))
        dest = self.get_dest_forward(action).absolute()

        logger.debug(f"do trash: executing move('{src}' -> '{dest}')")

        if self.dry_run:
            return

        validate_output_path(dest)
        shutil.move(str(src), str(dest))

    @override
    def undo_action(self, row: OperationRow, action: TrashAction) -> None:
        restore_dest = self.as_path(self._get_source_ref(action))
        trash_src = self.get_dest_undo(action).absolute()

        logger.debug(f"undo trash: executing move('{trash_src}' -> '{restore_dest}')")

        if self.dry_run:
            return

        restore_dest.parent.mkdir(parents=True, exist_ok=True)
        validate_output_path(restore_dest)
        shutil.move(str(trash_src), str(restore_dest))

    def verify_consistency_single(self, action: TrashAction) -> None:
        src = self.as_path(self._get_source_ref(action))

        if src == self.as_path(self.trash_root):
            raise ValueError(f"Trash source cannot be trash root: {src}")

        do_dest = self.get_dest_forward(action).absolute()
        validate_output_path(do_dest)
