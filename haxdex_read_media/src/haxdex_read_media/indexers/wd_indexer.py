from pathlib import Path
from typing import cast

from haxdex_core.database import IndexerStore
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseResource,
    RunContext,
)
from haxdex_core.types import IndexerRequest
from loguru import logger
from sqlalchemy import (
    Float,
    ForeignKey,
    Integer,
    String,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from haxdex_read_media.resources.wd_tagger import WdTagger


class WdTagsBase(DeclarativeBase):
    pass


class WdTags(WdTagsBase):
    __tablename__ = "wd_tags"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )
    file_hash: Mapped[str] = mapped_column(String(64), unique=True)


class WdTagEntry(WdTagsBase):
    __tablename__ = "wd_tag_entries"

    wd_tags_id: Mapped[int] = mapped_column(
        ForeignKey("wd_tags.id"),
        primary_key=True,
        autoincrement=False,
    )
    position: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=False,
    )
    category: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    probability: Mapped[float] = mapped_column(Float)


class WdTagIndexer(BaseIndexer[WdTags, BaseIndexerConfig]):
    asset_name = "wd_tags"
    required_resources = ("wd_tagger",)

    def can_run(self, path: Path) -> bool:
        return path.suffix.lower() in {".png", ".webp", ".jpg", ".jpeg"}

    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[str, BaseResource],
        assets: dict[str, IndexerStore],
    ) -> None:
        file_hash = request.get_hash_str()

        if self.database.has_file(file_hash):
            return

        path = ctx.get_path(request.file_ref)
        logger.debug("Tagging {}", path)

        tagger = cast(WdTagger, resources["wd_tagger"])
        tags = tagger.tag_image(ctx, path)

        with self.database.transaction() as connection:
            existing = connection.execute(
                select(WdTags.id).where(WdTags.file_hash == file_hash)
            ).first()

            if existing is not None:
                return

            wd_tags_id = connection.execute(
                WdTags.__table__.insert()
                .values(file_hash=file_hash)
                .returning(WdTags.id)
            ).scalar_one()

            rows = [
                {
                    "wd_tags_id": wd_tags_id,
                    "position": position,
                    "category": tag.category,
                    "name": tag.name,
                    "probability": tag.probability,
                }
                for position, tag in enumerate(tags)
            ]

            if rows:
                connection.execute(WdTagEntry.__table__.insert(), rows)
