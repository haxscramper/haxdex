from __future__ import annotations

from pydantic import BaseModel


class FileHash(BaseModel, extra="forbid", frozen=True):
    hash: str

    def __repr__(self) -> str:
        return self.hash


class RootRef(BaseModel, extra="forbid", frozen=True):
    name: str


class FileRef(BaseModel, extra="forbid", frozen=True):
    """
    A triple uniquely identifying the specific file in the indexed directory and
    its content. The relative file is resolved by joining with root, to allow for
    directory moves without having to re-index anything.
    """

    hash: FileHash
    relative: str
    root: RootRef


class IndexerRequest(BaseModel, extra="forbid", frozen=True):
    "Base type for the incoming indexer requests used for BaseIndexer.run"

    file_ref: FileRef

    def get_hash_str(self) -> str:
        return self.file_ref.hash.hash


type AnyFileRef = FileHash | FileRef | str


def get_file_hash(ref: AnyFileRef) -> str:
    if isinstance(ref, str):
        return ref

    if isinstance(ref, FileHash):
        return ref.hash

    return ref.hash.hash
