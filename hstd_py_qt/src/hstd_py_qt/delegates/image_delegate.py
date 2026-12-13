from pathlib import Path
from typing import override

from beartype import beartype
from PyQt6.QtCore import (
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QImage, QImageReader, QPainter
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)


class ImageLoaderSignals(QObject):
    done = pyqtSignal(str, QImage)


class ImageLoader(QRunnable):
    def __init__(self, path: str, size: QSize) -> None:
        super().__init__()
        self.path = path
        self.size = QSize(size)
        self.signals = ImageLoaderSignals()

    @override
    def run(self) -> None:
        reader = QImageReader(self.path)
        reader.setAutoTransform(True)
        source_size = reader.size()

        if source_size.isValid() and (
            self.size.width() < source_size.width()
            or self.size.height() < source_size.height()
        ):
            source_size.scale(
                self.size,
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            reader.setScaledSize(source_size)

        image = reader.read()
        self.signals.done.emit(self.path, image)


@beartype
class ImageDelegate(QStyledItemDelegate):
    def __init__(
        self,
        view: QAbstractItemView,
        # TODO: Later on, expose the image delegate size configuration in a more
        # appropriate manner.
        size: QSize = QSize(228, 228),
        thumbnail_size: QSize = QSize(480, 480),
        show_filename: bool = True,
        cache_limit: int = 256,
    ) -> None:
        super().__init__(view)

        from loguru import logger

        logger.debug("Created image delegate")

        if cache_limit < 1:
            raise ValueError(f"Image cache_limit must be positive, got {cache_limit}")

        self.view = view
        self.size = QSize(size)
        self.thumbnail_size = QSize(thumbnail_size)
        self.show_filename = show_filename
        self.cache_limit = cache_limit
        self.cache: dict[str, QImage] = {}
        self.pending: dict[str, ImageLoader] = {}
        self.pool = QThreadPool.globalInstance()

    @pyqtSlot(str, QImage)
    def on_done(self, path: str, image: QImage) -> None:
        self.pending.pop(path)
        self.cache[path] = image

        while self.cache_limit < len(self.cache):
            del self.cache[next(iter(self.cache))]

        self.view.viewport().update()

    def invalidate(self, path: Path) -> None:
        self.cache.pop(str(path), None)
        self.view.viewport().update()

    @override
    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QSize:
        label_height = option.fontMetrics.height() + 4 if self.show_filename else 0
        return QSize(
            self.size.width() + 8,
            self.size.height() + label_height + 8,
        )

    @override
    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        styled.text = ""

        style = (
            styled.widget.style() if styled.widget is not None else QApplication.style()
        )
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem,
            styled,
            painter,
            styled.widget,
        )

        path_value = index.data(Qt.ItemDataRole.EditRole)
        if path_value is None:
            path_value = index.data(Qt.ItemDataRole.DisplayRole)

        if path_value is None:
            return

        path = str(path_value)
        rect = styled.rect.adjusted(4, 4, -4, -4)
        label_height = styled.fontMetrics.height() + 4 if self.show_filename else 0
        picture = rect.adjusted(0, 0, 0, -label_height)

        image = self.cache.pop(path, None)
        if image is not None:
            self.cache[path] = image
        elif path not in self.pending:
            loader = ImageLoader(path, self.thumbnail_size)
            loader.signals.done.connect(self.on_done)
            self.pending[path] = loader
            self.pool.start(loader)

        painter.save()
        painter.setClipRect(styled.rect)

        if image is None or image.isNull():
            painter.drawText(
                picture,
                Qt.AlignmentFlag.AlignCenter,
                "loading…" if image is None else "no image",
            )
        elif picture.isValid():
            dimensions = image.size().scaled(
                picture.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            target = QRect(QPoint(), dimensions)
            target.moveCenter(picture.center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, image)

        if self.show_filename:
            label = QRect(
                rect.x(),
                rect.y() + picture.height(),
                rect.width(),
                label_height,
            )
            painter.drawText(
                label,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                styled.fontMetrics.elidedText(
                    Path(path).name,
                    Qt.TextElideMode.ElideRight,
                    max(0, label.width()),
                ),
            )

        painter.restore()
