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
from pydantic import (
    BaseModel,
    ConfigDict,
)
from PyQt6.QtCore import QModelIndex, Qt

from haxdex.gui.common.qt_model_roles import CustomModelRole


class VideoBitrateData(BaseModel, extra="forbid"):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    probe: OrmValue[FFProbeInfo]


@beartype
def format_bitrate(probe: FFProbeInfo) -> str:
    if probe.bitrate_bps is None:
        return ""

    result = f"{probe.bitrate_bps / 1_000_000:.2f} Mbps"

    if probe.width and probe.height:
        result += f" ({probe.bitrate_bps / (probe.height * probe.width):.2f} bpps)"

    return result


@beartype
class VideoBitrateColumnSpec(FileTreeColumnSpec):
    column_name = "video_bitrate"
    column_type = VideoBitrateData

    def initColumnData(
        self,
        args: FileTreeInitArgs,
        assets: IndexerToResultMap,
        nested: list[FileTreeNode],
    ) -> Optional[BaseModel]:
        if FFProbeIndexer.get_name() in assets:
            result = cast(FFProbeIndexerResult, assets[FFProbeIndexer.get_name()])
            if result.probe:
                return VideoBitrateData(probe=result.probe)

        return None

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        rate = cast(Optional[VideoBitrateData], self.getColumnData(index))

        if not rate:
            return None

        match role:
            case Qt.ItemDataRole.DisplayRole:
                return format_bitrate(rate.probe)

            case CustomModelRole.FullDataRole.value:
                return rate

            case (
                CustomModelRole.SortDataRole.value
                | CustomModelRole.FilterDataRole.value
            ):
                return rate.probe.bitrate_bps

            case _:
                return None
