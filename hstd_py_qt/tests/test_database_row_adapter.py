import sqlite3
from enum import Enum
from pathlib import Path

import duckdb
import pytest
from beartype import beartype
from hstd_py_qt.model.row_adapter_sql import (
    DuckDbRowProvider,
    SqliteRowProvider,
    SqlKey,
    SqlWrite,
)
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy
from pytestqt.qtbot import QtBot


class Backend(Enum):
    SQLITE = "sqlite"
    DUCKDB = "duckdb"


@beartype
def database_path(directory: Path, backend: Backend) -> Path:
    return directory / f"rows.{backend.value}"


@beartype
def initialize_database(path: Path, backend: Backend) -> None:
    connection = (
        sqlite3.connect(path)
        if backend is Backend.SQLITE
        else duckdb.connect(str(path))
    )
    try:
        # REFACTOR: This can be rewritten to use sqlalchemy as well
        connection.execute(
            "CREATE TABLE images (id INTEGER PRIMARY KEY, title VARCHAR NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE annotations "
            "(image_id INTEGER PRIMARY KEY, "
            "amount INTEGER CHECK(amount BETWEEN 0 AND 10))"
        )
        connection.execute("INSERT INTO images VALUES (42, 'second'), (7, 'first')")
        connection.execute("INSERT INTO annotations VALUES (42, 2), (7, 1)")
        connection.commit()
    finally:
        connection.close()


@beartype
def provider_type(
    backend: Backend,
) -> type[SqliteRowProvider] | type[DuckDbRowProvider]:
    return SqliteRowProvider if backend is Backend.SQLITE else DuckDbRowProvider


@beartype
@pytest.mark.parametrize("backend", list(Backend))
def test_joined_result_edits_explicit_target(
    qtbot: QtBot,
    tmp_path: Path,
    backend: Backend,
) -> None:
    path = database_path(tmp_path, backend)
    initialize_database(path, backend)

    # REFACTOR: to sqlalchemy
    query = (
        "SELECT i.id AS image_key, i.title AS image_title, "
        "a.amount AS annotation_amount, a.amount * 2 AS doubled "
        "FROM images i JOIN annotations a ON a.image_id = i.id "
        "ORDER BY i.title"
    )
    writes = {
        "image_title": SqlWrite(
            table="images",
            column="title",
            keys=(SqlKey("image_key", "id"),),
        ),
        "annotation_amount": SqlWrite(
            table="annotations",
            column="amount",
            keys=(SqlKey("image_key", "image_id"),),
        ),
    }

    provider = provider_type(backend)(
        path,
        query,
        identity_fields=("image_key",),
        writes=writes,
    )
    try:
        model = ProviderTableModel(provider)
        assert model.index(0, 0).data(Qt.ItemDataRole.EditRole) == 7
        assert model.index(1, 0).data(Qt.ItemDataRole.EditRole) == 42

        assert model.setData(model.index(1, 2), 6)
        assert model.index(1, 3).data(Qt.ItemDataRole.EditRole) == 12

        assert not model.setData(model.index(1, 3), 99)
        assert not (model.flags(model.index(1, 3)) & Qt.ItemFlag.ItemIsEditable)

        text = "quoted ' value; UPDATE images SET title = 'wrong'"
        assert model.setData(model.index(1, 1), text)

        spy = QSignalSpy(model.dataChanged)
        with pytest.raises(Exception, match=r"(?i)check|constraint"):
            model.setData(model.index(1, 2), 99)

        assert model.index(1, 2).data(Qt.ItemDataRole.EditRole) == 6
        assert len(spy) == 0
    finally:
        provider.close()

    connection = (
        sqlite3.connect(path)
        if backend is Backend.SQLITE
        else duckdb.connect(str(path))
    )
    try:
        assert connection.execute(
            "SELECT image_id, amount FROM annotations ORDER BY image_id"
        ).fetchall() == [(7, 1), (42, 6)]

        assert (
            connection.execute("SELECT title FROM images WHERE id = 42").fetchone()[0]
            == text
        )

        assert (
            connection.execute("SELECT title FROM images WHERE id = 7").fetchone()[0]
            == "first"
        )
    finally:
        connection.close()


class NullableSqlRow(BaseModel):
    image_key: int
    amount: int | None


@beartype
@pytest.mark.parametrize("backend", list(Backend))
def test_empty_and_null_results_with_schema(
    qtbot: QtBot,
    tmp_path: Path,
    backend: Backend,
) -> None:
    path = database_path(tmp_path, backend)
    initialize_database(path, backend)

    provider = provider_type(backend)(
        path,
        "SELECT image_id AS image_key, amount FROM annotations WHERE image_id = -1",
        schema=NullableSqlRow,
    )
    try:
        model = ProviderTableModel(provider)
        assert model.rowCount() == 0
        assert model.columnCount() == 2
    finally:
        provider.close()

    connection = (
        sqlite3.connect(path)
        if backend is Backend.SQLITE
        else duckdb.connect(str(path))
    )
    try:
        connection.execute("UPDATE annotations SET amount = NULL WHERE image_id = 42")
        connection.commit()
    finally:
        connection.close()

    provider = provider_type(backend)(
        path,
        "SELECT image_id AS image_key, amount FROM annotations ORDER BY image_id",
        identity_fields=("image_key",),
        schema=NullableSqlRow,
        writes={
            "amount": SqlWrite(
                "annotations",
                "amount",
                (SqlKey("image_key", "image_id"),),
            )
        },
    )
    try:
        model = ProviderTableModel(provider)
        assert model.index(1, 1).data(Qt.ItemDataRole.EditRole) is None
        assert model.setData(model.index(0, 1), None)
        assert model.index(0, 1).data(Qt.ItemDataRole.EditRole) is None
    finally:
        provider.close()


@beartype
@pytest.mark.parametrize("backend", list(Backend))
def test_duplicate_identity_is_rejected(
    tmp_path: Path,
    backend: Backend,
) -> None:
    path = database_path(tmp_path, backend)
    initialize_database(path, backend)

    with pytest.raises(ValueError, match=r"duplicate row identities"):
        provider_type(backend)(
            path,
            "SELECT 1 AS image_key, title FROM images",
            identity_fields=("image_key",),
        )


@beartype
@pytest.mark.parametrize("backend", list(Backend))
def test_write_matching_multiple_records_is_rolled_back(
    qtbot: QtBot,
    tmp_path: Path,
    backend: Backend,
) -> None:
    path = database_path(tmp_path, backend)
    initialize_database(path, backend)

    provider = provider_type(backend)(
        path,
        "SELECT id, title, 1 AS shared_key FROM images ORDER BY id",
        identity_fields=("id",),
        writes={
            "title": SqlWrite(
                table="images",
                column="title",
                keys=(SqlKey("shared_key", "id"),),
            )
        },
    )

    try:
        model = ProviderTableModel(provider)

        with pytest.raises(ValueError, match=r"matched 0 records"):
            model.setData(model.index(0, 1), "not persisted")

        assert model.index(0, 1).data() == "first"
    finally:
        provider.close()
