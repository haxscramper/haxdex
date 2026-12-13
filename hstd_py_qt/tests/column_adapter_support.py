from enum import Enum
from pathlib import Path
from typing import Annotated

from beartype import beartype
from hstd_py_qt.delegates.tags_delegate import (
    SelectableTag,
    TagsCollection,
)
from hstd_py_qt.model.columns.column_image import ImageColumn
from hstd_py_qt.model.columns.column_tags import TagsColumn
from hstd_py_qt.model.row_adapter import (
    ColumnSplicingConfig,
    FieldPath,
    RowProvider,
)
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel, ConfigDict, Field, model_validator


class CaptionKind(Enum):
    PHOTO = "photo"
    DRAWING = "drawing"


class CaptionFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caption: str = ""
    count: Annotated[int, Field(ge=0, le=100)] = 0
    approved: bool = False
    kind: CaptionKind = CaptionKind.PHOTO
    minimum: int = 0
    maximum: int = 10
    note: str | None = None

    @model_validator(mode="after")
    def validate_interval(self) -> "CaptionFields":
        if self.maximum < self.minimum:
            raise ValueError(
                f"minimum={self.minimum} exceeds maximum={self.maximum}; "
                "minimum must not exceed maximum"
            )
        return self


class UserTag(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    category: str | None = None


class Hint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_data: dict[str, str | int | bool | None] = Field(default_factory=dict)
    user_tags: list[UserTag] = Field(default_factory=list)


class Predictions(BaseModel):
    tags: tuple[SelectableTag, ...] = ()


class ComposedRow(BaseModel):
    image: Path
    tags: TagsCollection
    annotation: Annotated[CaptionFields, ColumnSplicingConfig()]


@beartype
def write_json(path: Path, value: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(value.model_dump_json(indent=2))
    temporary.replace(path)


# CLEAN: The tests involving composed adapter should be put into a
# separate test file, instead of having it into a common utility
# it is a very specific use case and it should be tested as an edge
# case for validating the complex model interacction, not as a common
# utility for multiple test files.
@beartype
class ComposedProvider(RowProvider):
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        images: list[Path] = []
        by_stem: dict[str, Path] = {}

        for image in sorted(directory.joinpath("input_images").iterdir()):
            if not image.is_file() or image.suffix.lower() not in {
                ".png",
                ".jpg",
                ".webp",
                ".jpeg",
            }:
                continue

            if image.stem in by_stem:
                raise ValueError(
                    f"Images '{by_stem[image.stem]}' and '{image}' share "
                    f"basename '{image.stem}' and would overwrite "
                    "the same annotation sidecars"
                )

            by_stem[image.stem] = image
            images.append(image)

        rows = [self.load_row(image) for image in images]
        super().__init__(ComposedRow, rows)

    def sidecar(self, image: Path, directory: str) -> Path:
        return self.directory.joinpath(directory, f"{image.stem}.json")

    def read_hint(self, image: Path) -> Hint:
        path = self.sidecar(image, "caption_hint")

        if path.is_file():
            try:
                return Hint.model_validate_json(path.read_text())
            except ValueError as error:
                raise ValueError(f"Cannot load hint '{path}': {error}") from error
        else:
            return Hint()

    def load_row(self, image: Path) -> ComposedRow:
        hint = self.read_hint(image)
        result_path = self.sidecar(image, "caption_result")

        if result_path.is_file():
            try:
                annotation = CaptionFields.model_validate_json(result_path.read_text())
            except ValueError as error:
                raise ValueError(
                    f"Cannot load annotation '{result_path}': {error}"
                ) from error
        else:
            annotation = CaptionFields()

        data = annotation.model_dump(mode="python")
        data.update(hint.user_data)
        annotation = CaptionFields.model_validate(data)

        prediction_path = self.sidecar(image, "convnext_tags")
        if prediction_path.is_file():
            try:
                predictions = Predictions.model_validate_json(
                    prediction_path.read_text()
                )
            except ValueError as error:
                raise ValueError(
                    f"Cannot load predictions '{prediction_path}': {error}"
                ) from error
        else:
            predictions = Predictions()

        selected = {(tag.category, tag.name) for tag in hint.user_tags}
        available = {(tag.category, tag.name) for tag in predictions.tags}

        tags = [
            tag.model_copy(update={"is_selected": (tag.category, tag.name) in selected})
            for tag in predictions.tags
        ]

        tags.extend(
            SelectableTag(
                name=tag.name,
                category=tag.category,
                is_selected=True,
            )
            for tag in hint.user_tags
            if (tag.category, tag.name) not in available
        )

        return ComposedRow(
            image=image,
            tags=TagsCollection(tags=tuple(tags)),
            annotation=annotation,
        )

    def identity(self, position: int) -> object:
        return self.rows[position].image.name

    def can_edit(self, path: FieldPath) -> bool:
        return path == ("tags",) or (len(path) == 2 and path[0] == "annotation")

    def write_data(
        self,
        position: int,
        current: BaseModel,
        candidate: BaseModel,
        path: FieldPath,
    ) -> BaseModel:
        hint = self.read_hint(current.image)

        if path == ("tags",):
            hint.user_tags = [
                UserTag(name=tag.name, category=tag.category)
                for tag in candidate.tags.tags
                if tag.is_selected
            ]
        else:
            field = path[1]
            value = getattr(candidate.annotation, field)

            if value is None or value == "":
                hint.user_data.pop(field, None)
            else:
                hint.user_data[field] = (
                    value.value if isinstance(value, Enum) else value
                )

        result_path = self.sidecar(current.image, "caption_result")
        result = (
            CaptionFields.model_validate_json(result_path.read_text())
            if result_path.is_file()
            else CaptionFields()
        )
        effective = result.model_dump(mode="python")
        effective.update(hint.user_data)
        CaptionFields.model_validate(effective)

        path_on_disk = self.sidecar(current.image, "caption_hint")

        if hint.user_data or hint.user_tags:
            write_json(path_on_disk, hint)
        else:
            path_on_disk.unlink(missing_ok=True)

        return self.load_row(current.image)


@beartype
def make_composed_model(directory: Path) -> ProviderTableModel:
    return ProviderTableModel(
        ComposedProvider(directory),
        overrides={
            ("image",): ImageColumn,
            ("tags",): TagsColumn,
        },
    )


@beartype
def column_number(
    model: ProviderTableModel,
    path: FieldPath,
) -> int:
    for position, column in enumerate(model.columns):
        if column.path == path:
            return position

    raise ValueError(
        f"Model has no column for {path!r}; available paths are "
        f"{[column.path for column in model.columns]!r}"
    )


@beartype
def populate_directory(directory: Path) -> None:
    image_directory = directory / "input_images"
    image_directory.mkdir(parents=True)

    for name in ("first.png", "second.jpg", "third.webp", "fourth.jpeg"):
        image = image_directory / name
        image.write_bytes(f"untouched image payload: {name}".encode())

        write_json(
            directory.joinpath("convnext_tags", f"{image.stem}.json"),
            Predictions(
                tags=(
                    SelectableTag(
                        name="portrait",
                        probability=0.9,
                        category="general",
                    ),
                    SelectableTag(
                        name="outdoors",
                        probability=0.6,
                        category="general",
                    ),
                )
            ),
        )

    for name in ("first", "second"):
        write_json(
            directory.joinpath("caption_result", f"{name}.json"),
            CaptionFields(caption=f"generated {name}", count=2),
        )

    write_json(
        directory.joinpath("caption_hint", "first.json"),
        Hint(
            user_data={"note": "preserve this"},
            user_tags=[UserTag(name="outdoors", category="general")],
        ),
    )
