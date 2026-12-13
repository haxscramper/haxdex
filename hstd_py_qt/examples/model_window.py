import json
import sys
from ctypes import ArgumentError
from pathlib import Path
from typing import Optional

import duckdb
import yaml
from beartype import beartype
from beartype.typing import Tuple
from hstd_py_lib.script_logging import get_custom_traceback_handler
from hstd_py_qt.delegates.tags_delegate import TagsCollection
from hstd_py_qt.model.columns.column_scalar import FieldColumn
from hstd_py_qt.model.row_adapter import FieldPath
from hstd_py_qt.model.row_adapter_sql import DuckDbRowProvider, SqlDatabase
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel
from pydantic_settings import (
    BaseSettings,
    CliApp,
    CliSubCommand,
    SettingsConfigDict,
)
from PyQt6.QtWidgets import QApplication, QHeaderView, QMainWindow, QTableView


def show_provider(model: ProviderTableModel):
    application = QApplication(sys.argv)
    window = QMainWindow()
    window.resize(1280, 720)
    window.show()

    view = QTableView()
    window.setCentralWidget(view)
    view.setModel(model)
    model.configureView(view)
    view.horizontalHeader().setSectionResizeMode(
        QHeaderView.ResizeMode.ResizeToContents,
    )
    view.verticalHeader().setSectionResizeMode(
        QHeaderView.ResizeMode.ResizeToContents,
    )

    return application.exec()


supported_overrides = {
    "TagsCollection": TagsCollection,
    "Path": Path,
}


class _ShowDuckDbTable(BaseModel):
    path: Path
    table: str | None = None
    query: Optional[str] = None

    @beartype
    def cli_cmd(self) -> None:
        if self.table is None and self.query is None:
            with duckdb.connect(str(self.path), read_only=True) as connection:
                tables = connection.execute("SHOW TABLES").fetchall()

            available = ", ".join(repr(row[0]) for row in tables) or "(none)"
            raise SystemExit(
                f"Missing TABLE or QUERY argument for database {str(self.path)!r}. "
                f"Available tables: {available}. "
                "Pass a table name after the database path."
            )

        show_provider(
            ProviderTableModel(
                DuckDbRowProvider(
                    databases=[
                        SqlDatabase(
                            path=self.path,
                            name=self.path.stem,
                        )
                    ],
                    query=self.query
                    if self.query
                    else f"select * from {self.path.stem}.{self.table}",
                ),
            ),
        )


class _ShowMultiTableQuery(BaseModel):
    paths: list[Path]
    query: str

    override: list[Tuple[FieldPath, str]]
    "Map the query result type to the column names"
    column_types: dict[str, str]

    @beartype
    def cli_cmd(self) -> None:
        show_provider(
            ProviderTableModel(
                DuckDbRowProvider(
                    databases=[
                        SqlDatabase(path=path, name=path.stem) for path in self.paths
                    ],
                    query=self.query,
                    schema_overrides={
                        k: supported_overrides[v] for k, v in self.column_types.items()
                    },
                ),
                overrides={
                    key: FieldColumn.get_type_map()[value]
                    for key, value in self.override
                },
            )
        )


class _Cli(BaseSettings):
    model_config = SettingsConfigDict(cli_kebab_case=True)

    show_duckdb_table: CliSubCommand[_ShowDuckDbTable]
    show_multi_query: CliSubCommand[_ShowMultiTableQuery]

    @beartype
    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


@beartype
def cli() -> None:
    arguments = sys.argv[1:]

    if arguments and (conf_file := Path(arguments[0])) and conf_file.is_file():
        config_path = Path(arguments.pop(0))
        match conf_file.suffix:
            case ".json":
                settings = json.loads(config_path.read_text())

            case ".yaml":
                settings = yaml.safe_load(config_path.read_text())

            case _:
                raise ArgumentError(f"Unexected input config {config_path!r}")

    else:
        settings = {}

    CliApp.run(_Cli, cli_args=arguments, **settings)


if __name__ == "__main__":
    sys.excepthook = get_custom_traceback_handler()
    cli()
