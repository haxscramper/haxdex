from beartype.typing import Protocol
from sqlalchemy.orm import DeclarativeBase


class BaseIndexerProtocol[TableT: DeclarativeBase](Protocol):
    """Structural interface the indexer store requires from an indexer type."""

    table_type: type[TableT]

    @classmethod
    def get_name(cls) -> str: ...
