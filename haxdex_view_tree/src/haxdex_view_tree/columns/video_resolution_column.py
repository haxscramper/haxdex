from beartype import beartype
from beartype.typing import Any, Optional, cast
from haxdex_core.db_utils import IndexerToResultMap, get_one_indexer_result
from haxdex_core.utils import OrmValue
from haxdex_read_media.indexers.ffprobe_indexer import FFProbeIndexer, FFProbeInfo
from haxdex_view_tree.columns.file_tree_column import (
    FileTreeColumnSpec,
    FileTreeInitArgs,
    FileTreeNode,
)
from pydantic import BaseModel, ConfigDict
from PyQt6.QtCore import QModelIndex, Qt

from haxdex.gui.common.qt_model_roles import CustomModelRole


class VideoResolutionData(BaseModel, extra="forbid"):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    probe: OrmValue[FFProbeInfo]


@beartype
def format_resolution(probe: FFProbeInfo) -> str:
    if probe.width is None or probe.height is None:
        return ""

    return f"{probe.width}x{probe.height}"


@beartype
class VideoResolutionColumnSpec(FileTreeColumnSpec):
    column_name = "video_resolution"
    column_type = VideoResolutionData

    def initColumnData(
        self,
        args: FileTreeInitArgs,
        assets: IndexerToResultMap,
        nested: list[FileTreeNode],
    ) -> Optional[BaseModel]:
        if FFProbeIndexer in assets:
            result = get_one_indexer_result(FFProbeIndexer, assets)
            return VideoResolutionData(probe=result)

        return None

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        res = cast(Optional[VideoResolutionData], self.getColumnData(index))

        if not res:
            return None

        match role:
            case Qt.ItemDataRole.DisplayRole:
                return format_resolution(res.probe)

            case (
                Qt.ItemDataRole.UserRole
                | CustomModelRole.SortDataRole.value
                | CustomModelRole.FilterDataRole.value
            ):
                if res.probe.width is None or res.probe.height is None:
                    return None

                else:
                    return res.probe.width * res.probe.height

            case CustomModelRole.FullDataRole.value:
                return res

            case _:
                return None
