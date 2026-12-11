from __future__ import annotations

import json
from datetime import UTC, datetime

from beartype import beartype
from beartype.typing import Iterable, Optional, Sequence
from haxdex_core.action.action_cfg import ActionExecutionConfig
from haxdex_core.action.action_db import OperationRow
from haxdex_core.action.action_handler import ActionContext, ActionHandler, BaseAction
from haxdex_core.action.action_move_file_verify import verify_move_file_actions
from haxdex_core.utils import dump_with_type, ident_to_upper_snake
from hstd_py_lib.indent_logging import read_logging_config
from hstd_py_lib.pydantic_utils import model_from_json_data, model_to_json_data
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

_PENDING_STR = "pending"
_DONE_STR = "done"


@beartype
def _now() -> datetime:
    return datetime.now(UTC)


@beartype
class ActionExecutor:
    def __init__(self, ctx: ActionContext, config: ActionExecutionConfig) -> None:
        self.config = config
        # TODO: Connection to external databases should be
        # done through a helper function, using duck db connector
        # instead of having to manually write the sqlite every time.
        self.engine = create_engine(
            f"sqlite+pysqlite:///{self.config.sqlite_path}", future=True
        )
        self.ctx = ctx

        self.config.output_directory.mkdir(parents=True, exist_ok=True)
        self.handlers: dict[str, ActionHandler] = {
            kind: handler_type(
                ctx=ctx,
                config=handler_type.get_config_type().model_validate(
                    self.config, from_attributes=True
                ),
                log_config=read_logging_config(
                    ident_to_upper_snake(handler_type.get_name()),
                    log_file=self.config.output_directory.joinpath(
                        f"{handler_type.get_name()}.log"
                    ),
                ),
            )
            for kind, handler_type in ActionHandler.get_type_map().items()
        }

    def init_db(self) -> None:
        from haxdex_core.action.action_db import Base

        Base.metadata.create_all(self.engine)

    def verify_actions_consistency(self, actions: Iterable[BaseAction]) -> None:
        action_list = list(actions)

        for action in action_list:
            kind = action.kind
            if kind not in self.handlers:
                raise ValueError(
                    f"Unsupported action kind: {kind!r}, supported {sorted(self.handlers.keys())}. "
                    "Check if the class is imported and is not an abstract class."
                )

            self.handlers[kind].verify_consistency_single(action)

        verify_move_file_actions(self.ctx, action_list)

    def register_actions(self, actions: Sequence[BaseAction]) -> None:
        self.verify_actions_consistency(actions)

        # Deduplicate incoming actions by hash and ensure type consistency in-batch.
        incoming_by_hash: dict[str, tuple[BaseAction, str, str]] = {}
        for action in actions:
            kind = action.kind
            execution_hash = self.handlers[kind].get_hash(action)

            existing_in_batch = incoming_by_hash.get(execution_hash)
            if existing_in_batch is not None:
                _, existing_kind, _ = existing_in_batch
                if existing_kind != action.kind:
                    raise ValueError(
                        f"Conflicting action types for hash '{execution_hash}': "
                        f"'{existing_kind}' vs '{action.kind}'"
                    )
                continue

            incoming_by_hash[execution_hash] = (action, action.kind, kind)

        if not incoming_by_hash:
            return

        with Session(self.engine) as session:
            existing_rows = session.execute(
                select(OperationRow.execution_hash, OperationRow.kind).where(
                    OperationRow.execution_hash.in_(list(incoming_by_hash.keys()))
                )
            ).all()
            existing_by_hash = {row.execution_hash: row.kind for row in existing_rows}

            for execution_hash, existing_kind in existing_by_hash.items():
                _, incoming_kind, _ = incoming_by_hash[execution_hash]
                if existing_kind != incoming_kind:
                    raise ValueError(
                        f"Hash '{execution_hash}' already exists with kind '{existing_kind}', "
                        f"cannot register action of kind '{incoming_kind}'"
                    )

            for execution_hash, (action, action_kind, kind) in incoming_by_hash.items():
                if execution_hash in existing_by_hash:
                    continue

                session.add(
                    OperationRow(
                        kind=kind,
                        action_data=model_to_json_data(action),
                        status=_PENDING_STR,
                        execution_hash=execution_hash,
                        started_at=None,
                        finished_at=None,
                    )
                )

            session.commit()

    def _load_action(self, row: OperationRow) -> BaseAction:
        result = model_from_json_data(
            row.action_data, self.handlers[row.kind].action_type
        )
        assert (
            isinstance(result, BaseAction)
            and type(result) is not BaseAction
            and type(result) is not BaseModel
        ), "type {}\n{}".format(
            type(result), json.dumps(dump_with_type(result), indent=2)
        )

        return result

    def load_all_actions(self) -> list[BaseAction]:
        result = list()
        with Session(self.engine) as session:
            for row in session.scalars(select(OperationRow)):
                result.append(self._load_action(row))

        return result

    def execute_pending(self, max_operations: Optional[int] = None) -> int:
        """
        Execute all pending operations or untill max count
        """
        self.config.trash_root.mkdir(parents=True, exist_ok=True)
        executed = 0
        with Session(self.engine) as session:
            rows = list(
                session.scalars(
                    # The table of actions intentionally acts as a queue
                    # right now parallel execution is not supported.
                    select(OperationRow)
                    .where(OperationRow.status == _PENDING_STR)
                    .order_by(OperationRow.id.asc())
                )
            )
            for row in rows:
                if max_operations is not None and max_operations <= executed:
                    break
                action = self._load_action(row)
                if self.config.dry_run:
                    # Try-catch might throw, but there is no wrapper
                    # code around this, deliberately.
                    self.handlers[row.kind].do_action(row, action)

                else:
                    row.started_at = _now()
                    session.commit()

                    try:
                        self.handlers[row.kind].do_action(row, action)
                        row.status = _DONE_STR
                        row.finished_at = _now()
                    except Exception as e:
                        logger.error(str(e))
                        logger.error(f"Could not execute action {action}")

                    finally:
                        session.commit()

                executed += 1
        return executed

    def revert_done(self) -> int:
        reverted = 0
        with Session(self.engine) as session:
            rows = list(
                session.scalars(
                    select(OperationRow)
                    .where(OperationRow.status == _DONE_STR)
                    .order_by(OperationRow.id.desc())
                )
            )
            for row in rows:
                action = self._load_action(row)

                if self.config.dry_run:
                    self.handlers[row.kind].undo_action(row, action)
                else:
                    self.handlers[row.kind].undo_action(row, action)
                    row.status = _PENDING_STR
                    row.started_at = None
                    row.finished_at = None
                    session.commit()

                reverted += 1
        return reverted
