import shutil
from pathlib import Path

import pytest
from beartype import beartype
from beartype.typing import Generator
from haxdex_core.hash_cache import HashCache
from PyQt6.QtCore import QCoreApplication
from sqlalchemy import Engine, create_engine

from haxdex.gui.common.directory_view_utils import (
    TEMPLATE_DIR,
    _populate_template_directory,
)


@pytest.fixture
def hash_cache(stable_test_dir: Path) -> HashCache:
    sqlite_path = stable_test_dir.joinpath("hash_cache.sqlite")
    return HashCache(database_path=sqlite_path)


@pytest.fixture
def index_cache_database(stable_test_dir: Path) -> Engine:
    sqlite_path = stable_test_dir.joinpath("index_cache.sqlite")
    return create_engine(f"sqlite+pysqlite:///{sqlite_path}", future=True)


@pytest.fixture(scope="session", autouse=True)
def setup_session():
    if TEMPLATE_DIR.exists():
        shutil.rmtree(TEMPLATE_DIR)


@pytest.fixture
def image_directory(request: pytest.FixtureRequest):
    """
    Fixture providing a temporary directory with 256 monotone color images (512x512).

    Uses a template directory at /tmp/haxdex_tests/image_template_directory
    to cache generated images and improve test speed by copying instead of regenerating.
    """
    # Ensure template directory is populated
    if not TEMPLATE_DIR.exists():
        _populate_template_directory(TEMPLATE_DIR)

    # Copy template to temporary directory
    dest_dir = get_test_dir(request) / "images"
    if dest_dir.exists():
        shutil.rmtree(dest_dir)

    shutil.copytree(TEMPLATE_DIR, dest_dir)

    yield dest_dir


@pytest.fixture(scope="session")
def qt_app():
    """Fixture providing QApplication instance."""
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.quit()


@pytest.fixture
def screenshot_dir(request: pytest.FixtureRequest):
    """Fixture providing directory for test screenshots."""
    screenshot_dir = get_test_dir(request) / "screenshots"
    screenshot_dir.mkdir(exist_ok=True, parents=True)
    yield screenshot_dir


@beartype
@pytest.fixture(scope="session", autouse=True)
def qt_core_app() -> Generator[QCoreApplication, None, None]:
    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
    yield app
