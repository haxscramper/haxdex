from beartype import beartype
from beartype.typing import Any, cast
from haxdex_core.db_utils import IndexerToResultMap
from haxdex_view_tree.columns.file_tree_column import (
    FileTreeColumnSpec,
    FileTreeInitArgs,
    FileTreeNode,
)
from pydantic import BaseModel
from PyQt6.QtCore import QModelIndex, Qt

from haxdex.gui.common.qt_model_roles import CustomModelRole


class FileNameData(BaseModel, extra="forbid"):
    name: str


@beartype
class FileNameColumnSpec(FileTreeColumnSpec):
    column_type = FileNameData
    column_name = "file_name"

    def initColumnData(
        self,
        args: FileTreeInitArgs,
        assets: IndexerToResultMap,
        nested: list[FileTreeNode],
    ) -> BaseModel:
        return FileNameData(name=args.path.name)

    def __init__(self) -> None:
        super().__init__("name")

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        data = cast(FileNameData, self.getColumnData(index))
        assert data is not None, "File name column spec cannot be null"
        match role:
            case Qt.ItemDataRole.DisplayRole | Qt.ItemDataRole.EditRole:
                return data.name

            case CustomModelRole.FullDataRole.value:
                return data

            case (
                CustomModelRole.SortDataRole.value
                | CustomModelRole.FilterDataRole.value
            ):
                return data.name

            case _:
                return None
