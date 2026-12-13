import sys
from pathlib import Path
from typing import Optional

import duckdb
from beartype import beartype
from hstd_py_lib.script_logging import get_custom_traceback_handler
from hstd_py_qt.model.row_adapter_sql import DuckDbRowProvider
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel
from pydantic_settings import (
    BaseSettings,
    CliApp,
    CliPositionalArg,
    CliSubCommand,
    SettingsConfigDict,
)
from PyQt6.QtWidgets import QApplication, QMainWindow, QTableView


def show_provider(model: ProviderTableModel):
    application = QApplication(sys.argv)
    window = QMainWindow()
    window.resize(1280, 720)
    window.show()

    view = QTableView()
    window.setCentralWidget(view)
    view.setModel(model)

    return application.exec()


class _ShowDuckDbTable(BaseModel):
    path: CliPositionalArg[Path]
    table: CliPositionalArg[str | None] = None
    query: Optional[str] = None

    @beartype
    def cli_cmd(self) -> None:
        if self.table is None:
            with duckdb.connect(str(self.path), read_only=True) as connection:
                tables = connection.execute("SHOW TABLES").fetchall()

            available = ", ".join(repr(row[0]) for row in tables) or "(none)"
            raise SystemExit(
                f"Missing TABLE argument for database {str(self.path)!r}. "
                f"Available tables: {available}. "
                "Pass a table name after the database path."
            )

        show_provider(
            ProviderTableModel(
                DuckDbRowProvider(
                    database=self.path,
                    query=self.query if self.query else f"select * from {self.table}",
                )
            )
        )


class _Cli(BaseSettings):
    model_config = SettingsConfigDict(cli_kebab_case=True)

    show_duckdb_table: CliSubCommand[_ShowDuckDbTable]

    @beartype
    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


@beartype
def cli() -> None:
    CliApp.run(_Cli)


if __name__ == "__main__":
    sys.excepthook = get_custom_traceback_handler()
    cli()
