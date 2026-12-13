import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import override

import duckdb
import pytest
from beartype import beartype
from beartype.typing import Any
from hstd_py_qt.misc.signal_logger import QtTrace
from hstd_py_qt.model.row_adapter_sql import (
    DuckDbRowProvider,
    SqlDatabase,
    SqliteRowProvider,
    SqlKey,
    SqlWrite,
)
from hstd_py_qt.model.row_provider_model import ProviderTableModel
from pydantic import BaseModel, Field
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication, QTableView
from pytestqt.qtbot import QtBot
from sqlalchemy import (
    CheckConstraint,
    Integer,
    MetaData,
    SelectBase,
    String,
    Table,
    bindparam,
    literal_column,
    select,
)
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateTable, ExecutableDDLElement
from sqlalchemy.sql import ClauseElement
from sqlalchemy.types import UserDefinedType


class Backend(Enum):
    SQLITE = "sqlite"
    DUCKDB = "duckdb"


class _Base(DeclarativeBase):
    """Declarative metadata used to create test databases without an engine."""


class _Image(_Base):
    __tablename__ = "images"
    __table_args__ = {"schema": "images_db"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String, nullable=False)


class _Annotation(_Base):
    __tablename__ = "annotations"
    __table_args__ = (
        CheckConstraint(
            "amount BETWEEN 0 AND 10",
            name="annotation_amount_range",
        ),
        {"schema": "annotations_db"},
    )

    image_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    language: Mapped[str] = mapped_column(String, primary_key=True)
    amount: Mapped[int | None] = mapped_column(Integer, nullable=True)


class _DuckType(UserDefinedType[Any]):
    """Render a DuckDB type declaration without installing a SQLAlchemy driver."""

    cache_ok = True

    def __init__(self, declaration: str) -> None:
        self.declaration = declaration

    @override
    def get_col_spec(self, **kwargs: Any) -> str:
        """Return the fixed type declaration supplied by the test."""

        return self.declaration


class _ComplexValue(_Base):
    __tablename__ = "complex_values"
    __table_args__ = {"schema": "complex_db"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    map_value: Mapped[Any] = mapped_column(
        _DuckType("MAP(VARCHAR, INTEGER)"),
    )
    struct_value: Mapped[Any] = mapped_column(
        _DuckType("STRUCT(label VARCHAR, score INTEGER)"),
    )
    variant_value: Mapped[Any] = mapped_column(
        _DuckType("VARIANT"),
    )
    list_value: Mapped[Any] = mapped_column(
        _DuckType("INTEGER[]"),
    )
    array_value: Mapped[Any] = mapped_column(
        _DuckType("INTEGER[3]"),
    )
    nested_value: Mapped[Any] = mapped_column(
        _DuckType("STRUCT(label VARCHAR, scores INTEGER[])[]"),
    )


class NullableSqlRow(BaseModel):
    image_key: int = Field(description="Image component of the result identity.")
    language: str = Field(description="Language component of the result identity.")
    amount: int | None = Field(description="Nullable annotation amount.")


@beartype
@dataclass(frozen=True)
class _DuckCase:
    """Describe one native DuckDB container-type round trip."""

    field_name: str
    """Result field to edit."""

    replacement: Any
    """Python value submitted to the provider."""

    expected_sql: str
    """Independent SQL expression producing the expected native result."""


@pytest.fixture(params=list(Backend), ids=["sqlite", "duckdb"])
@beartype
def backend(request: pytest.FixtureRequest) -> Backend:
    value = request.param
    assert isinstance(value, Backend)
    return value


@beartype
def _connection(path: Path, backend: Backend) -> Any:
    match backend:
        case Backend.SQLITE:
            return sqlite3.connect(path)
        case Backend.DUCKDB:
            return duckdb.connect(str(path))


@beartype
def _provider_type(
    backend: Backend,
) -> type[SqliteRowProvider] | type[DuckDbRowProvider]:
    match backend:
        case Backend.SQLITE:
            return SqliteRowProvider
        case Backend.DUCKDB:
            return DuckDbRowProvider


@beartype
def _execute(connection: Any, statement: ClauseElement) -> Any:
    dialect = DefaultDialect(paramstyle="qmark")
    dialect.supports_native_boolean = True
    compiled = statement.compile(dialect=dialect)

    if isinstance(statement, ExecutableDDLElement):
        return connection.execute(str(compiled))

    expanded = compiled.construct_expanded_state()

    values: list[Any] = []
    for name in expanded.positiontup or ():
        value = expanded.parameters[name]

        if name in expanded.processors:
            value = expanded.processors[name](value)

        values.append(value)

    return connection.execute(expanded.statement, tuple(values))


@beartype
def _create_database(
    path: Path,
    backend: Backend,
    source: Table,
    rows: Sequence[Mapping[str, Any]],
) -> None:
    local_table = source.to_metadata(MetaData(), schema=None)
    connection = _connection(path, backend)

    try:
        _execute(connection, CreateTable(local_table))

        for row in rows:
            _execute(connection, local_table.insert().values(dict(row)))

        connection.commit()
    finally:
        connection.close()


@beartype
def _databases(directory: Path, backend: Backend) -> list[SqlDatabase]:
    images_path = directory / f"images.{backend.value}"
    annotations_path = directory / f"annotations.{backend.value}"

    _create_database(
        images_path,
        backend,
        _Image.__table__,
        [
            {"id": 42, "title": "second"},
            {"id": 7, "title": "first"},
        ],
    )
    _create_database(
        annotations_path,
        backend,
        _Annotation.__table__,
        [
            {"image_id": 42, "language": "en", "amount": 2},
            {"image_id": 42, "language": "fr", "amount": 3},
            {"image_id": 7, "language": "en", "amount": 1},
        ],
    )

    return [
        SqlDatabase(
            name="images_db",
            path=images_path,
            writes={
                "image_title": SqlWrite(
                    table="images",
                    column="title",
                    keys=(SqlKey("image_key", "id"),),
                ),
            },
        ),
        SqlDatabase(
            name="annotations_db",
            path=annotations_path,
            writes={
                "annotation_amount": SqlWrite(
                    table="annotations",
                    column="amount",
                    keys=(
                        SqlKey("image_key", "image_id"),
                        SqlKey("language", "language"),
                    ),
                ),
            },
        ),
    ]


@beartype
def _query(use_expression: bool) -> str | SelectBase:
    if use_expression:
        return (
            select(
                _Image.id.label("image_key"),
                _Image.title.label("image_title"),
                _Annotation.language,
                _Annotation.amount.label("annotation_amount"),
                (_Annotation.amount * 2).label("doubled"),
            )
            .join_from(
                _Image,
                _Annotation,
                _Image.id == _Annotation.image_id,
            )
            .where(bindparam("minimum_id") <= _Image.id)
            .order_by(_Image.title, _Annotation.language)
        )
    else:
        return (
            "SELECT i.id AS image_key, i.title AS image_title, "
            "a.language AS language, "
            "a.amount AS annotation_amount, a.amount * 2 AS doubled "
            "FROM images_db.images AS i "
            "JOIN annotations_db.annotations AS a ON a.image_id = i.id "
            "WHERE :minimum_id <= i.id "
            "ORDER BY i.title, a.language"
        )


@beartype
def _read_images(
    database: SqlDatabase,
    backend: Backend,
) -> list[tuple[int, str]]:
    local_table = _Image.__table__.to_metadata(MetaData(), schema=None)
    connection = _connection(database.path, backend)

    try:
        return _execute(
            connection,
            select(local_table.c.id, local_table.c.title).order_by(local_table.c.id),
        ).fetchall()
    finally:
        connection.close()


@beartype
def _read_annotations(
    database: SqlDatabase,
    backend: Backend,
) -> list[tuple[int, str, int | None]]:
    local_table = _Annotation.__table__.to_metadata(MetaData(), schema=None)
    connection = _connection(database.path, backend)

    try:
        return _execute(
            connection,
            select(
                local_table.c.image_id,
                local_table.c.language,
                local_table.c.amount,
            ).order_by(
                local_table.c.image_id,
                local_table.c.language,
            ),
        ).fetchall()
    finally:
        connection.close()


@beartype
@pytest.mark.parametrize("use_expression", [False, True])
def test_cross_database_join_edits_explicit_targets(
    qtbot: QtBot,
    stable_test_dir: Path,
    backend: Backend,
    use_expression: bool,
) -> None:
    databases = _databases(stable_test_dir, backend)
    provider = _provider_type(backend)(
        databases=databases,
        query=_query(use_expression),
        identity_fields=("image_key", "language"),
        parameters={"minimum_id": 0},
    )

    try:
        model = ProviderTableModel(provider)

        assert model.rowCount() == 3
        assert model.index(0, 0).data(Qt.ItemDataRole.EditRole) == 7
        assert model.index(1, 0).data(Qt.ItemDataRole.EditRole) == 42
        assert model.index(1, 2).data(Qt.ItemDataRole.EditRole) == "en"
        assert model.index(2, 2).data(Qt.ItemDataRole.EditRole) == "fr"

        assert model.setData(model.index(1, 3), 6)
        assert model.index(1, 4).data(Qt.ItemDataRole.EditRole) == 12

        # The other row with the same image ID must not be updated.
        assert model.index(2, 3).data(Qt.ItemDataRole.EditRole) == 3

        assert not model.setData(model.index(1, 4), 99)
        assert not (model.flags(model.index(1, 4)) & Qt.ItemFlag.ItemIsEditable)

        title = "first ' value; UPDATE images SET title = 'wrong'"
        assert model.setData(model.index(0, 1), title)

        spy = QSignalSpy(model.dataChanged)
        with pytest.raises(Exception, match=r"(?i)check|constraint"):
            model.setData(model.index(1, 3), 99)

        assert model.index(1, 3).data(Qt.ItemDataRole.EditRole) == 6
        assert len(spy) == 0
    finally:
        provider.close()

    assert _read_images(databases[0], backend) == [
        (7, title),
        (42, "second"),
    ]
    assert _read_annotations(databases[1], backend) == [
        (7, "en", 1),
        (42, "en", 6),
        (42, "fr", 3),
    ]


@beartype
def test_single_database_and_positional_raw_parameters(
    qtbot: QtBot,
    stable_test_dir: Path,
    backend: Backend,
) -> None:
    databases = _databases(stable_test_dir, backend)
    database = replace(databases[0], writes={})

    provider = _provider_type(backend)(
        databases=[database],
        query=("SELECT id, title FROM images_db.images WHERE ? <= id ORDER BY id"),
        identity_fields=("id",),
        parameters=(7,),
    )

    try:
        model = ProviderTableModel(provider)

        assert model.rowCount() == 2
        assert model.index(0, 0).data(Qt.ItemDataRole.EditRole) == 7
        assert model.index(1, 0).data(Qt.ItemDataRole.EditRole) == 42
    finally:
        provider.close()


@beartype
def test_empty_and_null_results_with_schema(
    qtbot: QtBot,
    stable_test_dir: Path,
    backend: Backend,
) -> None:
    databases = _databases(stable_test_dir, backend)
    readonly = [replace(database, writes={}) for database in databases]

    provider = _provider_type(backend)(
        databases=readonly,
        query=(
            select(
                _Annotation.image_id.label("image_key"),
                _Annotation.language,
                _Annotation.amount,
            ).where(_Annotation.image_id == -1)
        ),
        schema=NullableSqlRow,
    )

    try:
        model = ProviderTableModel(provider)
        assert model.rowCount() == 0
        assert model.columnCount() == 3
    finally:
        provider.close()

    local_table = _Annotation.__table__.to_metadata(MetaData(), schema=None)
    connection = _connection(databases[1].path, backend)

    try:
        _execute(
            connection,
            local_table.update()
            .where(
                local_table.c.image_id == 42,
                local_table.c.language == "en",
            )
            .values(amount=None),
        )
        connection.commit()
    finally:
        connection.close()

    writable = replace(
        databases[1],
        writes={
            "amount": SqlWrite(
                table="annotations",
                column="amount",
                keys=(
                    SqlKey("image_key", "image_id"),
                    SqlKey("language", "language"),
                ),
            ),
        },
    )

    provider = _provider_type(backend)(
        databases=[writable],
        query=(
            select(
                _Annotation.image_id.label("image_key"),
                _Annotation.language,
                _Annotation.amount,
            )
            .where(_Annotation.language == "en")
            .order_by(_Annotation.image_id)
        ),
        identity_fields=("image_key", "language"),
        schema=NullableSqlRow,
    )

    try:
        model = ProviderTableModel(provider)

        assert model.index(1, 2).data(Qt.ItemDataRole.EditRole) is None
        assert model.setData(model.index(0, 2), None)
        assert model.index(0, 2).data(Qt.ItemDataRole.EditRole) is None
    finally:
        provider.close()

    assert _read_annotations(databases[1], backend) == [
        (7, "en", None),
        (42, "en", None),
        (42, "fr", 3),
    ]


@beartype
def test_duplicate_identity_is_rejected(
    stable_test_dir: Path,
    backend: Backend,
) -> None:
    databases = _databases(stable_test_dir, backend)

    with pytest.raises(ValueError, match="duplicate row identities"):
        _provider_type(backend)(
            databases=[replace(database, writes={}) for database in databases],
            query=select(
                literal_column("1").label("image_key"),
                _Image.title,
            ),
            identity_fields=("image_key",),
        )


@beartype
@pytest.mark.parametrize("matched_records", [0, 2])
def test_incorrect_target_cardinality_is_rolled_back(
    qtbot: QtBot,
    stable_test_dir: Path,
    backend: Backend,
    matched_records: int,
) -> None:
    databases = _databases(stable_test_dir, backend)

    if matched_records == 0:
        keys = (SqlKey("wrong_key", "image_id"),)
    else:
        keys = (SqlKey("language", "language"),)

    database = replace(
        databases[1],
        writes={
            "amount": SqlWrite(
                table="annotations",
                column="amount",
                keys=keys,
            ),
        },
    )
    provider = _provider_type(backend)(
        databases=[database],
        query=(
            select(
                _Annotation.image_id,
                _Annotation.language,
                _Annotation.amount,
                literal_column("0").label("wrong_key"),
            ).order_by(_Annotation.image_id, _Annotation.language)
        ),
        identity_fields=("image_id", "language"),
    )

    try:
        model = ProviderTableModel(provider)
        spy = QSignalSpy(model.dataChanged)

        with pytest.raises(
            ValueError,
            match=f"matched {matched_records} records",
        ):
            model.setData(model.index(0, 2), 9)

        assert model.index(0, 2).data(Qt.ItemDataRole.EditRole) == 1
        assert len(spy) == 0
    finally:
        provider.close()

    assert _read_annotations(databases[1], backend) == [
        (7, "en", 1),
        (42, "en", 2),
        (42, "fr", 3),
    ]


@beartype
def test_edit_removing_result_identity_is_rolled_back(
    qtbot: QtBot,
    stable_test_dir: Path,
    backend: Backend,
) -> None:
    databases = _databases(stable_test_dir, backend)
    provider = _provider_type(backend)(
        databases=databases,
        query=(
            select(
                _Image.id.label("image_key"),
                _Image.title.label("image_title"),
                _Annotation.language,
                _Annotation.amount.label("annotation_amount"),
            )
            .join_from(
                _Image,
                _Annotation,
                _Image.id == _Annotation.image_id,
            )
            .where(_Annotation.amount <= 5)
            .order_by(_Image.id, _Annotation.language)
        ),
        identity_fields=("image_key", "language"),
    )

    try:
        model = ProviderTableModel(provider)

        with pytest.raises(ValueError, match="left 0 matching query rows"):
            model.setData(model.index(0, 3), 6)

        assert model.index(0, 3).data(Qt.ItemDataRole.EditRole) == 1
    finally:
        provider.close()

    assert _read_annotations(databases[1], backend) == [
        (7, "en", 1),
        (42, "en", 2),
        (42, "fr", 3),
    ]


@beartype
def test_duplicate_writable_field_owners_are_rejected(
    stable_test_dir: Path,
    backend: Backend,
) -> None:
    databases = _databases(stable_test_dir, backend)
    duplicated = replace(
        databases[1],
        writes=databases[0].writes,
    )

    with pytest.raises(
        ValueError,
        match=r"multiple database owners.*image_title",
    ):
        _provider_type(backend)(
            databases=[databases[0], duplicated],
            query=_query(True),
            identity_fields=("image_key", "language"),
            parameters={"minimum_id": 0},
        )


@beartype
def test_attachment_and_target_identifiers_are_quoted(
    qtbot: QtBot,
    stable_test_dir: Path,
    backend: Backend,
) -> None:
    database_path = stable_test_dir / f"quoted ' database.{backend.value}"
    source = _Image.__table__.to_metadata(MetaData(), schema=None)
    source.name = 'image " records'
    source.c.title.name = 'display " title'

    _create_database(
        database_path,
        backend,
        source,
        [{"id": 7, "title": "before"}],
    )

    attachment_name = 'database " alias'
    query_table = source.to_metadata(
        MetaData(),
        schema=attachment_name,
    )

    provider = _provider_type(backend)(
        databases=[
            SqlDatabase(
                name=attachment_name,
                path=database_path,
                writes={
                    "image_title": SqlWrite(
                        table=source.name,
                        column=source.c.title.name,
                        keys=(SqlKey("image_key", "id"),),
                    ),
                },
            ),
        ],
        query=select(
            query_table.c.id.label("image_key"),
            query_table.c.title.label("image_title"),
        ),
        identity_fields=("image_key",),
    )

    try:
        model = ProviderTableModel(provider)

        assert model.setData(model.index(0, 1), "after")
        assert model.index(0, 1).data(Qt.ItemDataRole.EditRole) == "after"
    finally:
        provider.close()

    connection = _connection(database_path, backend)

    try:
        assert (
            _execute(
                connection,
                select(source.c.title),
            ).fetchone()[0]
            == "after"
        )
    finally:
        connection.close()


@beartype
def _edit_cell(
    qtbot: QtBot,
    view: QTableView,
    row: int,
    column: int,
    entered: str,
    expected: str | int,
    stable_test_dir: Path,
) -> None:
    index = view.model().index(row, column)
    view.scrollTo(index)
    view.setCurrentIndex(index)
    view.setFocus()

    qtbot.wait(100)
    # take_screenshot(view, stable_test_dir / "screenshot.png")
    # dump_widget(view, stable_test_dir / "view_state.txt")

    qtbot.keyClick(view, Qt.Key.Key_F2)

    editor = QApplication.focusWidget()
    assert editor is not None
    assert editor is not view
    assert editor is not view.viewport()
    assert view.isAncestorOf(editor)

    qtbot.keyClick(
        editor,
        Qt.Key.Key_A,
        modifier=Qt.KeyboardModifier.ControlModifier,
    )
    qtbot.keyClicks(editor, entered)
    qtbot.keyClick(editor, Qt.Key.Key_Return)

    qtbot.waitUntil(lambda: index.data(Qt.ItemDataRole.EditRole) == expected)


@beartype
@pytest.mark.parametrize("use_expression", [False, True])
def test_gui_edits_persist_to_both_databases(
    qtbot: QtBot,
    stable_test_dir: Path,
    backend: Backend,
    use_expression: bool,
    log_qt_signal_events: QtTrace,
) -> None:
    databases = _databases(stable_test_dir, backend)
    provider = _provider_type(backend)(
        databases=databases,
        query=_query(use_expression),
        identity_fields=("image_key", "language"),
        parameters={"minimum_id": 0},
    )

    view = QTableView()
    view.setObjectName("test_view")
    qtbot.addWidget(view)

    try:
        model = ProviderTableModel(provider)
        model.setObjectName("test_model")
        view.setModel(model)
        model.configureView(view)
        view.resize(1000, 400)
        view.show()
        qtbot.waitExposed(view)

        spy = QSignalSpy(model.dataChanged)

        _edit_cell(
            qtbot,
            view,
            row=0,
            column=1,
            entered="first edited in GUI",
            expected="first edited in GUI",
            stable_test_dir=stable_test_dir,
        )
        _edit_cell(
            qtbot,
            view,
            row=2,
            column=3,
            entered="8",
            expected=8,
            stable_test_dir=stable_test_dir,
        )

        assert model.index(2, 4).data(Qt.ItemDataRole.EditRole) == 16
        assert model.index(1, 3).data(Qt.ItemDataRole.EditRole) == 2
        assert 2 <= len(spy)
    finally:
        view.close()
        view.setModel(None)
        provider.close()

    assert _read_images(databases[0], backend) == [
        (7, "first edited in GUI"),
        (42, "second"),
    ]
    assert _read_annotations(databases[1], backend) == [
        (7, "en", 1),
        (42, "en", 2),
        (42, "fr", 8),
    ]


_DUCK_CASES = [
    _DuckCase(
        field_name="map_value",
        replacement={"b": 2, "c": 3},
        expected_sql="MAP(['b', 'c'], [2, 3])",
    ),
    _DuckCase(
        field_name="struct_value",
        replacement={"label": "after", "score": 4},
        expected_sql="{'label': 'after', 'score': 4}",
    ),
    _DuckCase(
        field_name="variant_value",
        replacement="different runtime type",
        expected_sql="CAST('different runtime type' AS VARIANT)",
    ),
    _DuckCase(
        field_name="list_value",
        replacement=[4, 5, 6, 7],
        expected_sql="[4, 5, 6, 7]",
    ),
    _DuckCase(
        field_name="array_value",
        replacement=(4, 5, 6),
        expected_sql="CAST([4, 5, 6] AS INTEGER[3])",
    ),
    _DuckCase(
        field_name="nested_value",
        replacement=[
            {"label": "after", "scores": [4, 5]},
            {"label": "another", "scores": []},
        ],
        expected_sql=(
            "CAST("
            "[{'label': 'after', 'scores': [4, 5]}, "
            "{'label': 'another', 'scores': []}] "
            "AS STRUCT(label VARCHAR, scores INTEGER[])[])"
        ),
    ),
]


@beartype
@pytest.mark.parametrize(
    "case",
    _DUCK_CASES,
    ids=[case.field_name for case in _DUCK_CASES],
)
def test_duckdb_complex_types_round_trip(
    stable_test_dir: Path,
    case: _DuckCase,
) -> None:
    path = stable_test_dir / "complex.duckdb"
    initial_values = {
        "id": 1,
        "map_value": literal_column("MAP(['a'], [1])"),
        "struct_value": literal_column("{'label': 'before', 'score': 1}"),
        "variant_value": literal_column("CAST(1 AS VARIANT)"),
        "list_value": literal_column("[1, 2]"),
        "array_value": literal_column("CAST([1, 2, 3] AS INTEGER[3])"),
        "nested_value": literal_column(
            "CAST([{'label': 'before', 'scores': [1, 2]}] "
            "AS STRUCT(label VARCHAR, scores INTEGER[])[])"
        ),
    }

    _create_database(
        path,
        Backend.DUCKDB,
        _ComplexValue.__table__,
        [initial_values],
    )

    local_table = _ComplexValue.__table__.to_metadata(
        MetaData(),
        schema=None,
    )
    connection = duckdb.connect(str(path))

    try:
        expected = _execute(
            connection,
            select(literal_column(case.expected_sql)),
        ).fetchone()[0]
        original = _execute(
            connection,
            select(local_table.c[case.field_name]),
        ).fetchone()[0]
    finally:
        connection.close()

    provider = DuckDbRowProvider(
        databases=[
            SqlDatabase(
                name="complex_db",
                path=path,
                writes={
                    case.field_name: SqlWrite(
                        table="complex_values",
                        column=case.field_name,
                        keys=(SqlKey("id", "id"),),
                    ),
                },
            ),
        ],
        query=select(
            _ComplexValue.id,
            _ComplexValue.__table__.c[case.field_name],
        ),
        identity_fields=("id",),
    )

    try:
        current = provider.rows[0]
        assert current.model_dump(mode="python")[case.field_name] == original

        candidate = provider.schema.model_validate(
            {
                **current.model_dump(),
                case.field_name: case.replacement,
            }
        )
        refreshed = provider.write_data(
            position=0,
            current=current,
            candidate=candidate,
            path=(case.field_name,),
        )

        assert refreshed.model_dump(mode="python")[case.field_name] == expected
    finally:
        provider.close()

    connection = duckdb.connect(str(path))

    try:
        persisted = _execute(
            connection,
            select(local_table.c[case.field_name]),
        ).fetchone()[0]
        assert persisted == expected
    finally:
        connection.close()
