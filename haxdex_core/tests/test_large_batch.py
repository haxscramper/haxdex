from pathlib import Path

from haxdex_core.core_tests import db as db  # noqa
from haxdex_core.db import IndexDatabase
from haxdex_core.job_runtime import IndexRuntime
from hstd_py_lib.pydantic_utils import first_by_field_value


def test_large_batch_indexing(
    db: IndexDatabase, tmp_path: Path, runtime: IndexRuntime
) -> None:

    root = db.add_root("root", tmp_path)
    for idx in range(20):
        path = tmp_path / f"doc_{idx}.txt"
        path.write_text(f"document {idx}\nalpha beta\n")
        ref = db.as_ref(root, path)

        runtime.run_indexer(
            ref,
            runtime.get_indexers(
                [
                    "file_size",
                    "file_stats",
                    "full_text",
                    "document_block",
                ]
            ),
        )

    record = runtime.get_indexer_result(
        db.as_ref(root, tmp_path.joinpath("doc_0.txt")),
        "full_text",
    )

    assert isinstance(record.result, FullTextIndexerResult)

    text_doc = first_by_field_value(record.result.documents, "type", "chunk")
    assert text_doc is not None
    assert isinstance(text_doc, FullTextChunk)
    assert "alpha beta" in text_doc.text
