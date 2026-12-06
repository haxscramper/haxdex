from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from beartype import beartype
from beartype.typing import Any, ClassVar, Optional, cast
from haxdex_core.db_utils import IndexerToResultMap
from haxdex_core.types import FileHash
from hstd_py_qt.file_view.column_model import ColumnSpec
from pydantic import BaseModel, Field
from PyQt6.QtCore import QModelIndex, Qt

from haxdex.gui.common.qt_model_roles import CustomModelRole


class FilePathResult(BaseModel):
    path: Path
    hash: str


class FileTreeNode(BaseModel):
    path: Path
    is_directory: bool
    root: str
    root_relative: str
    hash: FileHash | None = None
    columns: dict[str, Optional[BaseModel]] = Field(default_factory=dict)
    nested: list["FileTreeNode"] = Field(default_factory=list)


@beartype
@dataclass
class FileTreeInitArgs:
    is_directory: bool
    path: Path
    root: str
    relative: str
    hash: Optional[FileHash] = None


# TODO: Make it into a generic type following the same structure
# as the base model indexer -- the column should have a single
# generic argument, storing the information about what data type
# is stored in this column, and the rest of the code is validated
# against it. Same with the column name -- instead of using the
# column name with a custom string, use the class type for all
# column processing, and only define the column name getter as an
# override function for the qt visualization.
#
# QUESTION: I wonder if it is possible to automatically map the
# ORM result type to the column spec result. In a lot of cases
# the column value is nothing but a wrapper around the ORM data
# or even a subset of it.
#
# The type-based implementation should support both types that
# are derived from the pydantic base model and instances of the
# declarative base type.
@beartype
class FileTreeColumnSpec(ColumnSpec, ABC):
    """
    File tree column spec is a more narrow specialization of the general
    column spec, specifically targeting the representation of the
    `file -> visual data` mapping.

    File tree column object is very close to the base indexer and resource
    in a sense that it models a stateful functor mapping the incoming data
    (file) to some target model (the stored column information in this case)
    """

    def __init__(self, title: str) -> None:
        self.title = title

    column_type: ClassVar[type[BaseModel]]
    column_name: ClassVar[str]

    @abstractmethod
    def initColumnData(
        self,
        args: FileTreeInitArgs,
        assets: IndexerToResultMap,
        nested: list[FileTreeNode],
    ) -> Optional[BaseModel]:
        # TODO: Right now the whole model assumes the data fetch for the column
        # data happens one by one, but it should be possible to write a special
        # "query fusion" handling that will directly open multiple duck DBs for
        # the underlying indexes and directly select the target subset of the
        # information required, this is guaranteed to speed things up, since it
        # won't do any sequential access intermixed across multiple open files.
        #
        # NOTE: This rewrite must be implemented in addition to the existing
        # features for the processing, not as a replacement. The simple one-
        # query per item model is already implemented the two should be used
        # as a reference.
        #
        # NOTE: V2 actually it might be simpler to implement. Take the loop
        # that iterates over the results of the indexer run.
        #
        # TODO: The data init must have access to the underlying database in
        # case the column needs to do the join in order to get full access
        # to the data stored in the indexer result -- it is relevant in case
        # of the PDF indexers, wd tagger indexers and the like, which have
        # one to many mapping between the document file and the resulting
        # extracted information.
        #
        # IDEA: Actually select fusion could be achieved simpler. Each specific
        # column would need to define a class method returning the SQL query
        # returning the target results. These queries can then be joined into
        # a single main query that is posed to the IndexDatabase, which stores
        # all index stores, and can open a read-only query to perform the needed
        # data processing.
        #
        # NOTE: V3 Ultimately, the objective is to write some framework where
        # each individual column would require what it needs in terms of indexers
        # some class/static getter to fetch the needed info, and then the code
        # that will automatically tie everthing together and return individual
        # results to the model indexers.
        "Extract subset of data from assets to the column"
        raise NotImplementedError()

    def getColumnData(self, index: QModelIndex) -> Optional[BaseModel]:
        """
        Extract the stored model data object.
        """
        result = cast(FileTreeNode, index.internalPointer()).columns.get(
            self.column_name
        )
        assert result is None or isinstance(result, self.column_type), f"{type(result)}"
        return result

    def setColumnData(self, index: QModelIndex, value: BaseModel):
        "Assign a new column data to the target index"
        assert isinstance(value, self.column_type)
        cast(FileTreeNode, index.internalPointer()).columns[self.column_name] = value

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        return False

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        match orientation, role:
            case Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole:
                return self.title

            case (
                CustomModelRole.SortDataRole.value
                | CustomModelRole.FilterDataRole.value
            ):
                return self.title

            case _:
                return None
