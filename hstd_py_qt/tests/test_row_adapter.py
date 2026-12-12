from dataclasses import dataclass
from typing import Annotated

import pandas as pd
import pytest
from beartype import beartype
from column_adapter_support import column_number
from hstd_py_qt.misc.model_dataframe import qt_model_to_dataframe
from hstd_py_qt.model.row_adapter import (
    ColumnSplicingConfig,
)
from hstd_py_qt.model.row_adapter_pydantic import (
    ObjectListProvider,
    PydanticListProvider,
)
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel, Field, model_validator
from PyQt6.QtCore import QModelIndex, QPersistentModelIndex, Qt
from PyQt6.QtTest import QAbstractItemModelTester, QSignalSpy
from pytestqt.qtbot import QtBot

from haxdex.gui.common.qt_model_roles import CustomModelRole


@beartype
@dataclass
class ObjectRow:
    name: str
    amount: int


class ValidatedRow(BaseModel):
    name: str
    amount: Annotated[int, Field(ge=0, le=20)]
    maximum: int = 20

    @model_validator(mode="after")
    def validate_amount(self) -> "ValidatedRow":
        if self.maximum < self.amount:
            raise ValueError(f"amount={self.amount} exceeds maximum={self.maximum}")
        return self


@beartype
def test_object_list_mapping_and_edit(qtbot: QtBot) -> None:
    rows = [
        ObjectRow(name="first", amount=2),
        ObjectRow(name="second", amount=5),
    ]
    model = ProviderTableModel(ObjectListProvider(rows))
    tester = QAbstractItemModelTester(
        model,
        QAbstractItemModelTester.FailureReportingMode.Fatal,
    )

    assert tester.model() is model
    assert model.rowCount() == 2
    assert model.columnCount() == 2

    pd.testing.assert_frame_equal(
        qt_model_to_dataframe(model),
        pd.DataFrame(
            {
                "name": ["first", "second"],
                "amount": ["2", "5"],
            }
        ),
    )

    index = model.index(1, 1)
    persistent = QPersistentModelIndex(index)
    spy = QSignalSpy(model.dataChanged)

    assert model.setData(index, 7)
    assert rows == [
        ObjectRow(name="first", amount=2),
        ObjectRow(name="second", amount=7),
    ]
    assert index.data(Qt.ItemDataRole.EditRole) == 7
    assert persistent.data(Qt.ItemDataRole.EditRole) == 7
    assert len(spy) == 1
    assert spy[0][2] == []

    assert not model.setData(index, 7)
    assert len(spy) == 1


@beartype
def test_flat_model_contract(qtbot: QtBot) -> None:
    model = ProviderTableModel(ObjectListProvider([ObjectRow(name="first", amount=2)]))
    index = model.index(0, 0)

    assert model.rowCount(index) == 0
    assert model.columnCount(index) == 0
    assert not model.parent(index).isValid()

    for row, column in [(-1, 0), (1, 0), (0, -1), (0, 2)]:
        assert not model.index(row, column).isValid()

    assert not model.index(0, 0, index).isValid()
    assert model.data(QModelIndex()) is None
    assert not model.setData(QModelIndex(), "invalid")
    assert model.flags(QModelIndex()) == Qt.ItemFlag.NoItemFlags

    assert index.data(CustomModelRole.ColumnSpecRole.value) is model.columns[0]
    assert (
        model.headerData(
            0,
            Qt.Orientation.Horizontal,
        )
        == "name"
    )
    assert (
        model.headerData(
            0,
            Qt.Orientation.Vertical,
        )
        is None
    )

    other = ProviderTableModel(ObjectListProvider([ObjectRow(name="other", amount=1)]))
    assert model.data(other.index(0, 0)) is None
    assert not model.setData(other.index(0, 0), "wrong model")


@beartype
def test_empty_model(qtbot: QtBot) -> None:
    model = ProviderTableModel(PydanticListProvider([], ValidatedRow))
    tester = QAbstractItemModelTester(
        model,
        QAbstractItemModelTester.FailureReportingMode.Fatal,
    )

    assert tester.model() is model
    assert model.rowCount() == 0
    assert model.columnCount() == 3
    assert not model.index(0, 0).isValid()


@beartype
def test_pydantic_validation_is_atomic(qtbot: QtBot) -> None:
    rows = [ValidatedRow(name="first", amount=2, maximum=5)]
    model = ProviderTableModel(PydanticListProvider(rows))
    index = model.index(0, column_number(model, ("amount",)))
    spy = QSignalSpy(model.dataChanged)

    with pytest.raises(
        ValueError,
        match=r"(?s)row 0.*amount.*9.*maximum=5",
    ):
        model.setData(index, 9)

    assert rows[0].amount == 2
    assert index.data(Qt.ItemDataRole.EditRole) == 2
    assert len(spy) == 0

    with pytest.raises(ValueError, match=r"amount.*-1"):
        model.setData(index, -1)

    assert model.setData(index, 4)
    assert rows[0].amount == 4


@beartype
def test_persistence_error_does_not_publish(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [ValidatedRow(name="first", amount=2)]
    provider = PydanticListProvider(rows)
    model = ProviderTableModel(provider)
    spy = QSignalSpy(model.dataChanged)

    def fail(*arguments: object) -> BaseModel:
        raise OSError("Cannot write row 0 to test storage")

    monkeypatch.setattr(provider, "write_data", fail)

    with pytest.raises(OSError, match="row 0"):
        model.setData(model.index(0, 0), "replacement")

    assert rows[0].name == "first"
    assert model.index(0, 0).data() == "first"
    assert len(spy) == 0


class NestedFields(BaseModel):
    text: str
    number: int


class SplicedRow(BaseModel):
    left: Annotated[NestedFields, ColumnSplicingConfig()]
    right: Annotated[NestedFields, ColumnSplicingConfig()]


@beartype
def test_spliced_fields_preserve_paths_and_siblings(
    qtbot: QtBot,
) -> None:
    rows = [
        SplicedRow(
            left=NestedFields(text="left", number=1),
            right=NestedFields(text="right", number=2),
        )
    ]
    model = ProviderTableModel(PydanticListProvider(rows))

    assert [column.path for column in model.columns] == [
        ("left", "text"),
        ("left", "number"),
        ("right", "text"),
        ("right", "number"),
    ]

    assert model.setData(
        model.index(0, column_number(model, ("right", "text"))),
        "updated",
    )
    assert rows[0].left.text == "left"
    assert rows[0].right.text == "updated"
    assert rows[0].right.number == 2


class UnsupportedRow(BaseModel):
    values: list[str]


@beartype
def test_unsupported_annotation_names_field(qtbot: QtBot) -> None:
    with pytest.raises(
        TypeError,
        match=r"values.*override",
    ):
        ProviderTableModel(PydanticListProvider([UnsupportedRow(values=[])]))
