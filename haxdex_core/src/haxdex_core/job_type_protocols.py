from beartype.typing import ClassVar, Protocol
from sqlalchemy.orm import DeclarativeBase


class BaseIndexerProtocol(Protocol):
    """Structural interface the indexer store requires from an indexer type."""

    table_type: ClassVar[type[DeclarativeBase]]

    @classmethod
    def get_name(cls) -> str: ...
