from pathlib import Path

from haxdex_view_tree.columns.file_tree_column import FileTreeNode
from haxdex_view_tree.columns.size_column import (
    EntrySizeColumnSpec,
)
from haxdex_view_tree.index_test_utils import init_core_index_service
from haxdex_view_tree.qt_tree_window import FileTreeQueryCore
from PyQt6.QtCore import QModelIndex

from haxdex.services.default_job_types import (
    DEFAULT_INDEXER_TYPES,
    DEFAULT_RESOURCE_TYPES,
)
from tests.utils import (
    init_file_tree_columns,
    init_file_tree_config,
    sub_row_by_name,
)


def test_e2e_tree_build(stable_test_dir: Path):
    index = init_core_index_service(
        stable_test_dir,
        indexer_types=DEFAULT_INDEXER_TYPES,
        resource_types=DEFAULT_RESOURCE_TYPES,
    )

    dir = index.root_dirs[0]
    dir.joinpath("a.txt").write_text("random_content")
    dir.joinpath("b.txt").write_text("whatever")

    sub = dir / "sub"
    sub.mkdir(exist_ok=True, parents=True)
    sub.joinpath("sub_a.txt").write_text("nested")
    sub.joinpath("sub_b.txt").write_text("whatever 1123")

    index.service.run_index()

    tree_index_cfg = init_file_tree_config(index)

    core = FileTreeQueryCore(
        ctx=tree_index_cfg.service.ctx,
        db=tree_index_cfg.service.db,
        index_cfg=tree_index_cfg.cfg,
        indexer_instances=tree_index_cfg.service.indexer_instances,
        columns=init_file_tree_columns(index),
        file_tree_cfg=tree_index_cfg.file_tree_view,
    )

    assert core.model.rowCount() == 1
    root_index: QModelIndex = core.model.index(0, 0, QModelIndex())
    root_node: FileTreeNode = root_index.internalPointer()
    assert root_node
    assert root_node.root == "data"
    assert root_node.root_relative == ""
    assert str(root_node.path).endswith("data")

    a_txt_index = sub_row_by_name(root_index, core.model, "a.txt")
    b_txt_index = sub_row_by_name(root_index, core.model, "b.txt")
    sub_index = sub_row_by_name(root_index, core.model, "sub")

    assert a_txt_index.isValid()
    assert b_txt_index.isValid()
    assert sub_index.isValid()

    a_txt_node: FileTreeNode = a_txt_index.internalPointer()
    b_txt_node: FileTreeNode = b_txt_index.internalPointer()
    sub_node: FileTreeNode = sub_index.internalPointer()

    assert sub_node.is_directory
    assert not a_txt_node.is_directory
    assert not b_txt_node.is_directory

    assert EntrySizeColumnSpec.column_name in a_txt_node.columns
    assert EntrySizeColumnSpec.column_name in b_txt_node.columns
    assert EntrySizeColumnSpec.column_name in sub_node.columns
