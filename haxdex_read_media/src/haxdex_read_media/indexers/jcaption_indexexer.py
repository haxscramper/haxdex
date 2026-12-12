from pathlib import Path

from haxdex_core.database import IndexerStore
from haxdex_core.db_utils import duck_id_autoincrement, get_resource
from haxdex_core.job_types import (
    BaseIndexer,
    BaseIndexerConfig,
    BaseResource,
    RunContext,
)
from haxdex_core.types import IndexerRequest
from sqlalchemy import (
    ForeignKey,
    String,
    insert,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from haxdex_read_media.resources.jcaption_tagger import (
    JCaptionRequest,
    JCaptionResource,
    PromptConfig,
    ResultKind,
)
from haxdex_read_media.resources.wd_tagger import WdTaggerResult


class JCaptionBase(DeclarativeBase):
    pass


class JCaptionTags(JCaptionBase):
    __tablename__ = "jcaption_tags"

    @declared_attr
    def id(cls) -> Mapped[int]:
        return duck_id_autoincrement(cls)

    jcaption_file: Mapped[int] = mapped_column(ForeignKey("jcaption.id"))
    prompt_name: Mapped[str] = mapped_column(String, nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=True)
    name: Mapped[str] = mapped_column(String, nullable=False)


class JCaptionText(JCaptionBase):
    __tablename__ = "jcaption_base"

    @declared_attr
    def id(cls) -> Mapped[int]:
        return duck_id_autoincrement(cls)

    jcaption_file: Mapped[int] = mapped_column(ForeignKey("jcaption.id"))
    prompt_name: Mapped[str] = mapped_column(String, nullable=False)
    text: Mapped[str] = mapped_column(String, nullable=False)


class JCaption(JCaptionBase):
    __tablename__ = "jcaption"

    hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    @declared_attr
    def id(cls) -> Mapped[int]:
        return duck_id_autoincrement(cls)


class JCaptionIndexConfig(BaseIndexerConfig):
    prompts: dict[str, PromptConfig]


class JCaptionIndexer(BaseIndexer[JCaption, JCaptionIndexConfig]):
    required_resources = (JCaptionResource,)

    def can_run(self, path: Path) -> bool:
        # TODO: Extract the common resizing logic into utilities, alongside with the
        # "is this an image" queries.
        return path.suffix.lower() in {".png", ".webp", ".jpg", ".jpeg"}

    def run(
        self,
        ctx: RunContext,
        request: IndexerRequest,
        resources: dict[type[BaseResource], BaseResource],
        assets: dict[type[BaseIndexer], IndexerStore],
    ):
        hash = request.get_hash_str()

        resource = get_resource(JCaptionResource, resources)

        with self.database.transaction() as connection:
            existing = connection.execute(
                select(JCaption.id).where(JCaption.hash == hash)
            ).first()

            if existing is not None:
                return

            jcaption_file = connection.execute(
                insert(JCaption).values(hash=hash).returning(JCaption.id)
            ).scalar_one()

        for prompt_name, prompt in self.config.prompts.items():
            result = resource.handle(
                ctx,
                JCaptionRequest(
                    path=ctx.get_path(request.file_ref),
                    prompt=prompt,
                ),
                resources=resources,
            )

            with self.database.transaction() as connection:
                if prompt.result_kind == ResultKind.TAGS:
                    assert isinstance(result.result, WdTaggerResult)
                    for tag in result.result.tags:
                        connection.execute(
                            insert(JCaptionTags).values(
                                prompt_name=prompt_name,
                                category=tag.category,
                                name=tag.name,
                                jcaption_file=jcaption_file,
                            )
                        )

                else:
                    assert isinstance(result.result, str)
                    connection.execute(
                        insert(JCaptionText).values(
                            prompt_name=prompt_name,
                            text=result.result,
                            jcaption_file=jcaption_file,
                        )
                    )
