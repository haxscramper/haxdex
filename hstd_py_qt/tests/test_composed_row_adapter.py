import json
from enum import Enum
from pathlib import Path
from typing import Annotated

import pandas as pd
import pytest
from beartype import beartype
from column_adapter_support import (
    column_number,
)
from hstd_py_qt.delegates.image_delegate import ImageDelegate
from hstd_py_qt.delegates.tags_delegate import (
    SelectableTag,
    TagsCollection,
    TagsDelegate,
)
from hstd_py_qt.misc.model_dataframe import qt_model_to_dataframe
from hstd_py_qt.model.columns.column_image import ImageColumn
from hstd_py_qt.model.columns.column_tags import TagsColumn
from hstd_py_qt.model.row_adapter import (
    ColumnSplicingConfig,
    FieldPath,
    RowProvider,
)
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel, ConfigDict, Field, model_validator
from PyQt6.QtCore import QSortFilterProxyModel, Qt
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import (
    QLineEdit,
    QStyleOptionViewItem,
    QTableView,
)
from pytestqt.qtbot import QtBot


@beartype
def row_number(model: ProviderTableModel, filename: str) -> int:
    for position in range(model.rowCount()):
        if model.provider.get_row(position).image.name == filename:
            return position

    raise ValueError(f"Model contains no image named {filename!r}")


class UserTag(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    category: str | None = None


class Hint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_data: dict[str, str | int | bool | None] = Field(default_factory=dict)
    user_tags: list[UserTag] = Field(default_factory=list)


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


# CLEAN: The tests involving composed adapter should be put into a
# separate test file, instead of having it into a common utility
# it is a very specific use case and it should be tested as an edge
# case for validating the complex model interacction, not as a common
# utility for multiple test files.
@beartype
class ComposedProvider(RowProvider):
    rows: list[ComposedRow]  # type: ignore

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
        row_index: int,
        current: ComposedRow,
        candidate: ComposedRow,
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
def test_composed_edits_route_to_matching_hint(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    populate_directory(tmp_path)
    model = make_composed_model(tmp_path)

    protected_paths = [
        path
        for path in tmp_path.rglob("*")
        if path.is_file() and path.parent.name != "caption_hint"
    ]
    protected = {path: path.read_bytes() for path in protected_paths}

    first_row = row_number(model, "first.png")
    second_row = row_number(model, "second.jpg")
    caption_column = column_number(model, ("annotation", "caption"))

    assert model.setData(
        model.index(second_row, caption_column),
        "edited second",
    )

    second_hint = tmp_path.joinpath("caption_hint", "second.json")
    assert json.loads(second_hint.read_text())["user_data"] == {
        "caption": "edited second"
    }

    first_hint = tmp_path.joinpath("caption_hint", "first.json")
    first_data = json.loads(first_hint.read_text())
    assert first_data["user_data"] == {"note": "preserve this"}

    assert model.setData(
        model.index(first_row, caption_column),
        "edited first",
    )
    first_data = json.loads(first_hint.read_text())
    assert first_data["user_data"] == {
        "note": "preserve this",
        "caption": "edited first",
    }
    assert first_data["user_tags"] == [{"name": "outdoors", "category": "general"}]

    for path, original in protected.items():
        assert path.read_bytes() == original

    reopened = make_composed_model(tmp_path)
    pd.testing.assert_frame_equal(
        qt_model_to_dataframe(model),
        qt_model_to_dataframe(reopened),
    )


@beartype
def test_tag_selection_persists_without_probabilities(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    populate_directory(tmp_path)
    model = make_composed_model(tmp_path)
    position = row_number(model, "first.png")
    tags_column = column_number(model, ("tags",))
    index = model.index(position, tags_column)
    original = index.data(Qt.ItemDataRole.EditRole)

    assert original.tags[0].probability == 0.9
    assert not original.tags[0].is_selected
    assert original.tags[1].is_selected

    assert model.setData(index, original.with_selection(0, True))

    hint = json.loads(tmp_path.joinpath("caption_hint", "first.json").read_text())
    assert hint["user_data"] == {"note": "preserve this"}
    assert hint["user_tags"] == [
        {"name": "portrait", "category": "general"},
        {"name": "outdoors", "category": "general"},
    ]
    assert all("probability" not in tag for tag in hint["user_tags"])

    updated = index.data(Qt.ItemDataRole.EditRole)
    assert updated.tags[0].probability == 0.9
    assert updated.tags[0].category == "general"
    assert updated.tags[0].is_selected

    assert model.setData(index, updated.with_selection(0, False))
    reloaded = ComposedProvider(tmp_path)
    row = next(row for row in reloaded.rows if row.image.name == "first.png")
    assert not row.tags.tags[0].is_selected


@beartype
def test_falsy_values_and_empty_hint_removal(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    populate_directory(tmp_path)
    model = make_composed_model(tmp_path)
    position = row_number(model, "third.webp")

    count = column_number(model, ("annotation", "count"))
    approved = column_number(model, ("annotation", "approved"))
    caption = column_number(model, ("annotation", "caption"))

    assert model.setData(model.index(position, count), 1)
    assert model.setData(model.index(position, count), 0)
    assert model.setData(model.index(position, approved), True)
    assert model.setData(model.index(position, approved), False)

    hint_path = tmp_path.joinpath("caption_hint", "third.json")
    hint = json.loads(hint_path.read_text())
    assert hint["user_data"] == {"count": 0, "approved": False}

    hint_path.unlink()
    model = make_composed_model(tmp_path)
    position = row_number(model, "third.webp")

    assert model.setData(model.index(position, caption), "temporary")
    assert hint_path.is_file()
    assert model.setData(model.index(position, caption), "")
    assert not hint_path.exists()


@beartype
def test_invalid_edit_does_not_change_files_or_model(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    populate_directory(tmp_path)
    model = make_composed_model(tmp_path)
    position = row_number(model, "first.png")
    column = column_number(model, ("annotation", "minimum"))
    hint_path = tmp_path.joinpath("caption_hint", "first.json")
    original = hint_path.read_bytes()
    spy = QSignalSpy(model.dataChanged)

    with pytest.raises(
        ValueError,
        match=r"(?s)first\.png.*annotation\.minimum.*maximum",
    ):
        # DOC: Model can refuse to set the value, document the related
        # functions to outline this possibility in the docstring
        model.setData(model.index(position, column), 50)

    assert hint_path.read_bytes() == original
    assert model.index(position, column).data(Qt.ItemDataRole.EditRole) == 0
    assert len(spy) == 0


@beartype
def test_file_write_failure_does_not_publish(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    populate_directory(tmp_path)
    model = make_composed_model(tmp_path)
    position = row_number(model, "second.jpg")
    column = column_number(model, ("annotation", "caption"))
    index = model.index(position, column)
    original = index.data()

    def fail_replace(source: Path, target: Path) -> Path:
        raise OSError(f"Cannot replace hint '{target}'")

    monkeypatch.setattr(Path, "replace", fail_replace)

    with pytest.raises(OSError, match=r"second.json"):
        model.setData(index, "not saved")

    assert index.data() == original
    assert not tmp_path.joinpath(
        "caption_hint",
        "second.json",
    ).exists()


@beartype
def test_duplicate_basenames_are_rejected(tmp_path: Path) -> None:
    populate_directory(tmp_path)
    tmp_path.joinpath("input_images", "first.jpg").write_bytes(b"duplicate")

    with pytest.raises(
        ValueError,
        match=r"first.jpg.*first.png|first.png.*first.jpg",
    ):
        ComposedProvider(tmp_path)


@beartype
def test_malformed_predictions_report_path(tmp_path: Path) -> None:
    populate_directory(tmp_path)
    path = tmp_path.joinpath("convnext_tags", "first.json")
    path.write_text("{invalid")

    with pytest.raises(ValueError, match=r"convnext_tags/first.json"):
        ComposedProvider(tmp_path)


@beartype
def test_edit_through_reordered_proxy_updates_correct_file(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    populate_directory(tmp_path)
    source = make_composed_model(tmp_path)
    caption_column = column_number(source, ("annotation", "caption"))
    image_column = column_number(source, ("image",))

    proxy = QSortFilterProxyModel()
    proxy.setSourceModel(source)
    proxy.sort(image_column, Qt.SortOrder.DescendingOrder)

    view = QTableView()
    qtbot.addWidget(view)
    view.setModel(proxy)

    for position, column in enumerate(source.columns):
        if column.path[0] not in {"image", "tags"}:
            delegate = column.createDelegate(view)
            if delegate is not None:
                view.setItemDelegateForColumn(position, delegate)

    view.resize(1100, 350)
    view.show()

    source_position = row_number(source, "second.jpg")
    source_index = source.index(source_position, caption_column)
    proxy_index = proxy.mapFromSource(source_index)
    view.scrollTo(proxy_index)
    view.setCurrentIndex(proxy_index)
    view.edit(proxy_index)

    editor = view.findChild(QLineEdit)
    assert editor is not None
    editor.selectAll()
    qtbot.keyClicks(editor, "edited through proxy")
    qtbot.keyClick(editor, Qt.Key.Key_Return)

    assert (
        json.loads(tmp_path.joinpath("caption_hint", "second.json").read_text())[
            "user_data"
        ]["caption"]
        == "edited through proxy"
    )

    assert json.loads(tmp_path.joinpath("caption_hint", "first.json").read_text())[
        "user_data"
    ] == {"note": "preserve this"}


@beartype
def test_tag_delegate_click_updates_hint(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    populate_directory(tmp_path)
    model = make_composed_model(tmp_path)
    tags_column = column_number(model, ("tags",))
    image_column = column_number(model, ("image",))
    position = row_number(model, "second.jpg")

    view = QTableView()
    qtbot.addWidget(view)
    view.setModel(model)

    tags_delegate = model.columns[tags_column].createDelegate(view)
    view.setItemDelegateForColumn(tags_column, tags_delegate)
    view.setColumnHidden(image_column, True)
    view.setColumnWidth(tags_column, 300)
    view.setRowHeight(position, 90)
    view.resize(1000, 400)
    view.show()

    index = model.index(position, tags_column)
    view.scrollTo(index)

    option = QStyleOptionViewItem()
    option.initFrom(view)
    option.rect = view.visualRect(index)
    option.widget = view

    assert isinstance(tags_delegate, TagsDelegate)
    point = tags_delegate.tagRect(option, 0).center()
    qtbot.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=point,
    )

    hint_path = tmp_path.joinpath("caption_hint", "second.json")
    assert hint_path.is_file()
    assert json.loads(hint_path.read_text())["user_tags"] == [
        {"name": "portrait", "category": "general"}
    ]


@beartype
def test_image_column_installs_delegate_without_loading(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    populate_directory(tmp_path)
    model = make_composed_model(tmp_path)
    view = QTableView()
    qtbot.addWidget(view)
    view.setModel(model)
    model.configureView(view)

    image_column = column_number(model, ("image",))
    index = model.index(0, image_column)

    assert isinstance(
        view.itemDelegateForColumn(image_column),
        ImageDelegate,
    )
    assert isinstance(index.data(Qt.ItemDataRole.EditRole), Path)
    assert not model.setData(index, tmp_path / "replacement.png")
