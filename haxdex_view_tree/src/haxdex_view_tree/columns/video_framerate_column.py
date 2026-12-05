from beartype import beartype
from beartype.typing import Any, Optional, cast
from haxdex_core.db_utils import IndexerToResultMap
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


class VideoFramerateData(BaseModel, extra="forbid"):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    probe: OrmValue[FFProbeInfo]


@beartype
def format_framerate(probe: FFProbeInfo) -> str:
    if probe.fps is None:
        return ""

    if abs(probe.fps - round(probe.fps)) < 1e-6:
        return f"{round(probe.fps)} fps"

    return f"{probe.fps:.3f} fps"


@beartype
class VideoFramerateColumnSpec(FileTreeColumnSpec):
    column_name = "video_framerate"
    column_type = VideoFramerateData

    def initColumnData(
        self,
        args: FileTreeInitArgs,
        assets: IndexerToResultMap,
        nested: list[FileTreeNode],
    ) -> Optional[BaseModel]:
        if FFProbeIndexer.get_name() in assets:
            result = cast(FFProbeInfo, assets[FFProbeIndexer.get_name()])
            if result:
                return VideoFramerateData(probe=result)

        return None

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        rate = cast(Optional[VideoFramerateData], self.getColumnData(index))

        if not rate:
            return None

        match role:
            case Qt.ItemDataRole.DisplayRole:
                return format_framerate(rate.probe)

            case Qt.ItemDataRole.UserRole:
                return rate.probe.fps

            case CustomModelRole.FullDataRole.value:
                return rate

            case (
                CustomModelRole.SortDataRole.value
                | CustomModelRole.FilterDataRole.value
            ):
                return rate.probe.fps

            case _:
                return None
