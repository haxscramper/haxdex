from __future__ import annotations

from hstd_py_lib.pydantic_utils import FrozenModel


class FileHash(FrozenModel):
    hash: str

    def __repr__(self) -> str:
        return self.hash


class RootRef(FrozenModel):
    name: str


class FilePathRef(FrozenModel):
    """
    Reference to the fle under a specified root, does not have a hash field to
    disambiguate the elements from each other.
    """

    relative: str
    root: RootRef


class FileRef(FilePathRef):
    """
    A triple uniquely identifying the specific file in the indexed directory and
    its content. The relative file is resolved by joining with root, to allow for
    directory moves without having to re-index anything.
    """

    hash: FileHash


class IndexerRequest(FrozenModel):
    "Base type for the incoming indexer requests used for BaseIndexer.run"

    file_ref: FileRef

    def get_hash_str(self) -> str:
        return self.file_ref.hash.hash


type AnyHashRef = FileHash | FileRef | str
"Any value that can store the hash of the file"
type AnyRootedRef = FileRef | FilePathRef | RootRef
"Any value storing tuple `(root-name, relative-path)`"


def get_root(ref: AnyRootedRef) -> RootRef:
    match ref:
        case FileRef() | FilePathRef():
            return ref.root

        case RootRef():
            return ref


def get_hash(ref: AnyHashRef) -> str:
    match ref:
        case str():
            return ref

        case FileHash():
            return ref.hash

        case FileRef():
            return ref.hash.hash
