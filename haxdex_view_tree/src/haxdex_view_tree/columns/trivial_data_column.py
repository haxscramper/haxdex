from beartype import beartype
from beartype.typing import Any, cast
from haxdex_core.db_utils import IndexerToResultMap
from haxdex_core.job_types import BaseIndexerTypeModel
from haxdex_view_tree.columns.file_tree_column import (
    FileTreeColumnSpec,
    FileTreeInitArgs,
    FileTreeNode,
)
from pydantic import BaseModel
from PyQt6.QtCore import QModelIndex, Qt

from haxdex.gui.common.qt_model_roles import CustomModelRole


class TrivialEntryData(BaseModel, extra="forbid"):
    is_directory: bool
    assets: list[BaseIndexerTypeModel]
    root: str
    root_relative: str
    # hash: Optional[str]


@beartype
class TrivialDataColumnSpec(FileTreeColumnSpec):
    column_type = TrivialEntryData
    column_name = "trivial_data"

    def initColumnData(
        self,
        args: FileTreeInitArgs,
        assets: IndexerToResultMap,
        nested: list[FileTreeNode],
    ) -> BaseModel:
        return TrivialEntryData(
            is_directory=args.is_directory,
            # hash=hash.hash if hash else None,
            assets=sorted(assets.keys(), key=lambda it: it.get_name()),
            root=args.root,
            root_relative=args.relative,
        )

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        data = cast(TrivialEntryData, self.getColumnData(index))
        assert data is not None, "File name column spec cannot be null"
        match role:
            case Qt.ItemDataRole.DisplayRole | Qt.ItemDataRole.EditRole:
                return str(data.is_directory)

            case CustomModelRole.FullDataRole.value:
                return data

            case (
                CustomModelRole.SortDataRole.value
                | CustomModelRole.FilterDataRole.value
            ):
                return data.root_relative

            case _:
                return None
